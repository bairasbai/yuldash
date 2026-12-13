"""Record the exact booking version transition from one verified junction choice."""

import sqlalchemy as sa
from alembic import op


revision = "ei_detour_junction_transition"
down_revision = "eh_detour_junction_proof"
branch_labels = None
depends_on = None

_TABLE = "booking"
_COLUMN = "detour_junction_transition_json"


def upgrade() -> None:
    context = op.get_context()
    existing = set() if context.as_sql else {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    if _COLUMN not in existing:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Junction transition downgrade requires a live emptiness check")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {_TABLE} SET id = id WHERE 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {_TABLE} WHERE {_COLUMN} <> '' LIMIT 1")) is not None:
        raise RuntimeError("Preserve recorded junction transitions before rollback")
    op.drop_column(_TABLE, _COLUMN)
