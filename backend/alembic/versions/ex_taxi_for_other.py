"""Persist the explicit taxi guest booking flag."""

from alembic import op
import sqlalchemy as sa


revision = "ex_taxi_for_other"
down_revision = "ew_taxi_boarding_dispute"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("instantorder")
        if any(column["name"] == "for_other" for column in columns):
            return
    op.add_column("instantorder", sa.Column("for_other", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("instantorder", "for_other")
