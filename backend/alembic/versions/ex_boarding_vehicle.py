"""Keep the vehicle recorded at rideshare boarding until its safety window ends."""

import sqlalchemy as sa
from alembic import op

revision = "ex_boarding_vehicle"
down_revision = "ew_rideshare_wheelchair"
branch_labels = None
depends_on = None

_INDEX = "ix_booking_boarding_vehicle_present"


def upgrade() -> None:
    offline = op.get_context().as_sql
    schema = None if offline else sa.inspect(op.get_bind())
    if offline or not any(column["name"] == "boarding_vehicle" for column in schema.get_columns("booking")):
        op.add_column("booking", sa.Column("boarding_vehicle", sa.JSON(none_as_null=True)))
    if offline or not any(index["name"] == _INDEX for index in schema.get_indexes("booking")):
        present = sa.text("boarding_vehicle IS NOT NULL")
        op.create_index(_INDEX, "booking", ["id"], sqlite_where=present, postgresql_where=present)


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().scalar(sa.text(
        "SELECT 1 FROM booking WHERE boarding_vehicle IS NOT NULL LIMIT 1",
    )) is not None:
        raise RuntimeError("Refusing to discard active boarding vehicle records")
    op.drop_index(_INDEX, table_name="booking")
    with op.batch_alter_table("booking") as booking:
        booking.drop_column("boarding_vehicle")
