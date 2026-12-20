"""Expose promised return legs and destination waits before accepting a Taxi offer."""

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus
from test_instant import ORIG, _create_order, _driver_online, _heartbeat, fake_redis  # noqa: F401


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
