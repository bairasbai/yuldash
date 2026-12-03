"""Keep the agreed pickup and route of a disrupted rideshare booking."""

from alembic import op
import sqlalchemy as sa


revision = "dm_rideshare_replacement"
down_revision = "dl_rideshare_control_call"
branch_labels = None
depends_on = None


def upgrade() -> None:
    known = set()
    if not op.get_context().as_sql:
        known = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("booking")}
    if "schedule_agreed_pickup_at" not in known:
        op.add_column("booking", sa.Column("schedule_agreed_pickup_at", sa.DateTime()))
    if "replacement_snapshot_json" not in known:
        op.add_column("booking", sa.Column("replacement_snapshot_json", sa.String()))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE replacement_snapshot_json IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard saved rideshare replacement searches")
    op.drop_column("booking", "replacement_snapshot_json")
    op.drop_column("booking", "schedule_agreed_pickup_at")
