"""Keep bilateral exact-version detour fare agreements."""

import sqlalchemy as sa
from alembic import op


revision = "en_detour_fare_agreement"
down_revision = "em_taxi_order_attempt"
branch_labels = None
depends_on = None

TABLE = "detourfareagreement"
REVISION_FIELD = "detour_fare_revision"
TERMS_FIELDS = {
    "booking": (
        "price", "pay_amount", "pay_method", "seats", "traveler_count", "passenger_id", "ride_id",
        "pickup_stop", "dropoff_stop", "route_detour", "schedule_agreed_pickup_at", "schedule_agreed_depart_at",
    ),
    "ride": ("driver_id", "from_city", "to_city", "waypoints", "depart_at", "stop_boarding_minutes_json"),
}


def _install_terms_revision(table: str, fields: tuple[str, ...]) -> None:
    context = op.get_context()
    if context.as_sql or REVISION_FIELD not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}:
        op.add_column(table, sa.Column(REVISION_FIELD, sa.BigInteger(), nullable=False, server_default="0"))
    trigger = f"detour_fare_terms_{table}"
    columns = ", ".join(fields)
    if context.dialect.name == "postgresql":
        changed = " OR ".join(f"NEW.{field} IS DISTINCT FROM OLD.{field}" for field in fields)
        op.execute(f"""
            CREATE OR REPLACE FUNCTION {trigger}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF {changed} THEN
                    NEW.{REVISION_FIELD} := OLD.{REVISION_FIELD} + 1;
                END IF;
                RETURN NEW;
            END;
            $$
        """)
        op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
        op.execute(
            f"CREATE TRIGGER {trigger} BEFORE UPDATE OF {columns} ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {trigger}()"
        )
    elif context.dialect.name == "sqlite":
        changed = " OR ".join(f"NEW.{field} IS NOT OLD.{field}" for field in fields)
        op.execute(f"""
            CREATE TRIGGER IF NOT EXISTS {trigger} AFTER UPDATE OF {columns} ON {table}
            FOR EACH ROW WHEN {changed}
            BEGIN
                UPDATE {table} SET {REVISION_FIELD} = OLD.{REVISION_FIELD} + 1 WHERE id = NEW.id;
            END
        """)


def upgrade() -> None:
    for table, fields in TERMS_FIELDS.items():
        _install_terms_revision(table, fields)
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("booking_id", sa.Integer(), sa.ForeignKey("booking.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("passenger_id", sa.Integer(), nullable=False),
        sa.Column("driver_id", sa.Integer(), nullable=False),
        sa.Column("breakdown", sa.JSON(), nullable=False),
        sa.Column("passenger_accepted_at", sa.DateTime(), nullable=True),
        sa.Column("driver_accepted_at", sa.DateTime(), nullable=True),
        sa.Column("agreed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("booking_id", "version", name="uq_detour_fare_booking_version"),
        sa.CheckConstraint("passenger_id <> driver_id", name="ck_detour_fare_distinct_parties"),
        sa.CheckConstraint(
            "agreed_at IS NULL OR (passenger_accepted_at IS NOT NULL AND driver_accepted_at IS NOT NULL)",
            name="ck_detour_fare_bilateral",
        ),
    )


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Detour fare rollback requires checking saved agreements")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif bind.dialect.name == "sqlite":
        bind.exec_driver_sql(f"UPDATE {TABLE} SET id = id WHERE 1 = 0")
    if bind.scalar(sa.text(f"SELECT 1 FROM {TABLE} LIMIT 1")) is not None:
        raise RuntimeError("Preserve saved detour fare agreements before rollback")
    op.drop_table(TABLE)
    for table in TERMS_FIELDS:
        trigger = f"detour_fare_terms_{table}"
        if bind.dialect.name == "postgresql":
            op.execute(f"DROP TRIGGER {trigger} ON {table}")
            op.execute(f"DROP FUNCTION {trigger}()")
        elif bind.dialect.name == "sqlite":
            op.execute(f"DROP TRIGGER {trigger}")
        op.drop_column(table, REVISION_FIELD)
