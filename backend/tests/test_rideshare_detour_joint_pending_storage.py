"""Storage checks for the private joint offer on SQLite and PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.schema import CreateSchema
from sqlmodel import Session

from app import cleanup
from app.db import engine
from app.models import Booking, Ride, UserRole
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_joint_cap_models import PendingJointDetourCap


SHOWN_AT = datetime(2026, 12, 10, 9)
EXPIRES_AT = SHOWN_AT + timedelta(minutes=2)
PENDING = PendingJointDetourCap.__table__


def _values(booking_id, pickup_id, dropoff_id, **updates):
    return {
        "id": token_urlsafe(18),
        "booking_id": booking_id,
        "pickup_receipt_offer_id": pickup_id,
        "dropoff_receipt_offer_id": dropoff_id,
        "pickup_proposal_version": 1,
        "dropoff_proposal_version": 2,
        "rate_generation": 4,
        "rubles_per_km": 10,
        "maximum_rubles": 13,
        "snapshot_fingerprint": "a" * 64,
        "road_fingerprint": "b" * 64,
        "shown_at": SHOWN_AT,
        "expires_at": EXPIRES_AT,
        "passenger_confirmed_at": None,
    } | updates


@pytest.fixture
def parties(user_factory):
    driver = user_factory("Синтетический водитель", role=UserRole.driver, taxi_approved=False)
    passengers = [user_factory("Синтетический пассажир") for _ in range(2)]
    with Session(engine) as session:
        ride = Ride(driver_id=driver["id"], from_city="Сибай", to_city="Баймак", depart_at=SHOWN_AT)
        session.add(ride)
        session.flush()
        offers = []
        for passenger in passengers:
            booking = Booking(ride_id=ride.id, passenger_id=passenger["id"])
            session.add(booking)
            session.flush()
            receipt_ids = []
            for side, version in (("pickup", 1), ("dropoff", 2)):
                offer_id = token_urlsafe(18)
                receipt_ids.append(offer_id)
                session.add(DetourCapReceipt(
                    booking_id=booking.id, kind=side, proposal_version=version, offer_id=offer_id,
                    ride_id=ride.id, ride_terms_version=1, passenger_id=passenger["id"], driver_id=driver["id"],
                    proposal_id=f"synthetic-{side}", travelers=1, rate_generation=4, rubles_per_km=10,
                    maximum_rubles=13, road_fingerprint="a" * 64, shown_at=SHOWN_AT, expires_at=EXPIRES_AT,
                    passenger_confirmed_at=SHOWN_AT, driver_confirmed_at=SHOWN_AT + timedelta(seconds=1),
                ))
            offers.append(_values(booking.id, *receipt_ids))
        ride_id = ride.id
        session.commit()

    yield offers

    with Session(engine) as session:
        for offer in offers:
            session.delete(session.get(Booking, offer["booking_id"]))
        session.flush()
        session.delete(session.get(Ride, ride_id))
        session.commit()


def _assert_schema(connection):
    inspector = sa.inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(PENDING.name)}
    assert set(columns) == set(PENDING.c.keys())
    assert {name for name, column in columns.items() if column["nullable"]} == {"passenger_confirmed_at"}
    assert inspector.get_pk_constraint(PENDING.name)["constrained_columns"] == ["id"]
    unique_sets = {tuple(index["column_names"]) for index in inspector.get_unique_constraints(PENDING.name)}
    assert unique_sets == {("booking_id",)}
    indexed = {tuple(index["column_names"]) for index in inspector.get_indexes(PENDING.name) if not index["unique"]}
    assert indexed == {("expires_at",), ("pickup_receipt_offer_id",), ("dropoff_receipt_offer_id",)}
    foreign_keys = {
        (tuple(key["constrained_columns"]), key["referred_table"], tuple(key["referred_columns"]),
         key["options"].get("ondelete"))
        for key in inspector.get_foreign_keys(PENDING.name)
    }
    assert foreign_keys == {
        (("booking_id",), "booking", ("id",), "CASCADE"),
        (("pickup_receipt_offer_id",), "detourcapreceipt", ("offer_id",), "CASCADE"),
        (("dropoff_receipt_offer_id",), "detourcapreceipt", ("offer_id",), "CASCADE"),
    }
    maximum_type = columns["maximum_rubles"]["type"]
    assert isinstance(maximum_type, sa.Integer) and not isinstance(maximum_type, sa.BigInteger)
    checks = {constraint["name"] for constraint in inspector.get_check_constraints(PENDING.name)}
    assert checks == {
        "ck_pending_joint_detour_cap_sides", "ck_pending_joint_detour_cap_amount",
        "ck_pending_joint_detour_cap_time", "ck_pending_joint_detour_cap_proof",
    }


def test_runtime_schema_matches_the_joint_offer_model(parties):
    with engine.connect() as connection:
        _assert_schema(connection)


def test_one_pending_offer_per_booking_accepts_zero_and_wire_maximum(parties):
    first, second = parties
    with engine.begin() as connection:
        connection.execute(PENDING.insert(), [
            first | {"maximum_rubles": 0},
            second | {"maximum_rubles": 2_147_483_647, "passenger_confirmed_at": SHOWN_AT},
        ])
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(PENDING.insert().values(first | {"id": token_urlsafe(18)}))
        rows = connection.execute(sa.select(
            PENDING.c.id, PENDING.c.maximum_rubles, PENDING.c.passenger_confirmed_at,
        ).where(PENDING.c.id.in_((first["id"], second["id"])))).all()
        assert {row.id: (row.maximum_rubles, row.passenger_confirmed_at) for row in rows} == {
            first["id"]: (0, None), second["id"]: (2_147_483_647, SHOWN_AT),
        }


@pytest.mark.parametrize("updates", [
    {"maximum_rubles": -1}, {"maximum_rubles": 2_147_483_648},
    {"rate_generation": 0}, {"rubles_per_km": 0},
    {"pickup_proposal_version": 0}, {"dropoff_proposal_version": -1}, {"dropoff_proposal_version": 1},
    {"id": "too-short"}, {"snapshot_fingerprint": "a" * 63}, {"road_fingerprint": "b" * 63},
    {"expires_at": SHOWN_AT}, {"passenger_confirmed_at": SHOWN_AT - timedelta(microseconds=1)},
    {"passenger_confirmed_at": EXPIRES_AT}, {"pickup_receipt_offer_id": "q" * 24},
])
def test_database_rejects_invalid_joint_offer_data(parties, updates):
    with engine.connect() as connection, pytest.raises((IntegrityError, DataError)):
        connection.execute(PENDING.insert().values(parties[0] | updates))


@pytest.mark.skipif(engine.dialect.name != "sqlite", reason="checks the value before SQLite integer affinity")
@pytest.mark.parametrize("field", [
    "maximum_rubles", "rate_generation", "rubles_per_km", "pickup_proposal_version", "dropoff_proposal_version",
])
def test_sqlite_cannot_store_fractional_amounts_or_versions(parties, field):
    with engine.connect() as connection, pytest.raises(IntegrityError):
        connection.execute(PENDING.insert().values(parties[0] | {field: 1.5}))


def test_both_sides_cannot_reference_one_receipt(parties):
    offer = parties[0]
    duplicate = offer | {"dropoff_receipt_offer_id": offer["pickup_receipt_offer_id"]}
    with engine.connect() as connection, pytest.raises(IntegrityError):
        connection.execute(PENDING.insert().values(duplicate))


@pytest.mark.parametrize("source", ["pickup_receipt_offer_id", "dropoff_receipt_offer_id", "booking_id"])
def test_cascade_removes_only_the_offer_linked_to_the_deleted_row(parties, source):
    target, neighbor = parties
    with Session(engine) as session:
        session.execute(PENDING.insert(), [target, neighbor])
        if source == "booking_id":
            session.delete(session.get(Booking, target["booking_id"]))
        else:
            session.execute(sa.delete(DetourCapReceipt).where(DetourCapReceipt.offer_id == target[source]))
        session.flush()
        assert session.get(PendingJointDetourCap, target["id"]) is None
        assert session.get(PendingJointDetourCap, neighbor["id"]) is not None
        if source != "booking_id":
            kept = "dropoff_receipt_offer_id" if source == "pickup_receipt_offer_id" else "pickup_receipt_offer_id"
            assert session.execute(sa.select(DetourCapReceipt.offer_id).where(
                DetourCapReceipt.offer_id == target[kept],
            )).scalar_one() == target[kept]
            assert session.get(Booking, target["booking_id"]) is not None
        session.rollback()


def test_cleanup_starts_at_expiry_and_preserves_both_original_receipts(parties):
    target, neighbor = parties
    with engine.begin() as connection:
        connection.execute(PENDING.insert(), [
            target, neighbor | {"expires_at": EXPIRES_AT + timedelta(minutes=1)},
        ])

    receipt_ids = {offer[f"{side}_receipt_offer_id"] for offer in parties for side in ("pickup", "dropoff")}
    for offset in (-1, 0, 1):
        now = EXPIRES_AT + timedelta(microseconds=offset)
        _, table, where, params = next(rule for rule in cleanup._rules(now) if rule[1] == PENDING.name)
        cleanup._delete_batched(
            table, where + " AND id IN (:target, :neighbor)",
            {**params, "target": target["id"], "neighbor": neighbor["id"]},
        )
        with Session(engine) as session:
            assert (session.get(PendingJointDetourCap, target["id"]) is None) is (offset >= 0)
            assert session.get(PendingJointDetourCap, neighbor["id"]) is not None
            remaining = session.execute(sa.select(DetourCapReceipt.offer_id).where(
                DetourCapReceipt.offer_id.in_(receipt_ids),
            )).scalars()
            assert set(remaining) == receipt_ids


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_waiting_cleanup_keeps_offer_whose_expiry_changed(parties):
    target = parties[0]
    with engine.begin() as connection:
        connection.execute(PENDING.insert().values(target))
    _, table, where, params = next(rule for rule in cleanup._rules(EXPIRES_AT) if rule[1] == PENDING.name)
    renewed_until = EXPIRES_AT + timedelta(minutes=1)

    with ThreadPoolExecutor(max_workers=1) as pool, engine.connect() as holder:
        txn = holder.begin()
        holder_pid = holder.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        holder.execute(PENDING.update().where(PENDING.c.id == target["id"]).values(expires_at=renewed_until))
        future = pool.submit(cleanup._delete_batched, table, where + " AND id = :target", {
            **params, "target": target["id"],
        })
        try:
            deadline = monotonic() + 5
            while monotonic() < deadline:
                holder.execute(sa.text("SELECT pg_stat_clear_snapshot()"))
                waiting = holder.execute(sa.text(
                    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                    "WHERE :holder = ANY(pg_blocking_pids(pid)) AND query LIKE 'DELETE FROM pendingjointdetourcap%')",
                ), {"holder": holder_pid}).scalar_one()
                if waiting:
                    break
                assert not future.done()
                sleep(0.02)
            else:
                pytest.fail("Cleanup did not wait for that pending offer")
        finally:
            txn.commit()
        assert future.result(timeout=5) == 0

    with Session(engine) as session:
        assert session.get(PendingJointDetourCap, target["id"]).expires_at == renewed_until


@contextmanager
def _migration_workspace():
    if engine.dialect.name == "postgresql":
        schema = "qa_joint_" + uuid4().hex
        with engine.connect() as connection, connection.begin() as txn:
            connection.execute(CreateSchema(schema))
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
            yield connection
            txn.rollback()
    else:
        sqlite = sa.create_engine("sqlite://")
        try:
            with sqlite.begin() as connection:
                yield connection
        finally:
            sqlite.dispose()


def test_additive_migration_and_nonempty_downgrade_protection():
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    revision = ScriptDirectory.from_config(config).get_revision("ed_detour_joint_pending").module
    assert revision.down_revision == "ec_detour_pending_cap"
    parents = sa.MetaData()
    booking = sa.Table("booking", parents, sa.Column("id", sa.Integer(), primary_key=True))
    receipt = sa.Table("detourcapreceipt", parents, sa.Column("offer_id", sa.String(24), primary_key=True))
    with _migration_workspace() as connection, Operations.context(MigrationContext.configure(connection)):
        parents.create_all(connection)
        connection.execute(booking.insert().values(id=1))
        pickup_id, dropoff_id = token_urlsafe(18), token_urlsafe(18)
        connection.execute(receipt.insert(), [{"offer_id": pickup_id}, {"offer_id": dropoff_id}])
        assert not sa.inspect(connection).has_table(PENDING.name)
        revision.upgrade()
        revision.upgrade()
        _assert_schema(connection)

        offer = _values(1, pickup_id, dropoff_id)
        connection.execute(PENDING.insert().values(offer))
        with pytest.raises(RuntimeError, match="while pending joint detour offers exist"):
            revision.downgrade()
        assert connection.execute(sa.select(PENDING.c.id)).scalar_one() == offer["id"]

        connection.execute(PENDING.delete().where(PENDING.c.id == offer["id"]))
        revision.downgrade()
        assert not sa.inspect(connection).has_table(PENDING.name)
        assert connection.execute(sa.select(booking.c.id)).scalar_one() == 1
        assert set(connection.execute(sa.select(receipt.c.offer_id)).scalars()) == {pickup_id, dropoff_id}
