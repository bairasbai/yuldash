"""Version control-call evidence and protect a moderator's boarding decision."""

from alembic import op
import sqlalchemy as sa


revision = "er_control_call_review_revision"
down_revision = "eq_control_call_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for table, column in (
        ("booking", sa.Column("control_call_boarding_final", sa.Boolean(), nullable=False, server_default=sa.false())),
        ("incident", sa.Column("control_call_review_revision", sa.Integer(), nullable=False, server_default="0")),
    ):
        if inspector is None or column.name not in {c["name"] for c in inspector.get_columns(table)}:
            op.add_column(table, column)


def downgrade() -> None:
    op.drop_column("incident", "control_call_review_revision")
    op.drop_column("booking", "control_call_boarding_final")
