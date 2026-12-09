"""Store when a rideshare driver permanently closes new detour requests."""

from alembic import op
import sqlalchemy as sa


revision = "dr_detour_route_lock"
down_revision = "dq_rideshare_boarding_help"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("ride")
        if any(column["name"] == "detour_requests_closed_at" for column in columns):
            return
    op.add_column("ride", sa.Column("detour_requests_closed_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM ride WHERE detour_requests_closed_at IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded detour request closures")
    op.drop_column("ride", "detour_requests_closed_at")
