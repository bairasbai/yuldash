"""Keep verified expiry and closure for a rideshare bank deal."""

from alembic import op
import sqlalchemy as sa


revision = "dd_rideshare_deal_lifecycle"
down_revision = "dc_rideshare_widget_handoff"
branch_labels = None
depends_on = None


_TABLE = "ridesharebankcheckout"


def upgrade() -> None:
    columns = set()
    if not op.get_context().as_sql:
        columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    if "deal_expires_at" not in columns:
        op.add_column(_TABLE, sa.Column("deal_expires_at", sa.DateTime()))
    if "deal_closed_observed_at" not in columns:
        op.add_column(_TABLE, sa.Column("deal_closed_observed_at", sa.DateTime()))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM ridesharebankcheckout WHERE deal_expires_at IS NOT NULL "
        "OR deal_closed_observed_at IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to remove recorded bank deal lifecycle data")
    op.drop_column(_TABLE, "deal_closed_observed_at")
    op.drop_column(_TABLE, "deal_expires_at")
