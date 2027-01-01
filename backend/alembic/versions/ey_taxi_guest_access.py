"""Add order-scoped taxi guest access and one unregistered passenger rating per order."""

import sqlalchemy as sa
from alembic import op


revision = "ey_taxi_guest_access"
down_revision = "ex_taxi_for_other"
branch_labels = None
depends_on = None

CHECK = "rater_id IS NOT NULL OR (order_id IS NOT NULL AND booking_id IS NULL AND parcel_id IS NULL)"
INDEX = "uq_rating_guest_order"
CONSTRAINT = "ck_rating_guest_taxi_order"


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if inspector is None or not inspector.has_table("taxiguestaccess"):
        op.create_table(
            "taxiguestaccess",
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("instantorder.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("key_digest", sa.String(64), unique=True),
            sa.Column("customer_managed", sa.Boolean(), nullable=False),
            sa.Column("issuing_driver_id", sa.Integer()),
            sa.Column("claim_digest", sa.String(64)),
            sa.Column("claim_until", sa.DateTime()),
            sa.Column("claim_driver_id", sa.Integer()),
            sa.Column("claim_boarding_revision", sa.Integer()),
            sa.Column("confirmed_driver_id", sa.Integer()),
            sa.Column("confirmed_boarding_revision", sa.Integer()),
        )
    indexes = set() if inspector is None else {item["name"] for item in inspector.get_indexes("rating")}
    if INDEX not in indexes:
        with op.batch_alter_table("rating") as batch:
            batch.alter_column("rater_id", existing_type=sa.Integer(), nullable=True)
            batch.create_check_constraint(CONSTRAINT, CHECK)
        op.create_index(INDEX, "rating", ["order_id"], unique=True,
                        sqlite_where=sa.text("rater_id IS NULL"), postgresql_where=sa.text("rater_id IS NULL"))


def downgrade() -> None:
    # Older versions require a user as author. Do not silently delete or reattribute guest reviews.
    if op.get_bind().execute(sa.text("SELECT 1 FROM rating WHERE rater_id IS NULL LIMIT 1")).first():
        raise RuntimeError("Guest taxi ratings prevent downgrade")
    op.drop_index(INDEX, table_name="rating")
    with op.batch_alter_table("rating") as batch:
        batch.drop_constraint(CONSTRAINT, type_="check")
        batch.alter_column("rater_id", existing_type=sa.Integer(), nullable=False)
    op.drop_table("taxiguestaccess")
