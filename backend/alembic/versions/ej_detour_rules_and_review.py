"""Join detour terms and review history without changing either parent."""


revision = "ej_detour_rules_and_review"
down_revision = ("ee_detour_review_followup", "ei_detour_junction_transition")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
