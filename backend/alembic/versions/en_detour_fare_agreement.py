"""Keep bilateral exact-version detour fare agreements."""

import sqlalchemy as sa
from alembic import op


revision = "en_detour_fare_agreement"
down_revision = "em_taxi_order_attempt"
branch_labels = None
depends_on = None

TABLE = "detourfareagreement"


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("passenger_id", sa.Integer(), nullable=False),
        sa.Column("driver_id", sa.Integer(), nullable=False),
        sa.Column("breakdown", sa.JSON(), nullable=False),
        sa.Column("passenger_accepted_at", sa.DateTime(), nullable=True),
        sa.Column("driver_accepted_at", sa.DateTime(), nullable=True),
        sa.Column("agreed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("booking_id", "version", name="uq_detour_fare_booking_version"),
        sa.CheckConstraint("passenger_id <> driver_id", name="ck_detour_fare_distinct_parties"),
        sa.CheckConstraint(
            "agreed_at IS NULL OR (passenger_accepted_at IS NOT NULL AND driver_accepted_at IS NOT NULL)",
            name="ck_detour_fare_bilateral",
        ),
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Detour fare rollback requires checking saved agreements")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {TABLE} SET id = id WHERE 1 = 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) is not None:
        raise RuntimeError("Preserve saved detour fare agreements before rollback")
    op.drop_table(TABLE)
