"""Persist one monotonic v2 acceptance cutoff per Taxi order."""

import sqlalchemy as sa

from alembic import op

revision = "di_taxi_accept_cutoff"
down_revision = "dh_taxi_accept_attempt"
branch_labels = None
depends_on = None


def upgrade():
    if "accept_v2_closed_through" not in {
        c["name"] for c in sa.inspect(op.get_bind()).get_columns("instantorder")
    }:
        op.add_column("instantorder", sa.Column("accept_v2_closed_through", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("instantorder", "accept_v2_closed_through")
