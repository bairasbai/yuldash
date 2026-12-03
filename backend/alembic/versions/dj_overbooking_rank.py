"""Keep the original start of a confirmed rideshare ranking penalty."""

from alembic import op
import sqlalchemy as sa


revision = "dj_overbooking_rank"
down_revision = "di_ride_seat_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = set()
    if not op.get_context().as_sql:
        columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("incident")}
    if "overbooking_rank_at" not in columns:
        op.add_column("incident", sa.Column("overbooking_rank_at", sa.DateTime()))
    if "overbooking_rank_ride_id" not in columns:
        op.add_column("incident", sa.Column("overbooking_rank_ride_id", sa.Integer()))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM incident WHERE overbooking_rank_at IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard recorded overbooking decisions")
    op.drop_column("incident", "overbooking_rank_ride_id")
    op.drop_column("incident", "overbooking_rank_at")
