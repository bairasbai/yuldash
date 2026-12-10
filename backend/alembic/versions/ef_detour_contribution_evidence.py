"""Store timely group contribution evidence and the exact agreement of each booking."""

import sqlalchemy as sa
from alembic import op


revision = "ef_detour_contribution_evidence"
down_revision = "ee_detour_joint_receipt"
branch_labels = None
depends_on = None

_OBSERVATION = "detourcontributionobservation"
_MEMBER = "detourcontributionobservationmember"
_MEMBER_INDEX = "ix_detourcontributionobservationmember_booking_id"


def _set_cursor_stages(*, price: bool) -> None:
    stages = "('seal', 'observe', 'price')" if price else "('seal', 'observe')"
    with op.batch_alter_table("detourschedulercursor") as cursor:
        cursor.drop_constraint("ck_detour_scheduler_cursor", type_="check")
        cursor.create_check_constraint("ck_detour_scheduler_cursor", f"stage IN {stages} AND after_ride_id >= 0")


def upgrade() -> None:
    _set_cursor_stages(price=True)
    op.execute("INSERT INTO detourschedulercursor (stage, after_ride_id) VALUES ('price', 0) ON CONFLICT DO NOTHING")
    context = op.get_context()
    inspector = None if context.as_sql else sa.inspect(op.get_bind())
    if inspector is None or not inspector.has_table(_OBSERVATION):
        op.create_table(
            _OBSERVATION,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("ride_id", sa.Integer(), sa.ForeignKey("ride.id", ondelete="CASCADE"), nullable=False),
            sa.Column("branch_id", sa.String(64), nullable=False),
            sa.Column("route_fingerprint", sa.String(64), nullable=False),
            sa.Column("passage", sa.Integer(), nullable=False),
            sa.Column("ride_terms_version", sa.BigInteger(), nullable=False),
            sa.Column("composition_generation", sa.BigInteger(), nullable=False),
            sa.Column("planned_depart_at", sa.DateTime(), nullable=False),
            sa.Column("cutoff_at", sa.DateTime(), nullable=False),
            sa.Column("observed_at", sa.DateTime(), nullable=False),
            sa.Column("policy_generation", sa.BigInteger(), nullable=False),
            sa.Column("reference_revision", sa.BigInteger(), nullable=False),
            sa.Column("rate_generation", sa.BigInteger(), nullable=False),
            sa.Column("rubles_per_km", sa.BigInteger(), nullable=False),
            sa.Column("road_fingerprint", sa.String(64), nullable=False),
            sa.Column("graph_fingerprint", sa.String(64), nullable=False),
            sa.Column("proof_fingerprint", sa.String(64), nullable=False),
            sa.Column("total_rubles", sa.Integer(), nullable=False),
            sa.Column("member_count", sa.Integer(), nullable=False),
            sa.Column("split_available", sa.Boolean(), nullable=False),
            sa.Column("fixed_at", sa.DateTime(), nullable=True),
            sa.Column("fixed_reason", sa.String(16), nullable=True),
            sa.UniqueConstraint("ride_id", "branch_id", "route_fingerprint", "passage", name="uq_detour_contribution_passage"),
            sa.CheckConstraint(
                "passage > 0 AND observed_at < cutoff_at AND cutoff_at < planned_depart_at AND ride_terms_version >= 0 "
                "AND composition_generation > 0 AND policy_generation > 0 AND reference_revision >= 0 "
                "AND rate_generation > 0 AND rubles_per_km > 0",
                name="ck_detour_contribution_scope",
            ),
            sa.CheckConstraint(
                "length(route_fingerprint) = 64 AND length(road_fingerprint) = 64 AND length(proof_fingerprint) = 64 "
                "AND length(graph_fingerprint) = 64",
                name="ck_detour_contribution_fingerprints",
            ),
            sa.CheckConstraint(
                "total_rubles BETWEEN 0 AND 2147483647 AND total_rubles = CAST(total_rubles AS BIGINT) AND member_count > 0",
                name="ck_detour_contribution_amount",
            ),
            sa.CheckConstraint(
                "(fixed_at IS NULL AND fixed_reason IS NULL) OR "
                "(fixed_at IS NOT NULL AND fixed_reason IS NOT NULL AND fixed_at >= observed_at AND "
                "((fixed_reason = 'scheduled' AND fixed_at >= cutoff_at) OR "
                "(fixed_reason = 'early_departure' AND fixed_at < cutoff_at)))",
                name="ck_detour_contribution_fixed",
            ),
        )
    if inspector is None or not inspector.has_table(_MEMBER):
        op.create_table(
            _MEMBER,
            sa.Column("observation_id", sa.Integer(), sa.ForeignKey(f"{_OBSERVATION}.id", ondelete="CASCADE"),
                      primary_key=True),
            sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("booking_meet_version", sa.BigInteger(), nullable=False),
            sa.Column("traveler_count", sa.Integer(), nullable=False),
            sa.Column("cap_offer_id", sa.String(24), nullable=False),
            sa.Column("maximum_rubles", sa.Integer(), nullable=False),
            sa.Column("amount_rubles", sa.Integer(), nullable=True),
            sa.Column("pickup_proposal_id", sa.Text(), nullable=True),
            sa.Column("pickup_proposal_version", sa.BigInteger(), nullable=True),
            sa.Column("pickup_receipt_offer_id", sa.String(24), nullable=True),
            sa.Column("dropoff_proposal_id", sa.Text(), nullable=True),
            sa.Column("dropoff_proposal_version", sa.BigInteger(), nullable=True),
            sa.Column("dropoff_receipt_offer_id", sa.String(24), nullable=True),
            sa.CheckConstraint(
                "traveler_count > 0 AND booking_meet_version > 0 AND length(cap_offer_id) = 24 "
                "AND maximum_rubles BETWEEN 0 AND 2147483647 AND maximum_rubles = CAST(maximum_rubles AS BIGINT) "
                "AND (amount_rubles IS NULL OR (amount_rubles BETWEEN 0 AND maximum_rubles "
                "AND amount_rubles = CAST(amount_rubles AS BIGINT)))",
                name="ck_detour_contribution_member_amount",
            ),
            sa.CheckConstraint(
                "(pickup_proposal_version IS NULL AND pickup_receipt_offer_id IS NULL AND pickup_proposal_id IS NULL OR "
                "pickup_proposal_version IS NOT NULL AND pickup_receipt_offer_id IS NOT NULL AND pickup_proposal_id IS NOT NULL "
                "AND pickup_proposal_version > 0 AND pickup_proposal_version < booking_meet_version "
                "AND length(pickup_receipt_offer_id) = 24 AND length(pickup_proposal_id) > 0) "
                "AND (dropoff_proposal_version IS NULL AND dropoff_receipt_offer_id IS NULL AND dropoff_proposal_id IS NULL OR "
                "dropoff_proposal_version IS NOT NULL AND dropoff_receipt_offer_id IS NOT NULL AND dropoff_proposal_id IS NOT NULL "
                "AND dropoff_proposal_version > 0 AND dropoff_proposal_version < booking_meet_version "
                "AND length(dropoff_receipt_offer_id) = 24 AND length(dropoff_proposal_id) > 0) "
                "AND (pickup_proposal_version IS NULL AND cap_offer_id = dropoff_receipt_offer_id "
                "OR dropoff_proposal_version IS NULL AND cap_offer_id = pickup_receipt_offer_id "
                "OR pickup_proposal_version IS NOT NULL AND dropoff_proposal_version IS NOT NULL "
                "AND pickup_proposal_version <> dropoff_proposal_version AND pickup_receipt_offer_id <> dropoff_receipt_offer_id "
                "AND cap_offer_id <> pickup_receipt_offer_id AND cap_offer_id <> dropoff_receipt_offer_id) "
                "AND (pickup_proposal_version IS NOT NULL OR dropoff_proposal_version IS NOT NULL)",
                name="ck_detour_contribution_member_sides",
            ),
        )
    if inspector is None or _MEMBER_INDEX not in {item["name"] for item in sa.inspect(op.get_bind()).get_indexes(_MEMBER)}:
        op.create_index(_MEMBER_INDEX, _MEMBER, ["booking_id"])


def downgrade() -> None:
    context = op.get_context()
    if context.as_sql:
        raise RuntimeError("Contribution evidence downgrade requires a live emptiness check")
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = tuple(table for table in (_MEMBER, _OBSERVATION) if inspector.has_table(table))
    if bind.dialect.name == "postgresql" and tables:
        bind.exec_driver_sql(f"LOCK TABLE {', '.join(tables)} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite" and _OBSERVATION in tables:
        bind.exec_driver_sql(f"UPDATE {_OBSERVATION} SET id = id WHERE 0")
    for table in tables:
        if bind.scalar(sa.select(1).select_from(sa.table(table)).limit(1)) is not None:
            raise RuntimeError("Cannot remove recorded contribution evidence")
    for table in tables:
        op.drop_table(table)
    op.execute("DELETE FROM detourschedulercursor WHERE stage = 'price'")
    _set_cursor_stages(price=False)
