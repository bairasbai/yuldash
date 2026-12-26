"""Version the evidence and decisions in child restraint incidents."""

import sqlalchemy as sa
from alembic import op


revision = "ed_child_restraint_review"
down_revision = "ec_driver_restraint_stock"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("incident")
        if any(column["name"] == "child_restraint_revision" for column in columns):
            return
    op.add_column("incident", sa.Column("child_restraint_revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM incident WHERE type = 'rideshare_child_restraint_missing' LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded child restraint review revisions")
    op.drop_column("incident", "child_restraint_revision")
