"""Close passenger enrolment independently of seat occupancy."""

from alembic import op
import sqlalchemy as sa


revision = "dh_ride_boarding_closed"
down_revision = "dg_manual_ride_booking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("ride")
        if any(column["name"] == "boarding_closed" for column in columns):
            return
    op.add_column("ride", sa.Column("boarding_closed", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM ride WHERE boarding_closed LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to reopen closed rides")
    op.drop_column("ride", "boarding_closed")
