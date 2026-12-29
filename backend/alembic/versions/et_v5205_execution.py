"""Join child restraint, roadway pin and replacement support revisions."""

revision = "et_v5205_execution"
down_revision = ("ed_child_restraint_review", "es_roadway_pin_booking", "es_replacement_support")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
