"""Track committed PostgreSQL mutations of an observed rideshare group."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import delete, text, update
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride
from app.rideshare_detour_observation import (
    first_detour_observation_change, read_detour_observation, record_detour_observation_under_ride_lock,
)
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride
from app.rideshare_detour_snapshot_models import DetourGroupObservation, DetourGroupObservationChange
from test_rideshare_detour_departure_snapshot import approved_group, measured_trip, trip
from test_rideshare_detour_snapshot import CUTOFF, DEPARTS, TICK, detour_catalog, scene


PG_ONLY = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires migrated PostgreSQL triggers")


def _record(session, rid, when):
    ride = lock_detour_snapshot_ride(session, rid)
    return record_detour_observation_under_ride_lock(session, ride, clock=lambda: when, config=settings)


@pytest.fixture
def tracked(approved_group, monkeypatch):
    _, _, rid, bid, _, cutoff = approved_group
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_observation_enabled", True)
    with Session(engine) as session:
        candidate = _record(session, rid, cutoff - timedelta(minutes=5))
        assert candidate.changes_tracked == (engine.dialect.name == "postgresql")
        assert candidate.generation == 1 and not candidate.continuity_confirmed
        assert [member.booking_id for member in candidate.members] == [bid]
        session.commit()
    return rid, bid, cutoff


def test_unobserved_ride_does_not_create_markers(approved_group, user_factory):
    _, _, rid, bid, _, cutoff = approved_group
    other = user_factory("Проверка выключенного наблюдения")
    with Session(engine) as session:
        assert not settings.rideshare_detour_scheduled_observation_enabled
        assert _record(session, rid, cutoff - TICK) is None
        session.get(Ride, rid).terms_version += 1
        session.get(Booking, bid).meet_version += 1
        fresh = Booking(ride_id=rid, passenger_id=other["id"], route_detour=True)
        session.add(fresh)
        session.flush()
        session.delete(fresh)
        session.commit()
        assert first_detour_observation_change(session, rid) is None
        assert session.get(DetourGroupObservation, rid) is None


@PG_ONLY
@pytest.mark.parametrize("mutation", ["insert", "update", "delete"])
def test_only_committed_detour_booking_mutations_leave_a_marker(tracked, user_factory, mutation):
    rid, bid, _ = tracked
    other = user_factory("Новый участник заезда")
    with Session(engine) as session:
        session.execute(update(Booking).where(Booking.id == bid).values(meet_version=Booking.meet_version))
        session.execute(update(Booking).where(Booking.id == bid).values(driver_phase="arriving"))
        session.commit()
        assert first_detour_observation_change(session, rid) is None

    def change(session):
        if mutation == "insert":
            session.add(Booking(ride_id=rid, passenger_id=other["id"], route_detour=True))
        elif mutation == "update":
            session.get(Booking, bid).meet_version += 1
        else:
            session.execute(delete(Booking).where(Booking.id == bid))
        session.flush()
        assert first_detour_observation_change(session, rid) is not None

    with Session(engine) as session:
        change(session)
        session.rollback()
        assert first_detour_observation_change(session, rid) is None
        change(session)
        session.commit()
        assert first_detour_observation_change(session, rid) is not None
        if mutation == "delete":
            assert read_detour_observation(session, rid) is None
        session.execute(delete(DetourGroupObservation).where(DetourGroupObservation.ride_id == rid))
        session.commit()
        assert session.exec(select(DetourGroupObservationChange).where(
            DetourGroupObservationChange.ride_id == rid,
        )).first() is None


def test_generation_replacement_keeps_old_marker_on_rollback(tracked, monkeypatch):
    rid, _, cutoff = tracked
    monkeypatch.setattr(settings, "rideshare_detour_scheduled_observation_enabled", False)
    with Session(engine) as session:
        session.get(Ride, rid).terms_version += 1
        session.commit()
        first_change = first_detour_observation_change(session, rid)
        assert (first_change is not None) == (engine.dialect.name == "postgresql")

        session.get(Ride, rid).terms_version += 1
        session.commit()
        assert _record(session, rid, cutoff - timedelta(minutes=2)) is None
        assert first_detour_observation_change(session, rid) == first_change

        monkeypatch.setattr(settings, "rideshare_detour_scheduled_observation_enabled", True)
        assert _record(session, rid, cutoff) is None
        replaced = _record(session, rid, cutoff - timedelta(minutes=1))
        assert replaced.generation == 2 and first_detour_observation_change(session, rid) is None
        session.rollback()
        assert read_detour_observation(session, rid).generation == 1
        assert first_detour_observation_change(session, rid) == first_change
        assert _record(session, rid, cutoff - TICK).generation == 2
        session.commit()
        assert first_detour_observation_change(session, rid) is None


@PG_ONLY
def test_moving_a_booking_records_both_observed_rides(tracked):
    rid, bid, cutoff = tracked
    with Session(engine) as session:
        original = session.get(Ride, rid)
        next_ride = Ride(driver_id=original.driver_id, from_city=original.from_city, to_city=original.to_city,
                         waypoints=original.waypoints, depart_at=original.depart_at + timedelta(minutes=10),
                         seats_total=original.seats_total)
        session.add(next_ride)
        session.commit()
        next_id = next_ride.id
        assert _record(session, next_id, cutoff - TICK).members == ()
        session.commit()
        session.get(Booking, bid).ride_id = next_id
        session.commit()
        assert first_detour_observation_change(session, rid) is not None
        assert first_detour_observation_change(session, next_id) is not None
        session.execute(delete(Ride).where(Ride.id == rid))
        session.commit()
        assert read_detour_observation(session, rid) is None
        assert session.exec(select(DetourGroupObservationChange).where(
            DetourGroupObservationChange.ride_id == rid,
        )).first() is None
        assert first_detour_observation_change(session, next_id) is not None


@PG_ONLY
@pytest.mark.parametrize("commit_change", [False, True])
def test_new_generation_waits_for_the_booking_writer(tracked, commit_change):
    rid, bid, cutoff = tracked
    pid_of_recorder = Queue()

    def record():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            pid_of_recorder.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            candidate = _record(session, rid, cutoff - TICK)
            session.commit()
            return candidate

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as writer:
        writer_pid = writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
        booking = writer.exec(select(Booking).where(Booking.id == bid).with_for_update()).one()
        booking.status = BookingStatus.cancelled
        writer.flush()
        assert first_detour_observation_change(writer, rid) is not None
        recording = pool.submit(record)
        try:
            pid = pid_of_recorder.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                holders = writer.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                if writer_pid in holders:
                    break
                assert not recording.done()
                sleep(0.02)
            else:
                pytest.fail("The recorder did not wait for the competing booking update")
            writer.commit() if commit_change else writer.rollback()
        finally:
            writer.rollback()
        candidate = recording.result(timeout=10)
    assert candidate.generation == 2
    assert [member.booking_id for member in candidate.members] == ([] if commit_change else [bid])
    with Session(engine) as session:
        assert first_detour_observation_change(session, rid) is None


@pytest.mark.parametrize("scene", ["sqlite", pytest.param("postgresql", marks=PG_ONLY)], indirect=True)
def test_migration_keeps_existing_observations_untracked(scene):
    database, _, _ = scene
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    old = scripts.get_revision("dw_detour_group_observation").module
    current = scripts.get_revision("dx_detour_observation_changes").module
    with database.begin() as conn:
        if conn.dialect.name == "postgresql":
            schema = conn.get_execution_options()["schema_translate_map"][None]
            namespace = conn.dialect.identifier_preparer.quote(schema)
            conn.exec_driver_sql(f"SET LOCAL search_path TO {namespace}")
        old.op = current.op = Operations(MigrationContext.configure(conn))
        old.upgrade()
        conn.execute(text(
            "INSERT INTO detourgroupobservation "
            "(ride_id, ride_terms_version, planned_depart_at, cutoff_at, observed_at, axes_fingerprint, member_count) "
            "VALUES (1, 9, :departure, :cutoff, :observed, :fingerprint, 0)"
        ), {"departure": DEPARTS, "cutoff": CUTOFF, "observed": CUTOFF - TICK, "fingerprint": "a" * 64})
        current.upgrade()
        assert conn.execute(select(DetourGroupObservation.changes_tracked)).scalar_one() is False
        conn.execute(update(Booking).where(Booking.id == 1).values(meet_version=5))
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM detourgroupobservationchange").scalar_one() == 0
        with pytest.raises(RuntimeError, match="recorded detour observations"):
            current.downgrade()
        conn.exec_driver_sql("DELETE FROM detourgroupobservation")
        current.downgrade()
