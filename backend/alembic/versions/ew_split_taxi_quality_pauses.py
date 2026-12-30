"""Store independent taxi quality deadlines without rewriting existing pauses.

Stop old API and worker processes before enabling writes to the new table.
They only know how to read the legacy fields on the driver profile.
"""

import re

from alembic import op
import sqlalchemy as sa

revision = "ew_split_taxi_quality_pauses"
down_revision = "ev_merge_v5205"
branch_labels = None
depends_on = None

TABLE = "taxiqualitypause"


def _has_reason_check(check: dict) -> bool:
    if check["name"] != "ck_taxi_quality_pause_reason":
        return False
    # PostgreSQL reflects this IN predicate as a casted ANY expression.
    # Normalize SQL spelling only outside literals: 'ADMIN' is not 'admin'.
    parts = re.split(r"('(?:''|[^'])*')", check["sqltext"])
    for index in range(0, len(parts), 2):
        syntax = "".join(parts[index].lower().split())
        syntax = re.sub(r"::(?:charactervarying|varchar|text)(?:\[\])?", "", syntax)
        parts[index] = syntax.replace("(", "").replace(")", "")
    sql = "".join(parts)
    return sql in {"reasonin'admin','reports','review'", "reason=anyarray['admin','reports','review']"}


def upgrade() -> None:
    # Local startup can have created the metadata table already.
    if not op.get_context().as_sql:
        inspector = sa.inspect(op.get_bind())
        if inspector.has_table(TABLE):
            primary = inspector.get_pk_constraint(TABLE)["constrained_columns"]
            foreign = inspector.get_foreign_keys(TABLE)
            checks = inspector.get_check_constraints(TABLE)
            columns = {column["name"]: column for column in inspector.get_columns(TABLE)}
            if (primary != ["profile_id", "reason"]
                    or set(columns) != {"profile_id", "reason", "until"}
                    or any(column["nullable"] for column in columns.values())
                    or not isinstance(columns["profile_id"]["type"], sa.Integer)
                    or not isinstance(columns["reason"]["type"], sa.String)
                    or columns["reason"]["type"].length != 12
                    or not isinstance(columns["until"]["type"], sa.DateTime)
                    or not any(fk["constrained_columns"] == ["profile_id"]
                               and fk["referred_table"] == "driverprofile"
                               and fk["referred_columns"] == ["id"]
                               and fk["options"].get("ondelete") == "CASCADE" for fk in foreign)
                    or not any(_has_reason_check(check) for check in checks)):
                raise RuntimeError("Unexpected existing taxi quality pause schema")
            return
    op.create_table(
        TABLE,
        sa.Column("profile_id", sa.Integer(), sa.ForeignKey("driverprofile.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("reason", sa.String(12), primary_key=True),
        sa.Column("until", sa.DateTime(), nullable=False),
        sa.CheckConstraint("reason IN ('admin', 'reports', 'review')", name="ck_taxi_quality_pause_reason"),
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Taxi quality pause rollback requires inspecting saved deadlines")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {TABLE} SET reason = reason WHERE 1 = 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) is not None:
        raise RuntimeError("Preserve saved independent taxi quality deadlines before rollback")
    op.drop_table(TABLE)
