"""Track ride and detour-booking mutations after a preliminary observation."""

import sqlalchemy as sa
from alembic import op


revision = "dx_detour_observation_changes"
down_revision = "dw_detour_group_observation"
branch_labels = None
depends_on = None

_OBSERVATION = "detourgroupobservation"
_CHANGE = "detourgroupobservationchange"
_RIDE_FIELDS = (
    "status", "category", "depart_at", "actual_departed_at", "terms_version", "seats_total",
    "from_city", "to_city", "waypoints",
)
_BOOKING_FIELDS = (
    "ride_id", "status", "onboard_at", "route_detour", "seats", "traveler_count", "pickup_stop", "dropoff_stop",
    "meet_version", "detour_agreements_json", "meet_lat", "meet_lng", "meet_landmark_id",
    "alight_lat", "alight_lng", "alight_landmark_id",
)


def _changed(fields: tuple[str, ...]) -> str:
    old = ", ".join(f"OLD.{field}" for field in fields)
    new = ", ".join(f"NEW.{field}" for field in fields)
    return f"ROW({old}) IS DISTINCT FROM ROW({new})"


def _install_postgresql_tracking() -> None:
    op.execute("""
        CREATE FUNCTION yuldash_detour_observation_enroll() RETURNS trigger
        LANGUAGE plpgsql SET search_path FROM CURRENT
        AS $$
        BEGIN
            NEW.changes_tracked := TRUE;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE FUNCTION yuldash_detour_observation_mark(ride_a integer, ride_b integer) RETURNS void
        LANGUAGE sql SET search_path FROM CURRENT
        AS $$
            INSERT INTO detourgroupobservationchange (ride_id, generation, first_change_at)
            SELECT ride_id, generation, clock_timestamp() AT TIME ZONE 'UTC'
            FROM detourgroupobservation
            WHERE changes_tracked AND ride_id IN (ride_a, ride_b)
            ORDER BY ride_id
            ON CONFLICT (ride_id, generation) DO UPDATE
              SET first_change_at = LEAST(detourgroupobservationchange.first_change_at, EXCLUDED.first_change_at);
        $$;
    """)
    op.execute("""
        CREATE FUNCTION yuldash_detour_observation_ride_changed() RETURNS trigger
        LANGUAGE plpgsql SET search_path FROM CURRENT
        AS $$
        BEGIN
            PERFORM yuldash_detour_observation_mark(NEW.id, NULL);
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE FUNCTION yuldash_detour_observation_booking_changed() RETURNS trigger
        LANGUAGE plpgsql SET search_path FROM CURRENT
        AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                PERFORM yuldash_detour_observation_mark(NEW.ride_id, NULL);
                RETURN NEW;
            ELSIF TG_OP = 'DELETE' THEN
                PERFORM yuldash_detour_observation_mark(OLD.ride_id, NULL);
                RETURN OLD;
            END IF;
            PERFORM yuldash_detour_observation_mark(OLD.ride_id, NEW.ride_id);
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER detour_observation_enroll BEFORE INSERT OR UPDATE OF generation ON detourgroupobservation
        FOR EACH ROW EXECUTE FUNCTION yuldash_detour_observation_enroll();
    """)
    op.execute(f"""
        CREATE TRIGGER detour_observation_ride_update AFTER UPDATE OF {', '.join(_RIDE_FIELDS)} ON ride
        FOR EACH ROW WHEN ({_changed(_RIDE_FIELDS)}) EXECUTE FUNCTION yuldash_detour_observation_ride_changed();
    """)
    op.execute("""
        CREATE TRIGGER detour_observation_booking_insert AFTER INSERT ON booking
        FOR EACH ROW WHEN (NEW.route_detour) EXECUTE FUNCTION yuldash_detour_observation_booking_changed();
    """)
    op.execute("""
        CREATE TRIGGER detour_observation_booking_delete AFTER DELETE ON booking
        FOR EACH ROW WHEN (OLD.route_detour) EXECUTE FUNCTION yuldash_detour_observation_booking_changed();
    """)
    op.execute(f"""
        CREATE TRIGGER detour_observation_booking_update AFTER UPDATE OF {', '.join(_BOOKING_FIELDS)} ON booking
        FOR EACH ROW WHEN ((OLD.route_detour OR NEW.route_detour) AND ({_changed(_BOOKING_FIELDS)}))
        EXECUTE FUNCTION yuldash_detour_observation_booking_changed();
    """)


def upgrade() -> None:
    offline = op.get_context().as_sql
    inspector = None if offline else sa.inspect(op.get_bind())
    columns = set() if inspector is None else {column["name"] for column in inspector.get_columns(_OBSERVATION)}
    if "generation" not in columns:
        op.add_column(_OBSERVATION, sa.Column(
            "generation", sa.BigInteger(), sa.CheckConstraint("generation > 0", name="ck_detour_observation_generation"),
            server_default="1", nullable=False,
        ))
    if "changes_tracked" not in columns:
        op.add_column(_OBSERVATION, sa.Column("changes_tracked", sa.Boolean(), server_default=sa.false(),
                                              nullable=False))
    if inspector is None or not inspector.has_table(_CHANGE):
        op.create_table(
            _CHANGE,
            sa.Column("ride_id", sa.Integer(), sa.ForeignKey(f"{_OBSERVATION}.ride_id", ondelete="CASCADE"),
                      primary_key=True),
            sa.Column("generation", sa.BigInteger(), primary_key=True),
            sa.Column("first_change_at", sa.DateTime(), nullable=False),
            sa.CheckConstraint("generation > 0", name="ck_detour_observation_change_generation"),
        )
    if op.get_context().dialect.name == "postgresql":
        _install_postgresql_tracking()


def downgrade() -> None:
    if op.get_context().as_sql:
        raise RuntimeError("Refusing to remove detour tracking without checking observations")
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(
            f"LOCK TABLE ride, booking, {_OBSERVATION}, {_CHANGE} IN ACCESS EXCLUSIVE MODE NOWAIT",
        )
    elif connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"UPDATE {_OBSERVATION} SET ride_id = ride_id WHERE 0")
    if connection.exec_driver_sql(f"SELECT 1 FROM {_OBSERVATION} LIMIT 1").scalar() is not None:
        raise RuntimeError("Refusing to remove tracking from recorded detour observations")
    if connection.dialect.name == "postgresql":
        for trigger, table in (
            ("detour_observation_booking_update", "booking"), ("detour_observation_booking_delete", "booking"),
            ("detour_observation_booking_insert", "booking"), ("detour_observation_ride_update", "ride"),
            ("detour_observation_enroll", _OBSERVATION),
        ):
            op.execute(f"DROP TRIGGER {trigger} ON {table}")
        op.execute("DROP FUNCTION yuldash_detour_observation_booking_changed()")
        op.execute("DROP FUNCTION yuldash_detour_observation_ride_changed()")
        op.execute("DROP FUNCTION yuldash_detour_observation_mark(integer, integer)")
        op.execute("DROP FUNCTION yuldash_detour_observation_enroll()")
    op.drop_table(_CHANGE)
    with op.batch_alter_table(_OBSERVATION) as batch:
        batch.drop_constraint("ck_detour_observation_generation", type_="check")
        batch.drop_column("changes_tracked")
        batch.drop_column("generation")
