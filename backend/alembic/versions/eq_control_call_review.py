"""Keep offline call evidence separate from no-show reports."""

from alembic import op
import sqlalchemy as sa


revision = "eq_control_call_review"
down_revision = "ep_booking_baggage_fare"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for name in ("control_call_review_pending", "control_call_review_continued"):
        if inspector is None or name not in {c["name"] for c in inspector.get_columns("booking")}:
            op.add_column("booking", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))
    if inspector is None or "control_call_key" not in {c["name"] for c in inspector.get_columns("incident")}:
        op.add_column("incident", sa.Column("control_call_key", sa.String(), nullable=True))
    if inspector is None or not inspector.has_index("incident", "uq_incident_call_key"):
        op.create_index("uq_incident_call_key", "incident", ["control_call_key"], unique=True)


def downgrade() -> None:
    op.drop_index("uq_incident_call_key", table_name="incident")
    op.drop_column("incident", "control_call_key")
    op.drop_column("booking", "control_call_review_continued")
    op.drop_column("booking", "control_call_review_pending")
