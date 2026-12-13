"""Store a current whole-booking cap for two independently agreed detour points."""

import sqlalchemy as sa
from alembic import op


revision = "ed_detour_joint_pending"
down_revision = "ec_detour_pending_cap"
branch_labels = None
depends_on = None
_TABLE = "pendingjointdetourcap"
_INDEXED = ("expires_at", "pickup_receipt_offer_id", "dropoff_receipt_offer_id")


def upgrade() -> None:
    if op.get_context().as_sql or not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("id", sa.String(24), primary_key=True),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), nullable=False),
            sa.Column("pickup_receipt_offer_id", sa.String(24),
                      sa.ForeignKey("detourcapreceipt.offer_id", ondelete="CASCADE"), nullable=False),
            sa.Column("dropoff_receipt_offer_id", sa.String(24),
                      sa.ForeignKey("detourcapreceipt.offer_id", ondelete="CASCADE"), nullable=False),
            sa.Column("pickup_proposal_version", sa.BigInteger(), nullable=False),
            sa.Column("dropoff_proposal_version", sa.BigInteger(), nullable=False),
            sa.Column("rate_generation", sa.BigInteger(), nullable=False),
            sa.Column("rubles_per_km", sa.BigInteger(), nullable=False),
            sa.Column("maximum_rubles", sa.Integer(), nullable=False),
            sa.Column("snapshot_fingerprint", sa.String(64), nullable=False),
            sa.Column("road_fingerprint", sa.String(64), nullable=False),
            sa.Column("shown_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("passenger_confirmed_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("booking_id", name="uq_pending_joint_detour_cap_booking"),
            sa.CheckConstraint(
                "pickup_proposal_version > 0 AND dropoff_proposal_version > 0 "
                "AND pickup_proposal_version <> dropoff_proposal_version "
                "AND pickup_receipt_offer_id <> dropoff_receipt_offer_id "
                "AND pickup_proposal_version = CAST(pickup_proposal_version AS BIGINT) "
                "AND dropoff_proposal_version = CAST(dropoff_proposal_version AS BIGINT)",
                name="ck_pending_joint_detour_cap_sides",
            ),
            sa.CheckConstraint(
                "maximum_rubles BETWEEN 0 AND 2147483647 AND rate_generation > 0 AND rubles_per_km > 0 "
                "AND maximum_rubles = CAST(maximum_rubles AS BIGINT) "
                "AND rate_generation = CAST(rate_generation AS BIGINT) "
                "AND rubles_per_km = CAST(rubles_per_km AS BIGINT)",
                name="ck_pending_joint_detour_cap_amount",
            ),
            sa.CheckConstraint(
                "shown_at < expires_at AND (passenger_confirmed_at IS NULL OR "
                "(shown_at <= passenger_confirmed_at AND passenger_confirmed_at < expires_at))",
                name="ck_pending_joint_detour_cap_time",
            ),
            sa.CheckConstraint(
                "length(id) = 24 AND length(snapshot_fingerprint) = 64 AND length(road_fingerprint) = 64",
                name="ck_pending_joint_detour_cap_proof",
            ),
        )
        for column in _INDEXED:
            op.create_index(f"ix_{_TABLE}_{column}", _TABLE, [column])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove joint detour offers without checking for existing rows")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_TABLE} SET id = id WHERE 0")
    if connection.exec_driver_sql(f"SELECT 1 FROM {_TABLE} LIMIT 1").scalar() is not None:
        raise RuntimeError("Refusing to remove the table while pending joint detour offers exist")
    op.drop_table(_TABLE)
