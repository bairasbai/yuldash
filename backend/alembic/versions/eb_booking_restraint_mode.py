"""Store the optional declaration of a child restraint on a booking."""

import sqlalchemy as sa
from alembic import op


revision = "eb_booking_restraint_mode"
down_revision = "er_control_call_review_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("booking")
        if any(column["name"] == "child_restraint_mode" for column in columns):
            return
    op.add_column("booking", sa.Column("child_restraint_mode", sa.String(10), nullable=True))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE child_restraint_mode IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded child restraint choices")
    op.drop_column("booking", "child_restraint_mode")
