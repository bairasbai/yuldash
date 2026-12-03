"""Distinguish reservations from unconfirmed manual requests."""

from alembic import op
import sqlalchemy as sa


revision = "dg_manual_ride_booking"
down_revision = "df_ride_actual_departure"
branch_labels = None
depends_on = None

INDEX = "uq_booking_front_seat_live"
WHERE = "front_seat AND (status IN ('confirmed', 'onboard') OR (status = 'pending' AND manual_request_expires_at IS NULL))"
PREVIOUS_WHERE = "front_seat AND status IN ('pending', 'confirmed', 'onboard')"


def _index(predicate: str) -> None:
    where = sa.text(predicate)
    op.create_index(INDEX, "booking", ["ride_id"], unique=True, postgresql_where=where, sqlite_where=where)


def upgrade() -> None:
    columns = set()
    indexes = {INDEX}
    if not op.get_context().as_sql:
        inspector = sa.inspect(op.get_bind())
        columns = {column["name"] for column in inspector.get_columns("booking")}
        indexes = {index["name"] for index in inspector.get_indexes("booking")}
    if "manual_request_expires_at" not in columns:
        op.add_column("booking", sa.Column("manual_request_expires_at", sa.DateTime()))
    for name in ("large_baggage", "route_detour"):
        if name not in columns:
            op.add_column("booking", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))
    if INDEX in indexes:
        op.drop_index(INDEX, table_name="booking")
    _index(WHERE)


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE manual_request_expires_at IS NOT NULL OR large_baggage OR route_detour LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded manual booking conditions")
    op.drop_index(INDEX, table_name="booking")
    _index(PREVIOUS_WHERE)
    for name in ("route_detour", "large_baggage", "manual_request_expires_at"):
        op.drop_column("booking", name)
