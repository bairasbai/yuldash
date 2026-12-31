"""Сохранить спор о посадке и подтверждённые секунды ожидания такси."""

from alembic import op
import sqlalchemy as sa


revision = "ew_taxi_boarding_dispute"
down_revision = "ev_merge_v5205"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for table, columns in (
        ("instantorder", (
            sa.Column("boarding_dispute_id", sa.Integer(), nullable=True),
            sa.Column("boarding_revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("boarding_reviewed", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("boarding_wait_elapsed_s", sa.Integer(), nullable=False, server_default="0"),
        )),
        ("incident", (
            sa.Column("taxi_boarding_revision", sa.Integer(), nullable=True),
            sa.Column("taxi_boarding_snapshot", sa.JSON(), nullable=True),
        )),
    ):
        existing = set() if inspector is None else {c["name"] for c in inspector.get_columns(table)}
        for column in columns:
            if column.name not in existing:
                op.add_column(table, column)


def downgrade() -> None:
    op.drop_column("incident", "taxi_boarding_snapshot")
    op.drop_column("incident", "taxi_boarding_revision")
    op.drop_column("instantorder", "boarding_wait_elapsed_s")
    op.drop_column("instantorder", "boarding_reviewed")
    op.drop_column("instantorder", "boarding_revision")
    op.drop_column("instantorder", "boarding_dispute_id")
