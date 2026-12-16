"""Store the current detour offer for each side until its expiration."""

import sqlalchemy as sa
from alembic import op


revision = "ec_detour_pending_cap"
down_revision = "eb_detour_cap_receipt"
branch_labels = None
depends_on = None
_TABLE = "pendingdetourcap"
_INDEX = "ix_pendingdetourcap_expires_at"


def upgrade() -> None:
    if op.get_context().as_sql or not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("id", sa.String(24), primary_key=True),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), nullable=False),
            sa.Column("kind", sa.String(7), nullable=False),
            sa.Column("proposal_version", sa.BigInteger(), nullable=False),
            sa.Column("ride_terms_version", sa.BigInteger(), nullable=False),
            sa.Column("seats", sa.Integer(), nullable=False),
            sa.Column("travelers", sa.Integer(), nullable=False),
            sa.Column("rate_generation", sa.BigInteger(), nullable=False),
            sa.Column("rubles_per_km", sa.BigInteger(), nullable=False),
            sa.Column("maximum_rubles", sa.BigInteger(), nullable=False),
            sa.Column("snapshot_fingerprint", sa.String(64), nullable=False),
            sa.Column("road_fingerprint", sa.String(64), nullable=False),
            sa.Column("shown_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("passenger_confirmed_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("booking_id", "kind", name="uq_pending_detour_cap_side"),
            sa.CheckConstraint(
                "kind IN ('pickup', 'dropoff') AND proposal_version > 0 AND ride_terms_version >= 0 "
                "AND seats > 0 AND travelers > 0 AND travelers <= seats",
                name="ck_pending_detour_cap_scope",
            ),
            sa.CheckConstraint(
                "maximum_rubles >= 0 AND rate_generation > 0 AND rubles_per_km > 0",
                name="ck_pending_detour_cap_amount",
            ),
            sa.CheckConstraint(
                "shown_at < expires_at AND (passenger_confirmed_at IS NULL OR "
                "(shown_at <= passenger_confirmed_at AND passenger_confirmed_at < expires_at))",
                name="ck_pending_detour_cap_time",
            ),
            sa.CheckConstraint(
                "length(id) = 24 AND length(snapshot_fingerprint) = 64 AND length(road_fingerprint) = 64",
                name="ck_pending_detour_cap_proof",
            ),
        )
        op.create_index(_INDEX, _TABLE, ["expires_at"])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove detour offers without checking for existing rows")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_TABLE} SET id = id WHERE 0")
    if connection.exec_driver_sql(f"SELECT 1 FROM {_TABLE} LIMIT 1").scalar() is not None:
        raise RuntimeError("Refusing to remove the table while pending detour offers exist")
    op.drop_table(_TABLE)
