"""Объединить головы схемы после интеграции V52‑05."""

revision = "ev_merge_v5205"
down_revision = ("eq_taxi_stop_revision", "eu_child_restraint_offer")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
