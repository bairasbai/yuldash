"""Add an optional count of people to direct rideshare bookings."""

from alembic import op
import sqlalchemy as sa


revision = "ds_booking_traveler_count"
down_revision = "dr_detour_route_lock"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("booking")
        if any(column["name"] == "traveler_count" for column in columns):
            return
    op.add_column("booking", sa.Column("traveler_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE traveler_count IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded booking traveler counts")
    op.drop_column("booking", "traveler_count")
