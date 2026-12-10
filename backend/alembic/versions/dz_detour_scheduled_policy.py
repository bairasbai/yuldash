"""Register an authoritative generation for scheduled detour settings."""

import sqlalchemy as sa
from alembic import op


revision = "dz_detour_scheduled_policy"
down_revision = "dy_detour_reference_revision"
branch_labels = None
depends_on = None

_OBSERVATION = "detourgroupobservation"
_POLICY = "detourscheduledpolicy"


def upgrade() -> None:
    offline = op.get_context().as_sql
    inspector = None if offline else sa.inspect(op.get_bind())
    columns = set() if inspector is None else {column["name"] for column in inspector.get_columns(_OBSERVATION)}
    if "policy_generation" not in columns:
        op.add_column(_OBSERVATION, sa.Column(
            "policy_generation", sa.BigInteger(),
            sa.CheckConstraint("policy_generation IS NULL OR policy_generation > 0",
                               name="ck_detour_observation_policy"),
            nullable=True,
        ))
    if inspector is None or not inspector.has_table(_POLICY):
        op.create_table(
            _POLICY,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("generation", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("fingerprint", sa.String(64), nullable=True),
            sa.CheckConstraint(
                "id = 1 AND ((generation = 0 AND fingerprint IS NULL) OR "
                "(generation > 0 AND fingerprint IS NOT NULL AND length(fingerprint) = 64))",
                name="ck_detour_scheduled_policy_binding",
            ),
        )
    op.execute("INSERT INTO detourscheduledpolicy (id, generation) VALUES (1, 0) ON CONFLICT (id) DO NOTHING")


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove detour policy data without checking stored generations")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"LOCK TABLE {_OBSERVATION}, {_POLICY} IN ACCESS EXCLUSIVE MODE NOWAIT")
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_OBSERVATION} SET ride_id = ride_id WHERE 0")
    if (connection.exec_driver_sql(f"SELECT 1 FROM {_OBSERVATION} LIMIT 1").scalar() is not None
            or connection.exec_driver_sql(f"SELECT 1 FROM {_POLICY} WHERE generation > 0").scalar() is not None):
        raise RuntimeError("Refusing to remove a registered detour policy or stored observations")
    op.drop_table(_POLICY)
    with op.batch_alter_table(_OBSERVATION) as batch:
        batch.drop_constraint("ck_detour_observation_policy", type_="check")
        batch.drop_column("policy_generation")
