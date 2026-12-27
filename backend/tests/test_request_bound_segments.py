"""Предложение своего опубликованного рейса не создаёт второй рейс и не теряет участок."""
from concurrent.futures import ThreadPoolExecutor
from offer_consent_support import accept_displayed_offer
from datetime import timedelta
from threading import Barrier, Event, local
from types import SimpleNamespace

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.sql.dml import Update
from sqlmodel import Session, select

from app import antifraud, cleanup
from app.config import settings
from app.db import engine
from app.models import Block, Booking, BookingStatus, Notification, RequestResponse, Ride, RideRequest, RideStatus, SafetyProfile, User, UserRole
from app.routers import requests as requests_mod
from app.timeutil import utcnow
from test_booking_segments import seed_route


@pytest.fixture
def deal(client, user_factory):
    driver = user_factory("Bound driver", role=UserRole.driver, gender="female")
    passenger = user_factory("Bound passenger", gender="female")
    rid, reqid = seed_route(driver, passenger)
    return driver, passenger, rid, reqid


def offer(client, driver, reqid, rid):
    result = client.post(f"/requests/{reqid}/respond", headers=driver["auth"],
                         json={"ride_id": rid, "price": 450})
    assert result.status_code == 200, result.text
    return result.json()["id"]


def accept(client, passenger, respid):
    return accept_displayed_offer(client, respid, passenger["auth"])


def stored(rid, reqid, respid):
    with Session(engine) as session:
        return (session.get(Ride, rid).seats_left, session.get(RideRequest, reqid).status,
                session.get(RequestResponse, respid).status,
                [b.id for b in session.exec(select(Booking).where(Booking.ride_id == rid)).all()])


def test_bound_response_is_visible_before_accept_and_repeated_accept_returns_the_same_booking(client, deal, monkeypatch):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    shown = client.get(f"/requests/{reqid}/responses", headers=passenger["auth"])
    assert shown.status_code == 200
    row = next(r for r in shown.json() if r["id"] == respid)
    assert (row["ride_id"], row["pickup_stop"], row["dropoff_stop"]) == (rid, "Ургаза", "Бурибай")
    assert (row["ride_from_city"], row["ride_to_city"]) == ("Сибай", "Акъяр")
    assert row["ride_depart_at"] and "phone" not in row
    with Session(engine) as session:
        before = len(session.exec(select(Ride).where(Ride.driver_id == driver["id"])).all())
    confirmed_at = utcnow()
    monkeypatch.setattr(requests_mod, "utcnow", lambda: confirmed_at)
    accepted = accept(client, passenger, respid)
    assert accepted.status_code == 200, accepted.text
    bid = accepted.json()["booking_id"]
    monkeypatch.setattr(requests_mod, "utcnow", lambda: confirmed_at + timedelta(seconds=30))
    again = accept(client, passenger, respid)
    assert again.status_code == 200 and again.json()["booking_id"] == bid, again.text
    assert stored(rid, reqid, respid) == (2, "matched", "accepted", [bid])
    with Session(engine) as session:
        booking, ride, resp = session.get(Booking, bid), session.get(Ride, rid), session.get(RequestResponse, respid)
        assert booking.status == BookingStatus.confirmed
        assert booking.confirmed_at == confirmed_at
        assert (booking.pickup_stop, booking.dropoff_stop) == ("Ургаза", "Бурибай")
        assert booking.price == 450 and ride.price == 700 and resp.booking_id == bid
        assert len(session.exec(select(Ride).where(Ride.driver_id == driver["id"])).all()) == before


def test_repeated_accept_does_not_backfill_an_old_confirmed_booking(client, deal):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    accepted = accept(client, passenger, respid)
    assert accepted.status_code == 200, accepted.text
    bid = accepted.json()["booking_id"]
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.confirmed_at = None
        session.commit()

    again = accept(client, passenger, respid)
    assert again.status_code == 200 and again.json()["booking_id"] == bid
    with Session(engine) as session:
        assert session.get(Booking, bid).confirmed_at is None


def test_emergency_cancel_keeps_report_window_and_point_for_a_newly_accepted_offer(client, deal, user_factory):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    accepted = accept(client, passenger, respid)
    assert accepted.status_code == 200, accepted.text
    bid = accepted.json()["booking_id"]
    cancelled_at = utcnow()
    synthetic_point = "Синтетическая точка встречи"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.status = BookingStatus.cancelled
        booking.cancel_reason = "detour_emergency_breakdown"
        booking.cancelled_at = cancelled_at
        booking.meet_note = synthetic_point
        departure = session.get(Ride, rid).depart_at
        session.commit()

    role = client.get(f"/bookings/{bid}/role", headers=passenger["auth"])
    assert role.status_code == 200 and role.json()["problem_report_sec"] > 0
    details = client.get(f"/bookings/{bid}/details", headers=passenger["auth"])
    assert details.status_code == 200
    assert details.json()["overbooking_report_driver_id"] == driver["id"]
    assert details.json()["contact_unlocked"] is False
    outsider = user_factory("Outside request cancel viewer")
    assert client.get(f"/bookings/{bid}/details", headers=outsider["auth"]).status_code == 403

    cleanup.scrub_meeting_points(now=cancelled_at)
    with Session(engine) as session:
        assert session.get(Booking, bid).meet_note == synthetic_point
    expiry = departure + timedelta(days=settings.meeting_point_keep_days + 1)
    cleanup.scrub_meeting_points(now=expiry)
    with Session(engine) as session:
        assert session.get(Booking, bid).meet_note == ""


def test_accepted_booking_can_be_recovered_from_either_response_list(client, deal, user_factory):
    driver, passenger, rid, reqid = deal
    stranger = user_factory("Outside reviewer")
    admin = user_factory("Support reviewer", role=UserRole.admin)
    respid = offer(client, driver, reqid, rid)
    owner_path = f"/requests/{reqid}/responses"
    assert client.get(owner_path, headers=passenger["auth"]).json()[0].get("accepted_booking_id") is None
    accepted = accept(client, passenger, respid)
    assert accepted.status_code == 200, accepted.text
    bid = accepted.json()["booking_id"]

    # Simulate a lost POST response. Only fresh, read-only lists are needed on restart.
    for path, actor in ((owner_path, passenger), ("/responses/mine", driver)):
        response = client.get(path, headers=actor["auth"])
        assert response.status_code == 200, response.text
        row = next(r for r in response.json() if r["id"] == respid)
        assert row.get("accepted_booking_id") == bid
        assert not row["can_accept"]
        assert "phone" not in row
    assert client.get(owner_path, headers=stranger["auth"]).status_code == 403
    support = client.get(owner_path, headers=admin["auth"])
    assert support.status_code == 200, support.text
    assert support.json()[0].get("accepted_booking_id") is None
    assert stored(rid, reqid, respid) == (2, "matched", "accepted", [bid])


def test_inconsistent_accepted_booking_link_is_not_recoverable(client, deal, user_factory):
    driver, passenger, rid, reqid = deal
    other = user_factory("Other rider")
    respid = offer(client, driver, reqid, rid)
    accepted = accept(client, passenger, respid)
    assert accepted.status_code == 200, accepted.text
    with Session(engine) as session:
        booking = session.get(Booking, accepted.json()["booking_id"])
        booking.passenger_id = other["id"]
        session.add(booking)
        session.commit()
    owner_row = client.get(f"/requests/{reqid}/responses", headers=passenger["auth"]).json()[0]
    driver_row = client.get("/responses/mine", headers=driver["auth"]).json()[0]
    assert owner_row.get("accepted_booking_id") is None
    assert driver_row.get("accepted_booking_id") is None
    assert driver_row["pickup_stop"] is None and driver_row["dropoff_stop"] is None


def test_named_request_confirmation_keeps_one_booking_in_the_original_ride(client, deal):
    driver, passenger, rid, _ = deal
    named = client.post("/requests/for-another", headers=passenger["auth"], json={
        "from_city": "Ургаза", "to_city": "Бурибай", "for_relative_name": "Тест Пассажир",
    })
    assert named.status_code == 200, named.text
    reqid = named.json()["id"]
    respid = offer(client, driver, reqid, rid)
    path = f"/responses/{respid}/traveler-confirmation"
    listed = f"/requests/{reqid}/responses"
    assert client.get(listed, headers=driver["auth"]).status_code == 403
    assert [row["id"] for row in client.get(listed, headers=passenger["auth"]).json()] == [respid]
    old = accept(client, passenger, respid)
    assert old.status_code == 409 and old.json()["detail"]["code"] == "request_traveler_confirmation_required"
    assert stored(rid, reqid, respid) == (3, "active", "offered", [])
    offer_view = client.get(path, headers=passenger["auth"])
    assert offer_view.status_code == 200 and offer_view.json()["ride_id"] == rid
    assert offer_view.json()["for_another"] is True
    headers = {**passenger["auth"], "Idempotency-Key": "test-traveler-bound-confirmation"}
    body = {"version": offer_view.json()["version"], "for_another": True, "traveler_name": "Тест Пассажир"}

    accepted = client.post(path, headers=headers, json=body)
    assert accepted.status_code == 200, accepted.text
    bid = accepted.json()["booking_id"]
    assert client.post(path, headers=headers, json=body).json() == accepted.json()
    assert client.get(path, headers=passenger["auth"]).json() == {"state": "accepted", "booking_id": bid}
    assert stored(rid, reqid, respid) == (2, "matched", "accepted", [bid])
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.ride_id == rid and booking.traveler_name == body["traveler_name"]
        assert (booking.pickup_stop, booking.dropoff_stop, booking.price) == ("Ургаза", "Бурибай", 450)
        assert session.exec(select(Ride.id).where(Ride.driver_id == driver["id"])).all() == [rid]


def test_flagged_bound_offer_is_committed_before_moderation_log(client, deal, monkeypatch):
    driver, _, ride_id, request_id = deal
    comment = "У вокзала, звоните 8 917 000-00-00"
    real_log = antifraud.log_text_flag
    logged = []

    def check_committed(session, user_id, kind, place, ref_id):
        with Session(engine) as reader:
            row = reader.exec(select(RequestResponse).where(
                RequestResponse.request_id == request_id,
                RequestResponse.driver_id == driver["id"],
            )).one_or_none()
            logged.append((row.id if row else None, kind, place))
        real_log(session, user_id, kind, place, ref_id)

    monkeypatch.setattr(antifraud, "log_text_flag", check_committed)
    url = f"/requests/{request_id}/respond"
    data = {"ride_id": ride_id, "price": 450, "comment": comment}
    first = client.post(url, headers=driver["auth"], json=data)
    repeat = client.post(url, headers=driver["auth"], json=data)
    assert first.status_code == repeat.status_code == 200, first.text
    response_id = first.json()["id"]
    assert repeat.json()["id"] == response_id
    assert logged == [(response_id, "contact", "response")]
    with Session(engine) as session:
        assert session.get(RequestResponse, response_id).comment == comment


@pytest.mark.parametrize("profile_needs_refresh", [False, True])
def test_bound_offer_holds_route_and_request_locks_while_capturing_terms(
    client, deal, monkeypatch, profile_needs_refresh,
):
    driver, passenger, ride_id, request_id = deal
    if profile_needs_refresh:
        with Session(engine) as session:
            session.add(SafetyProfile(
                user_id=passenger["id"], standing="suspended", suspended_until=utcnow() - timedelta(days=1),
            ))
            session.commit()
    real_snapshot = requests_mod.request_segments.snapshot
    contended = []

    def check_locks(ride, req):
        for model, row_id in ((RideRequest, request_id), (Ride, ride_id)):
            with Session(engine) as writer:
                sqlite = writer.get_bind().dialect.name == "sqlite"
                if sqlite:
                    previous_timeout = writer.exec(text("PRAGMA busy_timeout")).scalar_one()
                    writer.execute(text("PRAGMA busy_timeout = 20"))
                try:
                    if sqlite:
                        writer.execute(update(model).where(model.id == row_id).values(id=model.id))
                    else:
                        writer.exec(select(model.id).where(model.id == row_id).with_for_update(nowait=True))
                except OperationalError as error:
                    if sqlite:
                        assert error.orig.sqlite_errorname == "SQLITE_BUSY"
                    else:
                        assert error.orig.pgcode == "55P03"
                    contended.append(model)
                finally:
                    if sqlite:
                        writer.execute(text(f"PRAGMA busy_timeout = {previous_timeout}"))
        return real_snapshot(ride, req)

    monkeypatch.setattr(requests_mod.request_segments, "snapshot", check_locks)
    offer(client, driver, request_id, ride_id)
    assert contended == [RideRequest, Ride]


def test_concurrent_bound_offer_replay_keeps_one_response(client, deal, monkeypatch):
    driver, _, ride_id, request_id = deal
    first_logged = Event()
    release_first = Event()
    real_log = antifraud.log_text_flag

    def hold_first_reply(session, user_id, kind, place, ref_id):
        real_log(session, user_id, kind, place, ref_id)
        if not first_logged.is_set():
            first_logged.set()
            assert release_first.wait(5), "Повтор не получил ответ параллельно первой отправке"

    monkeypatch.setattr(antifraud, "log_text_flag", hold_first_reply)
    url = f"/requests/{request_id}/respond"
    data = {"ride_id": ride_id, "price": 450, "comment": "У вокзала, звоните 8 917 000-00-00"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(client.post, url, headers=driver["auth"], json=data)
        try:
            assert first_logged.wait(5), "Первая отправка не дошла до записи метки"
            repeat = pool.submit(client.post, url, headers=driver["auth"], json=data).result(timeout=5)
        finally:
            release_first.set()
        first = first_future.result(timeout=5)

    assert first.status_code == repeat.status_code == 200, (first.text, repeat.text)
    response_id = first.json()["id"]
    assert repeat.json()["id"] == response_id
    with Session(engine) as session:
        assert session.exec(select(RequestResponse.id).where(
            RequestResponse.request_id == request_id,
            RequestResponse.driver_id == driver["id"],
        )).all() == [response_id]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_accept_keeps_bound_offer_locks_with_expired_safety_standing(client, deal, monkeypatch):
    driver, passenger, ride_id, request_id = deal
    response_id = offer(client, driver, request_id, ride_id)
    with Session(engine) as session:
        session.add(SafetyProfile(
            user_id=passenger["id"], standing="suspended", suspended_until=utcnow() - timedelta(days=1),
        ))
        session.commit()

    real_snapshot = requests_mod.request_segments.snapshot
    contended = []

    def check_locks(ride, req):
        for model, row_id in ((RideRequest, request_id), (RequestResponse, response_id), (Ride, ride_id)):
            with Session(engine) as competing:
                try:
                    competing.exec(select(model.id).where(model.id == row_id).with_for_update(nowait=True))
                except OperationalError as error:
                    assert error.orig.pgcode == "55P03"
                    contended.append(model)
        return real_snapshot(ride, req)

    monkeypatch.setattr(requests_mod.request_segments, "snapshot", check_locks)
    with Session(engine) as session:
        row = session.get(RequestResponse, response_id)
        booking = requests_mod.accept_request_response(session, row)
        assert booking.ride_id == ride_id
    assert contended == [RideRequest, RequestResponse, Ride]


def test_repeat_respond_cannot_silently_rebind_an_offer(client, deal):
    driver, _, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    same = client.post(f"/requests/{reqid}/respond", headers=driver["auth"], json={"ride_id": rid})
    assert same.status_code == 200 and same.json()["id"] == respid
    old_path = client.post(f"/requests/{reqid}/respond", headers=driver["auth"], json={})
    assert old_path.status_code == 409


def test_cannot_offer_someone_elses_ride(client, deal, user_factory):
    _, _, rid, reqid = deal
    other_driver = user_factory("Other bound driver", role=UserRole.driver)
    result = client.post(f"/requests/{reqid}/respond", headers=other_driver["auth"], json={"ride_id": rid})
    assert result.status_code == 403


@pytest.mark.parametrize("change", ["route", "depart", "request", "cancelled", "full"])
def test_changed_conditions_leave_request_and_seats_untouched(client, deal, change):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    with Session(engine) as session:
        ride, req = session.get(Ride, rid), session.get(RideRequest, reqid)
        if change == "route":
            ride.waypoints = "Бурибай | Ургаза"
        elif change == "depart":
            ride.depart_at += timedelta(minutes=10)
        elif change == "request":
            req.seats = 2
        elif change == "cancelled":
            ride.status = RideStatus.cancelled
        else:
            ride.seats_left = 0
        session.add(ride)
        session.add(req)
        session.commit()
    result = accept(client, passenger, respid)
    assert result.status_code == 409, result.text
    assert stored(rid, reqid, respid) == (0 if change == "full" else 3, "active", "offered", [])


def test_two_accepted_requests_cannot_take_the_last_seat_twice(client, deal, user_factory):
    driver, passenger, rid, reqid = deal
    other_passenger = user_factory("Another bound passenger")
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        ride.seats_left = ride.seats_total = 1
        req = session.get(RideRequest, reqid)
        other = RideRequest(passenger_id=other_passenger["id"], from_city=req.from_city,
                            to_city=req.to_city, desired_at=req.desired_at)
        session.add(ride)
        session.add(other)
        session.commit()
        other_id = other.id
    first = offer(client, driver, reqid, rid)
    second = offer(client, driver, other_id, rid)
    assert accept(client, passenger, first).status_code == 200
    assert accept(client, other_passenger, second).status_code == 409
    assert stored(rid, other_id, second)[0:3] == (0, "active", "offered")
    assert len(stored(rid, other_id, second)[3]) == 1



@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_two_manual_confirmations_race_for_the_last_bound_seat_pg(client, deal, user_factory, monkeypatch):
    driver, passenger, ride_id, request_id = deal
    second_passenger = user_factory("Second synthetic passenger", gender="female")
    with Session(engine) as session:
        ride, req = session.get(Ride, ride_id), session.get(RideRequest, request_id)
        ride.seats_left = ride.seats_total = 1
        second = RideRequest(passenger_id=second_passenger["id"], from_city=req.from_city,
                             to_city=req.to_city, desired_at=req.desired_at)
        session.add_all([ride, second])
        session.commit()
        second_request = second.id

    first_response = offer(client, driver, request_id, ride_id)
    second_response = offer(client, driver, second_request, ride_id)
    ready = Barrier(2)
    worker = local()
    check_parties = requests_mod.may_ride_together

    def meet_before_ride_lock(*args, **kwargs):
        ok = check_parties(*args, **kwargs)
        if not getattr(worker, 'met', False):
            worker.met = True
            ready.wait(timeout=10)
        return ok

    with monkeypatch.context() as patch:
        patch.setattr(requests_mod, "may_ride_together", meet_before_ride_lock)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(accept, client, passenger, first_response)
            second = pool.submit(accept, client, second_passenger, second_response)
            replies = [first.result(timeout=20), second.result(timeout=20)]

    assert sorted(r.status_code for r in replies) == [200, 409], [r.text for r in replies]
    winner = 0 if replies[0].status_code == 200 else 1
    booking_id = replies[winner].json()["booking_id"]
    arguments = [(passenger, request_id, first_response), (second_passenger, second_request, second_response)]
    winner_user, winner_request, winner_response = arguments[winner]
    _, loser_request, loser_response = arguments[1 - winner]
    assert stored(ride_id, winner_request, winner_response) == (0, "matched", "accepted", [booking_id])
    assert stored(ride_id, loser_request, loser_response) == (0, "active", "offered", [booking_id])
    assert accept(client, winner_user, winner_response).json() == {"booking_id": booking_id}
    with Session(engine) as session:
        note = session.exec(select(Notification).where(
            Notification.user_id == driver["id"], Notification.title_ru == "Заявку приняли",
        )).one()
        assert note.ref_kind == "booking" and note.ref_id == booking_id


@pytest.mark.parametrize("failure_at", ["before_commit", "after_commit"])
def test_bound_accept_commits_competing_responses_and_inbox_atomically(
    client, deal, user_factory, monkeypatch, failure_at,
):
    driver, passenger, ride_id, request_id = deal
    other_driver = user_factory("Other synthetic driver", role=UserRole.driver, gender="female")
    selected = offer(client, driver, request_id, ride_id)
    second = client.post(f"/requests/{request_id}/respond", headers=other_driver["auth"], json={"price": 460})
    assert second.status_code == 200, second.text
    competing = second.json()["id"]

    def notes_and_competing_status():
        with Session(engine) as session:
            note_rows = session.exec(select(Notification).where(
                Notification.user_id.in_([driver["id"], other_driver["id"]]),
                Notification.title_ru.in_(["Заявку приняли", "Заявку закрыли"]),
            )).all()
            return sorted((n.user_id, n.title_ru, n.ref_kind, n.ref_id) for n in note_rows), session.get(
                RequestResponse, competing,
            ).status

    def fail_after_commit():
        raise RuntimeError("simulated stop after commit")

    def stage_then_fail(*args, **kwargs):
        note = stage(*args, **kwargs)
        if note.ref_kind == "request":
            raise RuntimeError("simulated stop before commit")
        return note

    stage = requests_mod.stage_notification
    with monkeypatch.context() as patch:
        if failure_at == "before_commit":
            patch.setattr(requests_mod, "stage_notification", stage_then_fail)
        else:
            patch.setattr(requests_mod, "notify_map_changed", fail_after_commit)
        with pytest.raises(RuntimeError, match="simulated stop"):
            accept(client, passenger, selected)

    if failure_at == "before_commit":
        assert stored(ride_id, request_id, selected) == (3, "active", "offered", [])
        assert notes_and_competing_status() == ([], "offered")
    else:
        after_commit = stored(ride_id, request_id, selected)
        assert after_commit[:3] == (2, "matched", "accepted")
        assert len(after_commit[3]) == 1
        assert len(notes_and_competing_status()[0]) == 2
        assert notes_and_competing_status()[1] == "closed"

    result = accept(client, passenger, selected)
    assert result.status_code == 200, result.text
    booking_id = result.json()["booking_id"]
    assert stored(ride_id, request_id, selected) == (2, "matched", "accepted", [booking_id])
    assert notes_and_competing_status() == ([
        (driver["id"], "Заявку приняли", "booking", booking_id),
        (other_driver["id"], "Заявку закрыли", "request", request_id),
    ], "closed")
    assert accept(client, passenger, selected).json() == {"booking_id": booking_id}
    assert len(notes_and_competing_status()[0]) == 2



@pytest.mark.parametrize("taker_role", ["passenger", "driver"])
@pytest.mark.parametrize("new_price", [450, 500])
def test_ordinary_accept_checks_offer_version_from_the_card(client, deal, taker_role, new_price):
    driver, passenger, ride_id, request_id = deal
    response_id = offer(client, driver, request_id, ride_id)
    accept_url = f"/responses/{response_id}/accept"
    counter_url = f"/responses/{response_id}/counter"
    taker = passenger if taker_role == "passenger" else driver
    counterpart = driver if taker_role == "passenger" else passenger
    cards = f"/requests/{request_id}/responses" if taker_role == "passenger" else "/responses/mine"

    def counter(actor, price):
        result = client.post(counter_url, headers=actor["auth"], json={"price": price})
        assert result.status_code == 200, result.text

    def card():
        result = client.get(cards, headers=taker["auth"])
        assert result.status_code == 200, result.text
        return next(row for row in result.json() if row["id"] == response_id)

    if taker_role == "driver":
        counter(passenger, 450)
    previous = card()
    assert previous["can_accept"] and previous["current_price"] == 450
    missing = client.post(accept_url, headers=taker["auth"])
    assert missing.status_code == 409
    assert missing.json()["detail"]["code"] == "request_offer_version_required"
    counter(taker, 475)
    counter(counterpart, new_price)

    old_body = {"offer_version": previous["offer_version"]}
    rejected = client.post(accept_url, headers=taker["auth"], json=old_body)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "response_terms_changed"
    assert stored(ride_id, request_id, response_id) == (3, "active", "offered", [])
    with Session(engine) as session:
        assert session.exec(select(Notification.id).where(
            Notification.user_id == driver["id"], Notification.title_ru == "Заявку приняли",
        )).first() is None

    updated = card()
    assert updated["current_price"] == new_price
    assert updated["offer_version"] != previous["offer_version"]
    accepted = client.post(accept_url, headers=taker["auth"], json={"offer_version": updated["offer_version"]})
    assert accepted.status_code == 200, accepted.text
    booking_id = accepted.json()["booking_id"]
    assert stored(ride_id, request_id, response_id) == (2, "matched", "accepted", [booking_id])
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert (booking.price, booking.pickup_stop, booking.dropoff_stop) == (new_price, "Ургаза", "Бурибай")
        assert booking.confirmed_at is not None
    for repeated in (old_body, {}):
        retry = client.post(accept_url, headers=taker["auth"], json=repeated)
        assert retry.status_code == 200 and retry.json() == accepted.json()



def test_displayed_offer_matches_the_existing_booking_price_ceiling(client, deal):
    driver, passenger, ride_id, request_id = deal
    reply = client.post(f"/requests/{request_id}/respond", headers=driver["auth"],
                        json={"ride_id": ride_id, "price": 1_000_000})
    assert reply.status_code == 200, reply.text
    shown = client.get(f"/requests/{request_id}/responses", headers=passenger["auth"]).json()[0]
    assert shown["price"] == 1_000_000
    assert shown["current_price"] == 100_000
    accepted = client.post(f"/responses/{shown['id']}/accept", headers=passenger["auth"],
                           json={"offer_version": shown["offer_version"]})
    assert accepted.status_code == 200, accepted.text
    with Session(engine) as session:
        booking = session.get(Booking, accepted.json()["booking_id"])
        assert booking.price == shown["current_price"] * shown["request_seats"]


def test_existing_live_booking_is_not_merged_with_a_different_request(client, deal):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    booked = client.post("/bookings", headers=passenger["auth"],
                         json={"ride_id": rid, "pickup_stop": "Сибай", "dropoff_stop": "Акъяр"})
    assert booked.status_code == 200
    result = accept(client, passenger, respid)
    assert result.status_code == 409
    assert stored(rid, reqid, respid) == (2, "active", "offered", [booked.json()["id"]])


def test_failed_conditional_seat_claim_rolls_back_the_request_claim(client, deal, monkeypatch):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    real_execute = Session.execute

    def raced(session, statement, *args, **kwargs):
        if isinstance(statement, Update) and statement.table.name == "ride":
            return SimpleNamespace(rowcount=0)
        return real_execute(session, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "execute", raced)
    result = accept(client, passenger, respid)
    assert result.status_code == 409
    assert stored(rid, reqid, respid) == (3, "active", "offered", [])


@pytest.mark.parametrize("guard", ["block", "women_request", "women_ride", "trust_request", "trust_ride"])
def test_common_accept_rechecks_pair_restrictions(client, deal, guard, monkeypatch):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    with Session(engine) as session:
        req, ride = session.get(RideRequest, reqid), session.get(Ride, rid)
        if guard == "block":
            session.add(Block(user_id=passenger["id"], blocked_user_id=driver["id"]))
        elif guard == "women_request":
            req.women_only = True
            user = session.get(User, driver["id"])
            user.gender = "male"
            session.add(user)
        elif guard == "women_ride":
            ride.women_only = True
            user = session.get(User, passenger["id"])
            user.gender = "male"
            session.add(user)
        elif guard == "trust_request":
            req.only_trusted = True
        else:
            ride.only_trusted = True
        session.add(req)
        session.add(ride)
        session.commit()
    monkeypatch.setattr(requests_mod, "trust_level", lambda *a, **kw: 0)
    # Вызываем именно общее ядро: Telegram/автоподбор не зависят от проверок HTTP-обёртки.
    with Session(engine) as session:
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as refused:
            requests_mod.accept_request_response(session, session.get(RequestResponse, respid))
        assert refused.value.status_code in (403, 409)
    assert stored(rid, reqid, respid) == (3, "active", "offered", [])


def test_duplicate_accept_is_still_private(client, deal, user_factory):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    assert accept(client, passenger, respid).status_code == 200
    stranger = user_factory("Not a bound party")
    assert accept(client, stranger, respid).status_code == 403


def test_null_ride_id_keeps_the_existing_request_to_new_ride_flow(client, deal):
    driver, passenger, rid, reqid = deal
    response = client.post(f"/requests/{reqid}/respond", headers=driver["auth"], json={"price": 450})
    assert response.status_code == 200
    result = accept(client, passenger, response.json()["id"])
    assert result.status_code == 200
    with Session(engine) as session:
        booking = session.get(Booking, result.json()["booking_id"])
        assert booking.ride_id != rid and booking.dropoff_stop is None
        assert session.get(Ride, rid).seats_left == 3


@pytest.mark.parametrize("closed", ["cancelled", "old_done", "recent_done", "review_continued", "review_done"])
def test_accepted_response_respects_booking_privacy_window(client, deal, closed):
    driver, passenger, rid, reqid = deal
    respid = offer(client, driver, reqid, rid)
    bid = accept(client, passenger, respid).json()["booking_id"]
    with Session(engine) as session:
        booking, ride = session.get(Booking, bid), session.get(Ride, rid)
        if closed.startswith("review_"):
            booking.control_call_review_pending = True
            booking.control_call_review_continued = True
            if closed == "review_done":
                booking.status = BookingStatus.onboard
                ride.status = RideStatus.done
        else:
            booking.status = BookingStatus.cancelled if closed == "cancelled" else BookingStatus.done
        ride.depart_at = utcnow() - timedelta(days=30) if closed == "old_done" else utcnow()
        session.add(booking)
        session.add(ride)
        session.commit()
    responses = client.get("/responses/mine", headers=driver["auth"])
    assert responses.status_code == 200, responses.text
    row = next(r for r in responses.json() if r["id"] == respid)
    if closed == "recent_done":
        assert (row["pickup_stop"], row["dropoff_stop"]) == ("Ургаза", "Бурибай")
    else:
        assert row["pickup_stop"] is None and row["dropoff_stop"] is None
    own = client.get(f"/requests/{reqid}/responses", headers=passenger["auth"])
    assert own.status_code == 200, own.text
    own_row = next(r for r in own.json() if r["id"] == respid)
    assert (own_row["pickup_stop"], own_row["dropoff_stop"]) == ("Ургаза", "Бурибай")
