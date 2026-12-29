"""Link at most one support ticket to the disrupted booking."""

from alembic import op
import sqlalchemy as sa


revision = "es_replacement_support"
down_revision = "er_control_call_review_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    known = set()
    if not op.get_context().as_sql:
        known = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("supportticket")}
    if "replacement_booking_id" not in known:
        # Inline REFERENCES works on SQLite without rebuilding supportticket or its messages.
        op.execute(
            "ALTER TABLE supportticket ADD COLUMN replacement_booking_id INTEGER "
            "REFERENCES booking (id) ON DELETE SET NULL"
        )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_supportticket_replacement_booking_id "
        "ON supportticket (replacement_booking_id)"
    )


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM supportticket WHERE replacement_booking_id IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard linked rideshare support tickets")
    op.drop_index("uq_supportticket_replacement_booking_id", table_name="supportticket")
    op.drop_column("supportticket", "replacement_booking_id")
