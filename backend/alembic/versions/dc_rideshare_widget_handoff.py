"""Stage an encrypted widget token until the initiating driver confirms."""

from alembic import op
import sqlalchemy as sa


revision = "dc_rideshare_widget_handoff"
down_revision = "db_chat_message_receipt"
branch_labels = None
depends_on = None

_TABLE = "ridesharebankrecipientsetup"


def upgrade() -> None:
    columns = set()
    if not op.get_context().as_sql:
        columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    if "via_widget" not in columns:
        op.add_column(_TABLE, sa.Column("via_widget", sa.Boolean(), nullable=False, server_default=sa.false()))
    if "widget_token_ciphertext" not in columns:
        op.add_column(_TABLE, sa.Column("widget_token_ciphertext", sa.LargeBinary()))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM ridesharebankrecipientsetup WHERE via_widget LIMIT 1"
    )) is not None:
        raise RuntimeError("Widget payout recipient attempts must be preserved")
    op.drop_column(_TABLE, "widget_token_ciphertext")
    op.drop_column(_TABLE, "via_widget")
