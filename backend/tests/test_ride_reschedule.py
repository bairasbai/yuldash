from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app import ride_reschedule, safety_logic
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Notification, Ride, UserRole
from app.routers import bookings, ride_reschedule as route, rides
from test_segment_seats import _pax, _state


@pytest.fixture
def clock(monkeypatch, user_factory):
    seed = user_factory("Изолированный сценарий переноса")
    # Each test uses an earlier clock than the synthetic bookings left by preceding tests.
    now = [datetime(2092, 6, 10, 7) - timedelta(days=seed["id"] * 40)]
    for module in (route, ride_reschedule, rides, bookings):
        monkeypatch.setattr(module, "utcnow", lambda: now[0])
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    return now


def scenario(user_factory, clock, *, pickup="", status=BookingStatus.confirmed, deadline=None):
    driver = _pax(user_factory, "Водитель переноса", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир переноса")
    departure = clock[0] + timedelta(hours=2)
    with Session(engine) as s:
        ride = Ride(driver_id=driver["id"], from_city="Сибай", to_city="Акъяр", waypoints="Ургаза",
                    stop_boarding_minutes_json="[25]", depart_at=departure, seats_left=1, seats_total=2, price=500)
        s.add(ride)
        s.flush()
        booking = Booking(ride_id=ride.id, passenger_id=passenger["id"], pickup_stop=pickup, status=status,
                          price=500, pay_amount=450, manual_request_expires_at=deadline,
                          confirmed_at=clock[0] if status == BookingStatus.confirmed else None)
        s.add(booking)
        s.flush()
        rid, bid = ride.id, booking.id
        s.commit()
    return driver, passenger, rid, bid, departure


def propose(client, driver, ride_id, departure, version=None):
    return client.post(f"/rides/{ride_id}/reschedule", headers=driver["auth"], json={
        "depart_at": departure.replace(tzinfo=timezone.utc).isoformat(),
        "expected_terms_version": _state(ride_id)[3] if version is None else version,
    })


def details(client, passenger, bid):
    response = client.get(f"/bookings/{bid}/details", headers=passenger["auth"])
    assert response.status_code == 200, response.text
    return response.json()


def respond(client, passenger, bid, version, accept):
    return client.post(f"/bookings/{bid}/reschedule-answer", headers=passenger["auth"],
                       json={"version": version, "accept": accept})


def notice_count(passenger, bid, notification_type):
    with Session(engine) as s:
        return len(s.exec(select(Notification.id).where(
            Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.user_id == passenger["id"], Notification.type == notification_type,
        )).all())


@pytest.mark.parametrize(("minutes", "has_offer"), [(-31, True), (-30, False), (30, False), (31, True)])
def test_threshold_and_private_notification(client, user_factory, clock, minutes, has_offer):
    driver, passenger, rid, bid, original = scenario(user_factory, clock)
    old_version = _state(rid)[3]
    changed = original + timedelta(minutes=minutes)
    response = propose(client, driver, rid, changed, old_version)
    assert response.status_code == 200, response.text
    repeated = propose(client, driver, rid, changed, old_version)
    assert repeated.status_code == 200, repeated.text
    passenger_details = details(client, passenger, bid)
    assert passenger_details["status"] == "confirmed" and passenger_details["price"] == 500
    offer = passenger_details["schedule_offer"]
    assert bool(offer) == has_offer
    if has_offer:
        assert offer["agreed_depart_at"] == original.isoformat()
        assert offer["new_depart_at"] == offer["new_pickup_at"] == changed.isoformat()
        assert respond(client, driver, bid, offer["version"], True).status_code == 403
    assert details(client, driver, bid)["schedule_offer"] is None
    assert notice_count(passenger, bid, "ride_reschedule") == int(has_offer)
    assert notice_count(passenger, bid, "booking") == int(not has_offer)


def test_repeated_small_shift_outstanding_offer_and_stale_answer(client, user_factory, clock):
    driver, passenger, rid, bid, original = scenario(user_factory, clock)
    assert propose(client, driver, rid, original + timedelta(minutes=20)).status_code == 200
    assert details(client, passenger, bid)["schedule_offer"] is None
    assert propose(client, driver, rid, original + timedelta(minutes=40)).status_code == 200
    previous = details(client, passenger, bid)["schedule_offer"]
    assert propose(client, driver, rid, original + timedelta(minutes=10)).status_code == 200
    latest = details(client, passenger, bid)["schedule_offer"]
    assert previous["version"] != latest["version"]
    rejected = respond(client, passenger, bid, previous["version"], True)
    assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "schedule_change_stale"
    for _ in range(2):
        accepted = respond(client, passenger, bid, latest["version"], True)
        assert accepted.status_code == 200 and accepted.json()["state"] == "accepted", accepted.text
    assert details(client, passenger, bid)["schedule_offer"] is None
    assert notice_count(driver, bid, "booking") == 1


def test_seat_held_until_segment_pickup_even_after_departure_and_flag_off(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver, passenger, rid, bid, original = scenario(user_factory, clock, pickup="Ургаза")
    new_depart = original + timedelta(minutes=45)
    assert propose(client, driver, rid, new_depart).status_code == 200
    scheduled = details(client, passenger, bid)["schedule_offer"]
    pickup = new_depart + timedelta(minutes=25)
    assert scheduled["new_pickup_at"] == pickup.isoformat()
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", False)
    clock[0] = new_depart
    departed = client.post(f"/rides/{rid}/depart", headers=driver["auth"])
    assert departed.status_code == 200, departed.text
    for path, body in (("driver-status", {"status": "boarded"}), ("driver-status", {"status": "done"}), ("no-show", {})):
        blocked = client.post(f"/bookings/{bid}/{path}", headers=driver["auth"], json=body)
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "schedule_change_pending", blocked.text
    fake_no_show = client.post(f"/bookings/{bid}/cancel", headers=driver["auth"], json={"reason": "no_show"})
    assert fake_no_show.status_code == 409
    clock[0] = pickup - timedelta(seconds=1)
    with Session(engine) as s:
        assert ride_reschedule.expire_due(s) == 0
    assert details(client, passenger, bid)["status"] == "confirmed"
    clock[0] = pickup
    with Session(engine) as s:
        assert ride_reschedule.expire_due(s) == 1
        assert ride_reschedule.expire_due(s) == 0
        booking = s.get(Booking, bid)
        assert booking.status == BookingStatus.cancelled and not booking.no_show
        assert booking.cancel_reason == ride_reschedule.EXPIRED and not safety_logic.is_late_cancel(booking, s.get(Ride, rid))
    assert _state(rid)[0] == "2,2"
    replay = respond(client, passenger, bid, scheduled["version"], True)
    assert replay.status_code == 200 and replay.json()["state"] == "expired"


def test_ordinary_passenger_cancel_cannot_be_counted_as_late_after_offer(client, user_factory, clock):
    driver, passenger, rid, bid, original = scenario(user_factory, clock)
    moved = original + timedelta(minutes=45)
    assert propose(client, driver, rid, moved).status_code == 200
    clock[0] = moved - timedelta(minutes=1)
    preview = client.get(f"/bookings/{bid}/cancel-preview", headers=passenger["auth"])
    assert preview.json()["consequence"] == "early"
    response = client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"], json={
        "reason": "other", "expected_terms_key": preview.json()["terms_key"],
    })
    assert response.status_code == 200, response.text
    with Session(engine) as s:
        booking = s.get(Booking, bid)
        assert booking.cancel_reason == ride_reschedule.DECLINED and not booking.no_show
        assert safety_logic.reliability_for(s, passenger["id"]) == 100


def test_manual_request_remains_unreserved_and_keeps_shorter_deadline(client, user_factory, clock):
    driver, passenger, rid, bid, original = scenario(
        user_factory, clock, status=BookingStatus.pending, deadline=clock[0] + timedelta(minutes=90),
    )
    moved = original - timedelta(minutes=45)
    assert propose(client, driver, rid, moved).status_code == 200
    offer = details(client, passenger, bid)["schedule_offer"]
    assert offer["reply_until"] == (moved - timedelta(minutes=10)).isoformat() and not offer["holds_seat"]
    refusal = client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    assert refusal.status_code == 409 and refusal.json()["detail"]["code"] == "schedule_change_pending"
    accepted = respond(client, passenger, bid, offer["version"], True)
    assert accepted.status_code == 200 and accepted.json()["booking_status"] == "pending"
    with Session(engine) as s:
        assert s.get(Booking, bid).manual_request_expires_at == moved - timedelta(minutes=10)
    assert _state(rid)[0] == "2,2"


def test_answer_at_expiry_and_worker_serialize_on_postgres(client, user_factory, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    driver, passenger, rid, bid, original = scenario(user_factory, clock)
    moved = original + timedelta(minutes=45)
    assert propose(client, driver, rid, moved).status_code == 200
    offer = details(client, passenger, bid)["schedule_offer"]
    clock[0] = moved
    gate = Barrier(2, timeout=8)

    def worker():
        gate.wait()
        with Session(engine) as s:
            return ride_reschedule.expire_due(s)

    def accept():
        gate.wait()
        return respond(client, passenger, bid, offer["version"], True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        sweep, response = pool.submit(worker), pool.submit(accept)
        result = response.result(timeout=12)
        sweep.result(timeout=12)
    assert result.status_code == 200 and result.json()["state"] == "expired", result.text
    assert _state(rid)[0] == "2,2"
    assert notice_count(passenger, bid, "booking") == 1


def test_proposal_and_boarding_are_mutually_exclusive_on_postgres(client, user_factory, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    driver, passenger, rid, bid, original = scenario(user_factory, clock)
    clock[0] = original
    version = _state(rid)[3]
    gate = Barrier(2, timeout=8)

    def reschedule():
        gate.wait()
        return propose(client, driver, rid, original + timedelta(minutes=45), version)

    def board():
        gate.wait()
        return client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "boarded"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        proposed, boarding = pool.submit(reschedule), pool.submit(board)
        res, boarded = proposed.result(timeout=12), boarding.result(timeout=12)
    assert sorted([res.status_code, boarded.status_code]) == [200, 409], (res.text, boarded.text)
    current = details(client, passenger, bid)
    if res.status_code == 200:
        assert current["status"] == "confirmed" and current["schedule_offer"]
    else:
        assert current["status"] == "onboard" and current["schedule_offer"] is None


def test_opposite_passenger_answers_take_effect_only_once_on_postgres(client, user_factory, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    driver, passenger, rid, bid, original = scenario(user_factory, clock)
    assert propose(client, driver, rid, original + timedelta(minutes=45)).status_code == 200
    version = details(client, passenger, bid)["schedule_offer"]["version"]
    gate = Barrier(2, timeout=8)

    def submit(accept):
        gate.wait()
        return respond(client, passenger, bid, version, accept)

    with ThreadPoolExecutor(max_workers=2) as pool:
        agree, decline = pool.submit(submit, True), pool.submit(submit, False)
        accepted, cancelled = agree.result(timeout=12), decline.result(timeout=12)
    assert sorted([accepted.status_code, cancelled.status_code]) == [200, 409]
    assert details(client, passenger, bid)["status"] == ("confirmed" if accepted.status_code == 200 else "cancelled")
    assert _state(rid)[0] == ("1,1" if accepted.status_code == 200 else "2,2")


@pytest.mark.parametrize("minutes", [25, 40])
@pytest.mark.parametrize("pickup", ["", "Ургаза"])
def test_midnight_reschedule_notice_names_passenger_pickup(client, user_factory, clock, monkeypatch, minutes, pickup):
    day = clock[0].replace(hour=18, minute=50)
    clock[0] = day - timedelta(hours=2, minutes=minutes)
    driver, passenger, rid, bid, _ = scenario(user_factory, clock, pickup=pickup)
    monkeypatch.setattr(ride_reschedule.trip_wake, "poke", lambda _: None)
    monkeypatch.setattr(ride_reschedule, "notify_map_changed", lambda: None)
    sent = []
    monkeypatch.setattr(ride_reschedule, "send_recorded_notification",
                        lambda _, note, **_opts: sent.append(note.ref_id))
    assert propose(client, driver, rid, day).status_code == 200
    assert propose(client, driver, rid, day).status_code == 200
    category = "ride_reschedule" if minutes > 30 else "booking"
    with Session(engine) as session:
        rows = session.exec(select(Notification).where(
            Notification.user_id == passenger["id"], Notification.ref_kind == "booking",
            Notification.ref_id == bid, Notification.type == category,
        )).all()
    assert len(rows) == 1 and sent == [bid]
    departure = (day + timedelta(hours=5)).strftime("%d.%m %H:%M")
    assert departure in rows[0].body_ru and departure in rows[0].body_ba
    next_day = (day + timedelta(hours=5, minutes=25)).strftime("%d.%m %H:%M")
    if pickup:
        assert f"Ваша посадка {next_day}" in rows[0].body_ru
        assert f"Һеҙҙең ултырыу ваҡыты Өфө буйынса {next_day}" in rows[0].body_ba
    else:
        assert next_day not in rows[0].body_ru and next_day not in rows[0].body_ba
