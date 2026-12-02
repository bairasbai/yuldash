"""Keep the first actual departure recorded for a rideshare ride."""

from alembic import op
import sqlalchemy as sa


revision = "df_ride_actual_departure"
down_revision = "de_ride_stop_boarding_minutes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("ride")
        if any(column["name"] == "actual_departed_at" for column in columns):
            return
    op.add_column("ride", sa.Column("actual_departed_at", sa.DateTime()))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM ride WHERE actual_departed_at IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded ride departures")
    op.drop_column("ride", "actual_departed_at")
