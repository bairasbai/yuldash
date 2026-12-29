"""Record ride equipment capacity and quantities requested per booking."""

import sqlalchemy as sa
from alembic import op


revision = "ec_driver_restraint_stock"
down_revision = "eb_booking_restraint_mode"
branch_labels = None
depends_on = None


QUANTITIES = {
    "ride": ("child_restraint_stock_seats", "child_restraint_stock_boosters"),
    "booking": ("child_restraint_request_seats", "child_restraint_request_boosters"),
}
SIGNATURE = "child_restraint_vehicle_signature"


def upgrade() -> None:
    # The initial revision may already have created the current SQLModel schema.
    online = not op.get_context().as_sql
    inspector = sa.inspect(op.get_bind()) if online else None
    for table, names in QUANTITIES.items():
        existing = {column["name"] for column in inspector.get_columns(table)} if inspector is not None else set()
        for name in names:
            if name not in existing:
                op.add_column(table, sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
        if table == "ride" and SIGNATURE not in existing:
            op.add_column("ride", sa.Column(SIGNATURE, sa.String(64), nullable=True))


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Downgrade requires checking for recorded driver restraints")
    connection = op.get_bind()
    existing = connection.scalar(sa.text(
        "SELECT 1 WHERE EXISTS (SELECT 1 FROM ride WHERE child_restraint_vehicle_signature IS NOT NULL "
        "OR child_restraint_stock_seats <> 0 OR child_restraint_stock_boosters <> 0) "
        "OR EXISTS (SELECT 1 FROM booking WHERE child_restraint_mode = 'driver' "
        "OR child_restraint_request_seats <> 0 OR child_restraint_request_boosters <> 0)"
    ))
    if existing is not None:
        raise RuntimeError("Refusing to remove recorded driver restraint stock or requests")
    op.drop_column("ride", SIGNATURE)
    for table, names in QUANTITIES.items():
        for name in reversed(names):
            op.drop_column(table, name)
