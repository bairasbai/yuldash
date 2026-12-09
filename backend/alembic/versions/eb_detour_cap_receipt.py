"""Store the accepted detour maximum by booking, side, and proposal version."""

import sqlalchemy as sa
from alembic import op


revision = "eb_detour_cap_receipt"
down_revision = "ea_detour_scheduler_cursor"
branch_labels = None
depends_on = None
_TABLE = "detourcapreceipt"


def upgrade() -> None:
    if op.get_context().as_sql or not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("kind", sa.String(7), primary_key=True),
            sa.Column("proposal_version", sa.BigInteger(), primary_key=True),
            sa.Column("offer_id", sa.String(24), nullable=False, unique=True),
            sa.Column("ride_id", sa.Integer(), nullable=False),
            sa.Column("ride_terms_version", sa.BigInteger(), nullable=False),
            sa.Column("passenger_id", sa.Integer(), nullable=False),
            sa.Column("driver_id", sa.Integer(), nullable=False),
            sa.Column("proposal_id", sa.Text(), nullable=False),
            sa.Column("travelers", sa.Integer(), nullable=False),
            sa.Column("rate_generation", sa.BigInteger(), nullable=False),
            sa.Column("rubles_per_km", sa.BigInteger(), nullable=False),
            sa.Column("maximum_rubles", sa.BigInteger(), nullable=False),
            sa.Column("road_fingerprint", sa.String(64), nullable=False),
            sa.Column("shown_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("passenger_confirmed_at", sa.DateTime(), nullable=False),
            sa.Column("driver_confirmed_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint(
                "kind IN ('pickup', 'dropoff') AND proposal_version > 0 AND ride_terms_version >= 0 "
                "AND ride_id > 0 AND passenger_id > 0 AND driver_id > 0 AND driver_id <> passenger_id",
                name="ck_detour_cap_receipt_scope",
            ),
            sa.CheckConstraint(
                "travelers > 0 AND maximum_rubles >= 0 AND rate_generation > 0 AND rubles_per_km > 0",
                name="ck_detour_cap_receipt_amount",
            ),
            sa.CheckConstraint(
                "shown_at <= passenger_confirmed_at AND passenger_confirmed_at <= driver_confirmed_at "
                "AND driver_confirmed_at < expires_at",
                name="ck_detour_cap_receipt_time",
            ),
            sa.CheckConstraint(
                "length(offer_id) = 24 AND length(road_fingerprint) = 64 AND length(proposal_id) > 0",
                name="ck_detour_cap_receipt_proof",
            ),
        )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove accepted detour caps without checking for existing receipts")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_TABLE} SET offer_id = offer_id WHERE 0")
    if connection.exec_driver_sql(f"SELECT 1 FROM {_TABLE} LIMIT 1").scalar() is not None:
        raise RuntimeError("Refusing to remove accepted detour caps while receipts exist")
    op.drop_table(_TABLE)
