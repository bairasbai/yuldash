"""Storage and retention for private detour fallback choices on synthetic SQLite."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlmodel import Session, SQLModel, create_engine

from app import cleanup, visibility
from app.models import Booking, BookingStatus, Incident, Report, Ride, SosEvent, User


HISTORY = '{"pickup":{"version":1,"choice":"original_route"}}'
NOW = datetime(2026, 12, 9, 8, 0, 0, 123456)


@pytest.fixture
def database():
    engine = create_engine("sqlite:///:memory:")
    try:
        yield engine
    finally:
        engine.dispose()


def test_fallback_history_migration_adds_empty_history_to_existing_bookings(database):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    revision = script.get_revision("ds_detour_fallback_offer")
    assert revision.down_revision == "dr_detour_route_lock"
    migration = revision.module
    column = "detour_fallback_offers_json"
    with database.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        connection.exec_driver_sql("CREATE TABLE booking (id INTEGER PRIMARY KEY, detour_agreements_json TEXT)")
        connection.exec_driver_sql("INSERT INTO booking VALUES (1, 'existing consent')")
        migration.upgrade()
        migration.upgrade()  # The initial revision can already have today's model on a fresh database.
        assert not next(item for item in inspect(connection).get_columns("booking")
                        if item["name"] == column)["nullable"]
        connection.exec_driver_sql("INSERT INTO booking (id, detour_agreements_json) VALUES (2, 'new consent')")
        assert connection.exec_driver_sql(
            f"SELECT id, detour_agreements_json, {column} FROM booking ORDER BY id"
        ).all() == [(1, "existing consent", ""), (2, "new consent", "")]
        connection.execute(text(f"UPDATE booking SET {column} = :history WHERE id = 2"), {"history": HISTORY})
        with pytest.raises(RuntimeError, match="Refusing to discard rideshare detour fallback history"):
            migration.downgrade()
        assert connection.exec_driver_sql(f"SELECT {column} FROM booking WHERE id = 2").scalar_one() == HISTORY


@pytest.fixture
def ride_and_booking(database, monkeypatch):
    SQLModel.metadata.create_all(database)
    monkeypatch.setattr(cleanup, "engine", database)
    monkeypatch.setattr(cleanup, "DRY", False)
    monkeypatch.setattr(cleanup.settings, "meeting_point_keep_days", 30)
    monkeypatch.setattr(cleanup.settings, "chat_after_trip_hours", 48)
    with Session(database) as session:
        driver = User(phone="+12025550127")
        passenger = User(phone="+12025550128")
        session.add_all([driver, passenger])
        session.flush()
        ride = Ride(driver_id=driver.id, from_city="Сибай", to_city="Акъяр", depart_at=NOW - timedelta(days=31))
        session.add(ride)
        session.flush()
        booking = Booking(ride_id=ride.id, passenger_id=passenger.id, status=BookingStatus.done,
                          confirmed_at=ride.depart_at, detour_fallback_offers_json=HISTORY)
        session.add(booking)
        session.commit()
        yield session, ride, booking


@pytest.mark.parametrize("status", [BookingStatus.confirmed, BookingStatus.onboard])
def test_fallback_history_survives_active_booking(ride_and_booking, status):
    session, _, booking = ride_and_booking
    booking.status = status
    session.commit()
    assert cleanup.scrub_meeting_points(NOW) == 0
    session.refresh(booking)
    assert booking.detour_fallback_offers_json == HISTORY


@pytest.mark.parametrize(("case", "open_status", "closed_status"), [
    (SosEvent, "open", "handled"),
    (Incident, "under_review", "resolved"),
    (Report, "new", "resolved"),
    (Report, "reviewing", "rejected"),
])
def test_fallback_history_survives_open_case_until_it_closes(ride_and_booking, case, open_status, closed_status):
    session, _, booking = ride_and_booking
    extras = {
        SosEvent: {"user_id": booking.passenger_id},
        Incident: {"type": "other"},
        Report: {"reporter_id": booking.passenger_id},
    }
    record = case(booking_id=booking.id, status=open_status, **extras[case])
    session.add(record)
    session.commit()
    assert cleanup.scrub_meeting_points(NOW) == 0
    session.refresh(booking)
    assert booking.detour_fallback_offers_json == HISTORY

    record.status = closed_status
    session.commit()
    assert cleanup.scrub_meeting_points(NOW) == 1
    session.refresh(booking)
    assert booking.detour_fallback_offers_json == ""


@pytest.mark.parametrize("end", ["lost_item", "transit_cancel", "ordinary_contacts"])
def test_fallback_history_outlives_legacy_point_fields_while_contacts_are_open(ride_and_booking, end, monkeypatch):
    session, ride, booking = ride_and_booking
    if end == "lost_item":
        booking.lost_item_until = NOW
    elif end == "transit_cancel":
        booking.status = BookingStatus.cancelled
        booking.cancelled_by = ride.driver_id
        booking.cancelled_at = NOW - timedelta(hours=cleanup.settings.chat_after_trip_hours)
        booking.onboard_at = ride.depart_at
    else:
        monkeypatch.setattr(cleanup.settings, "chat_after_trip_hours", 31 * 24)
    booking.meet_lat = 51.0
    booking.detour_agreements_json = '{"pickup":{"version":1}}'
    session.commit()
    contacts_open = visibility.transit_cancel_car_open(booking, NOW) if end == "transit_cancel" else (
        visibility.booking_contacts_open(booking, ride, NOW)
    )
    assert contacts_open

    assert cleanup.scrub_meeting_points(NOW) == 1
    session.refresh(booking)
    assert booking.meet_lat is None
    assert booking.detour_agreements_json == ""
    assert booking.detour_fallback_offers_json == HISTORY
    assert cleanup.scrub_meeting_points(NOW) == 0

    assert cleanup.scrub_meeting_points(NOW + timedelta(microseconds=1)) == 1
    session.refresh(booking)
    assert booking.detour_fallback_offers_json == ""
    assert cleanup.scrub_meeting_points(NOW + timedelta(microseconds=1)) == 0


def test_fallback_history_without_confirmation_is_scrubbed_on_next_cleanup(ride_and_booking, monkeypatch):
    session, ride, booking = ride_and_booking
    ride.depart_at = NOW + timedelta(days=1)
    booking.status = BookingStatus.cancelled
    booking.confirmed_at = None
    session.commit()
    assert "detour_fallback_offers_json" not in booking.model_dump()

    monkeypatch.setattr(cleanup, "DRY", True)
    assert cleanup.scrub_meeting_points(NOW) == 1
    session.refresh(booking)
    assert booking.detour_fallback_offers_json == HISTORY

    monkeypatch.setattr(cleanup, "DRY", False)
    assert cleanup.scrub_meeting_points(NOW) == 1
    session.refresh(booking)
    assert booking.detour_fallback_offers_json == ""
