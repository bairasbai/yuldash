from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlmodel import Session, select

from app.command_fingerprint import KEY_PREFIX
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, DriverProfile, Ride, RideStatus, User, UserRole
from app.rideshare_codriver_models import RideCodriverInvitation
from app.timeutil import utcnow
from test_rideshare_pilot_corridors import FIRST, KUSEEVO, SIBAY
from test_segment_seats import _pax


def accepted_ride(owner: dict, codriver: dict, departure):
    with Session(engine) as session:
        ride = Ride(driver_id=owner["id"], from_city="Акъяр", to_city="Сибай", depart_at=departure,
                    price=400, seats_total=3, seats_left=3)
        session.add(ride)
        session.flush()
        ride_id = ride.id
        session.add(RideCodriverInvitation(id=uuid4().hex, ride_id=ride_id, invitee_id=codriver["id"],
                                          status="accepted", expires_at=departure))
        session.commit()
    return ride_id


def test_active_codriver_commitment_blocks_new_publication_and_preserves_replay(client, user_factory):
    owner = _pax(user_factory, "Владелец рейса", role=UserRole.driver)
    codriver = _pax(user_factory, "Второй водитель", role=UserRole.driver)
    initial = utcnow().replace(microsecond=0) + timedelta(hours=6)
    body = {"from_city": "Сибай", "to_city": "Акъяр", "depart_at": initial.isoformat() + "Z",
            "price": 400, "seats_total": 3}
    first = client.post("/rides", headers=codriver["auth"], json=body)
    assert first.status_code == 200, first.text

    ride_id = accepted_ride(owner, codriver, initial + timedelta(hours=1))

    replay = client.post("/rides", headers=codriver["auth"], json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first.json()["id"]

    new_ride = {**body, "depart_at": (initial + timedelta(days=1)).isoformat() + "Z"}
    headers = {**codriver["auth"], "Idempotency-Key": KEY_PREFIX + uuid4().hex}
    conflict = client.post("/rides/commands/v1", headers=headers, json=new_ride)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "codriver_schedule_unconfirmed"

    with Session(engine) as session:
        other = session.get(Ride, ride_id)
        other.status = RideStatus.done
        session.commit()

    refused_replay = client.post("/rides/commands/v1", headers=headers, json=new_ride)
    assert refused_replay.status_code == 409, refused_replay.text
    assert refused_replay.json()["detail"]["code"] == "codriver_schedule_unconfirmed"
    headers["Idempotency-Key"] = KEY_PREFIX + uuid4().hex
    permitted = client.post("/rides/commands/v1", headers=headers, json=new_ride)
    assert permitted.status_code == 200, permitted.text


def test_active_codriver_commitment_blocks_a_held_seat_but_allows_an_unheld_request(client, user_factory, monkeypatch):
    owner = _pax(user_factory, "Владелец рейса", role=UserRole.driver)
    codriver = _pax(user_factory, "Второй водитель", role=UserRole.driver)
    other_driver = _pax(user_factory, "Водитель для пассажира", role=UserRole.driver)
    initial = utcnow().replace(microsecond=0) + timedelta(hours=6)
    codriven = accepted_ride(owner, codriver, initial)

    body = {"from_city": "Сибай", "to_city": "Акъяр", "depart_at": (initial + timedelta(hours=1)).isoformat() + "Z",
            "price": 400, "seats_total": 3}
    publication = client.post("/rides", headers=other_driver["auth"], json=body)
    assert publication.status_code == 200, publication.text
    ride_id = publication.json()["id"]
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    blocked = client.post("/bookings", headers=codriver["auth"], json={"ride_id": ride_id})
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "codriver_schedule_unconfirmed"

    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    requested = client.post("/bookings", headers=codriver["auth"], json={"ride_id": ride_id, "large_baggage": True})
    assert requested.status_code == 200, requested.text
    booking_id = requested.json()["id"]
    rejected = client.post(f"/bookings/{booking_id}/confirm", headers=other_driver["auth"])
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"]["code"] == "codriver_schedule_unconfirmed"

    with Session(engine) as session:
        assert session.get(Booking, booking_id).status == BookingStatus.pending
        assert session.get(Ride, ride_id).seats_left == 3
        session.get(Ride, codriven).status = RideStatus.done
        session.commit()

    confirmed = client.post(f"/bookings/{booking_id}/confirm", headers=other_driver["auth"])
    assert confirmed.status_code == 200, confirmed.text
    with Session(engine) as session:
        assert session.get(Booking, booking_id).status == BookingStatus.confirmed
        assert session.get(Ride, ride_id).seats_left == 2


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL user lock")
def test_busy_commitment_lock_allows_exact_retry(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    driver = _pax(user_factory, "Водитель для повтора", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир для повтора")
    departure = utcnow().replace(microsecond=0) + timedelta(hours=4)
    publication = client.post("/rides", headers=driver["auth"], json={
        "from_city": "Сибай", "to_city": "Акъяр", "depart_at": departure.isoformat() + "Z",
        "price": 400, "seats_total": 3,
    })
    assert publication.status_code == 200, publication.text
    ride_id = publication.json()["id"]
    headers = {**passenger["auth"], "Idempotency-Key": KEY_PREFIX + uuid4().hex}
    body = {"ride_id": ride_id}

    with ThreadPoolExecutor(max_workers=1) as worker:
        with Session(engine) as held:
            held.exec(select(User.id).where(User.id == passenger["id"]).with_for_update()).one()
            blocked = worker.submit(client.post, "/bookings/commands/v1", headers=headers, json=body).result(timeout=8)
            assert blocked.status_code == 503, blocked.text
            assert blocked.json()["detail"]["code"] == "codriver_schedule_retry"
            assert held.get(Ride, ride_id).seats_left == 3

    retry = client.post("/bookings/commands/v1", headers=headers, json=body)
    assert retry.status_code == 200, retry.text
    with Session(engine) as session:
        assert len(session.exec(select(Booking).where(Booking.ride_id == ride_id)).all()) == 1
        assert session.get(Ride, ride_id).seats_left == 2


def test_accepted_codriver_requires_explicit_consent_and_an_open_direction(client, user_factory, monkeypatch):
    owner = _pax(user_factory, "Владелец рейса с участником", role=UserRole.driver)
    codriver = _pax(user_factory, "Второй водитель", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир рейса с участником")
    ride_id = accepted_ride(owner, codriver, utcnow() + timedelta(hours=6))
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        ride.from_city = SIBAY
        ride.to_city = KUSEEVO
        ride.terms_version = 2
        session.add_all(DriverProfile(user_id=member["id"], docs_status="verified") for member in (owner, codriver))
        session.commit()

    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    monkeypatch.setattr(settings, "rideshare_pilot_stop_order", FIRST)
    monkeypatch.setattr(settings, "rideshare_codriver_enabled", False)
    monkeypatch.setattr(settings, "rideshare_codriver_allowed_routes", {(SIBAY, KUSEEVO)})
    base = {"ride_id": ride_id, "expected_codriver_version": 2}
    closed = client.post("/bookings", headers=passenger["auth"], json=base)
    assert closed.status_code == 403, closed.text
    assert closed.json()["detail"]["code"] == "codriver_booking_unavailable"

    monkeypatch.setattr(settings, "rideshare_codriver_enabled", True)
    monkeypatch.setattr(settings, "rideshare_codriver_allowed_routes", {(KUSEEVO, SIBAY)})
    wrong_direction = client.post("/bookings", headers=passenger["auth"], json=base)
    assert wrong_direction.status_code == 403, wrong_direction.text

    monkeypatch.setattr(settings, "rideshare_codriver_allowed_routes", {(SIBAY, KUSEEVO)})
    for version in ({}, {"expected_codriver_version": 1}):
        refused = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, **version})
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "codriver_confirmation_required"
    with Session(engine) as session:
        assert session.get(Ride, ride_id).seats_left == 3
        assert not session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all()

    headers = {**passenger["auth"], "Idempotency-Key": KEY_PREFIX + uuid4().hex}
    agreed = client.post("/bookings/commands/v1", headers=headers, json=base)
    assert agreed.status_code == 200, agreed.text
    monkeypatch.setattr(settings, "rideshare_codriver_enabled", False)
    replay = client.post("/bookings/commands/v1", headers=headers, json=base)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == agreed.json()["id"]
    with Session(engine) as session:
        assert len(session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all()) == 1
        assert session.get(Ride, ride_id).seats_left == 2


def test_migration_keeps_consent_when_rollback_would_delete_it():
    revisions = ScriptDirectory.from_config(Config("alembic.ini"))
    migration = revisions.get_revision("ec_ride_codriver_invitations").module
    assert migration.down_revision == "eb_route_watch_one_shot"
    head = revisions.get_current_head()
    assert head is not None
    assert any(item.revision == migration.revision for item in revisions.iterate_revisions(head, "base"))

    temporary = sa.create_engine("sqlite://")
    with temporary.begin() as connection:
        connection.execute(sa.text('CREATE TABLE "user" (id INTEGER PRIMARY KEY)'))
        connection.execute(sa.text("CREATE TABLE ride (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text('INSERT INTO "user" (id) VALUES (2)'))
        connection.execute(sa.text("INSERT INTO ride (id) VALUES (1)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            columns = {column["name"] for column in sa.inspect(connection).get_columns("ridecodriverinvitation")}
            assert columns == {"id", "ride_id", "invitee_id", "status", "created_at", "expires_at"}
            connection.execute(sa.text(
                "INSERT INTO ridecodriverinvitation (id, ride_id, invitee_id, status, created_at, expires_at) "
                "VALUES ('synthetic', 1, 2, 'accepted', '2030-01-01', '2030-01-02')"
            ))
            with pytest.raises(RuntimeError, match="Preserve co-driver invitations"):
                migration.downgrade()
        assert connection.execute(sa.text("SELECT count(*) FROM ridecodriverinvitation")).scalar_one() == 1
    temporary.dispose()
