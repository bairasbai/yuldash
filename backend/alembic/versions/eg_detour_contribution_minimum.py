"""Keep verified group minimum and traveler count in contribution evidence."""

import sqlalchemy as sa
from alembic import op


revision = "eg_detour_contribution_minimum"
down_revision = "ef_detour_contribution_evidence"
branch_labels = None
depends_on = None

_TABLE = "detourcontributionobservation"


def upgrade() -> None:
    context = op.get_context()
    existing = set() if context.as_sql else {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    if "confirmed_travelers" not in existing:
        op.execute(
            f"ALTER TABLE {_TABLE} ADD COLUMN confirmed_travelers INTEGER CONSTRAINT ck_detour_contribution_people "
            "CHECK (confirmed_travelers IS NULL OR (confirmed_travelers BETWEEN member_count AND 2147483647 "
            "AND confirmed_travelers = CAST(confirmed_travelers AS BIGINT)))"
        )
    if "minimum_travelers" not in existing:
        op.execute(
            f"ALTER TABLE {_TABLE} ADD COLUMN minimum_travelers INTEGER CONSTRAINT ck_detour_contribution_minimum "
            "CHECK (minimum_travelers IS NULL OR (confirmed_travelers IS NOT NULL "
            "AND minimum_travelers BETWEEN 1 AND 2147483647 "
            "AND minimum_travelers = CAST(minimum_travelers AS BIGINT)))"
        )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Contribution minimum downgrade requires a live emptiness check")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {_TABLE} SET id = id WHERE 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {_TABLE} WHERE confirmed_travelers IS NOT NULL LIMIT 1")) is not None:
        raise RuntimeError("Cannot remove recorded contribution minimum evidence")
    op.drop_column(_TABLE, "minimum_travelers")
    op.drop_column(_TABLE, "confirmed_travelers")
