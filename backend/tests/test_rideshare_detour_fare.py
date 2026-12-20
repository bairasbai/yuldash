"""Check the private fare API with synthetic sealed evidence in memory."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, Header, Response
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.models import Booking, BookingStatus, Ride, User
from app.rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from app.rideshare_detour_contribution_read import read_fixed_detour_contributions_under_locks
from app.rideshare_detour_fare_models import DetourFareAgreement
from app.rideshare_detour_snapshot_models import DetourGroupSnapshot, DetourGroupSnapshotMember
from app.routers import bookings, meeting_detour_fare
from test_rideshare_detour_contribution_storage import _revision


_PATH = "/bookings/1/detour-fare"
_STOP_TIME = datetime(2026, 12, 20, 15)
_PASSAGE = {"branch_id": "test", "route_fingerprint": "a" * 64, "passage": 1}


@pytest.fixture
def fare_case(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    migration = Path(__file__).resolve().parents[1] / "alembic/versions/en_detour_fare_agreement.py"
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        _revision(migration).upgrade()
    with Session(engine) as db, db.begin():
        db.add_all(User(id=i, phone=f"test-{i}") for i in (1, 2, 3))
        db.flush()
        db.add(Ride(id=1, driver_id=1, from_city="A", to_city="B", depart_at=_STOP_TIME))
        db.flush()
        terms = {
            side: {"proposal_id": side, "proposal_version": version, "shared_branch": _PASSAGE}
            for version, side in enumerate(("pickup", "dropoff"), start=1)
        }
        db.add(Booking(
            id=1, ride_id=1, passenger_id=2, status=BookingStatus.confirmed, seats=3, price=600,
            traveler_count=2, route_detour=True, meet_version=3, detour_agreements_json=json.dumps(terms),
        ))
        db.flush()
        cutoff = _STOP_TIME - timedelta(hours=2)
        observed = cutoff - timedelta(minutes=10)
        db.add(DetourGroupSnapshot(
            ride_id=1, ride_terms_version=0, planned_depart_at=_STOP_TIME, cutoff_at=cutoff,
            captured_at=cutoff, reason="scheduled",
        ))
        db.add(DetourContributionObservation(
            id=1, ride_id=1, **_PASSAGE, ride_terms_version=0, composition_generation=1, planned_depart_at=_STOP_TIME,
            cutoff_at=cutoff, observed_at=observed, fixed_at=cutoff, fixed_reason="scheduled", policy_generation=1,
            reference_revision=0, rate_generation=1, rubles_per_km=10, road_fingerprint="b" * 64,
            graph_fingerprint="c" * 64, proof_fingerprint="d" * 64, total_rubles=50,
            member_count=1, split_available=True, confirmed_travelers=2, minimum_travelers=2,
        ))
        db.flush()
        db.add(DetourGroupSnapshotMember(
            ride_id=1, **_PASSAGE, booking_id=1, traveler_count=2, booking_meet_version=3,
            kind="pickup", proposal_version=1,
        ))
        db.add(DetourContributionObservationMember(
            observation_id=1, booking_id=1, booking_meet_version=3, traveler_count=2, cap_offer_id="j" * 24,
            maximum_rubles=50, amount_rubles=50, pickup_proposal_id="pickup", pickup_proposal_version=1,
            pickup_receipt_offer_id="p" * 24, dropoff_proposal_id="dropoff", dropoff_proposal_version=2,
            dropoff_receipt_offer_id="d" * 24,
        ))

    def session():
        with Session(engine) as db:
            yield db

    def user(x_actor: int = Header()):
        return User(id=x_actor, phone=f"test-{x_actor}")

    api = FastAPI()
    api.include_router(meeting_detour_fare.router)
    api.include_router(bookings.router)
    api.dependency_overrides.update({meeting_detour_fare.current_user: user, meeting_detour_fare.get_session: session})
    # Keep the production dialect gate enabled in production. Only this synthetic in-memory API bypasses it.
    monkeypatch.setattr(meeting_detour_fare, "fare_quote_enabled", lambda *_: True)
    with TestClient(api) as client:
        yield client, engine
    engine.dispose()


def _get(client, actor=2):
    return client.get(_PATH, headers={"x-actor": str(actor)})


def _post(client, version, actor=2, **extra):
    return client.post(_PATH, json={"version": version, **extra}, headers={"x-actor": str(actor)})


def _pay_method(client, method):
    response = client.post("/bookings/1/pay-agreement", json={"pay_method": method}, headers={"x-actor": "1"})
    assert response.status_code == 200


def test_restored_pay_method_requires_two_fresh_acceptances(fare_case):
    client, engine = fare_case
    _pay_method(client, "cash")
    first = _get(client).json()["quote"]["version"]
    _post(client, first)
    assert _post(client, first, actor=1).json()["receipt"]["current"] is True

    _pay_method(client, "sbp")
    second = _get(client).json()["quote"]["version"]
    _post(client, second)
    assert _post(client, second, actor=1).json()["receipt"]["current"] is True

    _pay_method(client, "cash")
    restored = _get(client).json()
    third = restored["quote"]["version"]
    assert len({first, second, third}) == 3
    assert restored["receipt"]["version"] == second
    assert restored["receipt"]["current"] is False
    assert restored["quote"]["passenger_accepted"] is False
    assert restored["quote"]["driver_accepted"] is False
    assert _post(client, first).status_code == 409
    _pay_method(client, "cash")
    assert _get(client).json()["quote"]["version"] == third

    pending = _post(client, third, actor=1).json()
    assert pending["quote"]["passenger_accepted"] is False
    assert pending["receipt"]["version"] == second
    assert _post(client, third).json()["receipt"]["version"] == third
    with Session(engine) as db:
        versions = db.exec(select(DetourFareAgreement).order_by(DetourFareAgreement.id)).all()
        assert [row.version for row in versions] == [first, second, third]
        assert all(row.agreed_at is not None for row in versions)


def test_fare_roles_exact_version_and_replay(fare_case):
    client, engine = fare_case
    passenger = _get(client).json()["quote"]
    assert passenger == _get(client, actor=1).json()["quote"]
    assert (passenger["unit_rubles"], passenger["paid_seats"], passenger["traveler_count"], passenger["baggage_seats"]) == (
        200, 3, 2, 1,
    )
    assert (passenger["section_rubles"], passenger["detour_rubles"], passenger["total_rubles"]) == (600, 50, 650)
    assert _get(client, actor=3).status_code == 403
    assert _post(client, passenger["version"], actor=3).status_code == 403
    assert _post(client, passenger["version"], total_rubles=1).status_code == 422
    assert _post(client, 1).status_code == 422
    assert _post(client, "stale").status_code == 409

    pending = _post(client, passenger["version"]).json()
    assert pending["receipt"] is None
    assert pending["quote"]["passenger_accepted"] is True
    assert pending["quote"]["can_accept"] is False
    assert _get(client, actor=1).json()["quote"]["can_accept"] is True
    assert _post(client, passenger["version"]).json() == pending

    with Session(engine) as db, db.begin():
        booking = db.get(Booking, 1)
        booking.pay_method = "cash"
    assert _post(client, passenger["version"], actor=1).status_code == 409
    new_quote = _get(client).json()["quote"]
    assert new_quote["passenger_accepted"] is False
    assert _post(client, new_quote["version"], actor=1).json()["quote"]["driver_accepted"] is True
    agreed = _post(client, new_quote["version"]).json()
    assert agreed["quote"] is None
    assert agreed["receipt"]["current"] is True
    assert agreed["receipt"]["pay_method"] == "cash"
    assert agreed == _post(client, new_quote["version"], actor=1).json()
    with Session(engine) as db:
        assert len(db.exec(select(DetourFareAgreement)).all()) == 2
        assert (db.get(Booking, 1).price, db.get(Booking, 1).pay_amount, db.get(Booking, 1).paid) == (600, None, False)


def test_fare_after_departure_and_boarding(fare_case):
    client, engine = fare_case
    before = _get(client).json()["quote"]
    with Session(engine) as db, db.begin():
        ride, booking = db.get(Ride, 1), db.get(Booking, 1)
        ride.actual_departed_at = _STOP_TIME
        assert read_fixed_detour_contributions_under_locks(db, ride, booking, config=settings) == []
    assert _get(client).json()["quote"] == before
    _post(client, before["version"])
    agreed = _post(client, before["version"], actor=1).json()["receipt"]
    with Session(engine) as db, db.begin():
        booking = db.get(Booking, 1)
        booking.onboard_at = _STOP_TIME
        booking.status = BookingStatus.onboard
    historical = _get(client).json()
    assert historical == {"quote": None, "receipt": agreed | {"current": False}}
    assert _post(client, before["version"]).json() == historical
    assert _post(client, "stale").status_code == 409
    with Session(engine) as db, db.begin():
        db.get(Booking, 1).status = BookingStatus.done
    assert _get(client, actor=1).json() == historical
    with Session(engine) as db:
        trip = bookings.trip_receipt(1, Response(), db.get(User, 2), db)
        assert (trip["amount"], trip["paid"]) == (600, False)
        assert trip["detour_fare_agreement"].model_dump(mode="json") == historical["receipt"]


def test_fare_can_first_appear_when_early_departure_seals_share(fare_case):
    client, engine = fare_case
    with Session(engine) as db, db.begin():
        evidence = db.get(DetourContributionObservation, 1)
        evidence.fixed_at = evidence.fixed_reason = None
    assert _get(client).json() == {"quote": None, "receipt": None}
    with Session(engine) as db, db.begin():
        evidence = db.get(DetourContributionObservation, 1)
        snapshot = db.get(DetourGroupSnapshot, 1)
        ride = db.get(Ride, 1)
        departed_at = evidence.cutoff_at - timedelta(minutes=1)
        evidence.fixed_at = snapshot.captured_at = ride.actual_departed_at = departed_at
        evidence.fixed_reason = snapshot.reason = "early_departure"
    quote = _get(client).json()["quote"]
    assert quote["detour_rubles"] == 50
    assert _post(client, quote["version"]).json()["quote"]["passenger_accepted"] is True
    with Session(engine) as db, db.begin():
        db.get(Booking, 1).status = BookingStatus.onboard
    assert _get(client).json() == {"quote": None, "receipt": None}
    assert _post(client, quote["version"], actor=1).status_code == 409


def test_fare_requires_known_section_price_but_allows_zero_detour_share(fare_case):
    client, engine = fare_case
    known_version = _get(client).json()["quote"]["version"]
    with Session(engine) as db, db.begin():
        db.get(Booking, 1).price = 0
    assert _get(client).json() == {"quote": None, "receipt": None}
    assert _post(client, known_version).status_code == 409

    with Session(engine) as db, db.begin():
        booking = db.get(Booking, 1)
        evidence = db.get(DetourContributionObservation, 1)
        member = db.get(DetourContributionObservationMember, (1, 1))
        booking.price = 600
        evidence.total_rubles = member.amount_rubles = 0
    quote = _get(client).json()["quote"]
    assert (quote["section_rubles"], quote["detour_rubles"], quote["total_rubles"]) == (600, 0, 600)
    assert _post(client, quote["version"]).json()["quote"]["passenger_accepted"] is True
    assert _post(client, quote["version"], actor=1).json()["receipt"]["total_rubles"] == 600


@pytest.mark.parametrize("change", ["shortfall", "manual_amount", "incomplete", "composition"])
def test_fare_rejects_ambiguous_or_unsupported_amounts(fare_case, change):
    client, engine = fare_case
    with Session(engine) as db, db.begin():
        booking = db.get(Booking, 1)
        if change == "shortfall":
            db.get(DetourContributionObservation, 1).minimum_travelers = 3
        elif change == "manual_amount":
            booking.pay_amount = 500
        elif change == "incomplete":
            terms = json.loads(booking.detour_agreements_json)
            terms["dropoff"]["shared_branch"]["passage"] = 2
            booking.detour_agreements_json = json.dumps(terms)
        else:
            booking.traveler_count = 1
    assert _get(client).json() == {"quote": None, "receipt": None}
