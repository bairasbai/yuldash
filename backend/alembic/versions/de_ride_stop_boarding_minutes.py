"""Store driver-confirmed boarding times for intermediate rideshare stops."""

from alembic import op
import sqlalchemy as sa


revision = "de_ride_stop_boarding_minutes"
down_revision = "dd_rideshare_deal_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("ride")
        if any(column["name"] == "stop_boarding_minutes_json" for column in columns):
            return
    op.add_column("ride", sa.Column("stop_boarding_minutes_json", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM ride WHERE stop_boarding_minutes_json <> '' LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded boarding times")
    op.drop_column("ride", "stop_boarding_minutes_json")
