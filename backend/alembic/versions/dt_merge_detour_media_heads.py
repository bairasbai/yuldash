"""Join ride detour fallback and chat media upload storage revisions."""

revision = "dt_merge_detour_media_heads"
down_revision = ("ds_detour_fallback_offer", "dr_rideshare_chat_media_upload")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
