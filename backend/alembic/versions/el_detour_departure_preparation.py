"""Keep early departure preparation separate from fixed detour contributions."""

import sqlalchemy as sa
from alembic import op


revision = "el_detour_departure_preparation"
down_revision = "ek_detour_cover_consent"
branch_labels = None
depends_on = None

TABLE = "detourdeparturepreparation"


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ride_id", sa.Integer(), sa.ForeignKey("ride.id", ondelete="CASCADE"), nullable=False),
        sa.Column("proof_key", sa.String(64), nullable=False),
        sa.Column("proof_manifest", sa.Text(), nullable=False),
        sa.Column("prepared_at", sa.DateTime(), nullable=False),
        sa.Column("cutoff_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("ride_id", "proof_key", name="uq_detour_departure_preparation_proof"),
        sa.CheckConstraint("length(proof_key) = 64", name="ck_detour_departure_preparation_key"),
        sa.CheckConstraint("prepared_at < cutoff_at", name="ck_detour_departure_preparation_time"),
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Early departure preparation rollback requires checking saved evidence")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {TABLE} SET id = id WHERE 1 = 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) is not None:
        raise RuntimeError("Preserve saved early departure preparations before rollback")
    op.drop_table(TABLE)
