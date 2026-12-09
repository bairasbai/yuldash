"""Validate the detour reference revision and the observer's consistent catalog."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from sqlalchemy import delete, func, text, update
from sqlmodel import Session, select

from app import geo
from app.db import engine
from app.models import Booking, PickupPoint, Ride, Settlement
from app.rideshare_detour_observation import first_detour_observation_change, read_detour_observation
from app.rideshare_detour_snapshot_models import DetourReferenceRevision
from test_rideshare_detour_observation_changes import _record, approved_group, measured_trip, tracked, trip
from test_rideshare_detour_snapshot import CUTOFF, DEPARTS, TICK, detour_catalog, scene


PG_ONLY = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires migrated PostgreSQL triggers")


def _revision(session: Session) -> int:
    return session.exec(select(DetourReferenceRevision.revision).where(DetourReferenceRevision.id == 1)).one()


@PG_ONLY
@pytest.mark.parametrize(("field", "value"), [
    ("id", None),
    ("name_ru", "Синтетическое поселение после правки"),
    ("name_ba", "Һынау ауылы"),
    ("region", "Синтетический регион"),
    ("district", "Синтетический район"),
    ("kind", "village"),
    ("lat", 54.125),
    ("lng", 55.125),
    ("active", False),
])
def test_settlement_changes_advance_the_reference_revision_and_roll_back(client, field, value):
    with Session(engine) as session:
        before = _revision(session)
        settlement = Settlement(name_ru="Синтетическое поселение", lat=54.0, lng=55.0)
        session.add(settlement)
        session.flush()
        settlement_id = settlement.id
        inserted = _revision(session)
        assert inserted > before

        if field == "id":
            value = session.exec(select(func.max(Settlement.id))).one() + 1
        session.execute(update(Settlement).where(Settlement.id == settlement_id).values({field: value}))
        changed = _revision(session)
        assert changed > inserted
        row_id = value if field == "id" else settlement_id

        same_value = update(Settlement).where(Settlement.id == row_id).values({field: value})
        assert session.execute(same_value).rowcount == 1
        assert _revision(session) == changed
        session.execute(delete(Settlement).where(Settlement.id == row_id))
        assert _revision(session) > changed

        session.rollback()
        assert _revision(session) == before


@PG_ONLY
def test_only_curated_pickup_point_changes_advance_the_reference_revision(client):
    with Session(engine) as session:
        before = _revision(session)
        user_pin = PickupPoint(city="Синтетический город", title_ru="Пользовательская точка",
                               lat=54.0, lng=55.0, is_seed=False)
        session.add(user_pin)
        session.flush()
        pin_id = user_pin.id
        assert _revision(session) == before
        update_pin = update(PickupPoint).where(PickupPoint.id == pin_id)

        session.execute(update_pin.values(lat=54.125, usage_count=1))
        assert _revision(session) == before
        session.execute(update_pin.values(is_seed=True))
        promoted = _revision(session)
        assert promoted > before

        session.execute(update_pin.values(title_ru="Другое название", usage_count=2))
        assert _revision(session) == promoted
        session.execute(update_pin.values(lat=54.25, lng=55.25))
        moved = _revision(session)
        assert moved > promoted
        session.execute(update_pin.values(lat=54.25, lng=55.25, is_seed=True))
        assert _revision(session) == moved

        session.execute(update_pin.values(is_seed=False))
        demoted = _revision(session)
        assert demoted > moved
        session.execute(delete(PickupPoint).where(PickupPoint.id == pin_id))
        assert _revision(session) == demoted

        curated_pin = PickupPoint(city="Синтетический город", title_ru="Курируемая точка",
                                  lat=54.0, lng=55.0, is_seed=True)
        session.add(curated_pin)
        session.flush()
        curated_id = curated_pin.id
        inserted = _revision(session)
        assert inserted > demoted
        session.execute(delete(PickupPoint).where(PickupPoint.id == curated_id))
        assert _revision(session) > inserted

        session.rollback()
        assert _revision(session) == before


@PG_ONLY
def test_observer_uses_changed_catalog_without_replacing_the_ordinary_cache(tracked, monkeypatch):
    rid, _, cutoff = tracked
    monkeypatch.setattr(geo, "_cache", {})
    old_name = "Синтетический населённый пункт до правки"
    new_name = "Синтетический населённый пункт после правки"
    with Session(engine) as session:
        settlement = Settlement(name_ru=old_name, lat=54.0, lng=55.0)
        session.add(settlement)
        session.flush()
        settlement_id = settlement.id
        initial = read_detour_observation(session, rid)
        cached = geo._entry(session)
        assert cached["exact"][geo.fold(old_name)].id == settlement_id
        session.execute(update(Settlement).where(Settlement.id == settlement_id).values(name_ru=new_name))
        changed_revision = _revision(session)
        assert changed_revision > initial.reference_revision
        assert geo._entry(session) is cached

        actual_names = []
        fresh_catalog = geo.fresh_catalog

        def capture_fresh_catalog(current_session):
            catalog = fresh_catalog(current_session)
            actual_names.extend(row.name_ru for row in catalog["rows"] if row.id == settlement_id)
            return catalog

        monkeypatch.setattr(geo, "fresh_catalog", capture_fresh_catalog)
        candidate = _record(session, rid, cutoff - TICK)
        assert actual_names == [new_name]
        assert candidate.reference_revision == changed_revision
        assert candidate.generation == initial.generation + 1
        assert candidate.members == initial.members
        assert geo._entry(session) is cached


@PG_ONLY
def test_concurrent_curated_point_change_preserves_previous_observation(tracked):
    rid, _, cutoff = tracked
    with Session(engine) as session:
        initial = read_detour_observation(session, rid)
        session.get(Ride, rid).terms_version += 1
        session.commit()
        first_change = first_detour_observation_change(session, rid)
        assert first_change is not None
        landmark_id = session.exec(select(Booking.meet_landmark_id).where(
            Booking.id == initial.members[0].booking_id,
        )).one()

    recorder_pid = Queue()

    def record():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            recorder_pid.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            candidate = _record(session, rid, cutoff - TICK)
            session.commit()
            return candidate

    with ThreadPoolExecutor(max_workers=1) as workers, Session(engine) as writer:
        writer_pid = writer.execute(text("SELECT pg_backend_pid()")).scalar_one()
        writer.execute(update(PickupPoint).where(PickupPoint.id == landmark_id).values(lat=PickupPoint.lat + 0.001))
        changed_revision = _revision(writer)
        assert changed_revision > initial.reference_revision
        recording = workers.submit(record)
        try:
            pid = recorder_pid.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                blockers = writer.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                if writer_pid in blockers:
                    break
                assert not recording.done()
                sleep(0.02)
            else:
                pytest.fail("The observer did not wait for the curated landmark")

            writer.execute(text("SELECT pg_stat_clear_snapshot()"))
            assert writer.execute(text("""
                SELECT position('pickuppoint' IN lower(query)) > 0
                   AND position('for update' IN lower(query)) > 0
                FROM pg_stat_activity WHERE pid = :pid
            """), {"pid": pid}).scalar_one() is True
            writer.commit()
        finally:
            writer.rollback()
        assert recording.result(timeout=10) is None

    with Session(engine) as session:
        assert _revision(session) == changed_revision
        assert read_detour_observation(session, rid) == initial
        assert first_detour_observation_change(session, rid) == first_change

@pytest.mark.parametrize("scene", ["sqlite", pytest.param("postgresql", marks=PG_ONLY)], indirect=True)
def test_reference_migration_keeps_legacy_candidates_and_guards_downgrade(scene):
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect

    database, _, _ = scene
    Settlement.__table__.create(database)
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    observation = scripts.get_revision("dw_detour_group_observation").module
    tracking = scripts.get_revision("dx_detour_observation_changes").module
    reference = scripts.get_revision("dy_detour_reference_revision").module
    with database.begin() as conn:
        if conn.dialect.name == "postgresql":
            schema = conn.get_execution_options()["schema_translate_map"][None]
            namespace = conn.dialect.identifier_preparer.quote(schema)
            conn.exec_driver_sql(f"SET LOCAL search_path TO {namespace}")
        observation.op = tracking.op = reference.op = Operations(MigrationContext.configure(conn))
        observation.upgrade()
        tracking.upgrade()
        conn.execute(text(
            "INSERT INTO detourgroupobservation "
            "(ride_id, ride_terms_version, planned_depart_at, cutoff_at, observed_at, axes_fingerprint, member_count) "
            "VALUES (1, 9, :departure, :cutoff, :observed, :fingerprint, 1)"
        ), {"departure": DEPARTS, "cutoff": CUTOFF, "observed": CUTOFF - TICK, "fingerprint": "a" * 64})
        conn.exec_driver_sql(
            "INSERT INTO detourgroupobservationmember "
            "(ride_id, branch_id, route_fingerprint, passage, booking_id, traveler_count, "
            "booking_meet_version, kind, proposal_version) "
            "VALUES (1, 'east', '" + "a" * 64 + "', 2, 1, 1, 4, 'pickup', 1)"
        )
        reference.upgrade()
        assert conn.exec_driver_sql("SELECT reference_revision FROM detourgroupobservation").scalar_one() is None
        with pytest.raises(RuntimeError, match="stored detour observations"):
            reference.downgrade()
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM detourgroupobservationmember").scalar_one() == 1
        conn.exec_driver_sql("DELETE FROM detourgroupobservation")
        reference.downgrade()
        assert not inspect(conn).has_table("detourreferencerevision")
