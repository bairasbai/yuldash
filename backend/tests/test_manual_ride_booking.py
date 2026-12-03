from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import ride_booking_expiry, ride_booking_policy, ride_seats
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Notification, Ride, UserRole
from app.timeutil import utcnow
from app.workday import local_now

from test_flows import _publish


@pytest.mark.parametrize(("depart", "now", "review", "manual"), [
    ("2030-04-11T04:59", "2030-04-10T21:59", False, True),
    ("2030-04-11T05:00", "2030-04-10T21:59", False, False),
    ("2030-04-11T05:00", "2030-04-10T22:00", False, True),
    ("2030-04-11T08:29", "2030-04-11T00:01", False, True),
    ("2030-04-11T08:30", "2030-04-11T00:01", False, False),
    ("2030-04-11T22:59", "2030-04-11T21:59", False, False),
    ("2030-04-11T23:00", "2030-04-11T21:59", False, True),
    ("2030-04-11T13:00", "2030-04-11T09:30", True, True),
])
def test_manual_booking_time_in_ride_timezone(monkeypatch, depart, now, review, manual):
    monkeypatch.setattr(settings, "local_tz_offset_hours", 5)
    offset = timedelta(hours=5)
    ride = Ride(depart_at=datetime.fromisoformat(depart) - offset, driver_id=1)
    assert ride_booking_policy.needs_manual_confirmation(
        ride, datetime.fromisoformat(now) - offset, passenger_needs_review=review,
    ) is manual


def test_manual_deadline_is_local_to_the_confirmed_stop_and_checks_actual_departure():
    depart = datetime(2030, 4, 11, 0, 50)  # 05:50 местного времени
    now = depart + timedelta(minutes=5)
    ride = Ride(depart_at=depart, driver_id=1, from_city="Сибай", to_city="Уфа",
                waypoints="Баймак | Темясово", stop_boarding_minutes_json="[10, 50]")
    with pytest.raises(HTTPException) as closed:
        ride_booking_policy.manual_request_deadline(ride, "Баймак", now)
    assert closed.value.detail["code"] == "manual_booking_window_closed"
    assert ride_booking_policy.manual_request_deadline(ride, "Темясово", now) == datetime(2030, 4, 11, 1, 30)
    assert ride_booking_policy.manual_request_deadline(ride, "Темясово", depart - timedelta(days=1)) == (
        depart - timedelta(hours=22)
    )
    ride.actual_departed_at = now
    with pytest.raises(HTTPException) as departed:
        ride_booking_policy.manual_request_deadline(ride, "Темясово", now)
    assert departed.value.detail["code"] == "manual_booking_ride_departed"


def test_timetable_edit_permission_matches_unheld_manual_request(client, user_factory):
    driver = user_factory("Водитель с остановкой", role=UserRole.driver)
    passenger = user_factory("Пассажир до остановки")
    ride_id = _publish(
        client, driver, frm="Сибай", to="Уфа", waypoints="Баймак", stop_boarding_minutes=[20],
    )["id"]
    auth = driver["auth"]

    def driver_ride():
        response = client.get("/driver/rides", headers=auth)
        assert response.status_code == 200, response.text
        return next(ride for ride in response.json() if ride["id"] == ride_id)

    assert driver_ride()["can_edit_stop_timetable"] is True
    assert client.get(f"/rides/{ride_id}").json().get("can_edit_stop_timetable") is None
    booking_id = _manual_pending(ride_id, passenger["id"])
    card = driver_ride()
    assert card["seats_booked"] == 0
    assert card["can_edit_stop_timetable"] is False
    blocked = client.patch(f"/rides/{ride_id}", headers=auth, json={"stop_boarding_minutes": [25]})
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "stop_boarding_times_with_bookings"
    with Session(engine) as session:
        session.get(Booking, booking_id).status = BookingStatus.cancelled
        session.commit()
    assert driver_ride()["can_edit_stop_timetable"] is True
    updated = client.patch(f"/rides/{ride_id}", headers=auth, json={"stop_boarding_minutes": [25]})
    assert updated.status_code == 200, updated.text


def test_pending_manual_rows_hold_neither_route_seats_nor_front_seat(client, user_factory):
    driver = user_factory("Водитель ручных заявок", role=UserRole.driver)
    ride_id = _publish(client, driver, seats=2)["id"]
    passengers = [user_factory(f"Пассажир ручной заявки {number}") for number in range(3)]
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        manual = [
            Booking(ride_id=ride_id, passenger_id=passenger["id"], front_seat=True,
                    manual_request_expires_at=utcnow() + timedelta(minutes=20))
            for passenger in passengers[:2]
        ]
        session.add_all(manual)
        session.commit()
        assert not any(ride_seats.holds_seat(request) for request in manual)
        assert ride_seats.occupancy_snapshot(session, ride) == [2]
        assert client.get(f"/rides/{ride_id}").json()["front_seat_taken"] is False
        assert client.get("/driver/rides", headers=driver["auth"]).json()[0]["seats_booked"] == 0

        existing = Booking(ride_id=ride_id, passenger_id=passengers[2]["id"], front_seat=True)
        session.add(existing)
        session.commit()
        assert ride_seats.holds_seat(existing)
        assert ride_seats.occupancy_snapshot(session, ride) == [1]
        assert client.get(f"/rides/{ride_id}").json()["front_seat_taken"] is True
        assert client.get("/driver/rides", headers=driver["auth"]).json()[0]["seats_booked"] == 1

        manual[0].status = BookingStatus.confirmed
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        assert manual[0].status == BookingStatus.pending


def _manual_pending(ride_id, passenger_id, *, expires=None, front=False, pickup="", dropoff=""):
    with Session(engine) as session:
        booking = Booking(ride_id=ride_id, passenger_id=passenger_id, front_seat=front, pickup_stop=pickup,
                          dropoff_stop=dropoff, manual_request_expires_at=expires or utcnow() + timedelta(minutes=20))
        session.add(booking)
        session.commit()
        return booking.id


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
@pytest.mark.parametrize("front", [False, True])
def test_two_pending_manual_confirmations_have_one_winner(client, user_factory, front):
    driver = user_factory("Водитель гонки ручных заявок", role=UserRole.driver)
    ride_id = _publish(client, driver, seats=2 if front else 1)["id"]
    ids = [_manual_pending(ride_id, user_factory(f"Участник ручной гонки {i}")["id"], front=front) for i in range(2)]
    headers = [{**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex} for _ in ids]
    gate = Barrier(2)

    def confirm(booking_id, headers):
        gate.wait(timeout=5)
        return client.post(f"/bookings/{booking_id}/commands/v1/confirm", headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        posts = [pool.submit(confirm, booking, auth) for booking, auth in zip(ids, headers)]
        replies = [post.result(timeout=12) for post in posts]
    assert sorted(reply.status_code for reply in replies) == [200, 409]
    winner = next(i for i, reply in enumerate(replies) if reply.status_code == 200)
    replay = client.post(f"/bookings/{ids[winner]}/commands/v1/confirm", headers=headers[winner])
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == ids[winner]
    loser = 1 - winner
    rejected_replay = client.post(f"/bookings/{ids[loser]}/commands/v1/confirm", headers=headers[loser])
    assert rejected_replay.status_code == 409
    assert rejected_replay.json()["detail"]["code"] == replies[loser].json()["detail"]["code"]
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        bookings = session.exec(select(Booking).where(Booking.ride_id == ride_id)).all()
        assert sorted(booking.status for booking in bookings) == [BookingStatus.confirmed, BookingStatus.pending]
        assert ride_seats.legs_free(ride) == [ride.seats_total - 1]


def test_expired_booking_and_after_start_booking_do_not_take_a_seat(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver = user_factory("Водитель просроченной заявки", role=UserRole.driver)
    first = user_factory("Пассажир после срока")
    second = user_factory("Пассажир после выезда")
    ride_id = _publish(client, driver, seats=1)["id"]
    expired = _manual_pending(ride_id, first["id"], expires=utcnow() - timedelta(minutes=1))
    started = _manual_pending(ride_id, second["id"])
    response = client.post(f"/bookings/{expired}/confirm", headers=driver["auth"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "manual_booking_window_closed"
    assert client.post(f"/rides/{ride_id}/depart", headers=driver["auth"]).status_code == 200
    response = client.post(f"/bookings/{started}/confirm", headers=driver["auth"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "manual_booking_ride_departed"
    assert client.get(f"/rides/{ride_id}").json()["seats_left"] == 1


def _noon_tomorrow():
    local = local_now(utcnow() + timedelta(days=1))
    return local.replace(hour=12, minute=0, second=0, microsecond=0).isoformat()


def test_direct_booking_is_instant_unless_the_request_needs_review(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver = user_factory("Водитель двух режимов брони", role=UserRole.driver)
    one, two = [user_factory(f"Пассажир двух режимов {i}") for i in range(2)]
    ride_id = _publish(client, driver, seats=2, depart_at=_noon_tomorrow())["id"]
    first = client.post("/bookings", headers=one["auth"], json={"ride_id": ride_id, "large_baggage": True})
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "pending"
    assert first.json()["large_baggage"] is True
    assert first.json()["manual_request_expires_at"]
    assert client.get(f"/rides/{ride_id}").json()["seats_left"] == 2

    second = client.post("/bookings", headers=two["auth"], json={"ride_id": ride_id})
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "confirmed"
    assert second.json()["confirmed_at"]
    assert second.json()["manual_request_expires_at"] is None
    assert client.get(f"/rides/{ride_id}").json()["seats_left"] == 1

    confirm = client.post(f"/bookings/{first.json()['id']}/confirm", headers=driver["auth"])
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["status"] == "confirmed"
    assert client.get(f"/rides/{ride_id}").json()["seats_left"] == 0


def test_sweeper_closes_only_unreserved_expired_requests_and_saves_one_notice(client, user_factory):
    driver = user_factory("Водитель проверки срока", role=UserRole.driver)
    passenger = user_factory("Пассажир проверки срока")
    ride_id = _publish(client, driver, seats=1)["id"]
    booking_id = _manual_pending(ride_id, passenger["id"], expires=utcnow() - timedelta(minutes=1))
    with Session(engine) as session:
        assert ride_booking_expiry.expire_due(session, dry_run=True) == 1
        assert session.get(Booking, booking_id).status == BookingStatus.pending
        assert ride_booking_expiry.expire_due(session) == 1
        row = session.get(Booking, booking_id, populate_existing=True)
        assert row.status == BookingStatus.cancelled
        assert row.cancel_reason == "manual_booking_window_closed"
        assert ride_booking_expiry.expire_due(session) == 0
        notices = session.exec(select(Notification.id).where(
            Notification.ref_kind == "booking", Notification.ref_id == booking_id,
        )).all()
        assert len(notices) == 1
    assert client.get(f"/rides/{ride_id}").json()["seats_left"] == 1


def test_cancelling_unreserved_request_does_not_release_someone_elses_seat(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver = user_factory("Водитель отказа без лишнего места", role=UserRole.driver)
    ride_id = _publish(client, driver, seats=1, depart_at=_noon_tomorrow())["id"]
    manual = user_factory("Пассажир с заездом")
    instant = user_factory("Пассажир мгновенной брони")
    requested = client.post("/bookings", headers=manual["auth"], json={"ride_id": ride_id, "route_detour": True}).json()
    booked = client.post("/bookings", headers=instant["auth"], json={"ride_id": ride_id}).json()
    assert requested["status"] == "pending" and booked["status"] == "confirmed"
    declined = client.post(f"/bookings/{requested['id']}/cancel", headers=driver["auth"])
    assert declined.status_code == 200, declined.text
    assert declined.json()["status"] == "cancelled"
    assert client.get(f"/rides/{ride_id}").json()["seats_left"] == 0


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
def test_disjoint_segments_can_both_confirm_and_departure_race_is_ordered(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver = user_factory("Водитель двух участков", role=UserRole.driver)
    passengers = [user_factory(f"Пассажир двух участков {i}") for i in range(2)]
    ride = _publish(client, driver, seats=1, frm="Сибай", to="Уфа", waypoints="Баймак")
    ride_id = ride["id"]
    first = _manual_pending(ride_id, passengers[0]["id"], dropoff="Баймак")
    second = _manual_pending(ride_id, passengers[1]["id"], pickup="Баймак")
    reply = client.post(f"/bookings/{first}/confirm", headers=driver["auth"])
    assert reply.status_code == 200, reply.text
    gate = Barrier(2)

    def post(path):
        gate.wait(timeout=5)
        return client.post(path, headers=driver["auth"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        confirm = pool.submit(post, f"/bookings/{second}/confirm")
        departure = pool.submit(post, f"/rides/{ride_id}/depart")
        confirm_reply = confirm.result(timeout=12)
        assert departure.result(timeout=12).status_code == 200
    with Session(engine) as session:
        stored_ride = session.get(Ride, ride_id)
        booked = session.get(Booking, second)
        assert ride_seats.legs_free(stored_ride)[0] == 0
        if confirm_reply.status_code == 200:
            assert booked.status == BookingStatus.confirmed
            assert booked.confirmed_at <= stored_ride.actual_departed_at
            assert ride_seats.legs_free(stored_ride)[1] == 0
        else:
            assert confirm_reply.status_code == 409
            assert confirm_reply.json()["detail"]["code"] == "manual_booking_ride_departed"
            assert booked.status == BookingStatus.cancelled
            assert ride_seats.legs_free(stored_ride)[1] == 1
