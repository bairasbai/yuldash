"""Store the baggage proposal and its separate consent versions."""

from alembic import op
import sqlalchemy as sa


revision = "ep_booking_baggage_fare"
down_revision = "eo_merge_detour_taxi_fares"
branch_labels = None
depends_on = None


TABLE = "bookingbaggagefareagreement"
COLUMN = "baggage_surcharge_rubles"
RETURNED_COLUMN = "baggage_detour_returned"


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    existing = set() if inspector is None else {column["name"] for column in inspector.get_columns("booking")}
    if COLUMN not in existing:
        op.add_column("booking", sa.Column(COLUMN, sa.Integer(), nullable=True))
    if RETURNED_COLUMN not in existing:
        op.add_column("booking", sa.Column(RETURNED_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()))
    if inspector is None or not inspector.has_table(TABLE):
        op.create_table(
            TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), nullable=False),
            sa.Column("passenger_id", sa.Integer(), nullable=False),
            sa.Column("driver_id", sa.Integer(), nullable=False),
            sa.Column("version", sa.String(64), nullable=False),
            sa.Column("breakdown", sa.JSON(), nullable=False),
            sa.Column("passenger_accepted_at", sa.DateTime(), nullable=True),
            sa.Column("driver_accepted_at", sa.DateTime(), nullable=True),
            sa.Column("agreed_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("booking_id", "version", name="uq_baggage_fare_booking_version"),
            sa.CheckConstraint("passenger_id <> driver_id", name="ck_baggage_fare_distinct_parties"),
            sa.CheckConstraint("agreed_at IS NULL OR (passenger_accepted_at IS NOT NULL AND driver_accepted_at IS NOT NULL)",
                               name="ck_baggage_fare_bilateral"),
        )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Baggage fare rollback requires checking saved agreements")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {TABLE} SET id = id WHERE 1 = 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) is not None:
        raise RuntimeError("Preserve saved baggage fare agreements before rollback")
    op.drop_table(TABLE)
    op.drop_column("booking", RETURNED_COLUMN)
    op.drop_column("booking", COLUMN)
