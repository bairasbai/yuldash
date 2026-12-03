"""Remember the passenger's last accepted schedule and outstanding offer."""

from alembic import op
import sqlalchemy as sa


revision = "dk_rideshare_schedule_offer"
down_revision = "dj_overbooking_rank"
branch_labels = None
depends_on = None


def _columns():
    return (
        sa.Column("schedule_agreed_depart_at", sa.DateTime()),
        sa.Column("schedule_offer_version", sa.Integer()),
        sa.Column("schedule_offer_depart_at", sa.DateTime()),
        sa.Column("schedule_offer_pickup_at", sa.DateTime()),
        sa.Column("schedule_offer_state", sa.String()),
    )


def upgrade() -> None:
    known = set()
    indexes = set()
    if not op.get_context().as_sql:
        inspector = sa.inspect(op.get_bind())
        known = {column["name"] for column in inspector.get_columns("booking")}
        indexes = {index["name"] for index in inspector.get_indexes("booking")}
    for column in _columns():
        if column.name not in known:
            op.add_column("booking", column)
    if "ix_booking_pending_schedule_due" not in indexes:
        pending = sa.text("schedule_offer_state = 'pending'")
        op.create_index("ix_booking_pending_schedule_due", "booking", ["schedule_offer_pickup_at", "ride_id"],
                        sqlite_where=pending, postgresql_where=pending)


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE schedule_offer_state = 'pending' LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard pending rideshare schedule offers")
    op.drop_index("ix_booking_pending_schedule_due", table_name="booking")
    for column in reversed(_columns()):
        op.drop_column("booking", column.name)
