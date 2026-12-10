"""Observe candidate detour membership without manufacturing a cutoff snapshot."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import delete, inspect, text, update
from sqlmodel import Session

from app.models import Booking, BookingStatus, Ride
from app.rideshare_detour_observation import read_detour_observation, record_detour_observation_under_ride_lock
from app.rideshare_detour_snapshot import lock_detour_snapshot_ride, read_detour_snapshot
from app.rideshare_detour_snapshot_models import (
    DetourGroupObservation, DetourGroupObservationChange, DetourGroupObservationMember,
    DetourReferenceRevision, DetourScheduledPolicy,
)
from test_rideshare_detour_snapshot import (
    CUTOFF, DEPARTS, TICK, _scene_db, _seal, configured_test_engine, detour_catalog, scene,
)


@pytest.fixture
def observation_scene(scene):
    database, config, axes = scene
    Ride.metadata.create_all(database, tables=[
        DetourGroupObservation.__table__, DetourGroupObservationMember.__table__, DetourGroupObservationChange.__table__,
        DetourReferenceRevision.__table__, DetourScheduledPolicy.__table__,
    ])
    config.rideshare_enabled = True
    return database, config, axes


def _observe(session, config, when):
    ride = lock_detour_snapshot_ride(session, 1)
    return record_detour_observation_under_ride_lock(session, ride, clock=lambda: when, config=config)


def test_candidate_is_private_and_disabled_by_default(observation_scene):
    database, config, _ = observation_scene
    observed_at = CUTOFF - TICK
    with Session(database) as session:
        assert not config.rideshare_detour_scheduled_observation_enabled
        assert _observe(session, config, observed_at) is None
        config.rideshare_detour_scheduled_observation_enabled = True
        config.rideshare_enabled = False
        assert _observe(session, config, observed_at) is None
        assert read_detour_observation(session, 1) is None
        config.rideshare_enabled = True
        candidate = _observe(session, config, observed_at)
        assert (candidate.ride_id, candidate.ride_terms_version, candidate.observed_at,
                candidate.cutoff_at, candidate.planned_depart_at) == (1, 9, observed_at, CUTOFF, DEPARTS)
        assert [(row.passage[0], row.booking_id, row.traveler_count) for row in candidate.members] == [
            ("east", 1, 2), ("east", 2, 1), ("west", 3, 1),
        ]
        assert candidate.continuity_confirmed is False
        assert len(candidate.axes_fingerprint) == 64
        assert read_detour_snapshot(session, 1) is None
        session.commit()
    with Session(database) as session:
        assert read_detour_observation(session, 1) == candidate
        assert read_detour_snapshot(session, 1) is None
        for model in (DetourGroupObservation, DetourGroupObservationMember):
            fields = model.__table__.columns.keys()
            assert all(not any(part in field for part in ("lat", "lng", "note", "phone", "json")) for field in fields)


@pytest.mark.parametrize("delta", [timedelta(0), TICK])
def test_first_observation_at_or_after_cutoff_is_absent(observation_scene, delta):
    database, config, _ = observation_scene
    config.rideshare_detour_scheduled_observation_enabled = True
    with Session(database) as session:
        assert _observe(session, config, CUTOFF + delta) is None
        assert read_detour_observation(session, 1) is None


@pytest.mark.parametrize(("retime", "observed_delta", "allowed"), [
    (timedelta(minutes=30), -timedelta(minutes=5), True),
    (-timedelta(minutes=5), -timedelta(minutes=9), True),
    (-timedelta(minutes=30), -timedelta(minutes=5), False),
    (timedelta(minutes=30), timedelta(0), False),
    (timedelta(minutes=30), TICK, False),
])
def test_retime_is_observed_only_before_the_old_and_new_cutoffs(observation_scene, retime, observed_delta, allowed):
    database, config, _ = observation_scene
    config.rideshare_detour_scheduled_observation_enabled = True
    with Session(database) as session:
        previous = _observe(session, config, CUTOFF - timedelta(minutes=40))
        session.commit()
        ride = lock_detour_snapshot_ride(session, 1)
        ride.depart_at += retime
        ride.terms_version += 1
        session.commit()
        replacement = _observe(session, config, CUTOFF + observed_delta)
        if allowed:
            assert replacement.planned_depart_at == DEPARTS + retime
            assert replacement.cutoff_at == CUTOFF + retime and replacement.ride_terms_version == 10
            assert len(replacement.members) == 3
        else:
            assert replacement is None and read_detour_observation(session, 1) == previous
        assert read_detour_snapshot(session, 1) is None


def test_replacement_is_atomic_and_cannot_move_the_server_clock_back(observation_scene):
    database, config, _ = observation_scene
    config.rideshare_detour_scheduled_observation_enabled = True
    with Session(database) as session:
        initial = _observe(session, config, CUTOFF - timedelta(minutes=2))
        session.commit()
        ride = lock_detour_snapshot_ride(session, 1)
        session.get(Booking, 1).status = BookingStatus.cancelled
        session.commit()
        assert _observe(session, config, initial.observed_at - TICK) is None
        assert read_detour_observation(session, 1) == initial
        refreshed = _observe(session, config, CUTOFF - timedelta(minutes=1))
        assert [row.booking_id for row in refreshed.members] == [2, 3]
        session.rollback()
        assert read_detour_observation(session, 1) == initial


def test_empty_candidate_is_valid_but_cascading_member_loss_is_not(observation_scene):
    database, config, _ = observation_scene
    config.rideshare_detour_scheduled_observation_enabled = True
    with Session(database) as session:
        initial = _observe(session, config, CUTOFF - timedelta(minutes=3))
        assert len(initial.members) == 3
        session.commit()
        session.execute(delete(Booking).where(Booking.id == 1))
        session.commit()
        assert read_detour_observation(session, 1) is None
        assert session.get(DetourGroupObservation, 1).member_count == 3
        session.execute(update(Booking).values(status=BookingStatus.cancelled))
        session.commit()
        verified_empty = _observe(session, config, CUTOFF - TICK)
        assert verified_empty is not None and verified_empty.members == ()
        assert verified_empty.continuity_confirmed is False
        session.commit()
        assert read_detour_observation(session, 1) == verified_empty
        session.execute(delete(Booking))
        session.execute(delete(Ride))
        session.commit()
        assert session.get(DetourGroupObservation, 1) is None


def test_an_existing_sealed_snapshot_cannot_be_replaced_by_observation(observation_scene):
    database, config, _ = observation_scene
    config.rideshare_detour_scheduled_observation_enabled = True
    with Session(database) as session:
        saved = _seal(session, config)
        assert saved is not None
        session.commit()
        assert _observe(session, config, CUTOFF - TICK) is None
        assert read_detour_observation(session, 1) is None
        assert read_detour_snapshot(session, 1) == saved


@pytest.mark.skipif(configured_test_engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("scene", ["postgresql"], indirect=True)
def test_late_observer_waits_on_the_first_ride_transaction(observation_scene):
    database, config, _ = observation_scene
    config.rideshare_detour_scheduled_observation_enabled = True
    contender = Queue()

    def record_late():
        with Session(database) as second:
            second.execute(text("SET LOCAL lock_timeout = '8s'"))
            contender.put(second.execute(text("SELECT pg_backend_pid()")).scalar_one())
            attempted = _observe(second, config, CUTOFF)
            second.commit()
            return attempted

    with ThreadPoolExecutor(max_workers=1) as pool, Session(database) as first:
        first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
        original = _observe(first, config, CUTOFF - TICK)
        request = pool.submit(record_late)
        try:
            pid = contender.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                holders = first.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                if first_pid in holders:
                    break
                assert not request.done()
                sleep(0.02)
            else:
                pytest.fail("Concurrent observation did not wait for the ride")
            first.commit()
        finally:
            first.rollback()
        assert request.result(timeout=10) is None
    with Session(database) as session:
        assert read_detour_observation(session, 1) == original


@pytest.mark.parametrize("dialect", [
    "sqlite",
    pytest.param("postgresql", marks=pytest.mark.skipif(
        configured_test_engine.dialect.name != "postgresql", reason="requires PostgreSQL schema",
    )),
])
def test_observation_migration_refuses_to_drop_a_recorded_empty_group(dialect):
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("dw_detour_group_observation")
    migration = revision.module
    with _scene_db(dialect) as database, database.begin() as conn:
        if dialect == "postgresql":
            schema = conn.get_execution_options()["schema_translate_map"][None]
            namespace = conn.dialect.identifier_preparer.quote(schema)
            conn.exec_driver_sql(f"SET LOCAL search_path TO {namespace}")
        conn.exec_driver_sql("CREATE TABLE ride (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE booking (id INTEGER PRIMARY KEY)")
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        migration.upgrade()
        migration.downgrade()
        assert not inspect(conn).has_table("detourgroupobservation")
        migration.upgrade()
        conn.exec_driver_sql("INSERT INTO ride (id) VALUES (1)")
        conn.execute(text(
            "INSERT INTO detourgroupobservation "
            "(ride_id, ride_terms_version, planned_depart_at, cutoff_at, observed_at, axes_fingerprint, member_count) "
            "VALUES (1, 0, :departure, :cutoff, :observed, :fingerprint, 0)"
        ), {"departure": DEPARTS, "cutoff": CUTOFF, "observed": CUTOFF - TICK, "fingerprint": "a" * 64})
        with pytest.raises(RuntimeError, match="recorded detour observations"):
            migration.downgrade()
        assert conn.exec_driver_sql("SELECT member_count FROM detourgroupobservation").scalar_one() == 0


@pytest.mark.parametrize("scene", [
    "sqlite",
    pytest.param("postgresql", marks=pytest.mark.skipif(
        configured_test_engine.dialect.name != "postgresql", reason="requires PostgreSQL schema",
    )),
], indirect=True)
def test_scheduled_policy_migration_preserves_legacy_and_guards_downgrade(scene):
    from sqlalchemy import inspect

    from app.models import Settlement

    database, _, _ = scene
    Settlement.__table__.create(database)
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    with database.begin() as conn:
        if conn.dialect.name == "postgresql":
            schema = conn.get_execution_options()["schema_translate_map"][None]
            namespace = conn.dialect.identifier_preparer.quote(schema)
            conn.exec_driver_sql(f"SET LOCAL search_path TO {namespace}")
        operations = Operations(MigrationContext.configure(conn))
        for revision_id in (
            "dw_detour_group_observation", "dx_detour_observation_changes", "dy_detour_reference_revision",
        ):
            module = scripts.get_revision(revision_id).module
            module.op = operations
            module.upgrade()
        conn.execute(text(
            "INSERT INTO detourgroupobservation "
            "(ride_id, ride_terms_version, planned_depart_at, cutoff_at, observed_at, axes_fingerprint, member_count) "
            "VALUES (1, 9, :departure, :cutoff, :observed, :fingerprint, 0)"
        ), {"departure": DEPARTS, "cutoff": CUTOFF, "observed": CUTOFF - TICK, "fingerprint": "a" * 64})
        module = scripts.get_revision("dz_detour_scheduled_policy").module
        module.op = operations
        module.upgrade()
        assert conn.exec_driver_sql("SELECT generation, fingerprint FROM detourscheduledpolicy").one() == (0, None)
        assert conn.exec_driver_sql("SELECT policy_generation FROM detourgroupobservation").scalar_one() is None
        with pytest.raises(RuntimeError, match="registered detour policy or stored observations"):
            module.downgrade()
        conn.exec_driver_sql("DELETE FROM detourgroupobservation")
        conn.execute(text("UPDATE detourscheduledpolicy SET generation = 1, fingerprint = :digest"), {
            "digest": "a" * 64,
        })
        with pytest.raises(RuntimeError, match="registered detour policy or stored observations"):
            module.downgrade()
        conn.exec_driver_sql("UPDATE detourscheduledpolicy SET generation = 0, fingerprint = NULL")
        module.downgrade()
        assert not inspect(conn).has_table("detourscheduledpolicy")
