"""Keep detour duty assignments separate from case evidence and decisions."""

import sqlalchemy as sa
from alembic import op


revision = "ee_detour_review_followup"
down_revision = "ed_detour_owner_response"
branch_labels = None
depends_on = None

TABLE = "detourreviewfollowup"


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("incident_id", sa.Integer(), sa.ForeignKey("incident.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("responsible_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL")),
        sa.Column("accepted_at", sa.DateTime()),
        sa.Column("delay_reason", sa.String(500), nullable=False),
        sa.Column("next_review_at", sa.DateTime()),
        sa.Column("handoff_to_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL")),
        sa.Column("handoff_offered_at", sa.DateTime()),
    )
    for column in ("responsible_id", "next_review_at", "handoff_to_id"):
        op.create_index(f"ix_{TABLE}_{column}", TABLE, [column])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Detour review rollback requires checking for assignments")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("LOCK TABLE detourreviewfollowup IN ACCESS EXCLUSIVE MODE"))
    else:
        bind.execute(sa.text("UPDATE detourreviewfollowup SET incident_id = incident_id WHERE 1 = 0"))
    if bind.execute(sa.text("SELECT 1 FROM detourreviewfollowup LIMIT 1")).first():
        raise RuntimeError("Preserve detour review assignments before rollback")
    op.drop_table(TABLE)
