"""Expose promised return legs and destination waits before accepting a Taxi offer."""

from datetime import timedelta

import pytest
from sqlmodel import Session

from app import instant_service as isv, pricing
from app.config import settings
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus
from app.timeutil import utcnow
from test_instant import ORIG, _create_order, _driver_online, _heartbeat, _order_body, fake_redis  # noqa: F401


@pytest.mark.usefixtures("fake_redis")
@pytest.mark.parametrize(
    ("round_trip", "requested_wait", "planned_wait"),
    [(False, 120, 0), (True, 0, 0), (True, 120, 120)],
    ids=["one-way-ignores-wait", "return-without-wait", "return-with-two-hour-wait"],
)
def test_planned_round_trip_terms_visible_in_offer_and_after_accept(
    client, user_factory, round_trip, requested_wait, planned_wait,
):
    driver = _driver_online(client, user_factory, "Возвращение: водитель")
    passenger = user_factory("Возвращение: пассажир")
    zone = client.post(
        "/instant/zone", headers=driver["auth"], json={
            "work_zone": "city", "work_city": "Баймак", "work_intercity": True,
        },
    )
    assert zone.status_code == 200
    _heartbeat(client, driver, ORIG)
    booked = _create_order(
        client, passenger, to=(54.7354, 55.9587), round_trip=round_trip,
        return_wait_min=requested_wait, to_text="Уфа", payment_method="cash",
    )
    order_id = booked["id"]
    with Session(engine) as session:
        stored = session.get(InstantOrder, order_id)
        assert stored.status == InstantOrderStatus.offered
        assert stored.round_trip is round_trip
        assert stored.return_wait_min == planned_wait

    response = client.get("/instant/driver/offer", headers=driver["auth"])
    assert response.status_code == 200
    offer = response.json()["offer"]
    assert offer["id"] == order_id and offer["role"] == "driver"
    assert offer["round_trip"] is round_trip
    assert offer["return_wait_min"] == planned_wait
    assert offer["passenger_name"] == "" and offer["passenger_phone"] == ""
    assert offer["to_lat"] == 54.74 and offer["to_lng"] == 55.96

    accepted = client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])
    assert accepted.status_code == 200
    passenger_view = client.get(f"/instant/orders/{order_id}", headers=passenger["auth"])
    assert passenger_view.status_code == 200
    for view in (booked, accepted.json(), passenger_view.json()):
        assert view["round_trip"] is round_trip
        assert view["return_wait_min"] == planned_wait
        assert view["price_estimate"] == offer["price_estimate"]
        assert view["distance_km"] == offer["distance_km"]
        assert view["eta_min"] == offer["eta_min"]
    assert accepted.json()["status"] == "accepted"


@pytest.mark.usefixtures("fake_redis")
@pytest.mark.parametrize("planned_wait", [0, 120], ids=["return-now", "wait-two-hours"])
def test_scheduled_return_offers_the_booked_route_at_unchanged_market(
    client, user_factory, monkeypatch, planned_wait,
):
    end = (54.7354, 55.9587)
    stops = [(52.64, 58.41), (52.68, 58.54)]
    metrics = {
        (ORIG, end): (46, 34),
        (ORIG, stops[0]): (9, 11),
        (stops[0], stops[1]): (30, 22),
        (stops[1], end): (13, 16),
    }

    def route(frm, to):
        return pricing.RouteMetrics(*metrics[(tuple(frm), tuple(to))])

    monkeypatch.setattr(pricing, "route_metrics", route)
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    monkeypatch.setattr(isv, "surge_k_for", lambda *_: 1.0)
    monkeypatch.setattr(isv, "night_k_for", lambda *_: 1.0)
    monkeypatch.setattr(settings, "round_trip_discount_percent", 12)
    monkeypatch.setattr(settings, "scheduled_price_guarantee_percent", 0)

    driver = _driver_online(client, user_factory, "Предзаказ: водитель")
    passenger = user_factory("Предзаказ: пассажир")
    zone = client.post(
        "/instant/zone", headers=driver["auth"], json={
            "work_zone": "city", "work_city": "Баймак", "work_intercity": True,
        },
    )
    assert zone.status_code == 200
    _heartbeat(client, driver, ORIG)
    response = client.post(
        "/instant/schedule", headers=passenger["auth"], json=_order_body(
            to=end, to_text="Уфа", scheduled_at=(utcnow() + timedelta(hours=1)).isoformat(),
            round_trip=True, return_wait_min=planned_wait, payment_method="cash",
            waypoints=[{"lat": lat, "lng": lng, "text": f"Точка {i}"} for i, (lat, lng) in enumerate(stops)],
        ),
    )
    assert response.status_code == 200, response.text
    booked = response.json()
    order_id = booked["id"]
    assert booked["status"] == "scheduled"
    assert (booked["distance_km"], booked["eta_min"]) == (52, 49)
    assert booked["round_trip"] is True and booked["return_wait_min"] == planned_wait
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        order.scheduled_at = utcnow() - timedelta(seconds=1)
        session.commit()

    path = f"/instant/scheduled/{order_id}/activate"
    activated = client.post(path, headers=passenger["auth"])
    assert activated.status_code == 200 and activated.json()["status"] == "offered"
    offer_response = client.get("/instant/driver/offer", headers=driver["auth"])
    assert offer_response.status_code == 200
    offer = offer_response.json()["offer"]
    assert offer["id"] == order_id and offer["role"] == "driver"
    assert offer["round_trip"] is True and offer["return_wait_min"] == planned_wait
    assert offer["passenger_phone"] == "" and offer["passenger_name"] == ""
    assert offer["price_estimate"] == booked["price_estimate"]
    assert (offer["distance_km"], offer["eta_min"]) == (52, 49)

    accepted = client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
    after = accepted.json()
    for key in ("id", "round_trip", "return_wait_min", "price_estimate", "distance_km", "eta_min"):
        assert after[key] == offer[key]
    assert client.post(path, headers=passenger["auth"]).status_code == 409
