"""Join direct booking composition with the detour and media storage history."""

revision = "du_merge_booking_media_heads"
down_revision = ("ds_booking_traveler_count", "dt_merge_detour_media_heads")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
