"""Join the independent taxi and rideshare fare agreement migrations."""

revision = "eo_merge_detour_taxi_fares"
down_revision = ("en_taxi_fare_consent", "en_detour_fare_agreement")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
