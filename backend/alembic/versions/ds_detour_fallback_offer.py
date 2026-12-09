"""Store private history of explicit rideshare detour fallback choices."""

from alembic import op
import sqlalchemy as sa


revision = "ds_detour_fallback_offer"
down_revision = "dr_detour_route_lock"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("booking")
        if any(column["name"] == "detour_fallback_offers_json" for column in columns):
            return
    op.add_column("booking", sa.Column("detour_fallback_offers_json", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE detour_fallback_offers_json != '' LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard rideshare detour fallback history")
    op.drop_column("booking", "detour_fallback_offers_json")
