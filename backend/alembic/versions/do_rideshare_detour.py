"""Store detour consent versions on rideshare bookings."""

from alembic import op
import sqlalchemy as sa


revision = "do_rideshare_detour"
down_revision = "dn_rideshare_disruption"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("booking")
        if any(column["name"] == "detour_agreements_json" for column in columns):
            return
    op.add_column("booking", sa.Column("detour_agreements_json", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE detour_agreements_json != '' "
        "OR meet_proposal LIKE '%\"detour_fallback\"%' LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard rideshare detour consent")
    op.drop_column("booking", "detour_agreements_json")
