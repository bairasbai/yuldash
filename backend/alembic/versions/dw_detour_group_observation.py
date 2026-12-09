"""Store a preliminary observation for the scheduled rideshare detour cutoff."""

import sqlalchemy as sa
from alembic import op


revision = "dw_detour_group_observation"
down_revision = "dv_merge_detour_snapshot_head"
branch_labels = None
depends_on = None

_OBSERVATION = "detourgroupobservation"
_MEMBER = "detourgroupobservationmember"


def upgrade() -> None:
    offline = op.get_context().as_sql
    inspector = None if offline else sa.inspect(op.get_bind())
    if offline or not inspector.has_table(_OBSERVATION):
        op.create_table(
            _OBSERVATION,
            sa.Column("ride_id", sa.Integer(), sa.ForeignKey("ride.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("ride_terms_version", sa.BigInteger(), nullable=False),
            sa.Column("planned_depart_at", sa.DateTime(), nullable=False),
            sa.Column("cutoff_at", sa.DateTime(), nullable=False),
            sa.Column("observed_at", sa.DateTime(), nullable=False),
            sa.Column("axes_fingerprint", sa.String(64), nullable=False),
            sa.Column("member_count", sa.Integer(), nullable=False),
            sa.CheckConstraint(
                "ride_terms_version >= 0 AND observed_at < cutoff_at AND cutoff_at < planned_depart_at "
                "AND member_count >= 0 AND length(axes_fingerprint) = 64",
                name="ck_detour_observation_evidence",
            ),
        )
    if offline or not inspector.has_table(_MEMBER):
        op.create_table(
            _MEMBER,
            sa.Column("ride_id", sa.Integer(), sa.ForeignKey(f"{_OBSERVATION}.ride_id", ondelete="CASCADE"),
                      primary_key=True),
            sa.Column("branch_id", sa.String(length=64), primary_key=True),
            sa.Column("route_fingerprint", sa.String(length=64), primary_key=True),
            sa.Column("passage", sa.Integer(), primary_key=True),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("traveler_count", sa.Integer(), nullable=False),
            sa.Column("booking_meet_version", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(7), nullable=False),
            sa.Column("proposal_version", sa.Integer(), nullable=False),
            sa.CheckConstraint(
                "passage > 0 AND traveler_count > 0 AND length(route_fingerprint) = 64",
                name="ck_detour_observation_membership",
            ),
            sa.CheckConstraint(
                "proposal_version > 0 AND booking_meet_version > proposal_version AND kind IN ('pickup', 'dropoff')",
                name="ck_detour_observation_agreement",
            ),
        )
        op.create_index("ix_detourgroupobservationmember_booking_id", _MEMBER, ["booking_id"])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove detour observations without checking stored history")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {_OBSERVATION}, {_MEMBER} IN ACCESS EXCLUSIVE MODE")
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_OBSERVATION} SET ride_id = ride_id WHERE 0")
    for table in (_OBSERVATION, _MEMBER):
        if connection.exec_driver_sql(f"SELECT 1 FROM {table} LIMIT 1").scalar() is not None:
            raise RuntimeError("Refusing to remove recorded detour observations")
    op.drop_table(_MEMBER)
    op.drop_table(_OBSERVATION)
