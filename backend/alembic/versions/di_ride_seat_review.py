"""Persist the reminder departure and the driver's seat review."""

from alembic import op
import sqlalchemy as sa


revision = "di_ride_seat_review"
down_revision = "dh_ride_boarding_closed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = set()
    if not op.get_context().as_sql:
        columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("ride")}
    if "seat_review_notice_depart_at" not in columns:
        op.add_column("ride", sa.Column("seat_review_notice_depart_at", sa.DateTime()))
    if "seat_review_confirmed_version" not in columns:
        op.add_column("ride", sa.Column("seat_review_confirmed_version", sa.BigInteger()))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM ride WHERE seat_review_notice_depart_at IS NOT NULL "
        "OR seat_review_confirmed_version IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard recorded seat reviews or repeat their reminders")
    op.drop_column("ride", "seat_review_confirmed_version")
    op.drop_column("ride", "seat_review_notice_depart_at")
