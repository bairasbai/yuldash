"""Test the private contribution schema against an isolated database."""

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import MetaData, Table, insert, inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import create_engine

from app.rideshare_detour_contribution_models import DetourContributionObservationMember


_PATH = Path(__file__).resolve().parents[1] / "alembic/versions/ef_detour_contribution_evidence.py"


def _revision(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    return revision


@pytest.fixture
def schema():
    revision = _revision(_PATH)
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            conn.exec_driver_sql("CREATE TABLE ride (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql("CREATE TABLE booking (id INTEGER PRIMARY KEY)")
            conn.exec_driver_sql(
                "CREATE TABLE detourschedulercursor (stage VARCHAR(7) PRIMARY KEY, after_ride_id BIGINT NOT NULL, "
                "CONSTRAINT ck_detour_scheduler_cursor CHECK (stage IN ('seal','observe') AND after_ride_id >= 0))"
            )
            conn.exec_driver_sql("INSERT INTO detourschedulercursor VALUES ('seal', 7), ('observe', 11)")
            with Operations.context(MigrationContext.configure(conn)):
                revision.upgrade()
                yield conn, revision
    finally:
        engine.dispose()


def test_contribution_migration_preserves_the_two_existing_cursor_positions(schema):
    conn, revision = schema
    assert conn.exec_driver_sql("SELECT stage, after_ride_id FROM detourschedulercursor ORDER BY stage").all() == [
        ("observe", 11), ("price", 0), ("seal", 7),
    ]
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.exec_driver_sql("INSERT INTO detourschedulercursor VALUES ('unknown', 0)")
    revision.downgrade()
    assert not inspect(conn).has_table("detourcontributionobservation")
    assert conn.exec_driver_sql("SELECT stage, after_ride_id FROM detourschedulercursor ORDER BY stage").all() == [
        ("observe", 11), ("seal", 7),
    ]
    revision.upgrade()
    assert inspect(conn).has_table("detourcontributionobservationmember")


def test_recorded_prices_cannot_be_removed_with_a_downgrade_and_follow_booking_cleanup(schema):
    conn, revision = schema
    conn.exec_driver_sql("INSERT INTO ride VALUES (10)")
    conn.exec_driver_sql("INSERT INTO booking VALUES (12)")
    observed = datetime(2026, 12, 10, 8)
    price = Table("detourcontributionobservation", MetaData(), autoload_with=conn)
    member = DetourContributionObservationMember.__table__
    conn.execute(insert(price).values(
        id=1, ride_id=10, branch_id="test", route_fingerprint="a" * 64, passage=1, ride_terms_version=2,
        composition_generation=1, planned_depart_at=observed + timedelta(hours=3), cutoff_at=observed + timedelta(hours=1),
        observed_at=observed, policy_generation=1, reference_revision=0, rate_generation=1, rubles_per_km=10,
        road_fingerprint="b" * 64, graph_fingerprint="c" * 64, proof_fingerprint="d" * 64,
        total_rubles=10, member_count=1, split_available=True,
    ))
    base = {
        "observation_id": 1, "booking_id": 12, "booking_meet_version": 3, "traveler_count": 2,
        "maximum_rubles": 10, "amount_rubles": 10, "pickup_proposal_id": "one", "pickup_proposal_version": 1,
        "pickup_receipt_offer_id": "p" * 24, "dropoff_proposal_id": "two", "dropoff_proposal_version": 2,
        "dropoff_receipt_offer_id": "d" * 24, "cap_offer_id": "j" * 24,
    }
    for invalid in (
        {"amount_rubles": 11}, {"dropoff_proposal_version": None}, {"dropoff_proposal_id": None},
        {"cap_offer_id": "p" * 24},
    ):
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(insert(member).values(base | invalid))
    conn.execute(insert(member).values(base))
    with pytest.raises(RuntimeError, match="recorded contribution evidence"):
        revision.downgrade()

    conn.exec_driver_sql("DELETE FROM booking WHERE id = 12")
    assert conn.exec_driver_sql("SELECT COUNT(*) FROM detourcontributionobservationmember").scalar_one() == 0
    with pytest.raises(RuntimeError, match="recorded contribution evidence"):
        revision.downgrade()
    conn.exec_driver_sql("DELETE FROM ride WHERE id = 10")
    revision.downgrade()
    assert not inspect(conn).has_table("detourcontributionobservationmember")


def test_minimum_upgrade_preserves_preexisting_observations_and_members(schema):
    conn, _ = schema
    migration = _revision(_PATH.with_name("eg_detour_contribution_minimum.py"))
    conn.exec_driver_sql("INSERT INTO ride VALUES (10)")
    conn.exec_driver_sql("INSERT INTO booking VALUES (12)")
    observed = datetime(2026, 12, 10, 8)
    cutoff = observed + timedelta(hours=1)
    price = Table("detourcontributionobservation", MetaData(), autoload_with=conn)
    values = {
        "ride_id": 10, "branch_id": "test", "route_fingerprint": "a" * 64, "ride_terms_version": 2,
        "composition_generation": 1, "planned_depart_at": observed + timedelta(hours=3),
        "cutoff_at": cutoff, "observed_at": observed, "policy_generation": 1,
        "reference_revision": 0, "rate_generation": 1, "rubles_per_km": 10,
        "road_fingerprint": "b" * 64, "graph_fingerprint": "c" * 64, "proof_fingerprint": "d" * 64,
        "total_rubles": 10, "member_count": 1, "split_available": True,
    }
    conn.execute(insert(price).values(values | {"id": 1, "passage": 1}))
    conn.execute(insert(price).values(values | {"id": 2, "passage": 2, "fixed_at": cutoff, "fixed_reason": "scheduled"}))
    conn.execute(insert(DetourContributionObservationMember.__table__).values(
        observation_id=2, booking_id=12, booking_meet_version=3, traveler_count=2, maximum_rubles=10,
        amount_rubles=10, pickup_proposal_id="one", pickup_proposal_version=1,
        pickup_receipt_offer_id="p" * 24, cap_offer_id="p" * 24,
    ))

    migration.upgrade()
    migration.upgrade()
    query = "SELECT id, confirmed_travelers, minimum_travelers FROM detourcontributionobservation ORDER BY id"
    assert conn.exec_driver_sql(query).all() == [(1, None, None), (2, None, None)]
    assert conn.exec_driver_sql("SELECT observation_id FROM detourcontributionobservationmember").scalar_one() == 2
    migration.downgrade()
    assert conn.exec_driver_sql("SELECT observation_id FROM detourcontributionobservationmember").scalar_one() == 2

    migration.upgrade()
    for invalid in (
        "minimum_travelers = 2",
        "confirmed_travelers = 0",
        "confirmed_travelers = 1.5",
        "confirmed_travelers = 2, minimum_travelers = 0",
        "confirmed_travelers = 2, minimum_travelers = 2.5",
    ):
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.exec_driver_sql(f"UPDATE detourcontributionobservation SET {invalid} WHERE id = 1")
    conn.exec_driver_sql(
        "UPDATE detourcontributionobservation SET confirmed_travelers = 2, minimum_travelers = 3 WHERE id = 1"
    )
    assert conn.exec_driver_sql(query).all() == [(1, 2, 3), (2, None, None)]
    with pytest.raises(RuntimeError, match="recorded contribution minimum evidence"):
        migration.downgrade()

    junction = _revision(_PATH.with_name("eh_detour_junction_proof.py"))
    junction.upgrade()
    junction.upgrade()
    junction_query = "SELECT id, junction_checked, junction_proof_json FROM detourcontributionobservation ORDER BY id"
    assert conn.exec_driver_sql(junction_query).all() == [(1, False, None), (2, False, None)]
    junction.downgrade()
    assert conn.exec_driver_sql(query).all() == [(1, 2, 3), (2, None, None)]
    assert conn.exec_driver_sql("SELECT observation_id FROM detourcontributionobservationmember").scalar_one() == 2
    junction.upgrade()
    conn.exec_driver_sql(
        "UPDATE detourcontributionobservation SET junction_proof_json = ? WHERE id = 1",
        ('{"place":"beta","district":"test","point":[54.2,56.2]}',),
    )
    with pytest.raises(RuntimeError, match="recorded junction evidence"):
        junction.downgrade()
