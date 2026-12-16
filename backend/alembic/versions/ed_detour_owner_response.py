"""Store typed owner statements and preserve their original command results."""

import sqlalchemy as sa
from alembic import op


revision = "ed_detour_owner_response"
down_revision = "ec_ride_codriver_invitations"
branch_labels = None
depends_on = None

TABLE = "detourownerresponse"
INDEXED_PARENTS = ("booking_id", "incident_id", "owner_id")


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("key_hash", sa.String(64), primary_key=True),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="SET NULL")),
        sa.Column("incident_id", sa.Integer(), sa.ForeignKey("incident.id", ondelete="CASCADE")),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(7), nullable=False),
        sa.Column("proposal_version", sa.Integer(), nullable=False),
        sa.Column("boarding_at", sa.DateTime(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(15), nullable=False),
        sa.Column("effect", sa.String(12), nullable=False),
        sa.Column("contact_claimed", sa.Boolean(), nullable=False),
        sa.Column("responded_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('pickup', 'dropoff') AND proposal_version > 0 AND version > 0",
                           name="ck_detour_owner_response_version"),
        sa.CheckConstraint("outcome IN ('fulfilled', 'not_fulfilled', 'cannot_verify') "
                           "AND effect IN ('fulfilled', 'under_review', 'recorded')",
                           name="ck_detour_owner_response_outcome"),
    )
    for column in INDEXED_PARENTS:
        op.create_index(f"ix_{TABLE}_{column}", TABLE, [column])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Detour owner-response rollback requires checking for recorded replies")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("LOCK TABLE detourownerresponse IN ACCESS EXCLUSIVE MODE"))
    else:
        bind.execute(sa.text("UPDATE detourownerresponse SET version = version WHERE 1 = 0"))
    if bind.execute(sa.text("SELECT 1 FROM detourownerresponse LIMIT 1")).first():
        raise RuntimeError("Preserve detour owner responses before rollback")
    op.drop_table(TABLE)
