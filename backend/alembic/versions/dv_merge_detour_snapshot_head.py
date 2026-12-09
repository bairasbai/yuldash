"""Join the detour group snapshot with booking and media migrations."""

revision = "dv_merge_detour_snapshot_head"
down_revision = ("du_merge_booking_media_heads", "dt_detour_group_snapshot")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
