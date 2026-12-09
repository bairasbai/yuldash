from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlmodel import Session, select

from app.config import Settings, settings
from app.db import engine
from app.models import Booking, Ride, RideStatus, UserRole
from app.timeutil import utcnow


START = "Сибай"
END = "Кусеево (Баймакский р-н)"
FIRST = "Мукасово 2-е (Баймакский р-н)"
SECOND = "2-е Туркменево (Баймакский р-н)"
THIRD = "Исянбетово (Баймакский р-н)"
JUNCTION = "Мукасово 1-е (Баймакский р-н)"
RANKS = {
    START: 0, JUNCTION: 1, FIRST: 1, "1-е Туркменево (Баймакский р-н)": 2,
    SECOND: 2, "Большебасаево (Баймакский р-н)": 3, THIRD: 3, END: 4,
}
EXTRA_SECONDS = {FIRST: 600, SECOND: 1200, THIRD: 1201}


@pytest.fixture
def pilot_detours(monkeypatch, user_factory):
    driver = user_factory("Водитель синтетических заездов", role=UserRole.driver)
    monkeypatch.setattr(settings, "rideshare_pilot_stop_order", RANKS)
    monkeypatch.setattr(settings, "rideshare_pilot_detour_seconds", EXTRA_SECONDS)
    monkeypatch.setattr(settings, "rideshare_pilot_detour_limit_minutes", 30)
    monkeypatch.setattr(settings, "rideshare_edit_stops_enabled", True)
    yield driver
    with Session(engine) as session:
        for ride in session.exec(select(Ride).where(Ride.driver_id == driver["id"])):
            ride.status = RideStatus.expired
        session.commit()


def ride_body(waypoints, origin=START, destination=END):
    departure = (utcnow() + timedelta(days=37)).replace(hour=8, minute=0, second=0, microsecond=0, tzinfo=timezone.utc)
    return {
        "from_city": origin, "to_city": destination, "depart_at": departure.isoformat(),
        "seats_total": 2, "price": 500, "waypoints": " | ".join(waypoints),
    }


def refusal(result, code, status=400):
    assert result.status_code == status, result.text
    detail = result.json()["detail"]
    assert detail["code"] == code and detail["ru"] and detail["ba"]


@pytest.mark.parametrize("strict", (False, True))
def test_publication_limits_include_exact_boundary_and_follow_return_order(client, pilot_detours, monkeypatch, strict):
    monkeypatch.setattr(settings, "rideshare_pilot_only", strict)
    auth = pilot_detours["auth"]
    route = ride_body([FIRST, SECOND])  # 600 + 1200 = 1800 s
    output = client.post("/rides", headers=auth, json=route)
    assert output.status_code == 200, output.text
    template = client.get(f"/rides/{output.json()['id']}/return-template", headers=auth)
    assert template.status_code == 200, template.text
    draft = template.json()
    assert (draft["from_city"], draft["waypoints"], draft["to_city"]) == (END, f"{SECOND} | {FIRST}", START)
    returned = client.post("/rides", headers=auth, json=ride_body([SECOND, FIRST], END, START))
    assert returned.status_code == 200, returned.text

    for origin, destination, direction in ((START, END, 1), (END, START, -1)):
        for stops, code in (
            ([FIRST, SECOND, THIRD], "pilot_route_too_many_detours"),
            ([FIRST, THIRD], "pilot_route_detour_time_limit"),  # 1801 s
            ([SECOND, FIRST], "pilot_route_backtracking"),
        ):
            response = client.post("/rides", headers={**auth, "Idempotency-Key": "cmd1_" + uuid4().hex},
                                   json=ride_body(stops[::direction], origin, destination))
            refusal(response, code)


def test_branch_at_either_endpoint_is_not_a_round_trip_detour(client, pilot_detours):
    for origin, destination in ((FIRST, END), (END, FIRST)):
        # Adding FIRST's 600 s complete circuit would put this route over 1800 s.
        response = client.post("/rides", headers=pilot_detours["auth"], json=ride_body([THIRD], origin, destination))
        assert response.status_code == 200, response.text


def test_existing_route_booking_and_price_edit_survive_limits(client, pilot_detours, monkeypatch, user_factory):
    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    monkeypatch.setattr(settings, "rideshare_pilot_detour_limit_minutes", None)
    auth = pilot_detours["auth"]
    route = ride_body([FIRST, SECOND, THIRD])
    published = client.post("/rides", headers=auth, json=route)
    assert published.status_code == 200, published.text
    ride_id = published.json()["id"]
    passenger = user_factory("Пассажир до ввода лимитов")
    booked = client.post("/bookings", headers=passenger["auth"],
                         json={"ride_id": ride_id, "seats": 1, "pickup_stop": FIRST, "dropoff_stop": THIRD})
    assert booked.status_code == 200 and booked.json()["status"] == "pending", booked.text
    booking_id = booked.json()["id"]

    monkeypatch.setattr(settings, "rideshare_pilot_detour_limit_minutes", 30)
    retry = client.post("/rides", headers=auth, json=route)
    assert retry.status_code == 200 and retry.json()["id"] == ride_id, retry.text
    confirmed = client.post(f"/bookings/{booking_id}/confirm", headers=auth)
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed", confirmed.text
    changed = client.patch(f"/rides/{ride_id}", headers=auth, json={"price": 450, "waypoints": route["waypoints"]})
    assert changed.status_code == 200 and changed.json()["price"] == 450, changed.text
    with Session(engine) as session:
        assert session.get(Booking, booking_id).price == 450


def test_stop_edit_applies_limit_before_changing_the_route(client, pilot_detours):
    auth = pilot_detours["auth"]
    result = client.post("/rides", headers=auth, json=ride_body([FIRST]))
    assert result.status_code == 200, result.text
    ride_id = result.json()["id"]
    url = f"/rides/{ride_id}"
    denied = client.patch(url, headers=auth, json={"waypoints": f"{FIRST} | {THIRD}"})
    refusal(denied, "pilot_route_detour_time_limit")
    with Session(engine) as session:
        assert session.get(Ride, ride_id).waypoints == FIRST
    accepted = client.patch(url, headers=auth, json={"waypoints": f"{FIRST} | {SECOND}"})
    assert accepted.status_code == 200 and accepted.json()["waypoints"] == f"{FIRST} | {SECOND}", accepted.text


def test_series_only_rejects_new_departures_after_limit_is_tightened(client, pilot_detours, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_pilot_detour_limit_minutes", 40)
    auth = {**pilot_detours["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}
    draft = ride_body([FIRST, THIRD])  # 1801 s, allowed with a 40-minute limit.
    first = draft.pop("depart_at")
    series = {"ride": draft, "departures": [first]}
    initial = client.post("/rides/series", headers=auth, json=series)
    assert initial.status_code == 200 and initial.json()["published"] == 1, initial.text
    ride_id = initial.json()["items"][0]["ride_id"]

    monkeypatch.setattr(settings, "rideshare_pilot_detour_limit_minutes", 30)
    series["departures"].append((datetime.fromisoformat(first) + timedelta(days=1)).isoformat())
    replay = client.post("/rides/series", headers=auth, json=series)
    assert replay.status_code == 200, replay.text
    answer = replay.json()
    assert (answer["published"], answer["failed"]) == (1, 1), answer
    old, refused = answer["items"]
    assert old["already"] and old["ride_id"] == ride_id
    assert refused["code"] == "pilot_route_detour_time_limit" and refused["ru"] and refused["ba"]
    with Session(engine) as session:
        assert session.exec(select(Ride.id).where(Ride.driver_id == pilot_detours["id"])).all() == [ride_id]


@pytest.mark.parametrize(("category", "destination"), (("regular", "Баймак"), ("parcel", END)))
def test_branch_limits_do_not_apply_outside_the_passenger_corridor(client, pilot_detours, category, destination):
    body = ride_body([FIRST, SECOND, THIRD], destination=destination) | {"category": category}
    result = client.post("/rides", headers=pilot_detours["auth"], json=body)
    assert result.status_code == 200, result.text


@pytest.mark.parametrize(("ranks", "branches", "limit", "message"), [
    (RANKS, {}, 30, "requires RIDESHARE_PILOT_DETOUR_SECONDS"),
    (RANKS, {FIRST: 600}, 29, "greater than or equal to 30"),
    (RANKS, {FIRST: 600}, 41, "less than or equal to 40"),
    (RANKS, {FIRST: 0}, 30, "greater than 0"),
    (RANKS, {FIRST: True}, 30, "valid integer"),
    (RANKS, {"Тестовая остановка": 600}, 30, "must be in RIDESHARE_PILOT_STOP_ORDER"),
    ({**RANKS, "Лишняя развилка": 1}, {FIRST: 600}, 30, "exactly one non-detour junction"),
    ({stop: rank for stop, rank in RANKS.items() if stop != JUNCTION}, {FIRST: 600}, 30,
     "exactly one non-detour junction"),
])
def test_invalid_pilot_detour_settings_fail_before_publication(ranks, branches, limit, message):
    with pytest.raises(ValidationError, match=message):
        Settings(_env_file=None, rideshare_pilot_stop_order=ranks, rideshare_pilot_detour_seconds=branches,
                 rideshare_pilot_detour_limit_minutes=limit)


def test_unknown_catalog_branch_fails_without_blocking_main_road(client, pilot_detours, monkeypatch):
    missing = "Несуществующий посёлок"
    monkeypatch.setattr(settings, "rideshare_pilot_stop_order", RANKS | {missing: 1})
    monkeypatch.setattr(settings, "rideshare_pilot_detour_seconds", {missing: 600})
    auth = pilot_detours["auth"]
    refusal(client.post("/rides", headers=auth, json=ride_body([missing])), "pilot_route_detours_unavailable", 403)
    main_road = client.post("/rides", headers=auth, json=ride_body([JUNCTION]))
    assert main_road.status_code == 200, main_road.text
