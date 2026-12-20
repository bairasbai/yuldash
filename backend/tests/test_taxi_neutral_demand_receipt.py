"""Synthetic quote to receipt, isolated actors and no external routing/payments."""
import pytest
from sqlmodel import Session

from app.db import engine
from app.models import InstantOrder

from app import instant_service as isv, pricing
from app.config import settings
from test_instant import ORIG, _driver_online, _heartbeat, _order_body, fake_redis  # noqa: F401
from test_taxi_fixed_route_api_journey import _assert_disposable_db, _fence_network


@pytest.mark.parametrize("round_trip,night,demand", [
    (False, 1.0, 1.0), (True, 1.0, 1.0), (False, 1.2, 1.0), (False, 1.0, 1.2),
], ids=["day", "round-trip", "night", "confirmed-demand-control"])
def test_receipt_does_not_call_other_price_changes_demand(request, monkeypatch, round_trip, night, demand):
    _assert_disposable_db()
    _fence_network(monkeypatch)
    client = request.getfixturevalue("client")
    users = request.getfixturevalue("user_factory")
    request.getfixturevalue("fake_redis")
    monkeypatch.setattr(settings, "surge_enabled", demand > 1.0)
    if demand > 1.0:
        monkeypatch.setattr(isv, "surge_k_for", lambda *_a, **_k: demand)
    monkeypatch.setattr(settings, "round_trip_discount_percent", 30)
    monkeypatch.setattr(isv, "night_k_for", lambda *_a, **_k: night)
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(46.0, 34.0))
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    passenger = users("Neutral demand passenger")
    driver = _driver_online(client, users, "Neutral demand driver")
    _heartbeat(client, driver, ORIG)
    body = _order_body(to=(54.0, 56.0), round_trip=round_trip, return_wait_min=30 if round_trip else 0)

    quote = client.post("/instant/estimate", headers=passenger["auth"], json=body)
    assert quote.status_code == 200, quote.text
    q = quote.json()
    assert q["surge_k"] == demand
    assert q["zone"] == "intercity"
    response = client.post("/instant/orders", headers=passenger["auth"], json=body)
    assert response.status_code == 200, response.text
    order = response.json()
    oid = order["id"]
    assert order["status"] == "offered"
    with Session(engine) as session:
        assert session.get(InstantOrder, oid).round_trip == round_trip
    for action, status in (("accept", "accepted"), ("arrived", "arriving"), ("onboard", "onboard"), ("done", "done")):
        loc = {"lat": ORIG[0], "lng": ORIG[1]} if action == "arrived" else None
        response = client.post(f"/instant/orders/{oid}/{action}", headers=driver["auth"], json=loc)
        assert response.status_code == 200 and response.json()["status"] == status, response.text

    with Session(engine) as session:
        stored = session.get(InstantOrder, oid)
        assert stored.surge_k == demand and stored.ride_base_price > 0
        base, ride = stored.ride_base_price, stored.ride_price
        assert (ride > base) == (round_trip or night > 1.0 or demand > 1.0)

    bills = []
    for actor, role in ((passenger, "passenger"), (driver, "driver")):
        response = client.get(f"/instant/orders/{oid}/receipt", headers=actor["auth"])
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert receipt["role"] == role and receipt["paid"] is False
        # Both existing clients fall back to the full ride amount when base is zero.
        shown_ride = receipt["ride_base_price"] or receipt["ride_price"]
        assert shown_ride + receipt["surge_rub"] == receipt["ride_price"] == ride
        assert receipt["amount_kop"] == receipt["price_kop"] == q["price"] * 100
        if role == "driver":
            assert receipt["driver_net_kop"] + receipt["driver_fee_kop"] == receipt["driver_gross_kop"]
        else:
            assert "driver_fee_kop" not in receipt
        bills.append(receipt)

    expected_demand = ride - base if demand > 1.0 else 0
    assert [r["surge_rub"] for r in bills] == [expected_demand, expected_demand]
