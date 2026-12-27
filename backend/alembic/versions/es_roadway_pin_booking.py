"""Keep the accepted terms of a roadway pin booking."""

from alembic import op
import sqlalchemy as sa


revision = "es_roadway_pin_booking"
down_revision = "er_control_call_review_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if inspector is None or "roadway_pin" not in {column["name"] for column in inspector.get_columns("booking")}:
        op.add_column("booking", sa.Column("roadway_pin", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("booking", "roadway_pin")
