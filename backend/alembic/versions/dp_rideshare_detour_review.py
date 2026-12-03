"""Keep one moderation case per agreed detour version."""

from alembic import op
import sqlalchemy as sa


revision = "dp_rideshare_detour_review"
down_revision = "do_rideshare_detour"
branch_labels = None
depends_on = None

INDEX_NAME = "uq_incident_detour_key"
COLUMNS = (
    sa.Column("detour_key", sa.String()),
    sa.Column("detour_context_json", sa.Text(), nullable=False, server_default=""),
    sa.Column("detour_revision", sa.Integer(), nullable=False, server_default="0"),
)


def upgrade() -> None:
    columns, indexes = set(), set()
    if not op.get_context().as_sql:
        inspector = sa.inspect(op.get_bind())
        columns = {column["name"] for column in inspector.get_columns("incident")}
        indexes = {index["name"] for index in inspector.get_indexes("incident")}
    for column in COLUMNS:
        if column.name not in columns:
            op.add_column("incident", column)
    if INDEX_NAME not in indexes:
        op.create_index(INDEX_NAME, "incident", ["detour_key"], unique=True)


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM incident WHERE detour_key IS NOT NULL LIMIT 1"
    )) is not None:
        raise RuntimeError("Refusing to discard reviewed rideshare detours")
    op.drop_index(INDEX_NAME, table_name="incident")
    for column in reversed(COLUMNS):
        op.drop_column("incident", column.name)
