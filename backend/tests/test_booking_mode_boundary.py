"""An open form must obtain fresh consent when the server's booking mode changes."""
from datetime import datetime

import pytest
from sqlmodel import Session, select

from app import idempotency, ride_booking_policy, services
from app.config import settings
from app.db import engine
from app.models import Booking, CommandReceipt, Notification, Ride, UserRole
from app.routers import bookings
from test_command_idempotency import _close, _get, _post, KEY
from test_flows import _publish


BEFORE = datetime(2030, 4, 10, 16, 59)
AFTER = datetime(2030, 4, 10, 17)


@pytest.fixture
def boundary(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "local_tz_offset_hours", 5)
    driver = user_factory("Водитель границы", role=UserRole.driver)
    passenger = user_factory("Пассажир границы")
    ride = _publish(client, driver, seats=3, depart_at="2030-04-11T05:00:00+05:00")
    return driver, passenger, ride["id"]


def test_public_timing_uses_route_clock_and_legacy_is_unknown(monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "local_tz_offset_hours", 5)
    ride = Ride(driver_id=1, depart_at=datetime(2030, 4, 11))
    before = ride_booking_policy.public_booking_timing(ride, BEFORE)
    assert before == dict(requires_manual_confirmation=False, instant_booking_ends_at="2030-04-10T17:00:00Z",
                          booking_server_at="2030-04-10T16:59:00Z")
    assert ride_booking_policy.public_booking_timing(ride, AFTER)["requires_manual_confirmation"] is True
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    assert set(ride_booking_policy.public_booking_timing(ride, AFTER).values()) == {None}


def test_get_refreshes_mode_without_a_ride_edit(client, boundary, monkeypatch):
    _, _, ride_id = boundary
    monkeypatch.setattr(services, "utcnow", lambda: BEFORE)
    first = client.get(f"/rides/{ride_id}")
    assert first.status_code == 200, first.text
    assert first.json()["requires_manual_confirmation"] is False
    assert first.json()["booking_server_at"] == "2030-04-10T16:59:00Z"
    monkeypatch.setattr(services, "utcnow", lambda: AFTER)
    second = client.get(f"/rides/{ride_id}")
    assert second.status_code == 200, second.text
    assert second.json()["requires_manual_confirmation"] is True
    assert second.json()["instant_booking_ends_at"] == "2030-04-10T17:00:00Z"
    assert first.json()["terms_version"] == second.json()["terms_version"]


def test_mode_refusal_is_durable_without_booking_seat_or_notice(client, boundary, monkeypatch):
    driver, passenger, ride_id = boundary
    monkeypatch.setattr(bookings, "utcnow", lambda: AFTER)
    payload = dict(ride_id=ride_id, expected_booking_mode="instant")
    with Session(engine) as session:
        notices = len(session.exec(select(Notification)).all())
    rejected = _post(client, passenger, payload)
    assert rejected.status_code == 409, rejected.text
    detail = rejected.json()["detail"]
    assert detail["code"] == "booking_mode_changed" and detail["booking_mode"] == "manual"
    assert detail["instant_booking_ends_at"] == "2030-04-10T17:00:00Z"
    assert detail["booking_server_at"] == "2030-04-10T17:00:00Z"
    monkeypatch.setattr(bookings, "utcnow", lambda: BEFORE)
    replay = _post(client, passenger, payload)
    assert replay.status_code == 409
    replay_detail = replay.json()["detail"]
    assert replay_detail["code"] == "booking_mode_changed"
    assert "instant_booking_ends_at" not in replay_detail and "booking_server_at" not in replay_detail
    assert _get(client, passenger).json()["state"] == "rejected"
    assert _close(client, passenger, payload).json()["state"] == "rejected"
    with Session(engine) as session:
        assert not session.exec(select(Booking).where(Booking.ride_id == ride_id)).all()
        assert session.get(Ride, ride_id).seats_left == 3
        assert len(session.exec(select(Notification)).all()) == notices
    monkeypatch.setattr(bookings, "utcnow", lambda: AFTER)
    fresh = _post(client, passenger, dict(ride_id=ride_id, expected_booking_mode="manual", pickup_stop=""),
                  key="93df916a-79d5-4e3e-91b0-b244dc2d82dd")
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["status"] == "pending"
    with Session(engine) as session:
        assert session.get(Ride, ride_id).seats_left == 3
    confirmed = client.post(f"/bookings/{fresh.json()['id']}/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    with Session(engine) as session:
        assert session.get(Ride, ride_id).seats_left == 2


@pytest.mark.parametrize("expected", [None, "instant"])
def test_legacy_fingerprint_and_applied_replay_survive_boundary(client, boundary, monkeypatch, expected):
    _, passenger, ride_id = boundary
    payload = dict(ride_id=ride_id)
    typed = bookings.BookIn.model_validate(payload)
    assert "expected_booking_mode" not in typed.model_dump(exclude_unset=True)
    assert idempotency.fingerprint(idempotency.Scope.BOOKING_CREATE, ride_id, typed) == idempotency.fingerprint(
        idempotency.Scope.BOOKING_CREATE, ride_id, payload)
    if expected is not None:
        payload["expected_booking_mode"] = expected
    monkeypatch.setattr(bookings, "utcnow", lambda: BEFORE)
    first = _post(client, passenger, payload)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "confirmed"
    with Session(engine) as session:
        receipt = session.exec(select(CommandReceipt).where(
            CommandReceipt.user_id == passenger["id"], CommandReceipt.request_key == KEY,
        )).one()
        saved = (receipt.payload_hash, receipt.ref_id, receipt.state)
    monkeypatch.setattr(bookings, "utcnow", lambda: AFTER)
    replay = _post(client, passenger, payload)
    assert replay.status_code == 200 and replay.json()["id"] == first.json()["id"]
    with Session(engine) as session:
        receipt = session.exec(select(CommandReceipt).where(
            CommandReceipt.user_id == passenger["id"], CommandReceipt.request_key == KEY,
        )).one()
        assert (receipt.payload_hash, receipt.ref_id, receipt.state) == saved
        assert session.get(Ride, ride_id).seats_left == 2
