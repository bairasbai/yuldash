"""Bind a passenger's submission to its order or a closed attempt."""
import sqlalchemy as sa
from alembic import op

revision = "em_taxi_order_attempt"
down_revision = "el_detour_departure_preparation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table("taxiorderattempt"):
        return
    op.create_table(
        "taxiorderattempt",
        sa.Column("passenger_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("request_key", sa.String(36), primary_key=True),
        sa.Column("body_hash", sa.String(64)),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("instantorder.id", ondelete="SET NULL")),
    )
    op.create_index("ix_taxiorderattempt_order_id", "taxiorderattempt", ["order_id"])


def downgrade() -> None:
    op.drop_table("taxiorderattempt")
