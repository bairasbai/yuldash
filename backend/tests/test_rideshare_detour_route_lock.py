from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import meeting_points, ride_seats
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, CommandReceipt, Ride, RideCategory, RideStatus, SafetyProfile, UserRole
from app.ride_stops import stop_point
from app.routers import meeting, rides
from app.timeutil import utcnow
from test_cancel_in_transit_honest import _board
from test_flows import _publish
from test_rideshare_detour_agreement import _agree, _confirm, _propose, trip as agreement_trip
from test_rideshare_detour_completion import _evidence, _fulfill
from test_rideshare_detour_emergency import _keyed


trip = agreement_trip


@pytest.fixture
def closable_trip(trip, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", True)
    return trip


def _close(client, driver, rid):
    return client.post(f"/rides/{rid}/close-detour-requests", headers=driver["auth"])


def _driver_ride(client, driver, rid):
    result = client.get("/driver/rides?status=all", headers=driver["auth"])
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store", result.text
    return next(ride for ride in result.json() if ride["id"] == rid)


def _locked_error(response):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "detour_route_locked" and detail["ru"] and detail["ba"]


@pytest.mark.parametrize(("reason", "code", "status"), [
    ("flag_off", "detour_route_lock_unavailable", 404),
    ("agreement_off", "detour_route_lock_unavailable", 404),
    ("legacy", "detour_route_lock_unavailable", 404),
    ("parcel", "detour_route_lock_unavailable", 404),
    ("departed", "detour_departed", 409),
    ("done", "trip_inactive", 409),
])
def test_initial_close_requires_enabled_active_passenger_ride(client, closable_trip, monkeypatch, reason, code, status):
    assert Settings(_env_file=None).rideshare_detour_route_lock_enabled is False
    driver, _, rid, _, _ = closable_trip
    if reason == "flag_off":
        monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", False)
    if reason == "agreement_off":
        monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    if reason == "legacy":
        monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        if reason == "parcel":
            ride.category = RideCategory.parcel
        if reason == "departed":
            ride.actual_departed_at = utcnow()
        if reason == "done":
            ride.status = RideStatus.done
        session.commit()
    state = _driver_ride(client, driver, rid)
    assert state["can_close_detour_requests"] is False and state["detour_requests_closed_at"] is None
    denied = _close(client, driver, rid)
    assert denied.status_code == status and denied.json()["detail"]["code"] == code, denied.text
    with Session(engine) as session:
        assert session.get(Ride, rid).detour_requests_closed_at is None


def test_only_owner_can_close_and_repeat_keeps_original_timestamp(client, closable_trip, monkeypatch):
    driver, passenger, rid, _, _ = closable_trip
    initial = _driver_ride(client, driver, rid)
    assert initial["can_close_detour_requests"] is True and initial["detour_requests_closed_at"] is None
    assert initial["status"] == "active" and initial["price"] == 300 and initial["seats_booked"] == 0
    outsider = client.get("/driver/rides?status=all", headers=passenger["auth"])
    assert outsider.status_code == 200 and outsider.json() == []
    assert _close(client, passenger, rid).status_code == 403
    first = _close(client, driver, rid)
    assert first.status_code == 200, first.text
    stamp = datetime.fromisoformat(first.json()["detour_requests_closed_at"])
    assert (first.json()["id"], stamp.utcoffset()) == (rid, timedelta(0))
    state = _driver_ride(client, driver, rid)
    assert state["can_close_detour_requests"] is False
    assert state["detour_requests_closed_at"] == first.json()["detour_requests_closed_at"]
    assert state["terms_version"] == initial["terms_version"]
    private_fields = {"can_close_detour_requests", "detour_requests_closed_at"}
    detail = client.get(f"/rides/{rid}", headers=passenger["auth"])
    assert detail.status_code == 200 and private_fields.isdisjoint(detail.json()), detail.text
    feed = client.get("/rides", params={"from_city": "Сибай", "to_city": "Акъяр", "date": "2030-01-01"})
    assert feed.status_code == 200, feed.text
    public_ride = next(item for item in feed.json() if item["id"] == rid)
    assert private_fields.isdisjoint(public_ride)
    assert _close(client, passenger, rid).status_code == 403
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        assert ride.detour_requests_closed_at == stamp.replace(tzinfo=None)
        ride.status = RideStatus.done
        ride.actual_departed_at = utcnow()
        session.commit()
    monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", False)
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    assert _close(client, driver, rid).json() == first.json()
    archived = _driver_ride(client, driver, rid)
    assert archived["detour_requests_closed_at"] == first.json()["detour_requests_closed_at"]
    assert archived["status"] == "done" and archived["can_close_detour_requests"] is False


def test_publication_response_keeps_driver_detour_controls_out(client, user_factory):
    driver = user_factory("Водитель нового рейса", role=UserRole.driver)
    published = _publish(client, driver)
    assert {"can_close_detour_requests", "detour_requests_closed_at"}.isdisjoint(published)


def test_driver_capability_read_respects_account_pause_without_database_writes(client, closable_trip):
    driver, _, rid, _, _ = closable_trip
    with Session(engine) as session:
        session.add(SafetyProfile(user_id=driver["id"], suspended_until=utcnow() + timedelta(hours=1)))
        session.commit()
    writes = []

    def capture_write(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ", "REPLACE ")):
            writes.append(statement)

    event.listen(engine, "before_cursor_execute", capture_write)
    try:
        state = _driver_ride(client, driver, rid)
    finally:
        event.remove(engine, "before_cursor_execute", capture_write)
    assert state["can_close_detour_requests"] is False and state["detour_requests_closed_at"] is None
    assert not writes
    assert _close(client, driver, rid).status_code == 403


@pytest.mark.parametrize(("kind", "fallback"), [("pickup", "Ургаза"), ("dropoff", "Бурибай")])
def test_close_hides_only_new_detours_and_survives_actual_reschedule(
    client, closable_trip, monkeypatch, kind, fallback,
):
    driver, passenger, rid, bid, _ = closable_trip
    _confirm(client, driver, bid)
    state_path = f"/bookings/{bid}/detour"
    state = client.get(state_path, headers=passenger["auth"]).json()
    assert state["request_fallbacks"][kind] == fallback
    first = _close(client, driver, rid)
    assert first.status_code == 200, first.text
    monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", False)
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        point = stop_point(ride, fallback)
        depart = (ride.depart_at + timedelta(hours=1)).replace(tzinfo=timezone.utc)
        version = ride.terms_version
    moved = client.post(f"/rides/{rid}/reschedule", headers=driver["auth"],
                        json={"depart_at": depart.isoformat(), "expected_terms_version": version})
    assert moved.status_code == 200, moved.text
    assert "detour_requests_closed_at" not in moved.json()
    assert _close(client, driver, rid).json() == first.json()
    state = client.get(state_path, headers=passenger["auth"]).json()
    assert state["fallbacks"][kind] == fallback and state["request_fallbacks"] == {}
    coordinates = {"lat": point.lat, "lng": point.lng}
    _locked_error(_propose(client, passenger, bid, coordinates, kind=kind, fallback=fallback))
    ordinary = _propose(client, passenger, bid, coordinates, kind=kind, fallback=None)
    assert ordinary.status_code == 200, ordinary.text


def test_closed_route_keeps_the_original_proposal_answer_and_fulfillment(client, closable_trip, monkeypatch):
    driver, passenger, rid, bid, point = closable_trip
    _confirm(client, driver, bid)
    original = _propose(client, passenger, bid, point)
    assert original.status_code == 200, original.text
    assert _close(client, driver, rid).status_code == 200
    duplicate = _propose(client, passenger, bid, point)
    assert duplicate.status_code == 200 and duplicate.json()["already"] is True, duplicate.text
    changed = _propose(client, passenger, bid, {**point, "note": "У ворот"})
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "meeting_point_stale", changed.text
    _locked_error(_propose(client, passenger, bid, point, version=1, proposal_id="new-after-close"))

    accepted = _agree(client, driver, bid)
    assert accepted.status_code == 200 and accepted.json()["meeting_version"] == 2, accepted.text
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        ride.depart_at = utcnow() + timedelta(minutes=1)
        session.commit()
    monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", False)
    _board(client, driver, bid)
    proof = _evidence(client, passenger, bid, "pickup")
    fulfilled = _fulfill(client, passenger, bid, proof)
    assert fulfilled.status_code == 200 and fulfilled.json()["fulfilled_at"], fulfilled.text


def test_existing_detour_booking_replays_and_new_request_gets_a_stable_refusal(
    client, closable_trip, monkeypatch, user_factory,
):
    driver, passenger, rid, bid, _ = closable_trip
    newcomer = user_factory("Пассажир без брони")
    payload = {"ride_id": rid, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай", "route_detour": True}
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 180)
    with Session(engine) as session:
        session.get(Ride, rid).depart_at = utcnow() + timedelta(hours=1)
        session.commit()

    # #505 still allows the raw booking inside the last three hours.
    before = client.post("/bookings", headers=newcomer["auth"], json=payload)
    assert before.status_code == 200, before.text
    assert _close(client, driver, rid).status_code == 200
    replay = client.post("/bookings", headers=passenger["auth"], json=payload)
    assert replay.status_code == 200 and replay.json()["id"] == bid, replay.text
    _confirm(client, driver, bid)

    later = user_factory("Новая заявка после закрытия")
    _locked_error(client.post("/bookings", headers=later["auth"], json=payload))
    keyed = _keyed(later)
    first = client.post("/bookings", headers=keyed, json=payload)
    _locked_error(first)
    monkeypatch.setattr(settings, "rideshare_detour_route_lock_enabled", False)
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    _locked_error(client.post("/bookings", headers=later["auth"], json=payload))
    again = client.post("/bookings", headers=keyed, json=payload)
    assert again.status_code == 409 and again.json() == first.json(), again.text
    with Session(engine) as session:
        receipt = session.exec(select(CommandReceipt).where(CommandReceipt.request_key == keyed["Idempotency-Key"])).one()
        assert (receipt.state, receipt.result_code) == ("rejected", "detour_route_locked")
        assert session.exec(select(Booking).where(Booking.passenger_id == later["id"])).first() is None
    normal = client.post("/bookings", headers=later["auth"], json=payload | {"route_detour": False})
    assert normal.status_code == 200, normal.text


@pytest.mark.parametrize("raw_booking", [False, True])
def test_requests_see_the_close_committed_during_moderation(
    client, closable_trip, monkeypatch, user_factory, raw_booking,
):
    driver, passenger, rid, bid, point = closable_trip
    _confirm(client, driver, bid)
    moderated = []

    def close_on_moderation(note, user_id, *, session, **kwargs):
        moderated.append(note)
        session.commit()
        with Session(engine) as closing_session:
            closing_session.get(Ride, rid).detour_requests_closed_at = utcnow()
            closing_session.commit()

    monkeypatch.setattr(meeting_points, "moderate_open_text", close_on_moderation)
    coordinates = {**point, "note": "У ворот"}
    if raw_booking:
        newcomer = user_factory("Новая заявка при модерации")
        response = client.post("/bookings", headers=newcomer["auth"], json={
            "ride_id": rid, "pickup_stop": "Ургаза", "route_detour": True, "meeting": coordinates,
        })
    else:
        response = _propose(client, passenger, bid, coordinates)
    _locked_error(response)
    assert moderated == ["У ворот"]


@pytest.mark.skipif(engine.dialect.name != "sqlite", reason="exercises the SQLite write predicate")
def test_sqlite_booking_rechecks_detour_when_closed_after_read(client, closable_trip, monkeypatch, user_factory):
    driver, _, rid, _, _ = closable_trip
    newcomer = user_factory("Новичок в гонке брони с закрытием")
    original = ride_seats.check_manual_request
    closed = False

    def close_before_write(session, ride, **kwargs):
        nonlocal closed
        if not closed:
            closed = True
            assert ride.detour_requests_closed_at is None
            # Another connection commits after _book has read the original row.
            with Session(engine) as other:
                other.get(Ride, rid).detour_requests_closed_at = utcnow()
                other.commit()
        return original(session, ride, **kwargs)

    monkeypatch.setattr(ride_seats, "check_manual_request", close_before_write)
    denied = client.post("/bookings", headers=newcomer["auth"], json={
        "ride_id": rid, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай", "route_detour": True,
    })
    _locked_error(denied)
    assert closed and _close(client, driver, rid).status_code == 200


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("close_first", [True, False])
def test_close_and_propose_serialize_in_both_orders(client, closable_trip, monkeypatch, close_first):
    driver, passenger, rid, bid, point = closable_trip
    _confirm(client, driver, bid)
    first_locked, second_started, release = Event(), Event(), Event()

    def controlled_clock():
        first_locked.set()
        if not release.wait(timeout=10):
            raise TimeoutError("concurrent contender did not reach the ride lock")
        return utcnow()

    def on_select(conn, cursor, statement, parameters, context, executemany):
        query = " ".join(statement.lower().split())
        if first_locked.is_set() and " from ride where ride.id " in query and query.endswith(" for update"):
            second_started.set()

    monkeypatch.setattr(rides if close_first else meeting, "utcnow", controlled_clock)
    event.listen(engine, "before_cursor_execute", on_select)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            close = lambda: _close(client, driver, rid)
            propose = lambda: _propose(client, passenger, bid, point)
            first = pool.submit(close if close_first else propose)
            try:
                assert first_locked.wait(timeout=10)
                second = pool.submit(propose if close_first else close)
                assert second_started.wait(timeout=10)
                assert not second.done()
            finally:
                release.set()
            first_result, second_result = first.result(timeout=20), second.result(timeout=20)
    finally:
        event.remove(engine, "before_cursor_execute", on_select)

    if close_first:
        assert first_result.status_code == 200, first_result.text
        _locked_error(second_result)
        with Session(engine) as session:
            booking = session.get(Booking, bid)
            assert not booking.meet_proposal and booking.meet_version == 0
    else:
        assert first_result.status_code == second_result.status_code == 200
        repeat = _propose(client, passenger, bid, point)
        assert repeat.status_code == 200 and repeat.json()["already"] is True
        assert _agree(client, driver, bid).status_code == 200
