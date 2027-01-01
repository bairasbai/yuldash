"""Join the published taxi breakdown revision with the V52-07 migration head."""

revision = "fa_merge_taxi07_v5207"
down_revision = ("ez_merge_v5207", "ez_taxi_breakdown_stop")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
