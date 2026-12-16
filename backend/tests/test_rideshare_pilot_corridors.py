import json
from datetime import timedelta, timezone
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import rideshare_pilot_route as pilot
from app.config import Settings, settings
from app.db import engine
from app.models import Ride, RideCategory, UserRole
from app.timeutil import local_date, utcnow


SIBAY = "Сибай"
KUSEEVO = "Кусеево (Баймакский р-н)"
MUKASOVO = "Мукасово 1-е (Баймакский р-н)"
UFA = "Уфа"
BELORETSK = "Белорецк"
FIRST = {SIBAY: 0, MUKASOVO: 1, KUSEEVO: 2}
SECOND = {UFA: 0, BELORETSK: 1, SIBAY: 2}
UNAVAILABLE = "pilot_route_unavailable"


@pytest.fixture
def corridors(monkeypatch):
    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    monkeypatch.setattr(settings, "rideshare_pilot_stop_order", FIRST)
    monkeypatch.setattr(settings, "rideshare_pilot_second_stop_order", json.dumps(SECOND))
    monkeypatch.setattr(settings, "rideshare_pilot_second_enabled", False)
    return monkeypatch


@pytest.fixture
def publish(client, user_factory):
    driver = user_factory("Водитель пилота", role=UserRole.driver)
    depart = (utcnow() + timedelta(days=12)).replace(tzinfo=timezone.utc)
    made = []

    def post(start, end, *stops, legacy=False):
        headers = driver["auth"] if legacy else {**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}
        reply = client.post("/rides" if legacy else "/rides/commands/v1", headers=headers, json={
            "from_city": start, "to_city": end, "waypoints": " | ".join(stops),
            "depart_at": depart.isoformat(), "seats_total": 3, "price": 0,
        })
        if reply.status_code == 200:
            made.append(reply.json()["id"])
        return reply

    yield post, driver, local_date(depart).isoformat()
    with Session(engine) as session:
        for row in session.exec(select(Ride).where(Ride.id.in_(made))):
            row.seats_left = 0
            session.add(row)
        session.commit()


def _refused(response, code=UNAVAILABLE, status=403):
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code


def test_second_corridor_opens_both_directions_without_joining_them(client, user_factory, corridors, publish):
    post, driver, _ = publish
    passenger = user_factory("Пассажир второго коридора")
    route = {"from_city": UFA, "to_city": SIBAY}
    assert post(KUSEEVO, SIBAY, MUKASOVO).status_code == 200
    for start, end in ((UFA, SIBAY), (SIBAY, UFA)):
        _refused(post(start, end, BELORETSK))
    _refused(client.post("/requests", headers=passenger["auth"], json=route))

    corridors.setattr(settings, "rideshare_pilot_second_enabled", True)
    for start, end in ((UFA, SIBAY), (SIBAY, UFA)):
        opened = post(start, end, BELORETSK)
        assert opened.status_code == 200, opened.text
        assert opened.json()["waypoints"] == BELORETSK
    for start, end in ((KUSEEVO, UFA), (UFA, KUSEEVO)):
        _refused(post(start, end, SIBAY, legacy=True))
        _refused(client.post("/requests", headers=passenger["auth"], json={"from_city": start, "to_city": end}))
    _refused(post(KUSEEVO, SIBAY, BELORETSK), "pilot_route_stop_unknown", 400)
    _refused(post(UFA, SIBAY, BELORETSK, UFA), "pilot_route_backtracking", 400)
    request = client.post("/requests", headers=passenger["auth"], json=route)
    assert request.status_code == 200, request.text
    request_id = request.json()["id"]

    def visible_requests():
        result = client.get("/requests/near", headers=driver["auth"], params=route)
        assert result.status_code == 200, result.text
        return {item["id"] for item in result.json()["items"]}

    assert request_id in visible_requests()
    corridors.setattr(settings, "rideshare_pilot_second_enabled", False)
    assert request_id not in visible_requests()


def test_closing_second_corridor_hides_public_ride_and_preserves_confirmed_booking(
    client, user_factory, corridors, publish,
):
    post, driver, date = publish
    corridors.setattr(settings, "rideshare_pilot_second_enabled", True)
    trip = post(UFA, SIBAY, BELORETSK)
    assert trip.status_code == 200, trip.text
    ride_id = trip.json()["id"]
    passenger = user_factory("Пассажир выполненной брони")
    newcomer = user_factory("Новый пассажир")
    body = {"ride_id": ride_id, "seats": 1}
    booked = client.post("/bookings", headers=passenger["auth"], json=body)
    assert booked.status_code == 200, booked.text
    booking_id = booked.json()["id"]
    confirmed = client.post(f"/bookings/{booking_id}/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed", confirmed.text
    assert client.get(f"/r/{ride_id}/preview").status_code == 200
    query = {"from_city": UFA, "to_city": SIBAY, "date": date}
    assert ride_id in {r["id"] for r in client.get("/rides", params=query).json()}

    corridors.setattr(settings, "rideshare_pilot_second_enabled", False)
    assert client.get(f"/r/{ride_id}/preview").status_code == 404
    assert client.get(f"/rides/{ride_id}").status_code == 404
    assert ride_id not in {r["id"] for r in client.get("/rides", params=query).json()}
    assert client.get(f"/rides/{ride_id}", headers=passenger["auth"]).status_code == 200
    assert client.get(f"/bookings/{booking_id}/details", headers=passenger["auth"]).status_code == 200
    _refused(client.post("/api/v1/bookings", headers=newcomer["auth"], json=body))
    replay = client.post("/bookings", headers=passenger["auth"], json=body)
    assert replay.status_code == 200 and replay.json()["id"] == booking_id, replay.text


@pytest.mark.parametrize("order", [
    "",
    "not-json",
    "[]",
    '{"Уфа":0,"Сибай":0}',
    '{"Уфа":0,"Сибай":true}',
    '{"Уфа":0,"Сибай":1,"Сибай":2}',
    json.dumps({**SECOND, KUSEEVO: 3}),
    json.dumps({UFA: 0, "Несуществующая остановка": 1, SIBAY: 2}),
])
def test_invalid_second_order_keeps_first_corridor_available(client, corridors, order):
    config = Settings(_env_file=None, rideshare_pilot_second_stop_order=order, rideshare_pilot_second_enabled=True)
    corridors.setattr(settings, "rideshare_pilot_second_enabled", config.rideshare_pilot_second_enabled)
    corridors.setattr(settings, "rideshare_pilot_second_stop_order", config.rideshare_pilot_second_stop_order)
    policy = pilot.active_policy()
    assert policy.issue(SIBAY, KUSEEVO, RideCategory.regular, MUKASOVO) is None
    assert policy.issue(UFA, SIBAY, RideCategory.regular) == UNAVAILABLE


def test_second_corridor_default_and_legacy_non_strict_mode(client, corridors):
    defaults = Settings(_env_file=None)
    assert not defaults.rideshare_pilot_second_enabled
    assert not defaults.rideshare_pilot_second_stop_order
    assert not Settings(_env_file=None, rideshare_pilot_second_enabled="invalid").rideshare_pilot_second_enabled
    corridors.setattr(settings, "rideshare_pilot_only", False)
    corridors.setattr(settings, "rideshare_pilot_second_enabled", True)
    assert pilot.active_policy() is None
    assert pilot.publication_issue(UFA, SIBAY, RideCategory.regular, f"{BELORETSK} | {BELORETSK}") is None
