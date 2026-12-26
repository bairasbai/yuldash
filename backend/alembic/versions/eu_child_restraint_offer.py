"""Persist driver restraint promises on rideshare request offers."""

import sqlalchemy as sa
from alembic import op

revision = "eu_child_restraint_offer"
down_revision = "et_v5205_execution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("child_restraint_request_seats", "child_restraint_request_boosters"):
        op.add_column("riderequest", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
    op.add_column("requestresponse", sa.Column("child_restraint_offer_version", sa.String(64)))
    op.add_column("requestresponse", sa.Column("child_restraint_accepted_version", sa.String(32)))


def downgrade() -> None:
    with op.batch_alter_table("requestresponse") as response:
        response.drop_column("child_restraint_accepted_version")
        response.drop_column("child_restraint_offer_version")
    with op.batch_alter_table("riderequest") as request:
        request.drop_column("child_restraint_request_boosters")
        request.drop_column("child_restraint_request_seats")
