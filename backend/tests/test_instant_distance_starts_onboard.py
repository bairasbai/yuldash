"""Only segments observed with the passenger aboard belong to the driven distance."""
from datetime import timedelta

import pytest
from sqlmodel import Session

from app import antifraud
from app.db import engine
from app.models import InstantOrder
from app.services import haversine_km
from app.timeutil import utcnow
from test_instant import fake_redis  # noqa: F401 — shared in-memory matcher fixture
from test_taxi_polish import _accepted_order


@pytest.mark.timeout(20)
@pytest.mark.parametrize("boarding", ["during", "before_connect", "never"])
@pytest.mark.parametrize("point_count", [4, 15], ids=["disconnect", "periodic"])
def test_distance_contains_only_segments_observed_onboard(
    client, user_factory, fake_redis, monkeypatch, boarding, point_count,  # noqa: F811 — imported pytest fixture
):
    driver, passenger, order = _accepted_order(client, user_factory, fake_redis, "Driver", "Passenger")
    order_id = order["id"]
    clock = [utcnow()]
    monkeypatch.setattr(antifraud, "utcnow", lambda: clock[0])
    points = [(52.591 + index * 0.001, 58.317) for index in range(point_count)]

    def mark_arrived():
        response = client.post(f"/instant/orders/{order_id}/arrived", headers=driver["auth"])
        assert response.status_code == 200, response.text

    def mark_onboard():
        response = client.post(f"/instant/orders/{order_id}/onboard", headers=driver["auth"])
        assert response.status_code == 200, response.text

    if boarding == "before_connect":
        mark_arrived()
        mark_onboard()
    first_onboard = 0 if boarding == "before_connect" else 2
    expected = 0 if boarding == "never" else sum(
        haversine_km(*points[index - 1], *points[index])
        for index in range(first_onboard + 1, point_count)
    )

    def assert_distance():
        with Session(engine) as session:
            saved = session.get(InstantOrder, order_id)
            assert saved.driven_km == pytest.approx(expected), (
                "The approach and boarding-boundary segment were charged as passenger distance"
            )

    with client.websocket_connect(f"/ws/instant/{order_id}/location") as passenger_ws:
        passenger_ws.send_json({"type": "auth", "token": passenger["token"]})
        with client.websocket_connect(f"/ws/instant/{order_id}/location") as driver_ws:
            driver_ws.send_json({"type": "auth", "token": driver["token"]})

            def send(index):
                clock[0] += timedelta(seconds=15)
                lat, lng = points[index]
                driver_ws.send_json({"type": "loc", "lat": lat, "lng": lng, "ts": index})
                received = passenger_ws.receive_json()
                assert received["lat"] == lat and received["lng"] == lng

            send(0)  # accepted: the driver is still approaching the passenger
            if boarding != "before_connect":
                mark_arrived()
            send(1)  # arriving: the passenger has not boarded yet
            if boarding == "during":
                mark_onboard()
            for index in range(2, point_count):
                send(index)
            if point_count == 15:
                assert_distance()  # The periodic write is visible before the channel closes.

    assert_distance()
