"""Store an immutable set of shared detour memberships for a ride."""

import sqlalchemy as sa
from alembic import op


revision = "dt_detour_group_snapshot"
down_revision = "ds_booking_traveler_count"
branch_labels = None
depends_on = None

_SNAPSHOT = "detourgroupsnapshot"
_MEMBER = "detourgroupsnapshotmember"


def upgrade() -> None:
    offline = op.get_context().as_sql
    inspector = None if offline else sa.inspect(op.get_bind())
    if offline or not inspector.has_table(_SNAPSHOT):
        op.create_table(
            _SNAPSHOT,
            sa.Column("ride_id", sa.Integer(), sa.ForeignKey("ride.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("ride_terms_version", sa.BigInteger(), nullable=False),
            sa.Column("planned_depart_at", sa.DateTime(), nullable=False),
            sa.Column("cutoff_at", sa.DateTime(), nullable=False),
            sa.Column("captured_at", sa.DateTime(), nullable=False),
            sa.Column("reason", sa.String(16), nullable=False),
            sa.CheckConstraint("ride_terms_version >= 0 AND cutoff_at < planned_depart_at",
                               name="ck_detour_snapshot_schedule"),
            sa.CheckConstraint(
                "(reason = 'scheduled' AND captured_at >= cutoff_at) OR "
                "(reason = 'early_departure' AND captured_at < cutoff_at)",
                name="ck_detour_snapshot_reason",
            ),
        )
    if offline or not inspector.has_table(_MEMBER):
        op.create_table(
            _MEMBER,
            sa.Column("ride_id", sa.Integer(), sa.ForeignKey(f"{_SNAPSHOT}.ride_id", ondelete="CASCADE"),
                      primary_key=True),
            sa.Column("branch_id", sa.String(64), primary_key=True),
            sa.Column("route_fingerprint", sa.String(64), primary_key=True),
            sa.Column("passage", sa.Integer(), primary_key=True),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"),
                      primary_key=True),
            sa.Column("traveler_count", sa.Integer(), nullable=False),
            sa.Column("booking_meet_version", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(7), nullable=False),
            sa.Column("proposal_version", sa.Integer(), nullable=False),
            sa.CheckConstraint("passage > 0 AND traveler_count > 0 AND length(route_fingerprint) = 64",
                               name="ck_detour_snapshot_membership"),
            sa.CheckConstraint("proposal_version > 0 AND booking_meet_version > proposal_version "
                               "AND kind IN ('pickup', 'dropoff')", name="ck_detour_snapshot_agreement"),
        )
        op.create_index("ix_detourgroupsnapshotmember_booking_id", _MEMBER, ["booking_id"])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove detour snapshot tables without checking stored history")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {_SNAPSHOT}, {_MEMBER} IN ACCESS EXCLUSIVE MODE")
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_SNAPSHOT} SET ride_id = ride_id WHERE 0")
    for table in (_SNAPSHOT, _MEMBER):
        if connection.exec_driver_sql(f"SELECT 1 FROM {table} LIMIT 1").scalar() is not None:
            raise RuntimeError("Refusing to remove recorded detour snapshots")
    op.drop_table(_MEMBER)
    op.drop_table(_SNAPSHOT)
