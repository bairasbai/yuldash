"""Сохранить срок повторной отправки ежедневной сводки."""
import sqlalchemy as sa
from alembic import op

revision = "ew_digest_retry"
down_revision = "ev_merge_v5205"
branch_labels = None
depends_on = None


def _has_retry_at() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns("dailydigestlog")
    return any(column["name"] == "retry_at" for column in columns)


def upgrade() -> None:
    if not _has_retry_at():
        op.add_column("dailydigestlog", sa.Column("retry_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    if _has_retry_at():
        with op.batch_alter_table("dailydigestlog") as digest:
            digest.drop_column("retry_at")
