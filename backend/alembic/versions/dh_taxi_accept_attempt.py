"""Create private evidence for a recoverable versioned driver Accept."""

import sqlalchemy as sa

from alembic import op

revision = "dh_taxi_accept_attempt"
down_revision = "dg_taxi_checkout_sweep"
branch_labels = None
depends_on = None
_TABLE = "taxiacceptattempt"


def upgrade():
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(_TABLE):
        return  # init_db may already have created the same metadata on a dev DB.
    op.create_table(
        _TABLE,
        sa.Column("driver_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("instantorder.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("attempt_id", sa.String(36), primary_key=True),
        sa.Column("binding", sa.LargeBinary(32), nullable=False),
        sa.Column("state", sa.String(9), nullable=False),
        sa.CheckConstraint("state IN ('committed', 'retired')", name="ck_taxi_accept_attempt_state"),
        sa.CheckConstraint("length(binding) = 32", name="ck_taxi_accept_attempt_binding"),
    )
    op.create_index("ix_taxi_accept_attempt_order", _TABLE, ["order_id"])


def downgrade():
    op.drop_index("ix_taxi_accept_attempt_order", table_name=_TABLE)
    op.drop_table(_TABLE)
