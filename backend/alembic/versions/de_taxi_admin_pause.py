"""Preserve a manual taxi pause when a separate review is recorded."""

import sqlalchemy as sa

from alembic import op

revision = "de_taxi_admin_pause"
down_revision = "dd_rideshare_deal_lifecycle"
branch_labels = None
depends_on = None

_TABLE = "driverprofile"
_COLUMN = "taxi_admin_paused_until"


def upgrade():
    if op.get_context().as_sql or _COLUMN not in {row["name"] for row in sa.inspect(op.get_bind()).get_columns(_TABLE)}:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.DateTime()))
    op.execute(sa.text(
        "UPDATE driverprofile SET taxi_admin_paused_until = taxi_paused_until "
        "WHERE taxi_pause_reason = 'admin' AND taxi_admin_paused_until IS NULL"
    ))


def downgrade():
    # The old pair cannot encode two concurrent policies. Do not silently drop one.
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM driverprofile WHERE taxi_admin_paused_until IS NOT NULL "
        "AND (taxi_pause_reason IS NULL OR taxi_pause_reason <> 'admin' "
        "OR taxi_paused_until IS NULL OR taxi_paused_until <> taxi_admin_paused_until) LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove independent manual taxi pause data")
    op.drop_column(_TABLE, _COLUMN)
