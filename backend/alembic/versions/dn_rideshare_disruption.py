"""Store moderated ride disruption decisions and the grounds for a publication restriction."""

from alembic import op
import sqlalchemy as sa


revision = "dn_rideshare_disruption"
down_revision = "dm_rideshare_replacement"
branch_labels = None
depends_on = None

INDEX = "uq_incident_disruption_ride"
COLUMNS = (
    sa.Column("disruption_ride_id", sa.Integer()),
    sa.Column("disruption_at", sa.DateTime()),
    sa.Column("disruption_pickup_at", sa.DateTime()),
    sa.Column("disruption_route", sa.String()),
    sa.Column("disruption_revision", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("disruption_confirmed_at", sa.DateTime()),
    sa.Column("disruption_restriction_at", sa.DateTime()),
    sa.Column("disruption_partner_id", sa.Integer()),
)


def upgrade() -> None:
    known = set()
    indexes = set()
    if not op.get_context().as_sql:
        db = sa.inspect(op.get_bind())
        known = {column["name"] for column in db.get_columns("incident")}
        indexes = {index["name"] for index in db.get_indexes("incident")}
    for column in COLUMNS:
        if column.name not in known:
            op.add_column("incident", column)
    if INDEX not in indexes:
        op.create_index(INDEX, "incident", ["disruption_ride_id"], unique=True)


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM incident WHERE disruption_ride_id IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard moderated rideshare disruptions")
    op.drop_index(INDEX, table_name="incident")
    for column in reversed(COLUMNS):
        op.drop_column("incident", column.name)
