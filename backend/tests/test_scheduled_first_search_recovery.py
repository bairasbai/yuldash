"""Restore a committed taxi search without recreating the scheduled order."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import timedelta
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app import instant_service as isv, pricing, taxi_worker as worker
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S
from app.timeutil import utcnow
from test_instant import ORIG, _driver_online, _heartbeat, fake_redis  # noqa: F401
from test_instant_scheduled import _schedule
from test_taxi_fixed_route_api_journey import _assert_disposable_db, _fence_network


class InterruptedFirstSearch(Exception):
    """Test-only interruption before a durable offer exists."""


@pytest.mark.parametrize("scenario", [
    "interrupted", "cancelled", "already_offered", "stale_marker", "two_workers", "cancel_after_selection",
])
def test_first_search_worker_recovery(request, user_factory, monkeypatch, scenario):
    if scenario == "two_workers" and engine.dialect.name != "postgresql":
        pytest.skip("Нужна блокировка строк PostgreSQL")
    _assert_disposable_db()
    _fence_network(monkeypatch)
    client = request.getfixturevalue("client")
    redis = request.getfixturevalue("fake_redis")
    driver = _driver_online(client, user_factory, "Driver for scheduled recovery")
    _heartbeat(client, driver, ORIG)
    passenger = user_factory("Passenger for scheduled recovery")
    # Staff and route provider are synthetic; scheduling and order reads use mounted FastAPI.
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(15.0, 12.0))
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    stops = [{"lat": 52.63, "lng": 58.41, "text": "Первая"},
             {"lat": 52.69, "lng": 58.59, "text": "Вторая"}]
    resp = _schedule(client, passenger, utcnow() + timedelta(hours=1), waypoints=stops,
                     round_trip=True, return_wait_min=120)
    assert resp.status_code == 200, resp.text
    oid = resp.json()["id"]
    sent = []

    def observe_offer(_session, order, driver_id):
        if order.id == oid:
            sent.append((order.id, driver_id))

    monkeypatch.setattr(isv, "_push_offer", observe_offer)

    def interrupt(*_args, **_kwargs):
        if scenario == "stale_marker":
            redis.sadd(isv._tried_key(oid), driver["id"])
        raise InterruptedFirstSearch()

    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.scheduled_at = utcnow() - timedelta(seconds=1)
        session.commit()
        if scenario == "already_offered":
            assert isv.activate_scheduled(session, order).status == S.offered
        else:
            with monkeypatch.context() as injected:
                injected.setattr(isv, "try_offer_next", interrupt)
                with pytest.raises(InterruptedFirstSearch):
                    isv.activate_scheduled(session, order)

    with Session(engine) as session:
        stored = session.get(InstantOrder, oid)
        assert stored.status == (S.offered if scenario == "already_offered" else S.searching)
        assert stored.current_offer_driver_id == (driver["id"] if scenario == "already_offered" else None)
        committed_price = stored.price_estimate
        started = stored.searching_at
    if scenario == "cancelled":
        resp = client.post(f"/instant/orders/{oid}/cancel", headers=passenger["auth"], json={})
        assert resp.status_code == 200 and resp.json()["status"] == "cancelled", resp.text

    # Реальный проход воркера одновременно обслуживает чужие предзаказы.
    control_id = None
    if scenario == "interrupted":
        other = user_factory("Passenger with a separate due preorder")
        response = _schedule(client, other, utcnow() + timedelta(hours=1),
                             frm=(54.735, 55.958), to=(53.630, 55.950))
        assert response.status_code == 200, response.text
        control_id = response.json()["id"]
        with Session(engine) as session:
            control = session.get(InstantOrder, control_id)
            control.scheduled_at = started - timedelta(seconds=1)
            session.commit()

    checked_order = ContextVar("checked_order", default=None)
    estimate, activate, finish_first = isv.estimate, isv.activate_scheduled, isv.finish_scheduled_first_search

    def estimate_other_orders(*args, **kwargs):
        if checked_order.get() == oid:
            pytest.fail("a committed search must not be repriced")
        return estimate(*args, **kwargs)

    def activate_other_orders(session, order):
        if order.id == oid:
            pytest.fail("a committed search must not return to scheduled activation")
        return activate(session, order)

    def finish_first_in_order_context(session, target_id, stamp, **kwargs):
        token = checked_order.set(target_id)
        try:
            return finish_first(session, target_id, stamp, **kwargs)
        finally:
            checked_order.reset(token)

    monkeypatch.setattr(isv, "estimate", estimate_other_orders)
    monkeypatch.setattr(isv, "activate_scheduled", activate_other_orders)
    monkeypatch.setattr(isv, "finish_scheduled_first_search", finish_first_in_order_context)
    monkeypatch.setattr(worker, "utcnow", lambda: started + timedelta(minutes=3))
    if scenario in ("two_workers", "cancel_after_selection"):
        ready = Barrier(2, timeout=6)
        finish = isv.finish_scheduled_first_search

        def after_selection(session, target_id, stamp, **kwargs):
            if target_id == oid:
                if scenario == "two_workers":
                    ready.wait()
                else:
                    cancelled = client.post(f"/instant/orders/{oid}/cancel", headers=passenger["auth"], json={})
                    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
            return finish(session, target_id, stamp, **kwargs)

        def activate_once():
            with Session(engine) as session:
                return worker.activate_due_scheduled(session)

        with monkeypatch.context() as synchronized:
            synchronized.setattr(isv, "finish_scheduled_first_search", after_selection)
            if scenario == "two_workers":
                with ThreadPoolExecutor(2) as pool:
                    futures = [pool.submit(activate_once) for _ in range(2)]
                    assert sum(oid in result.result(timeout=12) for result in futures) == 1
            else:
                assert oid not in activate_once()

    activated = []
    for _ in range(2):
        with Session(engine) as session:
            activated.extend(worker.activate_due_scheduled(session))
            worker.retry_waiting_orders(session)
            worker.advance_stale_offers(session)
            worker.close_stuck_orders(session)

    with Session(engine) as session:
        if control_id is not None:
            assert activated.count(control_id) == 1
            assert session.get(InstantOrder, control_id).status == S.expired
        (same,) = session.exec(select(InstantOrder).where(InstantOrder.passenger_id == passenger["id"])).all()
        print(f"witness: {scenario}: {same.status.value}, offer notification calls={len(sent)}")
        assert same.id == oid and same.price_estimate == committed_price
        assert same.round_trip is True and same.return_wait_min == 120
        if scenario in ("cancelled", "cancel_after_selection"):
            assert same.status == S.cancelled and same.current_offer_driver_id is None
        else:
            assert (same.status, same.search_round, same.current_offer_driver_id) == (S.offered, 1, driver["id"])

    response = client.get(f"/instant/orders/{oid}", headers=passenger["auth"])
    assert response.status_code == 200, response.text
    assert response.json()["stops"] == [{**stop, "done": False} for stop in stops]
    expected_offer = scenario not in ("cancelled", "cancel_after_selection")
    assert sent == ([(oid, driver["id"])] if expected_offer else [])
