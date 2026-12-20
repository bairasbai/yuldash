"""Согласие пассажира на изменение цены до назначения."""
from alembic import op
import sqlalchemy as sa

revision = "en_taxi_fare_consent"
down_revision = "em_taxi_order_attempt"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # При установке с нуля ранняя миграция создаёт таблицу из текущей модели.
    existing = set() if op.get_context().as_sql else {
        c["name"] for c in sa.inspect(op.get_bind()).get_columns("instantorder")
    }
    if "fare_reviewed_at" not in existing:
        op.add_column("instantorder", sa.Column("fare_reviewed_at", sa.DateTime(), nullable=True))
    if "fare_consent" not in existing:
        op.add_column("instantorder", sa.Column("fare_consent", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("instantorder", "fare_consent")
    op.drop_column("instantorder", "fare_reviewed_at")
