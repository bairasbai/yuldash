"""Version the trusted location inputs used by detour observations."""

import sqlalchemy as sa
from alembic import op


revision = "dy_detour_reference_revision"
down_revision = "dx_detour_observation_changes"
branch_labels = None
depends_on = None

_OBSERVATION = "detourgroupobservation"
_REFERENCE = "detourreferencerevision"
_SETTLEMENT_FIELDS = ("name_ru", "name_ba", "region", "district", "kind", "lat", "lng", "active")
_LANDMARK_FIELDS = ("lat", "lng", "is_seed")
_TRANSITIONS = {
    "insert": "REFERENCING NEW TABLE AS new_rows",
    "delete": "REFERENCING OLD TABLE AS old_rows",
    "update": "REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows",
    "truncate": "",
}


def _differences(fields: tuple[str, ...]) -> str:
    old = ", ".join(f"before.{field}" for field in fields)
    new = ", ".join(f"after.{field}" for field in fields)
    return f"(before.id IS NULL OR after.id IS NULL OR ROW({old}) IS DISTINCT FROM ROW({new}))"


def _install_postgresql_tracking() -> None:
    # Prevent writes between establishing the starting revision and installing its triggers.
    op.execute("LOCK TABLE settlement, pickuppoint IN SHARE ROW EXCLUSIVE MODE")
    op.execute("INSERT INTO detourreferencerevision (id, revision) VALUES (1, 0) ON CONFLICT (id) DO NOTHING")
    op.execute(f"""
        CREATE FUNCTION yuldash_detour_settlement_revision() RETURNS trigger
        LANGUAGE plpgsql SET search_path FROM CURRENT
        AS $$
        DECLARE changed boolean;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                SELECT EXISTS (SELECT 1 FROM new_rows) INTO changed;
            ELSIF TG_OP = 'DELETE' THEN
                SELECT EXISTS (SELECT 1 FROM old_rows) INTO changed;
            ELSIF TG_OP = 'UPDATE' THEN
                SELECT EXISTS (SELECT 1 FROM old_rows AS before FULL JOIN new_rows AS after USING (id)
                    WHERE {_differences(_SETTLEMENT_FIELDS)}) INTO changed;
            ELSE
                changed := TRUE;
            END IF;
            IF changed THEN
                UPDATE detourreferencerevision SET revision = revision + 1 WHERE id = 1;
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    op.execute(f"""
        CREATE FUNCTION yuldash_detour_landmark_revision() RETURNS trigger
        LANGUAGE plpgsql SET search_path FROM CURRENT
        AS $$
        DECLARE changed boolean;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                SELECT EXISTS (SELECT 1 FROM new_rows WHERE is_seed IS TRUE) INTO changed;
            ELSIF TG_OP = 'DELETE' THEN
                SELECT EXISTS (SELECT 1 FROM old_rows WHERE is_seed IS TRUE) INTO changed;
            ELSIF TG_OP = 'UPDATE' THEN
                SELECT EXISTS (SELECT 1 FROM old_rows AS before FULL JOIN new_rows AS after USING (id)
                    WHERE (before.is_seed IS TRUE OR after.is_seed IS TRUE)
                    AND {_differences(_LANDMARK_FIELDS)}) INTO changed;
            ELSE
                changed := TRUE;
            END IF;
            IF changed THEN
                UPDATE detourreferencerevision SET revision = revision + 1 WHERE id = 1;
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    for table, function in (
        ("settlement", "yuldash_detour_settlement_revision"),
        ("pickuppoint", "yuldash_detour_landmark_revision"),
    ):
        for event, transition in _TRANSITIONS.items():
            op.execute(f"""
                CREATE TRIGGER detour_reference_{event}
                AFTER {event.upper()} ON {table} {transition}
                FOR EACH STATEMENT EXECUTE FUNCTION {function}();
            """)


def upgrade() -> None:
    offline = op.get_context().as_sql
    inspector = None if offline else sa.inspect(op.get_bind())
    columns = set() if inspector is None else {column["name"] for column in inspector.get_columns(_OBSERVATION)}
    if "reference_revision" not in columns:
        op.add_column(_OBSERVATION, sa.Column(
            "reference_revision", sa.BigInteger(),
            sa.CheckConstraint("reference_revision IS NULL OR reference_revision >= 0",
                               name="ck_detour_observation_reference"),
            nullable=True,
        ))
    if inspector is None or not inspector.has_table(_REFERENCE):
        op.create_table(
            _REFERENCE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("revision", sa.BigInteger(), server_default="0", nullable=False),
            sa.CheckConstraint("id = 1 AND revision >= 0", name="ck_detour_reference_revision_singleton"),
        )
    if op.get_context().dialect.name == "postgresql":
        _install_postgresql_tracking()


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove detour reference revisions without checking observations")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(
            f"LOCK TABLE settlement, pickuppoint, {_OBSERVATION}, {_REFERENCE} IN ACCESS EXCLUSIVE MODE NOWAIT",
        )
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_OBSERVATION} SET ride_id = ride_id WHERE 0")
    if connection.exec_driver_sql(
        f"SELECT 1 FROM {_OBSERVATION} WHERE reference_revision IS NOT NULL LIMIT 1",
    ).scalar() is not None:
        raise RuntimeError("Refusing to remove revisions referenced by stored detour observations")
    if connection.dialect.name == "postgresql":
        for table in ("settlement", "pickuppoint"):
            for event in _TRANSITIONS:
                op.execute(f"DROP TRIGGER detour_reference_{event} ON {table}")
        op.execute("DROP FUNCTION yuldash_detour_settlement_revision()")
        op.execute("DROP FUNCTION yuldash_detour_landmark_revision()")
    op.drop_table(_REFERENCE)
    with op.batch_alter_table(_OBSERVATION) as batch:
        batch.drop_constraint("ck_detour_observation_reference", type_="check")
        batch.drop_column("reference_revision")
