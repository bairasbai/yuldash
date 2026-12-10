"""Persist independent rotation positions for the two scheduled detour stages."""

import sqlalchemy as sa
from alembic import op


revision = "ea_detour_scheduler_cursor"
down_revision = "dz_detour_scheduled_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().as_sql or not sa.inspect(op.get_bind()).has_table("detourschedulercursor"):
        op.create_table(
            "detourschedulercursor",
            sa.Column("stage", sa.String(7), primary_key=True),
            sa.Column("after_ride_id", sa.BigInteger(), nullable=False, server_default="0"),
            sa.CheckConstraint("stage IN ('seal', 'observe') AND after_ride_id >= 0",
                               name="ck_detour_scheduler_cursor"),
        )
    op.execute(
        "INSERT INTO detourschedulercursor (stage, after_ride_id) "
        "VALUES ('seal', 0), ('observe', 0) ON CONFLICT (stage) DO NOTHING"
    )


def downgrade() -> None:
    op.drop_table("detourschedulercursor")
