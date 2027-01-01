"""Join the V52-07 rideshare chain with the main migration head."""

revision = "ez_merge_v5207"
down_revision = ("ex_boarding_vehicle", "ey_taxi_guest_access")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
