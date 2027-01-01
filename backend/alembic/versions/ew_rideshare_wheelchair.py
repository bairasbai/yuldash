"""Keep the requested mode of wheelchair transport on rideshare requests."""

import sqlalchemy as sa
from alembic import op

revision = "ew_rideshare_wheelchair"
down_revision = "ev_merge_v5205"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("riderequest")
        if any(column["name"] == "wheelchair_type" for column in columns):
            return
    op.add_column("riderequest", sa.Column("wheelchair_type", sa.String(6)))


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM riderequest WHERE wheelchair_type IS NOT NULL LIMIT 1",
    )) is not None:
        raise RuntimeError("Refusing to discard recorded wheelchair transport choices")
    with op.batch_alter_table("riderequest") as request:
        request.drop_column("wheelchair_type")
