"""Срыв подтверждённой посадки: реальные API отмены, модерации и публикации."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import rideshare_disruption as disruption
from app.automatch import automatch_once
from app import safety_logic, services
from app.config import settings
from app.db import engine
from app.models import (Booking, BookingStatus, Incident, Notification, RequestResponse, Ride,
                        RideCategory, RideRequest, RideStatus, UserRole)
from app.routers import bookings, incidents, rides
from test_booking_segments import seed_route


@pytest.fixture
def clock(user_factory, monkeypatch):
    seed = user_factory("Часы проверки срыва")
    current = [datetime(2094, 5, 7, 8) + timedelta(days=40 * seed["id"])]
    for module in (disruption, bookings, incidents, rides, services, safety_logic):
        monkeypatch.setattr(module, "utcnow", lambda: current[0])
    monkeypatch.setattr(settings, "rideshare_disruption_enabled", True)
    return current


def ride_of(driver, when, **extra):
    with Session(engine) as session:
        ride = Ride(driver_id=driver["id"], from_city="Сибай", to_city="Акъяр", depart_at=when,
                    seats_total=4, seats_left=4, price=500, **extra)
        session.add(ride)
        session.commit()
        return ride.id


def booking_of(passenger, rid, now, **extra):
    with Session(engine) as session:
        booking = Booking(passenger_id=passenger["id"], ride_id=rid,
                          status=extra.pop("status", BookingStatus.confirmed), confirmed_at=now,
                          pickup_stop=extra.pop("pickup_stop", ""), dropoff_stop="", **extra)
        session.add(booking)
        session.commit()
        return booking.id


def cases(driver):
    with Session(engine) as session:
        return list(session.exec(select(Incident).where(
            Incident.respondent_id == driver["id"], Incident.type == disruption.INCIDENT_TYPE,
        ).order_by(Incident.id)).all())


def restrictions(now, driver):
    with Session(engine) as session:
        return disruption.active_restrictions(session, now, {driver["id"]})


def cancel(client, driver, rid, bid, *, whole=False, keyed=False, reason="not_going"):
    path = f"/rides/{rid}" if whole else f"/bookings/{bid}"
    path += "/commands/v1/cancel" if keyed else "/cancel"
    headers = {**driver["auth"]}
    if keyed:
        headers["Idempotency-Key"] = "cmd1_" + uuid4().hex
    body = {} if whole else {"json": {"reason": reason}}
    for _ in range(2):
        response = client.post(path, headers=headers, **body)
        assert response.status_code == 200, response.text


def new_case(client, user_factory, driver, now):
    passenger = user_factory("Пассажир срыва")
    rid = ride_of(driver, now + timedelta(hours=1))
    bid = booking_of(passenger, rid, now)
    cancel(client, driver, rid, bid)
    found = [case for case in cases(driver) if case.disruption_ride_id == rid]
    assert len(found) == 1
    return found[0].id


def revision(client, admin, iid):
    result = client.get("/admin/incidents", headers=admin["auth"])
    assert result.status_code == 200, result.text
    return next(row["disruption_revision"] for row in result.json() if row["id"] == iid)


def resolve(client, admin, iid, *, confirmed=True, expected=None, note="Обстоятельства проверены."):
    expected = revision(client, admin, iid) if expected is None else expected
    return client.post(f"/admin/incidents/{iid}/resolve", headers=admin["auth"], json={
        "expected_disruption_revision": expected,
        "resolution": disruption.CONFIRMED if confirmed else disruption.DISMISSED,
        "fault": "respondent" if confirmed else "none", "note": note,
    })


def confirm(client, admin, iid):
    result = resolve(client, admin, iid)
    assert result.status_code == 200, result.text
    return result.json()


def appeal(client, driver, iid, text="Прошу повторно проверить обстоятельства."):
    return client.post(f"/incidents/{iid}/appeal", headers=driver["auth"], json={"text": text})


def publish(client, driver, now):
    return client.post("/rides", headers=driver["auth"], json={
        "from_city": "Сибай", "to_city": "Акъяр", "depart_at": (now + timedelta(days=1)).isoformat() + "Z",
        "seats_total": 3, "price": 500,
    })


def incident_notes(driver, iid):
    with Session(engine) as session:
        return session.exec(select(Notification.id).where(
            Notification.user_id == driver["id"], Notification.ref_kind == "incident", Notification.ref_id == iid,
        ).order_by(Notification.id)).all()


@pytest.mark.parametrize("whole,keyed", [(False, False), (False, True), (True, False), (True, True)])
def test_cancellation_and_replay_record_one_system_case_per_ride(client, user_factory, clock, whole, keyed):
    driver = user_factory("Водитель отмены", role=UserRole.driver)
    first, second = user_factory("Первый пассажир"), user_factory("Второй пассажир")
    rid = ride_of(driver, clock[0] + timedelta(hours=3))
    bids = [booking_of(p, rid, clock[0]) for p in (first, second)]
    cancel(client, driver, rid, bids[0], whole=whole, keyed=keyed)
    if not whole:
        cancel(client, driver, rid, bids[1], keyed=keyed)
    rows = cases(driver)
    assert len(rows) == 1
    case = rows[0]
    assert case.reporter_id is None and case.reporter_role == "system"
    assert case.status == "awaiting_response" and case.disruption_ride_id == rid
    assert case.disruption_at == clock[0]
    assert not restrictions(clock[0], driver)
    assert len(incident_notes(driver, case.id)) == 1
    with Session(engine) as session:
        assert all(session.get(Booking, bid).status == BookingStatus.cancelled for bid in bids)


@pytest.mark.parametrize("scenario", [
    "early", "after_pickup", "pending", "passenger", "disabled", "onboard", "parcel", "unknown_stop",
])
def test_nonqualifying_cancellation_has_no_system_case(client, user_factory, clock, monkeypatch, scenario):
    driver = user_factory("Водитель исключения", role=UserRole.driver)
    passenger = user_factory("Пассажир исключения")
    delta = {"early": timedelta(hours=3, seconds=1), "after_pickup": timedelta(seconds=-1)}.get(
        scenario, timedelta(hours=1),
    )
    extra = {"category": RideCategory.parcel} if scenario == "parcel" else {}
    if scenario == "unknown_stop":
        extra["waypoints"] = "Ургаза"
    rid = ride_of(driver, clock[0] + delta, **extra)
    status = {"pending": BookingStatus.pending, "onboard": BookingStatus.onboard}.get(scenario, BookingStatus.confirmed)
    bid = booking_of(passenger, rid, clock[0], status=status,
                     pickup_stop="Ургаза" if scenario == "unknown_stop" else "")
    if scenario == "disabled":
        monkeypatch.setattr(settings, "rideshare_disruption_enabled", False)
    actor = passenger if scenario == "passenger" else driver
    cancel(client, actor, rid, bid)
    assert cases(driver) == []


@pytest.mark.parametrize("keyed", [False, True])
def test_no_show_label_requires_the_canonical_window_even_with_call_flag_off(client, user_factory, clock, monkeypatch, keyed):
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", False)
    driver = user_factory("Водитель проверяемой неявки", role=UserRole.driver)
    passenger = user_factory("Пассажир проверяемой неявки")
    departure = clock[0] + timedelta(hours=1)
    rid = ride_of(driver, departure)
    bid = booking_of(passenger, rid, clock[0])
    path = f"/bookings/{bid}/commands/v1/cancel" if keyed else f"/bookings/{bid}/cancel"
    headers = {**driver["auth"], **({"Idempotency-Key": "cmd1_" + uuid4().hex} if keyed else {})}
    early = client.post(path, headers=headers, json={"reason": "no_show"})
    assert early.status_code == 409 and early.json()["detail"]["code"] == "no_show_too_early"
    with Session(engine) as session:
        assert session.get(Booking, bid).status == BookingStatus.confirmed
    clock[0] = departure + bookings.NO_SHOW_WAIT
    cancel(client, driver, rid, bid, keyed=keyed, reason="no_show")
    assert cases(driver) == []
    with Session(engine) as session:
        assert session.get(Booking, bid).no_show


@pytest.mark.parametrize("minutes,expected", [(60, True), (61, False)])
def test_three_hours_are_measured_at_passenger_stop(client, user_factory, clock, minutes, expected):
    driver = user_factory("Водитель остановки", role=UserRole.driver)
    passenger = user_factory("Пассажир остановки")
    rid = ride_of(driver, clock[0] + timedelta(hours=2), waypoints="Ургаза",
                  stop_boarding_minutes_json=f"[{minutes}]")
    bid = booking_of(passenger, rid, clock[0], pickup_stop="Ургаза")
    cancel(client, driver, rid, bid)
    assert bool(cases(driver)) is expected


def test_resolution_requires_reason_and_current_revision(client, user_factory, clock):
    driver = user_factory("Водитель проверки вердикта", role=UserRole.driver)
    admin = user_factory("Модератор вердикта", role=UserRole.admin)
    iid = new_case(client, user_factory, driver, clock[0])
    for confirmed in (True, False):
        response = resolve(client, admin, iid, confirmed=confirmed, note=" ")
        assert response.status_code in (400, 422), response.text
    old_revision = revision(client, admin, iid)
    confirm(client, admin, iid)
    notes = incident_notes(driver, iid)
    response = resolve(client, admin, iid, expected=old_revision)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "disruption_revision_changed"
    assert incident_notes(driver, iid) == notes
    assert not restrictions(clock[0], driver)


@pytest.mark.parametrize("gap,blocked", [
    (timedelta(days=29), True), (timedelta(days=30), True), (timedelta(days=30, seconds=1), False),
])
def test_threshold_uses_event_window_and_has_exact_three_day_expiry(client, user_factory, clock, gap, blocked):
    driver = user_factory("Водитель окна событий", role=UserRole.driver)
    admin = user_factory("Модератор окна событий", role=UserRole.admin)
    first = new_case(client, user_factory, driver, clock[0])
    confirm(client, admin, first)
    clock[0] += gap
    second = new_case(client, user_factory, driver, clock[0])
    assert not restrictions(clock[0], driver)
    confirm(client, admin, second)
    expected = {driver["id"]: clock[0] + disruption.RESTRICTION} if blocked else {}
    assert restrictions(clock[0], driver) == expected
    if blocked:
        response = publish(client, driver, clock[0])
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == disruption.BLOCKED_CODE
        assert restrictions(clock[0] + disruption.RESTRICTION - timedelta(microseconds=1), driver) == expected
    assert not restrictions(clock[0] + disruption.RESTRICTION, driver)


def test_delayed_moderation_does_not_count_old_events_as_recent(client, user_factory, clock):
    driver = user_factory("Водитель давних событий", role=UserRole.driver)
    admin = user_factory("Модератор давних событий", role=UserRole.admin)
    old = new_case(client, user_factory, driver, clock[0])
    clock[0] += disruption.LOOKBACK + timedelta(seconds=1)
    confirm(client, admin, old)
    fresh = new_case(client, user_factory, driver, clock[0])
    confirm(client, admin, fresh)
    assert not restrictions(clock[0], driver)


def restricted_driver(client, user_factory, clock):
    driver = user_factory("Водитель ограничений", role=UserRole.driver)
    admin = user_factory("Модератор ограничений", role=UserRole.admin)
    first = new_case(client, user_factory, driver, clock[0])
    confirm(client, admin, first)
    second = new_case(client, user_factory, driver, clock[0])
    confirm(client, admin, second)
    assert restrictions(clock[0], driver) == {driver["id"]: clock[0] + disruption.RESTRICTION}
    return driver, admin, first, second


def test_regular_series_and_legacy_recurrence_are_refused_during_restriction(client, user_factory, clock):
    driver, _, _, _ = restricted_driver(client, user_factory, clock)
    now = clock[0]
    headers = {**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}
    draft = {"from_city": "Сибай", "to_city": "Акъяр", "seats_total": 3, "price": 450}
    dates = [(now + timedelta(days=offset)).isoformat() + "Z" for offset in (4, 5)]
    result = client.post("/rides/series", headers=headers, json={"ride": draft, "departures": dates})
    assert result.status_code == 200, result.text
    assert result.json()["failed"] == 2
    assert {row["code"] for row in result.json()["items"]} == {disruption.BLOCKED_CODE}
    legacy = client.post("/rides", headers=driver["auth"], json={
        **draft, "depart_at": dates[0], "recurrence": "weekly",
    })
    assert (legacy.status_code, legacy.json()["detail"]["code"]) == (409, disruption.BLOCKED_CODE)
    clock[0] += disruption.RESTRICTION
    replay = client.post("/rides/series", headers=headers, json={"ride": draft, "departures": dates})
    assert replay.status_code == 200 and replay.json()["failed"] == 2
    new_headers = {**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}
    published = client.post("/rides/series", headers=new_headers, json={"ride": draft, "departures": dates})
    assert published.status_code == 200 and published.json()["published"] == 2, published.text


def test_new_trip_offers_are_hidden_and_blocked_but_bound_offers_and_replays_work(
    client, user_factory, clock, monkeypatch,
):
    clock[0] = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    driver = user_factory("Водитель с откликами", role=UserRole.driver)
    admin = user_factory("Модератор откликов", role=UserRole.admin)
    passenger = user_factory("Владелец заявки")
    alternative = user_factory("Другой водитель", role=UserRole.driver)
    _, request_id = seed_route(driver, passenger, frm="Сибай", to="Акъяр")

    def offer(owner, rid, **body):
        return client.post(f"/requests/{rid}/respond", headers=owner["auth"], json=body)

    offered = offer(driver, request_id, price=100)
    assert offered.status_code == 200, offered.text
    offer_id = offered.json()["id"]
    shown = client.get(f"/requests/{request_id}/responses", headers=passenger["auth"]).json()
    acceptance = {"offer_version": shown[0]["offer_version"]}
    for _ in range(2):
        confirm(client, admin, new_case(client, user_factory, driver, clock[0]))

    rejected = client.post(f"/responses/{offer_id}/accept", headers=passenger["auth"], json=acceptance)
    assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "request_offer_unavailable"
    assert "until" not in rejected.json()["detail"]
    assert client.get(f"/requests/{request_id}/responses", headers=passenger["auth"]).json() == []
    mine = client.get("/responses/mine", headers=driver["auth"]).json()
    assert not next(r for r in mine if r["id"] == offer_id)["can_accept"]
    posted = offer(alternative, request_id, price=500)
    assert posted.status_code == 200, posted.text
    monkeypatch.setattr(settings, "automatch_enabled", True)
    monkeypatch.setattr(settings, "automatch_grace_sec", 0)
    with Session(engine) as session:
        assert session.get(RideRequest, request_id).status == "active"
        assert session.get(RequestResponse, offer_id).status == "offered"
        assert (request_id, posted.json()["id"]) in automatch_once(session, dry_run=True)

    second_passenger = user_factory("Пассажир действующего рейса")
    ride_id, second_request = seed_route(driver, second_passenger)
    refused = offer(driver, second_request, price=450)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == disruption.BLOCKED_CODE
    bound = offer(driver, second_request, ride_id=ride_id, price=450)
    assert bound.status_code == 200, bound.text
    bound_id = bound.json()["id"]
    bound_card = client.get(f"/requests/{second_request}/responses", headers=second_passenger["auth"]).json()[0]
    bound_terms = {"offer_version": bound_card["offer_version"]}
    accepted = client.post(f"/responses/{bound_id}/accept", headers=second_passenger["auth"], json=bound_terms)
    replay = client.post(f"/responses/{bound_id}/accept", headers=second_passenger["auth"], json=bound_terms)
    assert accepted.status_code == replay.status_code == 200, (accepted.text, replay.text)
    assert accepted.json() == replay.json()
    with Session(engine) as session:
        assert session.get(Booking, accepted.json()["booking_id"]).ride_id == ride_id


def test_third_case_does_not_extend_and_existing_trip_is_preserved(client, user_factory, clock):
    driver = user_factory("Водитель с действующим рейсом", role=UserRole.driver)
    admin = user_factory("Модератор действующего рейса", role=UserRole.admin)
    until = clock[0] + disruption.RESTRICTION
    passenger = user_factory("Пассажир действующего рейса")
    rid = ride_of(driver, clock[0] + timedelta(days=2))
    bid = booking_of(passenger, rid, clock[0])
    for _ in range(2):
        confirm(client, admin, new_case(client, user_factory, driver, clock[0]))
    with Session(engine) as session:
        assert session.get(Ride, rid).status == RideStatus.active
        assert session.get(Booking, bid).status == BookingStatus.confirmed
    clock[0] += timedelta(days=1)
    confirm(client, admin, new_case(client, user_factory, driver, clock[0]))
    assert restrictions(clock[0], driver) == {driver["id"]: until}
    with Session(engine) as session:
        assert session.get(Ride, rid).status == RideStatus.active
        assert session.get(Booking, bid).status == BookingStatus.confirmed
        assert not safety_logic.account_paused(session, driver["id"], refresh=False)
    clock[0] = until
    response = publish(client, driver, clock[0])
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("after_expiry", [False, True])
def test_upheld_appeal_keeps_original_end_and_retry_has_no_effect(client, user_factory, clock, after_expiry):
    driver, admin, first, _ = restricted_driver(client, user_factory, clock)
    until = clock[0] + disruption.RESTRICTION
    clock[0] += disruption.RESTRICTION + timedelta(seconds=1) if after_expiry else timedelta(days=1)
    response = appeal(client, driver, first)
    assert response.status_code == 200, response.text
    before_revision = revision(client, admin, first)
    before_notes = incident_notes(driver, first)
    retry = appeal(client, driver, first)
    assert retry.status_code in (200, 409), retry.text
    assert revision(client, admin, first) == before_revision
    assert incident_notes(driver, first) == before_notes
    result = confirm(client, admin, first)
    assert result["appeal_status"] == "upheld"
    assert restrictions(clock[0], driver) == ({} if after_expiry else {driver["id"]: until})
    assert not restrictions(until, driver)


def test_overturned_appeal_removes_its_restriction_without_new_charge(client, user_factory, clock):
    driver, admin, first, _ = restricted_driver(client, user_factory, clock)
    clock[0] += timedelta(days=1)
    assert appeal(client, driver, first).status_code == 200
    response = resolve(client, admin, first, confirmed=False)
    assert response.status_code == 200, response.text
    assert response.json()["appeal_status"] == "overturned"
    assert not restrictions(clock[0], driver)
    response = publish(client, driver, clock[0])
    assert response.status_code == 200, response.text
    with Session(engine) as session:
        assert session.get(Incident, first).disruption_confirmed_at is not None


@pytest.mark.parametrize("same_case", [False, True])
def test_postgres_concurrent_verdicts_serialize_per_driver_and_revision(client, user_factory, clock, same_case):
    if engine.dialect.name != "postgresql":
        pytest.skip("Нужны независимые транзакции PostgreSQL и настоящие блокировки строк")
    driver = user_factory("Водитель гонки решений", role=UserRole.driver)
    admin = user_factory("Модератор гонки решений", role=UserRole.admin)
    first = new_case(client, user_factory, driver, clock[0])
    second = first if same_case else new_case(client, user_factory, driver, clock[0])
    revisions = {iid: revision(client, admin, iid) for iid in (first, second)}
    barrier = Barrier(2, timeout=8)

    def decide(iid):
        barrier.wait()
        return resolve(client, admin, iid, expected=revisions[iid])

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(decide, iid) for iid in (first, second)]
        results = [future.result(timeout=20) for future in futures]
    assert sorted(result.status_code for result in results) == ([200, 409] if same_case else [200, 200])
    if same_case:
        rejected = next(result for result in results if result.status_code == 409)
        assert rejected.json()["detail"]["code"] == "disruption_revision_changed"
        assert not restrictions(clock[0], driver)
        assert len(incident_notes(driver, first)) == 2
    else:
        assert restrictions(clock[0], driver) == {driver["id"]: clock[0] + disruption.RESTRICTION}
        with Session(engine) as session:
            rows = session.exec(select(Incident).where(
                Incident.id.in_((first, second)), Incident.disruption_restriction_at.is_not(None),
            )).all()
            assert len(rows) == 1
