"""Store the one-shot delivery policy without changing existing subscriptions."""

import sqlalchemy as sa
from alembic import op


revision = "eb_route_watch_one_shot"
down_revision = "ea_detour_scheduler_cursor"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().as_sql or not sa.inspect(op.get_bind()).has_table("routewatchoneshot"):
        op.create_table(
            "routewatchoneshot",
            sa.Column("watch_id", sa.Integer(), sa.ForeignKey("routewatch.id", ondelete="CASCADE"),
                      primary_key=True),
        )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("One-shot watch rollback requires checking for saved subscriptions")
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT watch_id FROM routewatchoneshot LIMIT 1")).first():
        raise RuntimeError("One-shot watches must be preserved before rollback")
    op.drop_table("routewatchoneshot")
