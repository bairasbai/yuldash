"""Reserve stable storage names for retried chat uploads."""
from alembic import op
import sqlalchemy as sa


revision = "dr_rideshare_chat_media_upload"
down_revision = "dq_rideshare_boarding_help"
branch_labels = None
depends_on = None


def upgrade() -> None:
    context = op.get_context()
    if not context.as_sql and sa.inspect(op.get_bind()).has_table("chatmediaupload"):
        return
    op.create_table(
        "chatmediaupload",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("area", sa.String(5), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "area", "request_key", name="uq_chat_media_upload_owner_key"),
    )


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM chatmediaupload LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove chat upload retry records")
    op.drop_table("chatmediaupload")
