"""Keep a versioned early-exit request with its taxi order."""

import sqlalchemy as sa
from alembic import op


revision = "fb_taxi_early_exit_request"
down_revision = "fa_merge_taxi07_v5207"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("instantorder")
        if any(column["name"] == "early_exit_request" for column in columns):
            return
    op.add_column("instantorder", sa.Column("early_exit_request", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    op.drop_column("instantorder", "early_exit_request")
