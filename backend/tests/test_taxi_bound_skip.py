"""Skip must release precisely the displayed offer; feedback is not a Skip."""

from datetime import timedelta

import pytest
import test_taxi_accept_v2
from sqlalchemy import literal
from sqlmodel import Session

from app import instant_service as isv
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S
from app.timeutil import utcnow

offered = test_taxi_accept_v2.offered
fake_redis = test_taxi_accept_v2.fake_redis


def _body(client, auth):
    shown = client.get("/instant/driver/offer", headers=auth).json()["offer"]
    return {"offer_expires_at": shown["offer_expires_at"], "offer_revision": shown["accept_offer_revision"]}


def _rewrite_offer(oid, driver_id, *, same_deadline):
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        if not same_deadline:
            order.status = S.offered
            order.current_offer_driver_id = driver_id
            order.offered_at = utcnow()
            order.offer_expires_at = order.offered_at + timedelta(seconds=45)
            order.search_round += 1
        order.to_text = "New synthetic offer B"
        session.commit()


def test_bound_skip_releases_current_offer_once_and_returns_no_trip_details(client, offered):
    driver, rider, oid, a, _ = offered
    endpoint = f"/instant/orders/{oid}/decline/v2"
    assert client.post(endpoint, json=a).status_code == 401
    assert client.post(endpoint, headers=rider["auth"], json=a).status_code == 409
    reply = client.post(endpoint, headers=driver["auth"], json=a)
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"order_id": oid, "released": True}
    assert reply.headers["cache-control"] == "no-store"
    assert client.post(endpoint, headers=driver["auth"], json=a).status_code == 409


@pytest.mark.parametrize("same_deadline", [False, True])
def test_delayed_skip_for_a_does_not_change_b(client, offered, same_deadline):
    driver, _, oid, a, _ = offered
    auth = driver["auth"]
    endpoint = f"/instant/orders/{oid}/decline/v2"
    _rewrite_offer(oid, driver["id"], same_deadline=same_deadline)
    b = _body(client, auth)
    assert b["offer_revision"] != a["offer_revision"]
    assert (b["offer_expires_at"] == a["offer_expires_at"]) is same_deadline
    assert client.post(endpoint, headers=auth, json=a).status_code == 409
    assert client.post(endpoint, headers=auth, json={**b, "reason": "far"}).status_code == 422
    assert _body(client, auth) == b
    assert client.post(f"/instant/orders/{oid}/accept/v3", headers=auth, json=b).status_code == 200


def test_concurrent_change_after_check_is_fenced_in_the_write(client, offered, monkeypatch):
    driver, _, oid, a, _ = offered
    auth = driver["auth"]
    original = isv.advance_offer_snapshot

    def edit_between_read_and_write(session, snapshot, **kwargs):
        _rewrite_offer(oid, driver["id"], same_deadline=True)
        return original(session, snapshot, **kwargs)

    monkeypatch.setattr(isv, "advance_offer_snapshot", edit_between_read_and_write)
    assert client.post(f"/instant/orders/{oid}/decline/v2", headers=auth, json=a).status_code == 409
    b = _body(client, auth)
    assert b["offer_revision"] != a["offer_revision"]
    assert b["offer_expires_at"] == a["offer_expires_at"]
    assert client.post(f"/instant/orders/{oid}/accept/v3", headers=auth, json=b).status_code == 200


def test_skip_cannot_advance_an_expired_offer_at_write(client, offered, monkeypatch):
    driver, _, oid, a, _ = offered
    monkeypatch.setattr(isv, "_accept_write_clock", lambda _: literal(utcnow() + timedelta(minutes=5)))
    assert client.post(f"/instant/orders/{oid}/decline/v2", headers=driver["auth"], json=a).status_code == 409
    assert _body(client, driver["auth"]) == a
