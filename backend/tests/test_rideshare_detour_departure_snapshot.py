"""The real departure command seals eligible early detours without exposing them."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text
from sqlmodel import Session, select

from app import ride_booking_expiry, rideshare_detour
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, PickupPoint, Ride
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride, read_detour_snapshot, seal_detour_snapshot_under_ride_lock
from app.routers import meeting, rides
from test_rideshare_detour_measurement_answer import (
    _agree, _mock_osrm, _propose, _seed_landmark, _set_shared_branches, _submission_cutoff, measured_trip, trip,
)


@pytest.fixture
def approved_group(client, measured_trip, monkeypatch):
    driver, passenger, rid, bid, point, _pushes = measured_trip
    cutoff = _submission_cutoff(rid, 120)
    submitted = _submission_cutoff(rid, 180)
    landmark = _seed_landmark(point)
    _set_shared_branches(monkeypatch, [("east", [landmark])])
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 180)
    monkeypatch.setattr(settings, "rideshare_detour_early_departure_snapshot_enabled", True)
    monkeypatch.setattr(meeting, "utcnow", lambda: submitted)
    queued = _propose(client, passenger, bid, {**point, "landmark_id": landmark},
                      version=1, proposal_id="curated-early")
    assert queued.status_code == 200, queued.text

    agreed = submitted + timedelta(seconds=1)
    monkeypatch.setattr(meeting, "utcnow", lambda: agreed)
    monkeypatch.setattr(rideshare_detour, "utcnow", lambda: agreed)
    _mock_osrm(monkeypatch, point)
    accepted = _agree(client, driver, bid, version=2, proposal_id="curated-early")
    assert accepted.status_code == 200, accepted.text
    return driver, passenger, rid, bid, landmark, cutoff


def _depart(client, driver, rid):
    return client.post(f"/rides/{rid}/depart", headers=driver["auth"])


def _add_pending(user_factory, rid):
    passenger = user_factory("Ожидает выезда")
    with Session(engine) as session:
        expires = session.get(Ride, rid).depart_at - timedelta(minutes=10)
        booking = Booking(ride_id=rid, passenger_id=passenger["id"], manual_request_expires_at=expires)
        session.add(booking)
        session.commit()
        return booking.id


@pytest.mark.parametrize(("offset", "disabled", "sealed"), [
    (-1, None, True),
    (0, None, False),
    (1, None, False),
    (-1, "rideshare_detour_early_departure_snapshot_enabled", False),
    (-1, "rideshare_enabled", False),
    (-1, "rideshare_detour_address_measurement_enabled", False),
])
def test_departure_early_snapshot_switch_and_boundary(client, approved_group, user_factory, monkeypatch,
                                                      offset, disabled, sealed):
    driver, passenger, rid, bid, _, cutoff = approved_group
    pending = _add_pending(user_factory, rid)
    instant = cutoff + timedelta(microseconds=offset)
    monkeypatch.setattr(rides, "utcnow", lambda: instant)
    if disabled:
        monkeypatch.setattr(settings, disabled, False)

    assert _depart(client, passenger, rid).status_code == 403
    first = _depart(client, driver, rid)
    assert first.status_code == 200, first.text
    assert first.json() == {"id": rid, "actual_departed_at": instant.isoformat()}
    monkeypatch.setattr(rides, "utcnow", lambda: instant + timedelta(minutes=5))
    assert _depart(client, driver, rid).json() == first.json()
    with Session(engine) as session:
        pending_booking = session.get(Booking, pending)
        assert pending_booking.status == BookingStatus.cancelled
        assert pending_booking.cancel_reason == "manual_booking_ride_departed"
        assert pending_booking.cancelled_at == instant
        snapshot = read_detour_snapshot(session, rid)
        if sealed:
            assert snapshot.reason == "early_departure"
            assert snapshot.captured_at == session.get(Ride, rid).actual_departed_at == instant
            assert snapshot.cutoff_at == cutoff
            assert [(row.booking_id, row.traveler_count, row.passage[0]) for row in snapshot.members] == [(bid, 1, "east")]
        else:
            assert snapshot is None


def test_departure_v52_policy_remains_required(client, approved_group, monkeypatch):
    driver, _, rid, _, _, cutoff = approved_group
    monkeypatch.setattr(rides, "utcnow", lambda: cutoff - timedelta(seconds=1))
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    rejected = _depart(client, driver, rid)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "ride_departure_unavailable"
    with Session(engine) as session:
        assert session.get(Ride, rid).actual_departed_at is None
        assert read_detour_snapshot(session, rid) is None


def test_departure_keeps_previously_sealed_snapshot_and_uses_fresh_time(client, approved_group, monkeypatch):
    driver, _, rid, _, _, cutoff = approved_group
    with Session(engine) as session:
        ride = lock_detour_snapshot_ride(session, rid)
        original = seal_detour_snapshot_under_ride_lock(
            session, ride, clock=lambda: cutoff, reason="scheduled", config=settings,
        )
        assert original is not None and original.members
        session.commit()

    after = cutoff + timedelta(seconds=10)
    monkeypatch.setattr(rides, "utcnow", lambda: after)
    result = _depart(client, driver, rid)
    assert result.status_code == 200 and result.json()["actual_departed_at"] == after.isoformat(), result.text
    with Session(engine) as session:
        assert read_detour_snapshot(session, rid) == original


def test_departure_rolls_back_snapshot_and_pending_when_command_fails(client, approved_group, user_factory, monkeypatch):
    driver, _, rid, _, _, cutoff = approved_group
    pending = _add_pending(user_factory, rid)
    instant = cutoff - timedelta(seconds=1)
    monkeypatch.setattr(rides, "utcnow", lambda: instant)
    original = ride_booking_expiry.close_pending_at_departure
    observed = []

    def fail_after_updates(session, ride, *args, **kwargs):
        notices = original(session, ride, *args, **kwargs)
        observed.append((ride.actual_departed_at, read_detour_snapshot(session, rid), len(notices)))
        raise HTTPException(409, "synthetic rollback")

    with monkeypatch.context() as scoped:
        scoped.setattr(ride_booking_expiry, "close_pending_at_departure", fail_after_updates)
        aborted = _depart(client, driver, rid)
    assert aborted.status_code == 409 and aborted.json()["detail"] == "synthetic rollback"
    changed_at, snapshot, notes = observed[0]
    assert changed_at == snapshot.captured_at == instant and notes == 1
    with Session(engine) as session:
        assert session.get(Ride, rid).actual_departed_at is None
        assert read_detour_snapshot(session, rid) is None
        assert session.get(Booking, pending).status == BookingStatus.pending
    assert _depart(client, driver, rid).status_code == 200
    with Session(engine) as session:
        assert read_detour_snapshot(session, rid) is not None


@pytest.mark.parametrize("pickup, expected", [("", 409), ("Ургаза", 200)])
def test_control_call_order_before_early_snapshot(client, approved_group, user_factory, monkeypatch, pickup, expected):
    driver, _, rid, _, _, cutoff = approved_group
    other = user_factory("Пассажир контрольного звонка")
    instant = cutoff - timedelta(seconds=1)
    monkeypatch.setattr(rides, "utcnow", lambda: instant)
    with Session(engine) as session:
        session.add(Booking(ride_id=rid, passenger_id=other["id"], status=BookingStatus.confirmed,
                            pickup_stop=pickup, control_call_at=instant - timedelta(minutes=1)))
        session.commit()
    result = _depart(client, driver, rid)
    assert result.status_code == expected, result.text
    if expected == 409:
        assert result.json()["detail"]["code"] == "control_call_unresolved"
    with Session(engine) as session:
        assert (read_detour_snapshot(session, rid) is not None) is (expected == 200)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
@pytest.mark.parametrize("blocked_table", ["booking", "pickuppoint"])
def test_departure_samples_clock_after_booking_and_landmark_locks(client, approved_group, user_factory, monkeypatch, blocked_table):
    driver, _, rid, bid, landmark, cutoff = approved_group
    pending = _add_pending(user_factory, rid)
    with Session(engine) as session:
        session.get(Booking, pending).manual_request_expires_at = cutoff - timedelta(minutes=1)
        session.commit()
    now = cutoff - timedelta(microseconds=1)
    monkeypatch.setattr(rides, "utcnow", lambda: now)
    waiting = Queue()

    def observe(conn, cursor, statement, params, context, many):
        if statement.startswith(f"SELECT {blocked_table}.") and "FOR UPDATE" in statement:
            waiting.put(cursor.connection.get_backend_pid())

    model, row = (Booking, bid) if blocked_table == "booking" else (PickupPoint, landmark)
    with ThreadPoolExecutor(max_workers=1) as worker, Session(engine) as blocker:
        holder_pid = blocker.execute(text("SELECT pg_backend_pid()")).scalar_one()
        blocker.exec(select(model.id).where(model.id == row).with_for_update()).one()
        event.listen(engine, "before_cursor_execute", observe)
        try:
            request = worker.submit(_depart, client, driver, rid)
            pid = waiting.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                owners = blocker.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                if holder_pid in owners:
                    break
                assert not request.done()
                sleep(0.02)
            else:
                pytest.fail("The departure did not wait for the selected row")
            if blocked_table == "pickuppoint":
                with monkeypatch.context() as scoped, Session(engine) as sweeper:
                    sweeper.execute(text("SET LOCAL lock_timeout = '3s'"))
                    scoped.setattr(ride_booking_expiry, "utcnow", lambda: cutoff)
                    ride_booking_expiry.expire_due(sweeper)
                    assert sweeper.get(Booking, pending).status == BookingStatus.pending
            now = cutoff + timedelta(microseconds=1)
        finally:
            blocker.rollback()
            event.remove(engine, "before_cursor_execute", observe)
        response = request.result(timeout=10)
    assert response.status_code == 200 and response.json()["actual_departed_at"] == now.isoformat(), response.text
    with Session(engine) as session:
        assert read_detour_snapshot(session, rid) is None
        assert session.get(Booking, pending).cancel_reason == "manual_booking_ride_departed"
