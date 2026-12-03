from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app import visibility
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Notification, Ride, UserRole
from app.routers import bookings, ride_reschedule, rides
from test_segment_seats import _pax, _state


@pytest.fixture
def clock(monkeypatch, user_factory):
    seed = user_factory("Дата контрольного звонка")
    now = [datetime(2090, 5, 2, 7) - timedelta(days=seed["id"] * 40)]
    for module in (bookings, rides, ride_reschedule):
        monkeypatch.setattr(module, "utcnow", lambda: now[0])
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", True)
    return now


def fixture(user_factory, clock, *, stop=False):
    driver = _pax(user_factory, "Водитель контрольного звонка", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир контрольного звонка")
    with Session(engine) as session:
        ride = Ride(driver_id=driver["id"], from_city="Сибай", to_city="Акъяр", depart_at=clock[0],
                    waypoints="Ургаза" if stop else "", stop_boarding_minutes_json="[25]" if stop else "",
                    seats_total=2, seats_left=1, price=500)
        session.add(ride)
        session.flush()
        booking = Booking(ride_id=ride.id, passenger_id=passenger["id"], status=BookingStatus.confirmed,
                          confirmed_at=clock[0] - timedelta(hours=1), pickup_stop="Ургаза" if stop else "",
                          price=500, pay_amount=500)
        session.add(booking)
        session.flush()
        rid, bid = ride.id, booking.id
        session.commit()
    return driver, passenger, rid, bid


def confirm(client, actor, bid, epoch=0):
    return client.post(f"/bookings/{bid}/control-call", headers=actor["auth"], json={"epoch": epoch})


def show_terms(client, driver, bid):
    r = client.get(f"/bookings/{bid}/role", headers=driver["auth"])
    assert r.status_code == 200, r.text
    return r.json()


def no_show(client, driver, bid, *, cancel=False):
    path = f"/bookings/{bid}/" + ("cancel" if cancel else "no-show")
    return client.post(path, headers=driver["auth"], json={"reason": "no_show"} if cancel else {})


def count_notices(passenger, bid):
    with Session(engine) as session:
        return len(session.exec(select(Notification.id).where(
            Notification.user_id == passenger["id"], Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.title_ru == "Водитель ждёт у места посадки",
        )).all())


@pytest.mark.parametrize("cancel", [False, True])
def test_requires_call_then_exact_ten_minutes_even_after_switch_off(client, user_factory, clock, monkeypatch, cancel):
    driver, passenger, rid, bid = fixture(user_factory, clock)
    assert confirm(client, passenger, bid).status_code == 403
    assert "control_call_required" not in show_terms(client, passenger, bid)
    assert show_terms(client, driver, bid)["control_call_required"]
    early = no_show(client, driver, bid, cancel=cancel)
    assert (early.status_code, early.json()["detail"]["code"]) == (409, "control_call_required")
    first = confirm(client, driver, bid)
    assert first.status_code == 200, first.text
    deadline = first.json()["no_show_at"]
    assert first.json()["no_show_wait_sec"] == 600
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", False)
    clock[0] += timedelta(seconds=599)
    active_terms = show_terms(client, driver, bid)
    assert active_terms["control_call_started"] is True and active_terms["no_show_wait_sec"] == 1
    replay = confirm(client, driver, bid)
    assert (replay.json()["no_show_at"], replay.json()["no_show_wait_sec"]) == (deadline, 1)
    assert count_notices(passenger, bid) == 1
    early = no_show(client, driver, bid, cancel=cancel)
    assert (early.status_code, early.json()["detail"]["code"]) == (409, "no_show_too_early")
    clock[0] += timedelta(seconds=1)
    absent = no_show(client, driver, bid, cancel=cancel)
    assert absent.status_code == 200, absent.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.cancelled and booking.no_show and booking.cancel_reason == "no_show"
    assert _state(rid)[1] == 2


def test_planned_stop_and_arriving_are_required_without_extending_private_window(client, user_factory, clock):
    driver, _, rid, bid = fixture(user_factory, clock, stop=True)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        expected_geo_end = visibility.pre_boarding_until(booking, ride)
    refused = confirm(client, driver, bid)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "no_show_needs_arriving")
    planned = clock[0] + timedelta(minutes=25)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.arriving_at = planned - timedelta(minutes=1)
        session.add(booking)
        session.commit()
    clock[0] = planned - timedelta(seconds=1)
    too_early = confirm(client, driver, bid)
    assert (too_early.status_code, too_early.json()["detail"]["code"]) == (409, "control_call_too_early")
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        expected_geo_end = visibility.pre_boarding_until(booking, ride)
    clock[0] = planned
    started = confirm(client, driver, bid)
    assert started.status_code == 200, started.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        assert visibility.pre_boarding_until(booking, ride) == expected_geo_end
        assert booking.arriving_at == planned - timedelta(minutes=1)


def test_minor_reschedule_invalidates_the_old_attempt_and_wait(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    driver, _, rid, bid = fixture(user_factory, clock)
    assert confirm(client, driver, bid).status_code == 200
    reschedule = client.post(f"/rides/{rid}/reschedule", headers=driver["auth"], json={
        "depart_at": (clock[0] + timedelta(minutes=20)).replace(tzinfo=timezone.utc).isoformat(),
        "expected_terms_version": _state(rid)[3],
    })
    assert reschedule.status_code == 200, reschedule.text
    old_call = confirm(client, driver, bid)
    assert (old_call.status_code, old_call.json()["detail"]["code"]) == (409, "control_call_stale")
    current = show_terms(client, driver, bid)
    assert current["control_call_epoch"] == 1 and not current["control_call_started"]
    assert current["control_call_wait_sec"] == 1200


def test_active_wait_cannot_be_skipped_by_finishing_or_departing(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver, _, rid, bid = fixture(user_factory, clock)
    assert confirm(client, driver, bid).status_code == 200
    for path, body in [(f"/rides/{rid}/depart", {}), (f"/rides/{rid}/complete", {}),
                       (f"/bookings/{bid}/driver-status", {"status": "done"})]:
        result = client.post(path, headers=driver["auth"], json=body)
        assert (result.status_code, result.json()["detail"]["code"]) == (409, "control_call_unresolved"), result.text
    boarded = client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "boarded"})
    assert boarded.status_code == 200, boarded.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.onboard and booking.control_call_at is None and booking.control_call_epoch == 1
    assert no_show(client, driver, bid).status_code == 409


def test_duplicate_call_attempts_share_one_clock_and_notification_on_postgres(client, user_factory, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    driver, passenger, _, bid = fixture(user_factory, clock)
    gate = Barrier(2, timeout=8)

    def attempt():
        gate.wait()
        return confirm(client, driver, bid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(attempt), pool.submit(attempt)
        r1, r2 = a.result(timeout=12), b.result(timeout=12)
    assert r1.status_code == r2.status_code == 200, (r1.text, r2.text)
    assert r1.json()["no_show_at"] == r2.json()["no_show_at"]
    assert count_notices(passenger, bid) == 1


@pytest.mark.parametrize("change", ["boarded", "rescheduled"])
def test_call_racing_state_change_cannot_reopen_the_old_wait(client, user_factory, clock, monkeypatch, change):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    driver, passenger, rid, bid = fixture(user_factory, clock)
    terms_version = _state(rid)[3]
    gate = Barrier(2, timeout=8)

    def attempt():
        gate.wait()
        return confirm(client, driver, bid)

    def change_booking():
        gate.wait()
        if change == "boarded":
            return client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "boarded"})
        return client.post(f"/rides/{rid}/reschedule", headers=driver["auth"], json={
            "depart_at": (clock[0] + timedelta(minutes=20)).replace(tzinfo=timezone.utc).isoformat(),
            "expected_terms_version": terms_version,
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        call, state = pool.submit(attempt), pool.submit(change_booking)
        result, applied = call.result(timeout=12), state.result(timeout=12)

    assert applied.status_code == 200, applied.text
    assert result.status_code in (200, 409), result.text
    assert count_notices(passenger, bid) == int(result.status_code == 200)
    assert confirm(client, driver, bid).status_code == 409
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == (BookingStatus.onboard if change == "boarded" else BookingStatus.confirmed)
        assert booking.control_call_at is None and booking.control_call_epoch == 1


def test_switch_off_uses_the_previous_policy_for_a_new_attempt(client, user_factory, clock, monkeypatch):
    driver, _, _, bid = fixture(user_factory, clock)
    assert client.get("/safety/policy").json()["control_call_wait_min"] == 10
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", False)
    assert "control_call_wait_min" not in client.get("/safety/policy").json()
    assert "control_call_required" not in show_terms(client, driver, bid)
    assert confirm(client, driver, bid).status_code == 409
    clock[0] += timedelta(minutes=5)
    assert no_show(client, driver, bid).status_code == 200
