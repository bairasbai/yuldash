import json
from datetime import timedelta, timezone

import pytest
from sqlalchemy import event
from sqlmodel import Session

from app.config import settings
from app.db import engine
from app.models import Block, Ride, RideCategory, RideStatus, SafetyProfile, Trust, UserRole
from app.timeutil import utcnow


CAPABILITY = "/rides/roadway-pin/capabilities"
ORIGIN = "Начало синтетики"
MIDDLE = "Середина синтетики"
END = "Конец синтетики"
PIN = {"role": "pickup", "latitude": 54.127654, "longitude": 55.987654}


def _anchor(point_id, name_ru, name_ba, mark_m, minutes):
    return {
        "id": point_id, "ride_name": name_ru, "name_ru": name_ru, "name_ba": name_ba,
        "mark_m": mark_m, "minutes_from_departure": minutes,
    }


def _stop(point_id, name_ru, name_ba, latitude, mark_m, minutes, role):
    return {
        "id": point_id, "name_ru": name_ru, "name_ba": name_ba, "latitude": latitude, "longitude": 55.9,
        "mark_m": mark_m, "minutes_from_departure": minutes, "allowed_roles": [role],
    }


@pytest.fixture
def catalog(monkeypatch):
    data = {
        "version": "synthetic",
        "directions": [{
            "anchors": [
                _anchor("origin", ORIGIN, "Һынау башы", 0, 0),
                _anchor("middle", MIDDLE, "Һынау уртаһы", 10000, 20),
                _anchor("end", END, "Һынау аҙағы", 30000, 40),
            ],
            "stops": [
                _stop("west", "Карман", "Кеҫә", 54.1, 2600, 5, "pickup"),
                _stop("too_far", "Дальний карман", "Алыҫ кеҫә", 54.12, 4000, 10, "pickup"),
                _stop("east", "Остановка", "Туҡталыш", 54.2, 22100, 32, "dropoff"),
                _stop("unverified", "Запасная остановка", "Запас туҡталыш", 54.23, 25500, 36, "dropoff"),
            ],
            "measurements": [
                {"pickup_id": "west", "dropoff_id": "east", "extra_m": "1000"},
                {"pickup_id": "origin", "dropoff_id": "east", "extra_m": "999.999"},
                {"pickup_id": "too_far", "dropoff_id": "east", "extra_m": "1000.001"},
            ],
        }],
    }
    monkeypatch.setattr(settings, "rideshare_roadway_pin_preview_enabled", True)
    monkeypatch.setattr(settings, "rideshare_roadway_pin_catalog", json.dumps(data, ensure_ascii=False))
    return data


@pytest.fixture
def ride_scene(user_factory):
    passenger = user_factory("Synthetic passenger")
    driver = user_factory("Synthetic driver", role=UserRole.driver, taxi_approved=False)
    depart_at = utcnow().replace(second=0, microsecond=0) + timedelta(days=1)
    with Session(engine) as session:
        ride = Ride(
            driver_id=driver["id"], from_city=ORIGIN, to_city=END, waypoints=MIDDLE,
            depart_at=depart_at, price=500, stop_prices_json="[100]", stop_boarding_minutes_json="[20]",
            pickup="private-pickup", pickup_lat=53.009876, pickup_lng=56.001234,
            comment="private-ride-comment", terms_version=8,
        )
        session.add(ride)
        session.commit()
        return ride.id, passenger, driver, depart_at


def _lookup(client, scene, body=PIN):
    ride_id, user, _, _ = scene
    return client.post(f"/api/v1/rides/{ride_id}/roadway-pin/lookup", headers=user["auth"], json=body)


def _quote(client, scene, catalog_version, **overrides):
    ride_id, user, _, _ = scene
    body = {
        "catalog_version": catalog_version, "ride_terms_version": 8,
        "pickup_id": "west", "dropoff_id": "east", **overrides,
    }
    return client.post(f"/api/v1/rides/{ride_id}/roadway-pin/quote", headers=user["auth"], json=body)


def _error(response, status, code=None):
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert detail["ru"] and detail["ba"]
    assert detail.get("code") == code
    return detail


def _published_time(when):
    return when.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def test_roadway_lookup_and_quote_price_use_current_driver_contributions(client, ride_scene, catalog):
    assert client.get(CAPABILITY).json() == {"preview": True}
    _, _, _, departure = ride_scene
    pickup_lookup = _lookup(client, ride_scene)
    assert pickup_lookup.status_code == 200, pickup_lookup.text
    assert pickup_lookup.headers["cache-control"] == "private, no-store"
    lookup = pickup_lookup.json()
    assert lookup["ride_terms_version"] == 8
    assert [point["id"] for point in lookup["anchors"]] == ["origin", "middle", "end"]
    assert [point["scheduled_at"] for point in lookup["anchors"]] == [
        _published_time(departure), _published_time(departure + timedelta(minutes=20)), None,
    ]
    assert lookup["stops"] == [{
        "id": "west", "kind": "roadway_stop", "name_ru": "Карман", "name_ba": "Кеҫә",
        "latitude": 54.1, "longitude": 55.9, "scheduled_at": _published_time(departure + timedelta(minutes=5)),
    }]
    dropoff_lookup = _lookup(client, ride_scene, {**PIN, "role": "dropoff"})
    assert [point["id"] for point in dropoff_lookup.json()["stops"]] == ["east"]
    assert lookup["catalog_version"] == dropoff_lookup.json()["catalog_version"]
    priced = _quote(client, ride_scene, lookup["catalog_version"])
    assert priced.status_code == 200, priced.text
    assert priced.headers["cache-control"] == "private, no-store"
    quote = priced.json()
    assert quote["catalog_version"] == lookup["catalog_version"]
    assert quote["ride_terms_version"] == 8
    # 3/10 of 100 through the west point, 100 + 12/20 of 400 through the east point.
    assert quote["price_rub"] == 310 and type(quote["price_rub"]) is int
    assert quote["surcharge_rub"] == 0 and quote["extra_m"] == "1000"
    assert quote["pickup"] == lookup["stops"][0]
    assert quote["dropoff"] == dropoff_lookup.json()["stops"][0]
    assert quote["capacity_from"] == lookup["anchors"][0]
    assert quote["capacity_to"] == lookup["anchors"][-1]
    for literal in ("private-pickup", "private-ride-comment", "53.009876", "56.001234", "54.127654", "55.987654"):
        assert literal not in pickup_lookup.text and literal not in priced.text


def test_quote_returns_available_seats_for_the_covered_legs(client, ride_scene, catalog, monkeypatch):
    ride_id, _, _, _ = ride_scene
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        ride.seats_left = 1
        ride.leg_free = "1,3"
        session.add(ride)
        session.commit()
    catalog["directions"][0]["measurements"].append(
        {"pickup_id": "middle", "dropoff_id": "east", "extra_m": "0"}
    )
    monkeypatch.setattr(settings, "rideshare_roadway_pin_catalog", json.dumps(catalog, ensure_ascii=False))
    version = _lookup(client, ride_scene).json()["catalog_version"]
    whole_span = _quote(client, ride_scene, version)
    downstream = _quote(client, ride_scene, version, pickup_id="middle")
    assert whole_span.status_code == downstream.status_code == 200
    assert whole_span.json()["available_seats"] == 1
    assert downstream.json()["available_seats"] == 3


def test_quote_checks_the_whole_ordered_pair_and_exact_distance(client, ride_scene, catalog):
    version = _lookup(client, ride_scene).json()["catalog_version"]
    response = _quote(client, ride_scene, version, pickup_id="origin")
    assert response.status_code == 200, response.text
    assert response.json()["extra_m"] == "999.999"
    assert response.json()["price_rub"] == 340
    for pickup_id, dropoff_id in (
        ("too_far", "east"), ("east", "west"), ("west", "west"), ("west", "end"), ("west", "unverified"),
    ):
        response = _quote(client, ride_scene, version, pickup_id=pickup_id, dropoff_id=dropoff_id)
        _error(response, 409, "roadway_pin_pair_unavailable")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rideshare_roadway_pin_preview_enabled", False),
        ("rideshare_roadway_pin_catalog", ""),
        ("rideshare_roadway_pin_catalog", "{invalid"),
        ("rideshare_enabled", False),
        ("env", "prod"),
    ],
)
def test_preview_defaults_closed_and_requires_a_valid_catalog_in_dev(client, ride_scene, catalog, monkeypatch, field, value):
    monkeypatch.setattr(settings, field, value)
    capability = client.get(CAPABILITY)
    assert capability.json() == {"preview": False}
    assert capability.headers["cache-control"] == "no-store"
    _error(_lookup(client, ride_scene), 404, "roadway_pin_unavailable")
    _error(_quote(client, ride_scene, "previous-catalog"), 404, "roadway_pin_unavailable")


def test_quote_rejects_changed_catalog_even_with_same_label_and_reprices_current_terms(client, ride_scene, catalog, monkeypatch):
    ride_id, _, _, _ = ride_scene
    version = _lookup(client, ride_scene).json()["catalog_version"]
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        ride.stop_prices_json = "[150]"
        ride.price = 550
        ride.terms_version += 1
        session.commit()
    _error(_quote(client, ride_scene, version), 409, "roadway_pin_terms_changed")
    changed = _quote(client, ride_scene, version, ride_terms_version=9)
    assert changed.status_code == 200, changed.text
    assert changed.json()["price_rub"] == 345  # 150 + 12/20 * 400 - 3/10 * 150.

    catalog["directions"][0]["measurements"][0]["extra_m"] = "1000.00000000000001"
    monkeypatch.setattr(settings, "rideshare_roadway_pin_catalog", json.dumps(catalog, ensure_ascii=False))
    _error(_quote(client, ride_scene, version, ride_terms_version=9), 409, "roadway_pin_catalog_changed")
    dropoff_lookup = _lookup(client, ride_scene, {**PIN, "role": "dropoff"})
    new_version = dropoff_lookup.json()["catalog_version"]
    assert new_version != version
    _error(_quote(client, ride_scene, new_version, ride_terms_version=9), 409, "roadway_pin_pair_unavailable")


@pytest.mark.parametrize("broken_terms", [
    {"from_city": END, "to_city": ORIGIN},
    {"waypoints": ""},
    {"stop_prices_json": ""},
    {"stop_prices_json": "[true]"},
    {"stop_prices_json": "[500]"},
    {"stop_boarding_minutes_json": ""},
    {"stop_boarding_minutes_json": "[21]"},
])
def test_directed_catalog_requires_complete_published_route_prices_and_timetable(client, ride_scene, catalog, broken_terms):
    ride_id, _, _, _ = ride_scene
    version = _lookup(client, ride_scene).json()["catalog_version"]
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        for field, value in broken_terms.items():
            setattr(ride, field, value)
        session.commit()
    _error(_lookup(client, ride_scene), 409, "roadway_pin_route_unavailable")
    _error(_quote(client, ride_scene, version), 409, "roadway_pin_route_unavailable")


@pytest.mark.parametrize("restriction", [
    "trusted", "passenger_blocks", "driver_blocks", "cancelled", "boarding_closed", "departed", "past",
    "women", "suspended", "delivery",
])
def test_hidden_and_unrelated_rides_are_indistinguishable_from_missing(client, ride_scene, catalog, restriction):
    ride_id, user, driver, departure = ride_scene
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        if restriction == "trusted":
            ride.only_trusted = True
        elif restriction == "passenger_blocks":
            session.add(Block(user_id=user["id"], blocked_user_id=driver["id"]))
        elif restriction == "driver_blocks":
            session.add(Block(user_id=driver["id"], blocked_user_id=user["id"]))
        elif restriction == "cancelled":
            ride.status = RideStatus.cancelled
        elif restriction == "boarding_closed":
            ride.boarding_closed = True
        elif restriction == "departed":
            ride.actual_departed_at = utcnow()
        elif restriction == "past":
            ride.depart_at = utcnow() - timedelta(minutes=1)
        elif restriction == "women":
            ride.women_only = True
        elif restriction == "suspended":
            session.add(SafetyProfile(user_id=driver["id"], standing="suspended", suspended_until=departure))
        elif restriction == "delivery":
            ride.category = RideCategory.parcel
        session.commit()
    reference = _error(_lookup(client, (999999, user, driver, departure)), 404)
    assert _error(_lookup(client, ride_scene), 404) == reference
    assert _error(_quote(client, ride_scene, "cannot-check-the-version"), 404) == reference


def test_preview_does_not_write_for_a_trusted_passenger_and_requires_auth(client, ride_scene, catalog):
    ride_id, user, _, _ = ride_scene
    assert client.post(f"/rides/{ride_id}/roadway-pin/lookup", json=PIN).status_code == 401
    with Session(engine) as session:
        session.get(Ride, ride_id).only_trusted = True
        session.add(Trust(user_id=user["id"], level=3))
        session.add(SafetyProfile(user_id=user["id"], standing="suspended", suspended_until=utcnow() - timedelta(hours=1)))
        session.commit()
    writes = []

    def capture_write(conn, cursor, statement, parameters, context, executemany):
        if statement.split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE", "REPLACE"}:
            writes.append(statement)

    event.listen(engine, "before_cursor_execute", capture_write)
    try:
        lookup = _lookup(client, ride_scene)
        assert lookup.status_code == 200, lookup.text
        quote = _quote(client, ride_scene, lookup.json()["catalog_version"])
        assert quote.status_code == 200, quote.text
    finally:
        event.remove(engine, "before_cursor_execute", capture_write)
    assert writes == []


def test_bad_draft_pin_does_not_echo_the_supplied_coordinate(client, ride_scene, catalog):
    invalid = "bad-private-latitude"
    response = _lookup(client, ride_scene, {**PIN, "latitude": invalid})
    assert response.status_code == 422, response.text
    assert invalid not in response.text
    assert _lookup(client, ride_scene, {**PIN, "latitude": True}).status_code == 422
