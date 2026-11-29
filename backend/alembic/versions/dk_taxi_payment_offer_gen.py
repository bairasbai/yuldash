"""Persist a nonreused payment agreement generation on each taxi order."""

import sqlalchemy as sa

from alembic import op

revision = "dk_taxi_payment_offer_gen"
down_revision = "dj_taxi_skip_feedback"
branch_labels = None
depends_on = None


def upgrade():
    if "payment_offer_generation" not in {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("instantorder")
    }:
        op.add_column("instantorder", sa.Column("payment_offer_generation", sa.BigInteger(), nullable=True))


def downgrade():
    op.drop_column("instantorder", "payment_offer_generation")
