"""Persist driver restraint promises on rideshare request offers."""

import sqlalchemy as sa
from alembic import op

revision = "eu_child_restraint_offer"
down_revision = "et_v5205_execution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    additions = {
        "riderequest": (
            sa.Column("child_restraint_request_seats", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("child_restraint_request_boosters", sa.Integer(), nullable=False, server_default="0"),
        ),
        "requestresponse": (
            sa.Column("child_restraint_offer_version", sa.String(64)),
            sa.Column("child_restraint_accepted_version", sa.String(32)),
        ),
    }
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for table, columns in additions.items():
        existing = {column["name"] for column in inspector.get_columns(table)} if inspector is not None else set()
        for column in columns:
            if column.name not in existing:
                op.add_column(table, column)


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM riderequest WHERE child_restraint_request_seats <> 0 OR child_restraint_request_boosters <> 0 "
        "UNION ALL SELECT 1 FROM requestresponse WHERE child_restraint_offer_version IS NOT NULL "
        "OR child_restraint_accepted_version IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard rideshare child restraint promises")
    with op.batch_alter_table("requestresponse") as response:
        response.drop_column("child_restraint_accepted_version")
        response.drop_column("child_restraint_offer_version")
    with op.batch_alter_table("riderequest") as request:
        request.drop_column("child_restraint_request_boosters")
        request.drop_column("child_restraint_request_seats")
