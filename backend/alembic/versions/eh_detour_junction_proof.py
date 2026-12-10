"""Preserve the verified junction candidate with its private contribution evidence."""

import sqlalchemy as sa
from alembic import op


revision = "eh_detour_junction_proof"
down_revision = "eg_detour_contribution_minimum"
branch_labels = None
depends_on = None

_TABLE = "detourcontributionobservation"
_COLUMN = "junction_proof_json"
_CHECKED = "junction_checked"


def upgrade() -> None:
    context = op.get_context()
    existing = set() if context.as_sql else {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    if _COLUMN not in existing:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Text(), nullable=True))
    if _CHECKED not in existing:
        op.add_column(_TABLE, sa.Column(_CHECKED, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Junction proof downgrade requires a live emptiness check")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {_TABLE} SET id = id WHERE 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {_TABLE} WHERE {_COLUMN} IS NOT NULL LIMIT 1")) is not None:
        raise RuntimeError("Cannot remove recorded junction evidence")
    op.drop_column(_TABLE, _COLUMN)
    op.drop_column(_TABLE, _CHECKED)
