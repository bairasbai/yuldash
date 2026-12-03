"""Record the first confirmed call attempt for one pickup schedule."""

from alembic import op
import sqlalchemy as sa


revision = "dl_rideshare_control_call"
down_revision = "dk_rideshare_schedule_offer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    known = set()
    if not op.get_context().as_sql:
        known = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("booking")}
    if "control_call_at" not in known:
        op.add_column("booking", sa.Column("control_call_at", sa.DateTime()))
    if "control_call_epoch" not in known:
        op.add_column("booking", sa.Column("control_call_epoch", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE control_call_at IS NOT NULL AND status = 'confirmed' LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard active rideshare control call windows")
    op.drop_column("booking", "control_call_epoch")
    op.drop_column("booking", "control_call_at")
