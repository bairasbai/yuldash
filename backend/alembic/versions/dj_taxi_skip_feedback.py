"""Deduplicate feedback from an exact Taxi Skip without touching old rows."""

import sqlalchemy as sa

from alembic import op

revision = "dj_taxi_skip_feedback"
down_revision = "di_taxi_accept_cutoff"
branch_labels = None
depends_on = None

_TABLE = "offerdecline"
_INDEX = "ix_offerdecline_feedback_slot"


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if "feedback_slot" not in {c["name"] for c in inspector.get_columns(_TABLE)}:
        op.add_column(_TABLE, sa.Column("feedback_slot", sa.String(64), nullable=True))
    if _INDEX not in {i["name"] for i in inspector.get_indexes(_TABLE)}:
        op.create_index(_INDEX, _TABLE, ["feedback_slot"], unique=True)


def downgrade():
    op.drop_index(_INDEX, table_name=_TABLE)
    op.drop_column(_TABLE, "feedback_slot")
