"""Exercise scheduled detour worker queries, transactions, and rotation on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import rideshare_detour_observation as observation
from app import rideshare_detour_scheduled_seal as scheduled_seal
from app import rideshare_detour_scheduler as scheduler
from app import taxi_worker
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, RideStatus
from app.rideshare_detour_scheduled_policy import activate_scheduled_detour_policy
from app.rideshare_detour_snapshot import read_detour_snapshot
from app.rideshare_detour_snapshot_models import (
    DetourGroupObservationChange, DetourGroupObservationMember, DetourScheduledPolicy, DetourSchedulerCursor,
)
from test_rideshare_detour_departure_snapshot import approved_group, measured_trip, trip  # noqa: F401


postgres = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires migrated PostgreSQL")


def _run(*, dry_run=False):
    with Session(engine) as session:
        return scheduler.run_due(session, dry_run)


@pytest.fixture
def clock_and_rides(request, monkeypatch):
    _, _, ride_id, booking_id, _, cutoff = request.getfixturevalue("approved_group")
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_observation_enabled", True)
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_seal_enabled", True)
    with Session(engine) as session:
        generation = session.get(DetourScheduledPolicy, 1).generation
        assert activate_scheduled_detour_policy(session, settings, expected_generation=generation)
        session.commit()

    clock = {"now": cutoff - timedelta(minutes=2)}
    monkeypatch.setattr(observation, "detour_observation_time", lambda _: clock["now"])
    monkeypatch.setattr(scheduled_seal, "detour_observation_time", lambda _: clock["now"])
    monkeypatch.setattr(scheduler, "detour_observation_time", lambda _: clock["now"])

    # Other test modules share the CI database. Leave every eligibility check intact
    # and count only rides that belong to this scenario.
    rides = {ride_id}
    original = scheduler._eligible_rides

    def for_test(session, stage, fingerprint):
        query = original(session, stage, fingerprint)
        return None if query is None else query.where(Ride.id.in_(sorted(rides)))

    monkeypatch.setattr(scheduler, "_eligible_rides", for_test)
    return clock, rides, ride_id, booking_id, cutoff


def _copy_ride(session, original_id, **changes):
    original = session.get(Ride, original_id)
    ride = Ride(**{**original.model_dump(exclude={"id"}), **changes})
    session.add(ride)
    session.flush()
    return ride.id


def _positions():
    with Session(engine) as session:
        return dict(session.exec(select(DetourSchedulerCursor.stage, DetourSchedulerCursor.after_ride_id)).all())


def _advance_past_cutoff(clock, cutoff):
    clock["now"] = cutoff + timedelta(minutes=2)


def test_worker_order_and_defaults():
    names = [key for key, _, _ in taxi_worker.ЗАДАЧИ]
    index = names.index("rideshare_detour_scheduled")
    assert all(names.index(key) < index for key in ("sos_escalated", "winter_escalated", "incidents_escalated"))
    assert index < names.index("rideshare_requests_expired")
    assert index < names.index("rideshare_schedule_expiry")
    assert not Settings(_env_file=None).rideshare_detour_scheduled_observation_enabled
    assert not Settings(_env_file=None).rideshare_detour_scheduled_seal_enabled

    class UnusedSession:
        def get_bind(self):
            pytest.fail("disabled job touched the database")

    assert scheduler.run_due(UnusedSession()) == (0, 0)


@postgres
def test_observe_seal_retry_and_dry_run_does_not_lock_or_write(clock_and_rides):
    clock, _, rid, bid, cutoff = clock_and_rides
    statements = []
    before = _positions()

    def inspect(_, _cursor, statement, *_args):
        statements.append(statement.upper())

    with Session(engine) as held:
        original = held.exec(select(Ride).where(Ride.id == rid).with_for_update()).one()
        assert original.id == rid
        event.listen(engine, "before_cursor_execute", inspect)
        try:
            assert _run(dry_run=True) == (0, 1)
        finally:
            event.remove(engine, "before_cursor_execute", inspect)
    assert "SET TRANSACTION READ ONLY" in statements
    assert all(sql.startswith(("SELECT", "SET LOCAL", "SET TRANSACTION", "SHOW")) for sql in statements)
    assert all("FOR UPDATE" not in sql and "FOR SHARE" not in sql for sql in statements)
    assert _positions() == before
    assert _run() == (0, 1)
    assert _run() == (0, 0)

    with Session(engine) as session:
        previous = observation.read_detour_observation(session, rid)
        assert previous is not None and [(member.booking_id, member.traveler_count) for member in previous.members] == [(bid, 1)]
        assert read_detour_snapshot(session, rid) is None

    clock["now"] = cutoff
    assert _run(dry_run=True) == (1, 0)
    assert _run() == (1, 0)
    assert _run() == (0, 0)
    with Session(engine) as session:
        snapshot = read_detour_snapshot(session, rid)
        assert snapshot.reason == "scheduled" and snapshot.cutoff_at == cutoff
        assert snapshot.captured_at == cutoff and snapshot.members == previous.members


@postgres
@pytest.mark.parametrize("change_seconds, expected", [(-1, 0), (0, 0), (1, 1)])
def test_due_selection_uses_original_cutoff_on_rescheduled_and_terminal_ride(clock_and_rides, change_seconds, expected):
    clock, _, rid, bid, cutoff = clock_and_rides
    assert _run() == (0, 1)
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        ride.depart_at += timedelta(hours=4)
        ride.status = RideStatus.cancelled
        session.get(Booking, bid).status = BookingStatus.cancelled
        session.flush()
        old = observation.read_detour_observation(session, rid)
        marker = session.get(DetourGroupObservationChange, (rid, old.generation))
        assert marker is not None
        marker.first_change_at = cutoff + timedelta(seconds=change_seconds)
        session.commit()

    _advance_past_cutoff(clock, cutoff)
    assert _run() == (expected, 0)
    with Session(engine) as session:
        snap = read_detour_snapshot(session, rid)
        if expected:
            assert snap.cutoff_at == cutoff and snap.planned_depart_at == old.planned_depart_at
            assert snap.members == old.members
        else:
            assert snap is None


@postgres
def test_stages_are_separate_and_disabled_seal_preserves_observation(clock_and_rides, monkeypatch):
    clock, rides, rid, _, cutoff = clock_and_rides
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_seal_enabled", False)
    assert _run() == (0, 1)
    _advance_past_cutoff(clock, cutoff)
    assert _run() == (0, 0)

    with Session(engine) as session:
        later_id = _copy_ride(session, rid, depart_at=cutoff + timedelta(hours=4))
        session.commit()
        rides.add(later_id)

    monkeypatch.setattr(settings, "rideshare_detour_scheduled_seal_enabled", True)
    monkeypatch.setattr(scheduler, "_BATCH_SIZE", 1)
    assert _run() == (1, 1)
    with Session(engine) as session:
        later = observation.read_detour_observation(session, later_id)
        assert later is not None and later.members == ()
        assert read_detour_snapshot(session, rid) is not None


@postgres
@pytest.mark.parametrize("block_booking", [False, True])
def test_rotation_progresses_past_busy_ride_with_batch_one(clock_and_rides, monkeypatch, block_booking):
    _, rides, rid, bid, _ = clock_and_rides
    monkeypatch.setattr(scheduler, "_BATCH_SIZE", 1)
    with Session(engine) as session:
        later_id = _copy_ride(session, rid)
        session.get(DetourSchedulerCursor, "observe").after_ride_id = 0
        session.commit()
        rides.add(later_id)

    with Session(engine) as held:
        locked = held.exec(select(Booking).where(Booking.id == bid).with_for_update()).one() if block_booking else (
            held.exec(select(Ride).where(Ride.id == rid).with_for_update()).one()
        )
        assert locked.id == (bid if block_booking else rid)
        assert _run() == (0, 0)
        assert _positions()["observe"] == rid
        assert _run() == (0, 1)
        assert _positions()["observe"] == later_id

    assert _run() == (0, 1)
    with Session(engine) as session:
        assert observation.read_detour_observation(session, rid) is not None
        assert observation.read_detour_observation(session, later_id) is not None


@postgres
def test_rotation_passes_unmeasurable_route_and_does_not_skip_valid_empty_group(clock_and_rides, monkeypatch):
    _, rides, rid, _, _ = clock_and_rides
    monkeypatch.setattr(scheduler, "_BATCH_SIZE", 1)
    with Session(engine) as session:
        later_id = _copy_ride(session, rid)
        session.get(Ride, rid).from_city = "Вымышленный маршрут вне оси"
        session.get(DetourSchedulerCursor, "observe").after_ride_id = 0
        session.commit()
        rides.add(later_id)
    assert _run() == (0, 0)
    assert _run() == (0, 1)
    assert _run() == (0, 0)
    with Session(engine) as session:
        current = observation.read_detour_observation(session, later_id)
        assert current is not None and current.members == ()


@postgres
def test_two_worker_sessions_do_not_duplicate_observation_or_snapshot(clock_and_rides):
    clock, _, rid, _, cutoff = clock_and_rides

    def concurrently():
        barrier = Barrier(2)

        def one_run():
            barrier.wait(timeout=5)
            return _run()

        with ThreadPoolExecutor(max_workers=2) as pool:
            pair = [pool.submit(one_run) for _ in range(2)]
            return [job.result(timeout=6) for job in pair]

    observed = concurrently()
    assert sum(result[1] for result in observed) == 1
    _advance_past_cutoff(clock, cutoff)
    sealed = concurrently()
    assert sum(result[0] for result in sealed) == 1
    with Session(engine) as session:
        assert observation.read_detour_observation(session, rid).generation == 1
        assert read_detour_snapshot(session, rid) is not None


@postgres
def test_worker_owns_its_commit_and_can_refresh_incomplete_members(clock_and_rides):
    _, _, rid, bid, _ = clock_and_rides
    with Session(engine) as worker:
        untouched = worker.get(Booking, bid)
        initial_note = untouched.meet_note
        untouched.meet_note = "Только в сессии общего воркера"
        assert scheduler.run_due(worker) == (0, 1)
        worker.rollback()

    with Session(engine) as session:
        assert session.get(Booking, bid).meet_note == initial_note
        candidate = observation.read_detour_observation(session, rid)
        row = session.exec(select(DetourGroupObservationMember).where(
            DetourGroupObservationMember.ride_id == rid,
        )).one()
        session.delete(row)
        session.commit()
        assert observation.read_detour_observation(session, rid) is None
    assert _run() == (0, 1)
    with Session(engine) as session:
        recovered = observation.read_detour_observation(session, rid)
        assert recovered.members == candidate.members and recovered.generation == candidate.generation + 1


@postgres
def test_worker_refuses_wrong_policy_and_non_read_committed(clock_and_rides, monkeypatch):
    _, _, rid, _, _ = clock_and_rides
    positions = _positions()
    different = settings.rideshare_detour_address_axes + " "
    with monkeypatch.context() as config:
        config.setattr(settings, "rideshare_detour_address_axes", different)
        assert _run() == (0, 0)
    repeatable = engine.execution_options(isolation_level="REPEATABLE READ")
    with Session(repeatable) as session:
        assert scheduler.run_due(session) == (0, 0)
    assert _positions() == positions
    with Session(engine) as session:
        assert observation.read_detour_observation(session, rid) is None
