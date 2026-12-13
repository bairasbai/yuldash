"""Store the receipt accepted by the passenger and the driver for both detour points."""

import sqlalchemy as sa
from alembic import op


revision = "ee_detour_joint_receipt"
down_revision = "ed_detour_joint_pending"
branch_labels = None
depends_on = None
_TABLE = "jointdetourcapreceipt"
_INDEXED = ("pickup_receipt_offer_id", "dropoff_receipt_offer_id")


def upgrade() -> None:
    if op.get_context().as_sql or not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("offer_id", sa.String(24), primary_key=True),
            sa.Column("ride_id", sa.Integer(), nullable=False),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), nullable=False),
            sa.Column("passenger_id", sa.Integer(), nullable=False),
            sa.Column("driver_id", sa.Integer(), nullable=False),
            sa.Column("pickup_receipt_offer_id", sa.String(24),
                      sa.ForeignKey("detourcapreceipt.offer_id", ondelete="CASCADE"), nullable=False),
            sa.Column("dropoff_receipt_offer_id", sa.String(24),
                      sa.ForeignKey("detourcapreceipt.offer_id", ondelete="CASCADE"), nullable=False),
            sa.Column("pickup_proposal_id", sa.Text(), nullable=False),
            sa.Column("dropoff_proposal_id", sa.Text(), nullable=False),
            sa.Column("pickup_proposal_version", sa.BigInteger(), nullable=False),
            sa.Column("dropoff_proposal_version", sa.BigInteger(), nullable=False),
            sa.Column("rate_generation", sa.BigInteger(), nullable=False),
            sa.Column("rubles_per_km", sa.BigInteger(), nullable=False),
            sa.Column("maximum_rubles", sa.Integer(), nullable=False),
            sa.Column("snapshot_fingerprint", sa.String(64), nullable=False),
            sa.Column("road_fingerprint", sa.String(64), nullable=False),
            sa.Column("shown_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("passenger_confirmed_at", sa.DateTime(), nullable=False),
            sa.Column("driver_confirmed_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "booking_id", "pickup_proposal_version", "dropoff_proposal_version",
                name="uq_joint_detour_cap_receipt_pair",
            ),
            sa.CheckConstraint(
                "ride_id > 0 AND passenger_id > 0 AND driver_id > 0 AND passenger_id <> driver_id "
                "AND ride_id = CAST(ride_id AS BIGINT) AND passenger_id = CAST(passenger_id AS BIGINT) "
                "AND driver_id = CAST(driver_id AS BIGINT)",
                name="ck_joint_detour_cap_receipt_scope",
            ),
            sa.CheckConstraint(
                "pickup_proposal_version > 0 AND dropoff_proposal_version > 0 "
                "AND pickup_proposal_version <> dropoff_proposal_version "
                "AND pickup_receipt_offer_id <> dropoff_receipt_offer_id "
                "AND pickup_proposal_version = CAST(pickup_proposal_version AS BIGINT) "
                "AND dropoff_proposal_version = CAST(dropoff_proposal_version AS BIGINT)",
                name="ck_joint_detour_cap_receipt_sides",
            ),
            sa.CheckConstraint(
                "maximum_rubles BETWEEN 0 AND 2147483647 AND rate_generation > 0 AND rubles_per_km > 0 "
                "AND maximum_rubles = CAST(maximum_rubles AS BIGINT) "
                "AND rate_generation = CAST(rate_generation AS BIGINT) "
                "AND rubles_per_km = CAST(rubles_per_km AS BIGINT)",
                name="ck_joint_detour_cap_receipt_amount",
            ),
            sa.CheckConstraint(
                "shown_at <= passenger_confirmed_at AND passenger_confirmed_at <= driver_confirmed_at "
                "AND driver_confirmed_at < expires_at",
                name="ck_joint_detour_cap_receipt_time",
            ),
            sa.CheckConstraint(
                "length(offer_id) = 24 AND length(snapshot_fingerprint) = 64 AND length(road_fingerprint) = 64 "
                "AND length(pickup_proposal_id) > 0 AND length(dropoff_proposal_id) > 0",
                name="ck_joint_detour_cap_receipt_proof",
            ),
        )
        for column in _INDEXED:
            op.create_index(f"ix_{_TABLE}_{column}", _TABLE, [column])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove joint detour receipts without checking for existing rows")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_TABLE} SET offer_id = offer_id WHERE 0")
    if connection.exec_driver_sql(f"SELECT 1 FROM {_TABLE} LIMIT 1").scalar() is not None:
        raise RuntimeError("Refusing to remove the table while joint detour receipts exist")
    op.drop_table(_TABLE)
