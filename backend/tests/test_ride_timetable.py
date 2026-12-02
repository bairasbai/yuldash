from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlmodel import Session

from app import request_segments
from app.db import engine
from app.models import Ride, UserRole
from app.timeutil import utcnow

from test_flows import _book


@pytest.fixture
def timetable(user_factory, monkeypatch):
    from app.routers import rides

    monkeypatch.setattr(rides, "_ride_coordinates", lambda *_: {})
    driver = user_factory("Водитель расписания", role=UserRole.driver)
    local = timezone(timedelta(hours=5))
    tomorrow = utcnow().date() + timedelta(days=2)
    departure = datetime.combine(tomorrow, datetime.min.time(), local).replace(hour=23, minute=20)
    body = {
        "from_city": "Сибай",
        "to_city": "Уфа",
        "waypoints": "Баймак | Темясово",
        "depart_at": departure.isoformat(),
        "price": 500,
    }
    return driver, body


def _publish(client, driver, data, headers=None):
    response = client.post("/rides", json=data, headers=headers or driver["auth"])
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _read(client, ride_id):
    response = client.get(f"/rides/{ride_id}")
    assert response.status_code == 200, response.text
    return response.json()


def test_timetable_roundtrip_distinguishes_republication_and_legacy(client, timetable):
    driver, data = timetable
    legacy_id = _publish(client, driver, data)
    data = {**data, "stop_boarding_minutes": [25, 65]}
    ride_id = _publish(client, driver, data)
    assert ride_id != legacy_id
    assert _publish(client, driver, data) == ride_id
    assert _read(client, legacy_id)["stop_boarding_minutes"] == []
    ride = _read(client, ride_id)
    assert ride["waypoints"] == "Баймак | Темясово"
    assert ride["stop_boarding_minutes"] == [25, 65]
    departure = datetime.fromisoformat(data["depart_at"])
    pickup = departure + timedelta(minutes=ride["stop_boarding_minutes"][1])
    assert pickup.date() == departure.date() + timedelta(days=1)
    assert (pickup.hour, pickup.minute) == (0, 25)
    assert "stop_boarding_minutes_json" not in ride
    template = client.get(f"/rides/{ride_id}/return-template", headers=driver["auth"]).json()
    assert "stop_boarding_minutes" in template["dropped"]
    assert "stop_boarding_minutes" not in template


@pytest.mark.parametrize(("stops", "minutes", "status"), [
    ("Баймак | Темясово", [20], 400),
    ("Баймак | Темясово", [0, 30], 400),
    ("Баймак | Темясово", [20, 20], 400),
    ("Баймак | Темясово", [30, 20], 400),
    ("Баймак | Баймак", [20, 30], 400),
    ("Баймак | Уфа", [20, 30], 400),
    ("", [20], 400),
    ("Баймак", [10**16], 400),
    ("Баймак", [True], 422),
    ("Баймак", [12.5], 422),
])
def test_timetable_rejects_unclear_or_invalid_stop_times(client, timetable, stops, minutes, status):
    driver, data = timetable
    response = client.post("/rides", json={**data, "waypoints": stops, "stop_boarding_minutes": minutes},
                           headers=driver["auth"])
    assert response.status_code == status, response.text
    if status == 400:
        assert response.json()["detail"]["code"] == "stop_boarding_times_invalid"


def test_timetable_edit_requires_current_terms_and_keeps_existing_booking(client, timetable, user_factory):
    driver, data = timetable
    ride_id = _publish(client, driver, data)
    path = f"/rides/{ride_id}/edit"
    previous = _read(client, ride_id)["terms_version"]
    response = client.post(path, headers=driver["auth"],
                           json={"stop_boarding_minutes": [30, 65], "expected_terms_version": previous})
    assert response.status_code == 200, response.text
    assert response.json()["terms_version"] == previous + 1
    assert response.json()["stop_boarding_minutes"] == [30, 65]

    changed = client.post(path, headers=driver["auth"],
                          json={"stop_boarding_minutes": [31, 66], "expected_terms_version": previous})
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "ride_terms_changed"
    departure = datetime.fromisoformat(data["depart_at"]) + timedelta(minutes=10)
    changed = client.post(path, headers=driver["auth"], json={"depart_at": departure.isoformat()})
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "stop_boarding_times_required"

    passenger = user_factory("Пассажир расписания")
    _book(client, passenger, ride_id)
    changed = client.post(path, headers=driver["auth"], json={"stop_boarding_minutes": []})
    assert changed.status_code == 409
    assert changed.json()["detail"]["code"] == "stop_boarding_times_with_bookings"
    assert _read(client, ride_id)["stop_boarding_minutes"] == [30, 65]


def test_timetable_series_preserves_offsets_and_replays_same_rides(client, timetable):
    driver, draft = timetable
    departure = datetime.fromisoformat(draft["depart_at"])
    request = {
        "ride": {**draft, "stop_boarding_minutes": [25, 65]},
        "departures": [departure.isoformat(), (departure + timedelta(days=2)).isoformat()],
    }
    headers = {**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}
    response = client.post("/rides/series", json=request, headers=headers)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert response.json()["published"] == len(items) == 2
    for item in items:
        assert _read(client, item["ride_id"])["stop_boarding_minutes"] == [25, 65]
    replay = client.post("/rides/series", json=request, headers=headers)
    assert replay.status_code == 200, replay.text
    assert [item["ride_id"] for item in replay.json()["items"]] == [item["ride_id"] for item in items]
    assert all(item["already"] for item in replay.json()["items"])


def test_keyed_publication_replays_and_recovers_timetable(client, timetable):
    driver, data = timetable
    key = "cmd1_" + uuid4().hex
    headers = {**driver["auth"], "Idempotency-Key": key}
    body = {**data, "stop_boarding_minutes": [25, 65]}
    first = client.post("/rides/commands/v1", headers=headers, json=body)
    assert first.status_code == 200, first.text
    ride_id = first.json()["id"]
    assert first.json()["stop_boarding_minutes"] == [25, 65]

    replay = client.post("/rides", headers=headers, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == ride_id
    assert replay.json()["stop_boarding_minutes"] == [25, 65]
    receipt = client.get(f"/command-intents/{key}", headers=driver["auth"]).json()
    assert receipt["state"] == "applied"
    assert receipt["current"]["id"] == ride_id
    assert receipt["current"]["stop_boarding_minutes"] == [25, 65]


def test_timetable_changes_bound_offer_snapshot_but_legacy_shape_is_stable(client, timetable):
    driver, data = timetable
    ride_id = _publish(client, driver, data)
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        original = request_segments.snapshot(ride, None)
        assert "stop_boarding_minutes" not in original
        ride.stop_boarding_minutes_json = "[25, 65]"
        assert request_segments.snapshot(ride, None) != original
        ride.stop_boarding_minutes_json = "[25]"
        assert request_segments.snapshot(ride, None) == original
