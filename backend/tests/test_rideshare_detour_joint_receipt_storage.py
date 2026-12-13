"""Schema, retention, and migration checks for the accepted two-point receipt."""

from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DataError, IntegrityError
from sqlmodel import Session

from app import cleanup
from app.db import engine
from app.models import Booking
from app.rideshare_detour_cap_models import DetourCapReceipt
from app.rideshare_detour_joint_cap_models import JointDetourCapReceipt
from test_rideshare_detour_joint_pending_storage import (
    EXPIRES_AT,
    SHOWN_AT,
    _migration_workspace,
    parties,  # noqa: F401
)


RECEIPT = JointDetourCapReceipt.__table__
SIDES = ("pickup", "dropoff")


def _values(booking_id, pickup_id, dropoff_id, *, ride_id=1, passenger_id=2, driver_id=3):
    return {
        "offer_id": token_urlsafe(18),
        "booking_id": booking_id,
        "ride_id": ride_id,
        "passenger_id": passenger_id,
        "driver_id": driver_id,
        "pickup_receipt_offer_id": pickup_id,
        "dropoff_receipt_offer_id": dropoff_id,
        "pickup_proposal_id": "synthetic-pickup",
        "dropoff_proposal_id": "synthetic-dropoff",
        "pickup_proposal_version": 1,
        "dropoff_proposal_version": 2,
        "rate_generation": 4,
        "rubles_per_km": 10,
        "maximum_rubles": 13,
        "snapshot_fingerprint": "a" * 64,
        "road_fingerprint": "b" * 64,
        "shown_at": SHOWN_AT,
        "expires_at": EXPIRES_AT,
        "passenger_confirmed_at": SHOWN_AT + timedelta(seconds=5),
        "driver_confirmed_at": SHOWN_AT + timedelta(seconds=6),
    }


@pytest.fixture
def joint_receipts(parties):  # noqa: F811
    with Session(engine) as session:
        rows = []
        for pending in parties:
            booking_id = pending["booking_id"]
            source = session.get(DetourCapReceipt, (booking_id, "pickup", 1))
            rows.append(_values(
                booking_id, pending["pickup_receipt_offer_id"], pending["dropoff_receipt_offer_id"],
                ride_id=source.ride_id, passenger_id=source.passenger_id, driver_id=source.driver_id,
            ))
    return rows


def _assert_schema(connection):
    inspector = sa.inspect(connection)
    columns = {column["name"]: column for column in inspector.get_columns(RECEIPT.name)}
    assert set(columns) == set(RECEIPT.c.keys())
    assert all(not column["nullable"] for column in columns.values())
    assert inspector.get_pk_constraint(RECEIPT.name)["constrained_columns"] == ["offer_id"]
    assert {tuple(key["column_names"]) for key in inspector.get_unique_constraints(RECEIPT.name)} == {
        ("booking_id", "pickup_proposal_version", "dropoff_proposal_version"),
    }
    assert {tuple(index["column_names"]) for index in inspector.get_indexes(RECEIPT.name) if not index["unique"]} == {
        ("pickup_receipt_offer_id",), ("dropoff_receipt_offer_id",),
    }
    assert {
        (tuple(key["constrained_columns"]), key["referred_table"], tuple(key["referred_columns"]),
         key["options"].get("ondelete"))
        for key in inspector.get_foreign_keys(RECEIPT.name)
    } == {
        (("booking_id",), "booking", ("id",), "CASCADE"),
        (("pickup_receipt_offer_id",), "detourcapreceipt", ("offer_id",), "CASCADE"),
        (("dropoff_receipt_offer_id",), "detourcapreceipt", ("offer_id",), "CASCADE"),
    }
    for field in ("pickup_proposal_version", "dropoff_proposal_version", "rate_generation", "rubles_per_km"):
        assert isinstance(columns[field]["type"], sa.BigInteger)
    maximum_type = columns["maximum_rubles"]["type"]
    assert isinstance(maximum_type, sa.Integer) and not isinstance(maximum_type, sa.BigInteger)

    constraints = {check.name for check in RECEIPT.constraints if isinstance(check, sa.CheckConstraint)}
    assert {check["name"] for check in inspector.get_check_constraints(RECEIPT.name)} == constraints


@pytest.mark.usefixtures("client")
def test_runtime_schema_and_retention_match_the_accepted_receipt_model():
    with engine.connect() as connection:
        _assert_schema(connection)
    assert cleanup.CLEANED_BY_CASCADE[RECEIPT.name] == {"booking_id": "booking.id"}
    assert all(table != RECEIPT.name for _, table, _, _ in cleanup._rules(EXPIRES_AT + timedelta(days=1)))


def test_exact_pair_is_unique_and_history_survives_a_new_pair(joint_receipts):
    first, neighbor = joint_receipts
    with Session(engine) as session:
        session.execute(RECEIPT.insert(), [
            first | {"maximum_rubles": 0, "passenger_confirmed_at": SHOWN_AT, "driver_confirmed_at": SHOWN_AT},
            neighbor | {"maximum_rubles": 2_147_483_647},
        ])
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(RECEIPT.insert().values(first | {"offer_id": token_urlsafe(18)}))

        old_side = session.get(DetourCapReceipt, (first["booking_id"], "dropoff", 2))
        new_side = DetourCapReceipt(**(old_side.model_dump() | {"proposal_version": 3, "offer_id": token_urlsafe(18)}))
        session.add(new_side)
        session.flush()
        later = first | {
            "offer_id": token_urlsafe(18), "dropoff_proposal_version": 3, "dropoff_receipt_offer_id": new_side.offer_id,
        }
        session.execute(RECEIPT.insert().values(later))
        assert session.get(JointDetourCapReceipt, first["offer_id"]).maximum_rubles == 0
        assert session.get(JointDetourCapReceipt, neighbor["offer_id"]).maximum_rubles == 2_147_483_647
        assert session.get(JointDetourCapReceipt, later["offer_id"]).dropoff_proposal_version == 3
        session.rollback()


@pytest.mark.parametrize("updates", [
    {"maximum_rubles": -1}, {"maximum_rubles": 2_147_483_648}, {"rate_generation": 0}, {"rubles_per_km": 0},
    {"pickup_proposal_version": 0}, {"dropoff_proposal_version": -1}, {"dropoff_proposal_version": 1},
    {"booking_id": -1}, {"ride_id": 0}, {"passenger_id": 0}, {"driver_id": -1}, {"pickup_proposal_id": ""}, {"dropoff_proposal_id": ""},
    {"offer_id": "short"}, {"snapshot_fingerprint": "a" * 63}, {"road_fingerprint": "b" * 63},
    {"pickup_receipt_offer_id": "q" * 24}, {"dropoff_receipt_offer_id": "q" * 24},
    {"passenger_confirmed_at": None}, {"driver_confirmed_at": None},
    {"passenger_confirmed_at": SHOWN_AT - timedelta(microseconds=1)},
    {"driver_confirmed_at": SHOWN_AT + timedelta(seconds=4)},
    {"driver_confirmed_at": EXPIRES_AT},
])
def test_database_rejects_invalid_accepted_receipt_data(joint_receipts, updates):
    with engine.connect() as connection, pytest.raises((IntegrityError, DataError)):
        connection.execute(RECEIPT.insert().values(joint_receipts[0] | updates))


@pytest.mark.parametrize("duplicate", ["driver_id", "dropoff_receipt_offer_id"])
def test_roles_and_original_receipts_must_be_distinct(joint_receipts, duplicate):
    receipt = joint_receipts[0]
    source = "passenger_id" if duplicate == "driver_id" else "pickup_receipt_offer_id"
    with engine.connect() as connection, pytest.raises(IntegrityError):
        connection.execute(RECEIPT.insert().values(receipt | {duplicate: receipt[source]}))


@pytest.mark.skipif(engine.dialect.name != "sqlite", reason="PostgreSQL has native integer storage types")
@pytest.mark.parametrize("field", [
    "ride_id", "passenger_id", "driver_id", "maximum_rubles", "rate_generation",
    "rubles_per_km", "pickup_proposal_version", "dropoff_proposal_version",
])
def test_sqlite_cannot_store_fractional_accepted_receipt_values(joint_receipts, field):
    with engine.connect() as connection, pytest.raises(IntegrityError):
        connection.execute(RECEIPT.insert().values(joint_receipts[0] | {field: 1.5}))


@pytest.mark.parametrize("source", ["pickup", "dropoff", "booking"])
def test_booking_or_either_original_receipt_cascades_only_its_joint_receipt(joint_receipts, source):
    target, neighbor = joint_receipts
    with Session(engine) as session:
        session.execute(RECEIPT.insert(), [target, neighbor])
        if source == "booking":
            session.delete(session.get(Booking, target["booking_id"]))
        else:
            session.execute(sa.delete(DetourCapReceipt).where(
                DetourCapReceipt.offer_id == target[f"{source}_receipt_offer_id"],
            ))
        session.flush()
        assert session.get(JointDetourCapReceipt, target["offer_id"]) is None
        assert session.get(JointDetourCapReceipt, neighbor["offer_id"]) is not None
        receipt_ids = {row[f"{side}_receipt_offer_id"] for row in joint_receipts for side in SIDES}
        remaining = set(session.execute(sa.select(DetourCapReceipt.offer_id).where(
            DetourCapReceipt.offer_id.in_(receipt_ids),
        )).scalars())
        removed = {target[f"{side}_receipt_offer_id"] for side in SIDES if source in ("booking", side)}
        assert remaining == receipt_ids - removed
        session.rollback()


def test_additive_migration_protects_historical_receipts_from_downgrade():
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    revision = ScriptDirectory.from_config(config).get_revision("ee_detour_joint_receipt").module
    assert revision.down_revision == "ed_detour_joint_pending"
    parents = sa.MetaData()
    booking = sa.Table("booking", parents, sa.Column("id", sa.Integer(), primary_key=True))
    single = sa.Table("detourcapreceipt", parents, sa.Column("offer_id", sa.String(24), primary_key=True))
    with _migration_workspace() as connection, Operations.context(MigrationContext.configure(connection)):
        parents.create_all(connection)
        connection.execute(booking.insert().values(id=1))
        pickup_id, dropoff_id = token_urlsafe(18), token_urlsafe(18)
        connection.execute(single.insert(), [{"offer_id": pickup_id}, {"offer_id": dropoff_id}])
        assert not sa.inspect(connection).has_table(RECEIPT.name)
        revision.upgrade()
        revision.upgrade()
        _assert_schema(connection)

        value = _values(1, pickup_id, dropoff_id)
        connection.execute(RECEIPT.insert().values(value))
        with pytest.raises(RuntimeError, match="while joint detour receipts exist"):
            revision.downgrade()
        assert connection.execute(sa.select(RECEIPT.c.offer_id)).scalar_one() == value["offer_id"]

        connection.execute(RECEIPT.delete().where(RECEIPT.c.offer_id == value["offer_id"]))
        revision.downgrade()
        assert not sa.inspect(connection).has_table(RECEIPT.name)
        assert connection.execute(sa.select(booking.c.id)).scalar_one() == 1
        assert set(connection.execute(sa.select(single.c.offer_id)).scalars()) == {pickup_id, dropoff_id}
