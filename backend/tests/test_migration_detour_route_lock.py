from alembic import command
from sqlalchemy import inspect
from sqlmodel import Session, create_engine
import pytest

from app.models import Ride, User
from app.timeutil import utcnow
from test_migrations_match_the_models import _config


PREVIOUS = "dq_rideshare_boarding_help"
CURRENT = "dr_detour_route_lock"
COLUMN = "detour_requests_closed_at"


def test_route_lock_migration_preserves_old_trip_and_cannot_reopen_a_closed_trip(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'legacy.sqlite').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    database = create_engine(url)
    cfg = _config(url)
    departure = utcnow()
    try:
        command.upgrade(cfg, CURRENT)
        with Session(database) as session:
            driver = User(phone="+12025550127")
            session.add(driver)
            session.flush()
            ride = Ride(driver_id=driver.id, from_city="Сибай", to_city="Акъяр", depart_at=departure)
            session.add(ride)
            session.flush()
            ride_id = ride.id
            session.commit()

        # The initial revision uses today's models. Remove the new column
        # to exercise the upgrade from the actual former schema.
        command.downgrade(cfg, PREVIOUS)
        assert COLUMN not in {column["name"] for column in inspect(database).get_columns("ride")}
        command.upgrade(cfg, CURRENT)
        column = next(column for column in inspect(database).get_columns("ride") if column["name"] == COLUMN)
        assert column["nullable"] and column["default"] is None
        with Session(database) as session:
            ride = session.get(Ride, ride_id)
            assert (ride.depart_at, ride.detour_requests_closed_at) == (departure, None)
            stamp = utcnow()
            ride.detour_requests_closed_at = stamp
            session.commit()
        with pytest.raises(RuntimeError, match="Refusing to remove recorded detour request closures"):
            command.downgrade(cfg, PREVIOUS)
        with Session(database) as session:
            assert session.get(Ride, ride_id).detour_requests_closed_at == stamp
    finally:
        database.dispose()
