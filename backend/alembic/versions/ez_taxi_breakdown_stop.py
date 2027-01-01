"""Keep the consented taxi stopping point separate from the planned destination."""

import sqlalchemy as sa
from alembic import op


revision = "ez_taxi_breakdown_stop"
down_revision = "ey_taxi_guest_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("instantorder")
        if any(column["name"] == "breakdown_stop" for column in columns):
            return
    op.add_column("instantorder", sa.Column("breakdown_stop", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    op.drop_column("instantorder", "breakdown_stop")
