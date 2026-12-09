from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from queue import Queue
from threading import Event
from time import monotonic
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import delete, event, func, inspect, text
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlmodel import Session, create_engine, select

from app import geo, rideshare_detour
from app.db import engine as configured_test_engine
from app.models import Booking, BookingStatus, MedicalPartner, PickupPoint, Ride, RideCategory, User
from app.rideshare_detour_measurement import read_address_measurement_policy
from app.rideshare_detour_route import current_shared_branch_passage
from app.rideshare_detour_snapshot import (
    lock_detour_snapshot_ride, read_detour_snapshot, seal_detour_snapshot_under_ride_lock,
)
from app.rideshare_detour_snapshot_models import DetourGroupSnapshot, DetourGroupSnapshotMember
from test_rideshare_detour_measurement_config import _config
from test_rideshare_detour_route import A, B, B_IN_DISTRICT, C, D, PIN
from test_rideshare_detour_route import catalog


CUTOFF = datetime(2026, 12, 9, 12)
DEPARTS = CUTOFF + timedelta(minutes=120)
CONFIRMED = CUTOFF - timedelta(minutes=10)
SUBMITTED = CONFIRMED - timedelta(hours=1)
TICK = timedelta(microseconds=1)
detour_catalog = catalog


def _memory_db():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine


@contextmanager
def _scene_db(dialect):
    if dialect == "postgresql":
        if configured_test_engine.url.host not in ("127.0.0.1", "::1", "localhost"):
            pytest.fail("Expected a local isolated PostgreSQL test database")
        schema = f"test_detour_snapshot_{uuid4().hex}"
        with configured_test_engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        try:
            yield configured_test_engine.execution_options(schema_translate_map={None: schema})
        finally:
            with configured_test_engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
        return
    engine = _memory_db()
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def scene(detour_catalog, monkeypatch, request):
    area = {"latitude": [54.24, 54.26], "longitude": [56.24, 56.26]}
    branches = [{"id": "east", "landmark_ids": [11]}, {"id": "west", "landmark_ids": [12]}]
    axes = [{
        "anchors": [{"place": place, "point": point} for place, point in (
            ("Альфа", A), (B_IN_DISTRICT, B), ("Гамма", C), ("Дельта", D),
        )],
        "slots": [
            {"stop": stop, "kind": kind, "edge": [B_IN_DISTRICT, "Гамма"], "area": area,
             "shared_branches": branches}
            for stop, kind in ((B_IN_DISTRICT, "pickup"), ("Гамма", "dropoff"))
        ],
    }]
    config = _config(axes)
    axis, = read_address_measurement_policy(config).axes
    monkeypatch.setattr(geo, "_entry", lambda session: detour_catalog)
    monkeypatch.setattr(rideshare_detour, "utcnow", lambda: CONFIRMED)
    models = (User, MedicalPartner, Ride, Booking, PickupPoint, DetourGroupSnapshot, DetourGroupSnapshotMember)
    with _scene_db(getattr(request, "param", "sqlite")) as engine:
        Ride.metadata.create_all(engine, tables=[model.__table__ for model in models])
        with Session(engine) as session:
            session.add_all(User(id=i, phone=f"+120255501{i:02d}") for i in range(1, 6))
            session.flush()
            ride = Ride(id=1, driver_id=1, from_city="Альфа", to_city="Дельта",
                        waypoints="Битә | Гамма", depart_at=DEPARTS, seats_total=4,
                        terms_version=9, created_at=SUBMITTED - timedelta(minutes=1))
            session.add(ride)
            session.flush()
            points = {
                11: PickupPoint(id=11, city="Битә", lat=PIN[0], lng=PIN[1], is_seed=True),
                12: PickupPoint(id=12, city="Битә", lat=PIN[0] + 0.001, lng=PIN[1], is_seed=True),
            }
            session.add_all(points.values())
            for i, landmark_id, travelers, kinds in (
                (1, 11, 2, ("pickup", "dropoff")), (2, 11, None, ("dropoff",)),
                (3, 12, 1, ("pickup",)), (4, 11, 1, ("pickup",)),
            ):
                point = points[landmark_id]
                booking = Booking(
                    id=i, passenger_id=i + 1, ride_id=ride.id, pickup_stop="Битә", dropoff_stop="Гамма",
                    route_detour=True, status=BookingStatus.confirmed, seats=3, traveler_count=travelers,
                    meet_version=4, meet_lat=point.lat, meet_lng=point.lng, meet_landmark_id=point.id,
                    alight_lat=point.lat, alight_lng=point.lng, alight_landmark_id=point.id,
                )
                for kind, version in (("pickup", 1), ("dropoff", 2)):
                    if kind in kinds:
                        passage = current_shared_branch_passage(
                            ride, booking, kind, catalog=detour_catalog, axis=axis, landmark=point,
                        )
                        assert passage is not None
                        booking.detour_agreements_json = rideshare_detour.approved_terms(
                            booking, kind,
                            {"proposal_id": f"proposal-{kind}", "detour_fallback": getattr(booking, f"{kind}_stop"),
                             "submission_proof": {"submitted_at": SUBMITTED.isoformat(),
                                                  "deadline_at": SUBMITTED.isoformat()}},
                            version, shared_branch=passage,
                        )
                if i == 4:
                    booking.meet_landmark_id = 12
                session.add(booking)
            session.commit()
        yield engine, config, axes


def _seal(session, config, reason="scheduled", now=CUTOFF):
    ride = lock_detour_snapshot_ride(session, 1)
    return seal_detour_snapshot_under_ride_lock(session, ride, clock=lambda: now, reason=reason, config=config)


def test_snapshot_keeps_one_source_per_booking_and_passage_and_survives_retries(scene):
    engine, config, _ = scene
    with Session(engine) as session:
        snapshot = _seal(session, config)
        assert (snapshot.ride_terms_version, snapshot.planned_depart_at, snapshot.cutoff_at,
                snapshot.captured_at, snapshot.reason) == (9, DEPARTS, CUTOFF, CUTOFF, "scheduled")
        assert [(m.passage[0], m.booking_id, m.traveler_count, m.kind, m.proposal_version, m.booking_meet_version)
                for m in snapshot.members] == [
            ("east", 1, 2, "pickup", 1, 4), ("east", 2, 1, "dropoff", 2, 4), ("west", 3, 1, "pickup", 1, 4),
        ]
        assert read_detour_snapshot(session, 1) == snapshot
        session.commit()

    with Session(engine) as session:
        ride = lock_detour_snapshot_ride(session, 1)
        ride.depart_at = DEPARTS + timedelta(hours=4)
        ride.terms_version = 10
        booking = session.get(Booking, 1)
        booking.status = BookingStatus.cancelled
        booking.detour_agreements_json = ""
        booking.traveler_count = 1
        session.commit()
    with Session(engine) as session:
        assert _seal(session, config.model_copy(update={"rideshare_detour_agreement_enabled": False}),
                     "early_departure", DEPARTS) == snapshot


def test_snapshot_rolls_back_together_with_early_departure(scene):
    engine, config, _ = scene
    with Session(engine) as session:
        early = _seal(session, config, "early_departure", CUTOFF - TICK)
        assert early.captured_at == CUTOFF - TICK and early.cutoff_at == CUTOFF
        assert early.reason == "early_departure" and len(early.members) == 3
        session.get(Ride, 1).actual_departed_at = early.captured_at
        session.rollback()
    with Session(engine) as session:
        assert read_detour_snapshot(session, 1) is None
        assert session.get(Ride, 1).actual_departed_at is None
        assert _seal(session, config).reason == "scheduled"


def test_capture_clock_is_read_once_after_loading_the_ride_bookings_and_points(scene):
    engine, config, _ = scene
    queries = []

    @event.listens_for(engine, "before_cursor_execute")
    def record_select(_connection, _cursor, statement, _params, _context, _executemany):
        if statement.startswith("SELECT"):
            queries.append(statement)

    def clock():
        live_rows = [table for query in queries for table in ("ride", "booking", "pickuppoint")
                     if f"\nFROM {table} " in query]
        assert live_rows == ["ride", "booking", "pickuppoint"]
        queries.append("clock")
        return CUTOFF

    with Session(engine) as session:
        ride = lock_detour_snapshot_ride(session, 1)
        snapshot = seal_detour_snapshot_under_ride_lock(session, ride, clock=clock, reason="scheduled", config=config)
        assert snapshot.captured_at == CUTOFF
        assert queries.count("clock") == 1


@pytest.mark.parametrize(("reason", "now"), [
    ("scheduled", CUTOFF - TICK), ("scheduled", CUTOFF + TICK), ("scheduled", DEPARTS),
    ("early_departure", CUTOFF), ("early_departure", CUTOFF + TICK),
    ("scheduled", CUTOFF.replace(tzinfo=timezone.utc)),
])
def test_a_first_snapshot_requires_an_observable_boundary(scene, reason, now):
    engine, config, _ = scene
    with Session(engine) as session:
        assert _seal(session, config, reason, now) is None
        assert read_detour_snapshot(session, 1) is None


def test_early_departure_excludes_agreement_at_the_observed_instant(scene):
    engine, config, _ = scene
    with Session(engine) as session:
        snapshot = _seal(session, config, "early_departure", CONFIRMED)
        assert snapshot is not None and snapshot.members == ()


def test_ride_that_has_already_departed_cannot_reconstruct_a_snapshot(scene):
    engine, config, _ = scene
    with Session(engine) as session:
        session.get(Ride, 1).actual_departed_at = CUTOFF - TICK
        session.commit()
        assert _seal(session, config) is None
        assert read_detour_snapshot(session, 1) is None


def test_empty_snapshot_requires_valid_shared_configuration_and_supported_ride(scene):
    engine, config, axes = scene
    with Session(engine) as session:
        session.execute(delete(Booking))
        ride = session.get(Ride, 1)
        ride.category = RideCategory.parcel
        session.commit()
        assert _seal(session, config) is None
        ride.category = RideCategory.regular
        session.commit()
        assert _seal(session, config.model_copy(update={"rideshare_detour_agreement_enabled": False})) is None
        axes[0]["slots"][1]["shared_branches"] = [{"id": "conflict", "landmark_ids": [11]}]
        assert _seal(session, _config(axes)) is None
        for slot in axes[0]["slots"]:
            slot.pop("shared_branches")
        assert _seal(session, _config(axes)) is None
        assert read_detour_snapshot(session, 1) is None
        assert _seal(session, config).members == ()


def test_pre_cutoff_reschedule_changes_the_cutoff_without_rebuilding_an_existing_snapshot(scene):
    engine, config, _ = scene
    with Session(engine) as session:
        ride = lock_detour_snapshot_ride(session, 1)
        ride.depart_at += timedelta(hours=3)
        ride.terms_version += 1
        session.commit()
        assert _seal(session, config) is None
        snapshot = _seal(session, config, now=CUTOFF + timedelta(hours=3))
        assert snapshot.cutoff_at == CUTOFF + timedelta(hours=3)
        assert snapshot.ride_terms_version == 10


def test_deleting_a_booking_or_ride_cascades_only_its_snapshot_data(scene):
    engine, config, _ = scene
    with Session(engine) as session:
        assert _seal(session, config) is not None
        session.commit()
        session.execute(delete(Booking).where(Booking.id == 1))
        assert [member.booking_id for member in read_detour_snapshot(session, 1).members] == [2, 3]
        session.execute(delete(Booking))
        assert read_detour_snapshot(session, 1).members == ()
        session.execute(delete(Ride).where(Ride.id == 1))
        assert read_detour_snapshot(session, 1) is None
        session.commit()


@pytest.mark.skipif(configured_test_engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("scene", ["postgresql"], indirect=True)
@pytest.mark.parametrize("commit_first", [True, False])
def test_concurrent_first_snapshot_reloads_after_commit_or_rollback(scene, commit_first):
    engine, config, _ = scene
    contender_pid = Queue()
    clock_used = Event()

    def later_clock():
        clock_used.set()
        return CUTOFF + TICK if commit_first else CUTOFF

    def contend():
        with Session(engine) as second:
            contender_pid.put(second.execute(text("SELECT pg_backend_pid()")).scalar_one())
            ride = lock_detour_snapshot_ride(second, 1)
            snapshot = seal_detour_snapshot_under_ride_lock(
                second, ride, clock=later_clock, reason="scheduled", config=config,
            )
            second.commit()
            return snapshot

    with ThreadPoolExecutor(max_workers=1) as worker, Session(engine) as first:
        original = _seal(first, config, "early_departure", CUTOFF - TICK)
        first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
        competing = worker.submit(contend)
        try:
            pid = contender_pid.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                blockers = first.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                if first_pid in blockers:
                    break
                assert not competing.done()
                clock_used.wait(0.02)
            else:
                pytest.fail("Second transaction did not wait on the first ride lock")
            assert not clock_used.is_set() and not competing.done()
        finally:
            first.commit() if commit_first else first.rollback()
        replacement = competing.result(timeout=10)

    assert replacement.members == original.members
    if commit_first:
        assert replacement == original and not clock_used.is_set()
    else:
        assert replacement.captured_at == CUTOFF and replacement.reason == "scheduled" and clock_used.is_set()
    with Session(engine) as session:
        assert read_detour_snapshot(session, 1) == replacement
        assert session.exec(select(func.count()).select_from(DetourGroupSnapshot)).one() == 1
        assert session.exec(select(func.count()).select_from(DetourGroupSnapshotMember)).one() == 3
        session.execute(delete(Booking).where(Booking.id == 1))
        assert [member.booking_id for member in read_detour_snapshot(session, 1).members] == [2, 3]
        session.execute(delete(Booking))
        session.execute(delete(Ride))
        assert read_detour_snapshot(session, 1) is None
        session.commit()


def test_additive_migration_checks_history_and_keeps_existing_ride_and_booking():
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("dt_detour_group_snapshot").module
    engine = _memory_db()
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE ride (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("CREATE TABLE booking (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("INSERT INTO ride VALUES (1)")
            connection.exec_driver_sql("INSERT INTO booking VALUES (2)")
            with Operations.context(MigrationContext.configure(connection)):
                revision.upgrade()
                revision.upgrade()
                assert inspect(connection).has_table("detourgroupsnapshotmember")
                connection.exec_driver_sql(
                    "INSERT INTO detourgroupsnapshot VALUES "
                    "(1, 9, '2026-12-09 14:00:00', '2026-12-09 12:00:00', '2026-12-09 12:00:00', 'scheduled')",
                )
                connection.exec_driver_sql(
                    "INSERT INTO detourgroupsnapshotmember VALUES (1, 'east', ?, 2, 2, 1, 3, 'pickup', 1)",
                    ("a" * 64,),
                )
                with pytest.raises(RuntimeError, match="recorded detour snapshots"):
                    revision.downgrade()
                connection.exec_driver_sql("DELETE FROM booking WHERE id = 2")
                assert connection.exec_driver_sql("SELECT COUNT(*) FROM detourgroupsnapshotmember").scalar() == 0
                connection.exec_driver_sql("DELETE FROM detourgroupsnapshot")
                connection.exec_driver_sql("INSERT INTO booking VALUES (2)")
                revision.downgrade()
                assert not inspect(connection).has_table("detourgroupsnapshot")
                assert connection.exec_driver_sql("SELECT id FROM ride").scalar() == 1
                assert connection.exec_driver_sql("SELECT id FROM booking").scalar() == 2
    finally:
        engine.dispose()
