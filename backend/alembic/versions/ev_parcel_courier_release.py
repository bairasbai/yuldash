"""Keep reassigned parcel expenses out of the new courier's settlement."""
import sqlalchemy as sa
from alembic import op

revision = "ev_parcel_courier_release"
down_revision = "ev_merge_v5205"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table("parcel_courier_release"):
        return
    op.create_table(
        "parcel_courier_release",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("parcel_id", sa.Integer(), sa.ForeignKey("parceldelivery.id", ondelete="CASCADE"), nullable=False),
        sa.Column("courier_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source", sa.String(length=12), nullable=False),
        sa.Column("accepted_at", sa.DateTime()),
        sa.Column("released_at", sa.DateTime(), nullable=False),
        sa.Column("service_price_kop", sa.BigInteger(), nullable=False),
        sa.Column("pickup_fee_kop", sa.BigInteger(), nullable=False),
        sa.Column("pickup_km", sa.Float(), nullable=False),
        sa.Column("waiting_started_at", sa.DateTime()),
        sa.Column("waiting_sender_kop", sa.BigInteger(), nullable=False),
        sa.Column("waiting_receiver_kop", sa.BigInteger(), nullable=False),
        sa.Column("open_waiting_kop", sa.BigInteger()),
    )
    op.create_index("ix_parcel_courier_release_parcel_id", "parcel_courier_release", ["parcel_id"])
    op.create_index("ix_parcel_courier_release_courier_id", "parcel_courier_release", ["courier_id"])


def downgrade() -> None:
    op.drop_table("parcel_courier_release")
