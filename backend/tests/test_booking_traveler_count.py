"""Explicit traveler counts in direct passenger bookings."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlmodel import Session

from app.config import settings
from app.db import engine
from app.meeting_points import booking_public_dto
from app.models import Booking, Ride, RideCategory, UserRole
from app.routers.bookings import BookIn
from test_flows import _publish
from test_manual_ride_booking import _noon_tomorrow


FLAG = "rideshare_booking_traveler_count_enabled"
PARTY = {"traveler_count": 1, "baggage_seats": 1, "large_baggage": True}
UNKNOWN = {"traveler_count": None, "baggage_seats": None}


@pytest.fixture
def trip(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, FLAG, True)
    driver = user_factory("Водитель состава брони", role=UserRole.driver)
    passenger = user_factory("Пассажир состава брони")
    ride = _publish(client, driver, seats=3, price=500, depart_at=_noon_tomorrow())
    return driver, passenger, ride["id"]


def _key(actor):
    return {**actor["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}


def _party(payload):
    return {key: payload[key] for key in UNKNOWN}


def _left(client, rid):
    return client.get(f"/rides/{rid}").json()["seats_left"]


@pytest.mark.parametrize("payload", [
    {"traveler_count": True}, {"traveler_count": "1"}, {"traveler_count": 1.0}, {"traveler_count": 0},
    {"traveler_count": 3}, {"traveler_count": 1}, {"baggage_seats": 0},
    {"traveler_count": 1, "baggage_seats": 1},
    {"traveler_count": 1, "baggage_seats": 2, "large_baggage": True},
    {"traveler_count": 1, "baggage_seats": -1, "large_baggage": True},
    {"traveler_count": 1, "baggage_seats": True, "large_baggage": True},
    {"traveler_count": 1, "baggage_seats": "1", "large_baggage": True},
    {"traveler_count": 1, "baggage_seats": 1.0, "large_baggage": True},
])
def test_direct_booking_requires_an_explicit_valid_composition(payload):
    with pytest.raises(ValidationError):
        BookIn(ride_id=1, seats=2, **payload)


def test_ride_details_advertise_traveler_count_only_with_supported_policy(client, trip, monkeypatch):
    _, _, ride_id = trip
    assert client.get(f"/rides/{ride_id}").json()["traveler_count_available"] is True

    monkeypatch.setattr(settings, FLAG, False)
    assert client.get(f"/rides/{ride_id}").json()["traveler_count_available"] is False
    assert "traveler_count" not in client.get("/bookings/capabilities").json()

    monkeypatch.setattr(settings, FLAG, True)
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    assert client.get(f"/rides/{ride_id}").json()["traveler_count_available"] is False
    assert "traveler_count" not in client.get("/bookings/capabilities").json()


@pytest.mark.parametrize("keyed", [False, True])
def test_known_composition_is_saved_on_auto_confirmation_without_changing_price_or_capacity(client, trip, keyed):
    driver, passenger, rid = trip
    assert client.get("/bookings/capabilities").json()["traveler_count"] is True
    path = "/bookings/commands/v1" if keyed else "/bookings"
    headers = _key(passenger) if keyed else passenger["auth"]
    payload = {"ride_id": rid, "seats": 2, "traveler_count": 2}

    created = client.post(path, headers=headers, json=payload)

    assert created.status_code == 200, created.text
    data = created.json()
    assert _party(data) == {"traveler_count": 2, "baggage_seats": 0}
    assert data["status"] == "confirmed"
    assert data["seats"] == 2 and data["price"] == data["pay_amount"] == 1000
    assert _left(client, rid) == 1
    with Session(engine) as session:
        booking = session.get(Booking, data["id"])
        assert booking.traveler_count == 2
        assert "traveler_count" not in booking.model_dump()
    for actor in (driver, passenger):
        details = client.get(f"/bookings/{data['id']}/details", headers=actor["auth"])
        assert details.status_code == 200, details.text
        assert _party(details.json()) == _party(data)
    queue = client.get("/driver/bookings", headers=driver["auth"]).json()
    assert _party(next(row for row in queue if row["booking_id"] == data["id"])) == _party(data)
    mine = client.get("/bookings/mine", headers=passenger["auth"]).json()
    assert _party(next(row for row in mine if row["id"] == data["id"])) == _party(data)
    assert client.post(path, headers=headers, json=payload).json()["id"] == data["id"]
    assert _left(client, rid) == 1


@pytest.mark.parametrize("assisted", [False, True])
def test_explicit_baggage_stays_unreserved_until_manual_confirmation(client, trip, monkeypatch, assisted):
    driver, passenger, rid = trip
    monkeypatch.setattr(settings, "rideshare_boarding_assistance_enabled", assisted)
    payload = {"ride_id": rid, "seats": 2, **PARTY}
    if assisted:
        path = "/bookings/with-boarding-assistance/commands/v1"
        payload["boarding_assistance"] = True
    else:
        path = "/bookings/commands/v1"

    pending = client.post(path, headers=_key(passenger), json=payload)

    assert pending.status_code == 200, pending.text
    data = pending.json()
    assert data["status"] == "pending" and data["manual_request_expires_at"]
    assert _party(data) == {"traveler_count": 1, "baggage_seats": 1}
    assert data["seats"] == 2 and data["price"] == 1000 and _left(client, rid) == 3
    bid = data["id"]
    queue = client.get("/driver/bookings", headers=driver["auth"]).json()
    assert _party(next(row for row in queue if row["booking_id"] == bid)) == _party(data)
    if assisted:
        confirmed = client.post(
            f"/bookings/{bid}/commands/v1/confirm-boarding-assistance", headers=_key(driver),
            json={"boarding_assistance_seen": True},
        )
    else:
        confirmed = client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert _party(confirmed.json()) == _party(data)
    assert confirmed.json()["price"] == 1000 and _left(client, rid) == 1


@pytest.mark.parametrize("assisted", [False, True])
def test_versioned_composition_paths_replay_exactly_with_flag_off(client, trip, user_factory, monkeypatch, assisted):
    _, passenger, ride_id = trip
    other = user_factory("Пассажир без принятой команды")
    monkeypatch.setattr(settings, "rideshare_boarding_assistance_enabled", assisted)
    path = "/bookings/with-boarding-assistance-and-traveler-count/commands/v1" if assisted else (
        "/bookings/with-traveler-count/commands/v1"
    )
    headers = _key(passenger)
    payload = {"ride_id": ride_id, "seats": 2, **PARTY}
    if assisted:
        payload["boarding_assistance"] = True

    missing_count = {key: value for key, value in payload.items() if key not in PARTY}
    assert client.post(path, headers=headers, json=missing_count).status_code == 422
    refused_other_traveler = client.post(path, headers=headers, json={**payload, "traveler_name": "Тест"})
    assert refused_other_traveler.status_code == 422
    if assisted:
        assert client.post(
            path, headers=headers, json={key: value for key, value in payload.items() if key != "boarding_assistance"}
        ).status_code == 422
    else:
        assert client.post(path, headers=headers, json={**payload, "boarding_assistance": True}).status_code == 422

    created = client.post(path, headers=headers, json=payload)
    assert created.status_code == 200, created.text
    assert _party(created.json()) == _party(payload)
    monkeypatch.setattr(settings, FLAG, False)
    replayed = client.post(path, headers=headers, json=payload)
    assert replayed.status_code == 200 and replayed.json()["id"] == created.json()["id"]
    new = client.post(path, headers=_key(other), json=payload)
    assert new.status_code == 409 and new.json()["detail"]["code"] == "booking_traveler_count_unavailable"
    assert _left(client, ride_id) == 3


def test_unknown_composition_remains_null_and_a_new_repeat_cannot_rewrite_it(client, trip):
    driver, passenger, rid = trip
    body = {"ride_id": rid, "seats": 2}
    first = client.post("/bookings", headers=passenger["auth"], json=body)
    assert first.status_code == 200, first.text
    assert _party(first.json()) == UNKNOWN
    bid = first.json()["id"]
    assert _party(client.get(f"/bookings/{bid}/details", headers=driver["auth"]).json()) == UNKNOWN
    assert _party(client.post("/bookings", headers=passenger["auth"], json={**body, **UNKNOWN}).json()) == UNKNOWN

    conflict = client.post("/bookings", headers=passenger["auth"], json={**body, "traveler_count": 2})

    assert conflict.status_code == 409 and conflict.json()["detail"]["booking_id"] == bid
    assert _left(client, rid) == 1
    with Session(engine) as session:
        assert session.get(Booking, bid).traveler_count is None


@pytest.mark.parametrize("keyed", [False, True])
def test_switch_off_rejects_new_composition_but_preserves_existing_recovery(client, trip, user_factory, monkeypatch, keyed):
    _, passenger, rid = trip
    another = user_factory("Другой пассажир состава")
    payload = {"ride_id": rid, "seats": 2, **PARTY}
    path = "/bookings/commands/v1" if keyed else "/bookings"
    headers = _key(passenger) if keyed else passenger["auth"]
    created = client.post(path, headers=headers, json=payload)
    assert created.status_code == 200, created.text
    bid = created.json()["id"]

    monkeypatch.setattr(settings, FLAG, False)
    assert "traveler_count" not in client.get("/bookings/capabilities").json()
    assert client.post(path, headers=headers, json=payload).json()["id"] == bid
    legacy = client.post("/bookings", headers=passenger["auth"], json={"ride_id": rid, "seats": 2, **UNKNOWN})
    assert _party(legacy.json()) == {"traveler_count": 1, "baggage_seats": 1}
    if keyed:
        assert client.post(path, headers=_key(passenger), json=payload).json()["id"] == bid
        changed_key = client.post(path, headers=_key(passenger), json={"ride_id": rid, "seats": 2, "traveler_count": 2})
        assert changed_key.status_code == 409 and changed_key.json()["detail"]["booking_id"] == bid
    changed = client.post(path, headers=headers, json={"ride_id": rid, "seats": 2, "traveler_count": 2})
    assert changed.status_code == 409, changed.text
    rejected = client.post("/bookings", headers=another["auth"], json={"ride_id": rid, "traveler_count": 1})
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"]["code"] == "booking_traveler_count_unavailable"
    assert _left(client, rid) == 3


def test_capability_and_writes_require_the_current_passenger_policy(client, trip, monkeypatch):
    _, passenger, rid = trip
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    assert "traveler_count" not in client.get("/bookings/capabilities").json()
    response = client.post("/bookings", headers=passenger["auth"], json={"ride_id": rid, "traveler_count": 1})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "booking_traveler_count_unavailable"
    assert _left(client, rid) == 3


def test_party_is_visible_only_to_booking_participants(client, trip, user_factory):
    _, passenger, rid = trip
    outsider = user_factory("Посторонний к составу брони")
    response = client.post("/bookings", headers=passenger["auth"], json={"ride_id": rid, "traveler_count": 1})
    assert response.status_code == 200, response.text
    bid = response.json()["id"]
    assert client.get(f"/bookings/{bid}/details", headers=outsider["auth"]).status_code == 403
    assert client.get("/driver/bookings", headers=outsider["auth"]).json() == []
    assert "traveler_count" not in client.get(f"/rides/{rid}").json()
    with Session(engine) as session:
        dto = booking_public_dto(session, session.get(Booking, bid), session.get(Ride, rid), outsider["id"])
        assert dto.get("traveler_count") is None and dto.get("baggage_seats") is None


@pytest.mark.parametrize("category", [RideCategory.parcel, RideCategory.cargo])
def test_delivery_categories_refuse_the_new_fields_but_keep_legacy_booking(client, trip, category):
    _, passenger, rid = trip
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        ride.category = category
        session.add(ride)
        session.commit()

    requested = client.post("/bookings", headers=passenger["auth"], json={"ride_id": rid, "traveler_count": 1})

    assert requested.status_code == 409, requested.text
    assert requested.json()["detail"]["code"] == "booking_traveler_count_unavailable"
    assert _left(client, rid) == 3
    legacy = client.post("/bookings", headers=passenger["auth"], json={"ride_id": rid, **UNKNOWN})
    assert legacy.status_code == 200, legacy.text
    assert _party(legacy.json()) == UNKNOWN
