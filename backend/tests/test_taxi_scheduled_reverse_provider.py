"""Synthetic official route responses: hold only an explicit reverse build failure."""
from datetime import timedelta

import pytest

from app import pricing
from app.config import settings
from app.timeutil import utcnow
from test_instant import _driver_online, _heartbeat, fake_redis  # noqa: F401
from test_instant_scheduled import DEST, ORIG, _assert_held, _mark_due, _schedule, _trigger_activation
from app import taxi_worker
from app.db import engine
from sqlalchemy import func
from sqlmodel import Session, select
from app.models import InstantOrder, InstantOrderStatus
import httpx
from test_taxi_fixed_route_api_journey import _assert_disposable_db, _fence_network

def points(frm, to):
    return f"{frm[0]:.6f},{frm[1]:.6f}|{to[0]:.6f},{to[1]:.6f}"

def _mark_only_target_due_for_worker(order_id, monkeypatch):
    # The session-wide CI database can contain due orders from other tests.
    # Move only this synthetic row before them and run the real worker at that cutoff.
    with Session(engine) as session:
        earliest_other = session.exec(
            select(func.min(InstantOrder.scheduled_at)).where(
                InstantOrder.id != order_id, InstantOrder.status == InstantOrderStatus.scheduled,
            )
        ).one()
        cutoff = min(utcnow(), earliest_other or utcnow()) - timedelta(seconds=1)
        target = session.get(InstantOrder, order_id)
        target.scheduled_at = cutoff
        session.commit()
    monkeypatch.setattr(taxi_worker, "utcnow", lambda: cutoff)
    with Session(engine) as session:
        assert taxi_worker.activate_due_scheduled(session, dry_run=True) == [order_id]


@pytest.mark.usefixtures("fake_redis")
@pytest.mark.parametrize("via", ["post", "list", "worker"])
@pytest.mark.parametrize("reverse", ["fail", "timeout", "ok", "cached-neighbor-fail"])
def test_round_trip_activation_holds_explicit_failed_reverse(client, user_factory, monkeypatch, via, reverse):
    _assert_disposable_db()
    _fence_network(monkeypatch)
    monkeypatch.setattr(settings, "taxi_external_pricing_enabled", True)
    monkeypatch.setattr(settings, "yandex_router_key", "synthetic-only")
    monkeypatch.setattr(settings, "round_trip_discount_percent", 12)
    monkeypatch.setattr(settings, "instant_intercity_km", 40.0)
    warm_neighbor = reverse == "cached-neighbor-fail"
    if warm_neighbor:
        reverse = "fail"
    monkeypatch.setattr(settings, "taxi_route_cache_sec", 60)
    monkeypatch.setattr(pricing, "_cache", {})
    neighbor = (DEST[0] + 0.0002, DEST[1])
    if not warm_neighbor:
        monkeypatch.setattr(pricing, "_cache_get", lambda *_: None)
        monkeypatch.setattr(pricing, "_cache_put", lambda *_: None)
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    calls = []

    class Reply:
        def __init__(self, body):
            self.body = body
        def raise_for_status(self):
            return None
        def json(self):
            return self.body

    def route(url, *, params, timeout):
        assert url == "https://api.routing.yandex.net/v2/route"
        direction = params["waypoints"]
        calls.append(direction)
        if direction == points(DEST, ORIG):
            if reverse == "fail":
                return Reply({"route": {"legs": [{"status": "FAIL"}]}})
            if reverse == "timeout":
                raise httpx.ReadTimeout("synthetic timeout")
        else:
            assert direction in (points(ORIG, DEST), points(neighbor, ORIG))
        return Reply({"route": {"legs": [{"status": "OK", "steps": [{"length": 46000, "duration": 2040}]}]}})

    monkeypatch.setattr(pricing.httpx, "get", route)
    assert pricing.route_metrics(DEST, ORIG).source == ("yandex" if reverse == "ok" else "fallback")
    assert calls.pop() == points(DEST, ORIG)
    driver = _driver_online(client, user_factory, "Reverse synthetic driver")
    zone = client.post("/instant/zone", headers=driver["auth"], json={
        "work_zone": "city", "work_city": "Баймак", "work_intercity": True,
    })
    assert zone.status_code == 200
    _heartbeat(client, driver, ORIG)
    pax = user_factory("Reverse synthetic passenger")
    response = _schedule(client, pax, utcnow() + timedelta(hours=1), round_trip=True, return_wait_min=120)
    assert response.status_code == 200, response.text
    order = response.json()
    if via == "worker":
        _mark_only_target_due_for_worker(order["id"], monkeypatch)
    else:
        _mark_due(order["id"])
    if warm_neighbor:
        pricing._cache.clear()
        assert pricing.route_metrics(neighbor, ORIG).source == "yandex"
        assert calls[-1] == points(neighbor, ORIG)
    calls.clear()
    if reverse != "fail":
        after = _trigger_activation(client, pax, order["id"], via)
        assert calls == [points(ORIG, DEST), points(DEST, ORIG)]
        assert after["status"] == "offered" and after["return_wait_min"] == 120
        assert after["price_estimate"] == order["price_estimate"]
        return
    if via == "post":
        res = client.post(f"/instant/scheduled/{order['id']}/activate", headers=pax["auth"])
        assert res.status_code == 409, res.text
        assert res.json()["detail"]["code"] == "scheduled_return_unavailable"
    elif via == "list":
        res = client.get("/instant/scheduled", headers=pax["auth"])
        assert res.status_code == 200, res.text
        assert res.json()["activated"] == []
    else:
        with Session(engine) as session:
            assert order["id"] not in taxi_worker.activate_due_scheduled(session)
    assert calls == [points(ORIG, DEST), points(DEST, ORIG)]
    _assert_held(client, pax, order)
    got = client.get("/instant/driver/offer", headers=driver["auth"])
    assert got.status_code == 200
    offer = got.json()["offer"]
    assert offer is None
    cancel = client.post(f"/instant/scheduled/{order['id']}/cancel", headers=pax["auth"])
    assert cancel.status_code == 200 and cancel.json()["cancel_fee_kop"] == 0
