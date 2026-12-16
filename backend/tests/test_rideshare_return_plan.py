from datetime import datetime, time, timedelta, timezone
from itertools import count

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Block, Booking, BookingStatus, Ride, RideStatus, UserRole
from app.routers import rideshare_return_plan
from app.timeutil import client_dt_to_utc, local_date, utcnow


PLAN_DAYS = count(21, 2)


def at(day, clock):
    return client_dt_to_utc(datetime.combine(day, time.fromisoformat(clock)))


@pytest.fixture
def plan(user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_pilot_only", False)
    driver = user_factory(role=UserRole.driver)
    day = local_date(utcnow() + timedelta(days=next(PLAN_DAYS)))
    return driver, {
        "from_city": "Акъяр", "to_city": "Ургаза", "date": day.isoformat(),
        "earliest_time": "15:00", "deadline": "18:00",
    }, day


def ride(driver, day, departure, **changes):
    fields = {
        "driver_id": driver["id"], "depart_at": at(day, departure),
        "from_city": "Акъяр", "to_city": "Сибай", "waypoints": "Ургаза",
        "seats_total": 3, "seats_left": 3, "stop_boarding_minutes_json": "[45]",
    }
    with Session(engine) as session:
        record = Ride(**{**fields, **changes})
        session.add(record)
        session.commit()
        return record.id


def lookup(client, body, viewer=None):
    response = client.post("/rides/return-plan", json=body, headers=viewer["auth"] if viewer else {})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_latest_return_respects_direction_published_timetable_and_the_cutoff(client, plan):
    driver, body, day = plan
    ride(driver, day, "16:00")
    latest = ride(driver, day, "17:15")
    ride(driver, day, "17:16")  # At the same stop one minute too late.
    ride(driver, day, "17:45", from_city="Сибай", to_city="Акъяр")
    ride(driver, day, "17:30", status=RideStatus.cancelled)
    before = lookup(client, body)
    assert before["status"] == "available" and before["partial"] is False
    assert before["trip"] == {
        "ride_id": latest, "booking_id": None, "pickup_stop": "Акъяр", "dropoff_stop": "Ургаза",
        "pickup_from_start": True, "dropoff_at_end": False,
        "pickup_at": at(day, "17:15").replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
        "scheduled_dropoff_at": at(day, "18:00").replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
        "timing": "fits",
    }
    with Session(engine) as session:
        assert session.exec(select(Booking).where(Booking.ride_id == latest)).first() is None
        assert session.get(Ride, latest).seats_left == 3


def test_full_segment_and_alternate_stop_need_explicit_choice(client, plan):
    driver, body, day = plan
    route = ride(
        driver, day, "16:00", waypoints="Баймак | Ургаза", stop_boarding_minutes_json="[20,60]",
        seats_left=0, seats_free_max=3, leg_free="0,3,3", terms_version=1,
    )
    assert lookup(client, body) == {"status": "no_offer", "partial": False, "trip": None}
    chosen = lookup(client, {**body, "pickup_stops": ["Баймак"], "seats": 2})
    assert chosen["status"] == "available"
    assert chosen["trip"]["ride_id"] == route
    assert chosen["trip"]["pickup_stop"] == "Баймак"
    assert chosen["trip"]["pickup_from_start"] is False


def test_missing_terminal_schedule_and_limited_feed_are_not_definite_results(client, plan, monkeypatch):
    driver, body, day = plan
    known = ride(driver, day, "16:00")
    no_arrival = lookup(client, {**body, "to_city": "Сибай"})
    assert no_arrival["status"] == "incomplete" and no_arrival["partial"] is True
    assert no_arrival["trip"]["ride_id"] == known and no_arrival["trip"]["timing"] == "unknown"
    assert no_arrival["trip"]["scheduled_dropoff_at"] is None
    ride(driver, day, "17:40", from_city="Уфа", to_city="Стерлитамак", waypoints="")
    monkeypatch.setattr(rideshare_return_plan, "SCAN_LIMIT", 1)
    assert lookup(client, body) == {"status": "incomplete", "partial": True, "trip": None}


def test_private_return_ids_require_the_booking_owner_and_the_exact_segment(client, plan, user_factory):
    driver, body, day = plan
    passenger = user_factory()
    stranger = user_factory()
    target = ride(driver, day, "16:00")
    with Session(engine) as session:
        booking = Booking(
            passenger_id=passenger["id"], ride_id=target, status=BookingStatus.pending,
            pickup_stop="", dropoff_stop="Ургаза",
        )
        session.add(booking)
        session.commit()
        booking_id = booking.id
    pending = lookup(client, body, passenger)
    assert pending["status"] == "pending" and pending["trip"]["booking_id"] == booking_id
    assert lookup(client, body, stranger)["trip"]["booking_id"] is None
    assert lookup(client, body)["trip"]["booking_id"] is None
    assert lookup(client, {**body, "to_city": "Сибай"}, passenger) == {
        "status": "no_offer", "partial": False, "trip": None,
    }
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        booking.status = BookingStatus.confirmed
        session.add(booking)
        session.commit()
    confirmed = lookup(client, body, passenger)
    assert confirmed["status"] == "confirmed" and confirmed["trip"]["booking_id"] == booking_id
    too_late = lookup(client, {**body, "deadline": "16:20"}, passenger)
    assert too_late["status"] == "confirmed" and too_late["trip"]["timing"] == "late"
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        booking.schedule_offer_state = "pending"
        booking.schedule_agreed_depart_at = at(day, "16:00")
        record = session.get(Ride, target)
        record.depart_at = at(day, "17:30")
        session.add_all((booking, record))
        session.commit()
    undecided = lookup(client, body, passenger)
    assert undecided["status"] == "pending" and undecided["partial"] is True
    assert undecided["trip"]["pickup_at"].startswith(at(day, "16:00").isoformat())
    assert undecided["trip"]["scheduled_dropoff_at"] is None


def test_return_filters_and_hidden_driver_reuse_the_discovery_rules(client, plan, user_factory):
    driver, body, day = plan
    ride(driver, day, "16:30", only_trusted=True)
    public = ride(driver, day, "16:00", child_seat=True)
    passenger = user_factory()
    filtered = lookup(client, {**body, "conditions": ["child"]})
    assert filtered["trip"]["ride_id"] == public
    with Session(engine) as session:
        session.add(Block(user_id=passenger["id"], blocked_user_id=driver["id"]))
        session.commit()
    assert lookup(client, body, passenger)["status"] == "no_offer"


def test_expired_and_cancelled_own_bookings_do_not_pass_as_a_return_plan(client, plan, user_factory):
    driver, body, day = plan
    passenger = user_factory()
    target = ride(driver, day, "16:00")
    with Session(engine) as session:
        booking = Booking(
            passenger_id=passenger["id"], ride_id=target, status=BookingStatus.pending,
            pickup_stop="", dropoff_stop="Ургаза", manual_request_expires_at=utcnow() - timedelta(seconds=1),
        )
        session.add(booking)
        session.commit()
        booking_id = booking.id
    assert lookup(client, body, passenger)["status"] == "no_offer"
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        booking.status = BookingStatus.cancelled
        session.add(booking)
        session.commit()
    assert lookup(client, body, passenger)["trip"]["booking_id"] is None
    with Session(engine) as session:
        record = session.get(Ride, target)
        record.status = RideStatus.cancelled
        session.add(record)
        session.commit()
    assert lookup(client, body, passenger) == {"status": "no_offer", "partial": False, "trip": None}


def test_return_requires_a_same_day_nonempty_future_window(client, plan):
    _driver, body, _day = plan
    backward = client.post("/rides/return-plan", json={**body, "earliest_time": "18:00", "deadline": "01:00"})
    assert backward.status_code == 400
    assert backward.json()["detail"]["code"] == "return_window"
    clock_with_offset = client.post("/rides/return-plan", json={**body, "earliest_time": "15:00Z"})
    assert clock_with_offset.status_code == 422
