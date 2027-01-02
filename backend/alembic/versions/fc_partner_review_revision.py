"""Version partner moderation decisions and owner edits."""

import sqlalchemy as sa
from alembic import op


revision = "fc_partner_review_revision"
down_revision = "fb_taxi_early_exit_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if inspector is None or "review_revision" not in {column["name"] for column in inspector.get_columns("partner")}:
        op.add_column("partner", sa.Column("review_revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("partner", "review_revision")
