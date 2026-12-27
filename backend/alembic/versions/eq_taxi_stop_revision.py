"""Keep the version of a taxi waiting action across requests."""

from alembic import op
import sqlalchemy as sa


revision = "eq_taxi_stop_revision"
down_revision = "ep_booking_baggage_fare"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    existing = set() if inspector is None else {column["name"] for column in inspector.get_columns("instantorder")}
    if "stop_revision" not in existing:
        op.add_column("instantorder", sa.Column("stop_revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("instantorder", "stop_revision")
