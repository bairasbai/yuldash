"""Store passenger-selected boarding assistance separately from trip notes."""

from alembic import op
import sqlalchemy as sa


revision = "dq_rideshare_boarding_help"
down_revision = "dp_rideshare_detour_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    context = op.get_context()
    if not context.as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("booking")
        if any(column["name"] == "boarding_assistance" for column in columns):
            return
    op.add_column(
        "booking",
        sa.Column("boarding_assistance", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE boarding_assistance LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded boarding assistance requests")
    op.drop_column("booking", "boarding_assistance")
