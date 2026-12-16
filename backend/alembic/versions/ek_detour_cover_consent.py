"""Store the explicit passenger consent to the full shortfall contribution."""

import sqlalchemy as sa
from alembic import op


revision = "ek_detour_cover_consent"
down_revision = "ej_detour_rules_and_review"
branch_labels = None
depends_on = None

TABLE = "detourshortfallcoverconsent"


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("terms_key", sa.String(64), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("observation_id", sa.Integer(), sa.ForeignKey("detourcontributionobservation.id", ondelete="SET NULL")),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("sides", sa.String(14), nullable=False),
        sa.Column("total_rubles", sa.Integer(), nullable=False),
        sa.Column("maximum_rubles", sa.Integer(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("booking_id", "payload_hash", name="uq_detour_cover_consent_payload"),
        sa.CheckConstraint("length(terms_key) = 64 AND length(payload_hash) = 64", name="ck_detour_cover_consent_keys"),
        sa.CheckConstraint("sides IN ('pickup', 'dropoff', 'pickup,dropoff')", name="ck_detour_cover_consent_sides"),
        sa.CheckConstraint(
            "total_rubles BETWEEN 0 AND maximum_rubles AND maximum_rubles <= 2147483647 "
            "AND total_rubles = CAST(total_rubles AS BIGINT) AND maximum_rubles = CAST(maximum_rubles AS BIGINT)",
            name="ck_detour_cover_consent_amount",
        ),
    )
    for field in ("owner_id", "observation_id"):
        op.create_index(f"ix_{TABLE}_{field}", TABLE, [field])


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Shortfall-cover rollback requires checking saved consents")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {TABLE} SET booking_id = booking_id WHERE 1 = 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) is not None:
        raise RuntimeError("Preserve accepted detour-cover consents before rollback")
    op.drop_table(TABLE)
