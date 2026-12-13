"""A past-deadline offer doesn't have to wait for the offline driver."""
from datetime import datetime, timedelta
import pytest
from sqlalchemy import update
from sqlmodel import Session

from app import instant_service as isv, taxi_worker as tw
from app.config import settings
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S
from test_instant import _create_order, _driver_online, _heartbeat, ORIG, fake_redis  # noqa: F401
from test_taxi_offer_equipment import _offer
from test_taxi_offer_offline import _go_offline


@pytest.mark.parametrize("path", ["offline_worker", "passenger_refresh", "online_worker", "race_with_refresh", "race_two_reads"])
def test_no_skip_reassignment_boundary(client, user_factory, fake_redis, monkeypatch, request, path):
    start = datetime(2026, 12, 13, 13, 0)
    now = start
    monkeypatch.setattr(isv, "utcnow", lambda: now)
    monkeypatch.setattr(tw, "utcnow", lambda: now)
    monkeypatch.setattr(settings, "instant_offer_ttl_sec", 20)
    monkeypatch.setattr(settings, "order_offer_stale_min", 3)
    events = []
    monkeypatch.setattr(isv, "_push_offer", lambda _s, order, driver: events.append((order.id, driver, now)))

    first = _driver_online(client, user_factory, "Fixture driver one")
    second = _driver_online(client, user_factory, "Fixture driver two")
    passenger = user_factory("Fixture passenger")
    _heartbeat(client, first, ORIG)
    second_pos = (ORIG[0] + 0.013, ORIG[1])
    _heartbeat(client, second, second_pos)
    order = _create_order(client, passenger, payment_method="cash")
    oid = order["id"]
    url = f"/instant/orders/{oid}"

    def retire_fixture():
        # A failed parametrized case must not leave demand for the next synthetic drivers.
        with Session(engine) as s:
            s.execute(update(InstantOrder).where(InstantOrder.id == oid).values(status=S.expired))
            s.commit()

    request.addfinalizer(retire_fixture)

    def peek():
        # SQL observation only. GET order/current offer would itself advance expiry.
        with Session(engine) as s:
            o = s.get(InstantOrder, oid)
            return o.status, o.current_offer_driver_id, o.driver_id, o.price_estimate, o.offer_expires_at

    def worker(dry_run=False):
        with Session(engine) as s:
            return tw.advance_stale_offers(s, dry_run=dry_run)

    assert peek() == (S.offered, first["id"], None, order["price_estimate"], start + timedelta(seconds=20))
    assert events == [(oid, first["id"], start)]
    if path not in ("online_worker", "race_two_reads"):
        _go_offline(client, first)
    now = start + timedelta(seconds=19)
    assert oid not in worker()
    assert peek()[:4] == (S.offered, first["id"], None, order["price_estimate"])

    if path == "online_worker":
        now = start + timedelta(seconds=21)
        assert oid not in worker()
        now = start + timedelta(seconds=179)
        assert oid not in worker()
        now = start + timedelta(seconds=180)
    else:
        now = start + timedelta(seconds=21)
    _heartbeat(client, second, second_pos)
    if path not in ("passenger_refresh", "race_two_reads"):
        assert oid in worker(dry_run=True)
    assert peek()[:4] == (S.offered, first["id"], None, order["price_estimate"])
    assert events == [(oid, first["id"], start)]

    def refresh():
        result = client.get(url, headers=passenger["auth"])
        assert result.status_code == 200 and result.json()["id"] == oid

    interleaved_once = False
    if path in ("race_with_refresh", "race_two_reads"):
        advance = isv.advance_after_no_accept

        def interleaved(session, selected, notify=True, **kwargs):
            nonlocal interleaved_once
            if selected.id == oid and not interleaved_once:
                # The worker or driver's GET selected the old offer; the passenger refresh wins.
                interleaved_once = True
                refresh()
                assert peek()[1] == second["id"]
            return advance(session, selected, notify, **kwargs)

        monkeypatch.setattr(isv, "advance_after_no_accept", interleaved)

    if path == "passenger_refresh":
        refresh()
    elif path == "race_two_reads":
        assert _offer(client, first) is None
    else:
        moved = worker()
        if path != "race_with_refresh":
            assert oid in moved
    if path in ("race_with_refresh", "race_two_reads"):
        assert interleaved_once

    assert peek() == (S.offered, second["id"], None, order["price_estimate"], now + timedelta(seconds=20))
    assert events == [(oid, first["id"], start), (oid, second["id"], now)]
    assert oid not in worker()
    shown = _offer(client, second)
    assert shown["id"] == oid and shown["price_estimate"] == order["price_estimate"]
    accept = client.post(f"{url}/accept", headers=second["auth"])
    assert accept.status_code == 200 and accept.json()["driver_id"] == second["id"]
    assert accept.json()["price_estimate"] == order["price_estimate"]
    now = start + timedelta(seconds=400)
    assert oid not in worker()
    assert peek()[:4] == (S.accepted, None, second["id"], order["price_estimate"])
    assert len(events) == 2
