"""Changes to the taxi cancellation fee require a new decision."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import CommissionDebt, InstantOrder, LedgerEntry
from app.timeutil import utcnow
from test_instant import ORIG, _create_order, _driver_online, _heartbeat
from test_instant import fake_redis as fake_redis


@pytest.fixture
def trip(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "Fixture taxi driver")
    _heartbeat(client, driver, ORIG)
    passenger = user_factory("Fixture taxi passenger")
    oid = _create_order(client, passenger, payment_method="cash")["id"]
    url = f"/instant/orders/{oid}"
    assert client.post(f"{url}/accept", headers=driver["auth"]).status_code == 200
    with Session(engine) as setup:
        order = setup.get(InstantOrder, oid)
        order.accepted_at = utcnow() - timedelta(minutes=settings.cancel_free_minutes + 2)
        setup.commit()
    return driver, passenger, oid, url


def _cancel(client, passenger, url, fee):
    return client.post(f"{url}/cancel-confirmed", headers=passenger["auth"], json={
        "reason": "changed_mind", "expected_cancel_fee_kop": fee,
    })


def _snapshot(client, passenger, url):
    response = client.get(url, headers=passenger["auth"])
    assert response.status_code == 200
    return response.json()


def _check_no_money_or_strike(passenger, oid):
    with Session(engine) as setup:
        order = setup.get(InstantOrder, oid)
        assert order.cancelled_at is None and not order.cancel_fee_kop and not order.contact_then_cancel
        assert not isv.order_strike_times(setup, passenger["id"], utcnow() - timedelta(hours=1))
        assert setup.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).first() is None
        assert setup.exec(select(LedgerEntry).where(LedgerEntry.order_id == oid)).first() is None


def test_fee_change_keeps_the_trip_and_requires_a_new_confirmation(client, trip):
    driver, passenger, oid, url = trip
    initial = _snapshot(client, passenger, url)["cancel_fee_now_kop"]
    assert initial == 0
    assert client.post(f"{url}/arrived", headers=driver["auth"]).status_code == 200
    changed = _snapshot(client, passenger, url)["cancel_fee_now_kop"]
    assert changed > 0
    conflict = _cancel(client, passenger, url, initial)
    assert conflict.status_code == 409, "server cancelled before the rider agreed to the new amount"
    detail = conflict.json()["detail"]
    assert detail["code"] == "taxi_cancel_fee_changed"
    assert detail["cancel_fee_now_kop"] == changed
    assert detail["ru"] and detail["ba"]
    assert _snapshot(client, passenger, url)["status"] == "arriving"
    _check_no_money_or_strike(passenger, oid)
    confirmed = _cancel(client, passenger, url, changed)
    assert confirmed.status_code == 200
    assert confirmed.json()["cancel_fee_kop"] == changed
    assert confirmed.json()["status"] == "cancelled"
    replay = _cancel(client, passenger, url, changed)
    assert replay.status_code == 200 and replay.json()["cancel_fee_kop"] == changed
    with Session(engine) as setup:
        assert len(isv.order_strike_times(setup, passenger["id"], utcnow() - timedelta(hours=1))) == 1
        assert setup.exec(select(LedgerEntry).where(LedgerEntry.order_id == oid)).first() is None


def test_arrival_committed_after_an_initial_read_is_seen_under_lock(client, trip, monkeypatch):
    driver, passenger, oid, url = trip
    before, arrived = Event(), Event()
    original = isv.cancel_order

    def interleave(session, order_id, *args, **kwargs):
        snapshot = session.get(InstantOrder, order_id)
        assert snapshot.waiting_started_at is None
        before.set()
        assert arrived.wait(10)
        return original(session, order_id, *args, **kwargs)

    monkeypatch.setattr(isv, "cancel_order", interleave)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(_cancel, client, passenger, url, 0)
        try:
            assert before.wait(10), "route did not reach the cancellation service"
            assert client.post(f"{url}/arrived", headers=driver["auth"]).status_code == 200
        finally:
            arrived.set()
        response = pending.result(timeout=10)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "taxi_cancel_fee_changed"
    assert _snapshot(client, passenger, url)["status"] == "arriving"
    _check_no_money_or_strike(passenger, oid)


def test_matching_free_terms_still_cancel_once(client, trip):
    _, passenger, oid, url = trip
    result = _cancel(client, passenger, url, 0)
    assert result.status_code == 200
    assert result.json()["status"] == "cancelled" and result.json()["cancel_fee_kop"] == 0
    with Session(engine) as setup:
        assert not isv.order_strike_times(setup, passenger["id"], utcnow() - timedelta(hours=1))
        assert setup.exec(select(LedgerEntry).where(LedgerEntry.order_id == oid)).first() is None


@pytest.mark.parametrize("request_kind", ["legacy", "scheduled"])
def test_request_without_paid_confirmation_does_not_record_a_fee(client, trip, request_kind):
    driver, passenger, oid, url = trip
    assert client.post(f"{url}/arrived", headers=driver["auth"]).status_code == 200
    cancel_url, body = (f"{url}/cancel", {}) if request_kind == "legacy" else (f"/instant/scheduled/{oid}/cancel", {})
    response = client.post(cancel_url, headers=passenger["auth"], json=body)
    assert response.status_code == 409
    assert _snapshot(client, passenger, url)["status"] == "arriving"
    _check_no_money_or_strike(passenger, oid)


@pytest.mark.parametrize("amount", [None, "0", True, -1])
def test_confirmed_route_rejects_invalid_or_missing_explicit_fee(client, trip, amount):
    _, passenger, oid, url = trip
    body = {} if amount is None else {"expected_cancel_fee_kop": amount}
    response = client.post(f"{url}/cancel-confirmed", headers=passenger["auth"], json=body)
    assert response.status_code == 422
    _check_no_money_or_strike(passenger, oid)
