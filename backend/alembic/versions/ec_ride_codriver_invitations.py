"""Store co-driver consent after the route-watch migration."""

import sqlalchemy as sa
from alembic import op


revision = "ec_ride_codriver_invitations"
down_revision = "eb_route_watch_one_shot"
branch_labels = None
depends_on = None

_TABLE = "ridecodriverinvitation"


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("ride_id", sa.Integer(), sa.ForeignKey("ride.id", ondelete="CASCADE"), nullable=False),
        sa.Column("invitee_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("expires_at > created_at", name="ck_ride_codriver_expiry"),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'declined', 'revoked', 'expired')",
            name="ck_ride_codriver_status",
        ),
    )
    op.create_index("ix_ridecodriverinvitation_ride_id", _TABLE, ["ride_id"])
    op.create_index("ix_ridecodriverinvitation_invitee_id", _TABLE, ["invitee_id"])
    occupied = sa.text("status IN ('pending', 'accepted', 'declined')")
    op.create_index(
        "uq_ride_codriver_open", _TABLE, ["ride_id"], unique=True,
        sqlite_where=occupied, postgresql_where=occupied,
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Co-driver rollback requires checking for saved invitations")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("LOCK TABLE ridecodriverinvitation IN ACCESS EXCLUSIVE MODE"))
    else:
        # Start the SQLite write transaction before checking that the table is empty.
        bind.execute(sa.text("UPDATE ridecodriverinvitation SET id = id WHERE 1 = 0"))
    if bind.execute(sa.text("SELECT id FROM ridecodriverinvitation LIMIT 1")).first():
        raise RuntimeError("Preserve co-driver invitations before rollback")
    op.drop_table(_TABLE)
