"""One payment discussion per taxi order, including resolved cases."""

import sqlalchemy as sa
from alembic import op

revision = "fc_taxi_payment_dispute"
down_revision = "fb_taxi_early_exit_request"
branch_labels = None
depends_on = None

INDEX = "uq_incident_taxi_payment"


def upgrade() -> None:
    # The initial migration builds today's metadata on a fresh database.
    if not op.get_context().as_sql:
        if any(index["name"] == INDEX for index in sa.inspect(op.get_bind()).get_indexes("incident")):
            return
    condition = sa.text("type = 'taxi_payment_dispute'")
    op.create_index(INDEX, "incident", ["order_id"], unique=True,
                    sqlite_where=condition, postgresql_where=condition)


def downgrade() -> None:
    op.drop_index(INDEX, table_name="incident")
