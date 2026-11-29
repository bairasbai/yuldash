"""The exact Skip commits once; late reasons are analytics only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from threading import Barrier

import pytest
import test_taxi_accept_v2
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from test_taxi_bound_skip import _body, _rewrite_offer

from app import instant_service as isv
from app import taxi_skip_feedback as feedback
from app.account import delete_user_account
from app.db import engine
from app.models import OfferDecline, User
from app.timeutil import utcnow

offered = test_taxi_accept_v2.offered
fake_redis = test_taxi_accept_v2.fake_redis


def _skip(client, auth, url, offer):
    reply = client.post(f"{url}/decline/v3", headers=auth, json=offer)
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    assert set(reply.json()) == {"order_id", "released", "feedback_receipt"}
    assert reply.json()["released"] is True
    return reply.json()["feedback_receipt"]


def _reasons(oid):
    with Session(engine) as observer:
        return observer.exec(select(OfferDecline.reason).where(OfferDecline.order_id == oid)).all()


def test_late_feedback_cannot_change_fresh_offer_and_first_reason_wins(client, offered, monkeypatch):
    driver, _, oid, a, _ = offered
    auth = driver["auth"]
    url = f"/instant/orders/{oid}"
    receipt = _skip(client, auth, url, a)
    assert _reasons(oid) == []
    _rewrite_offer(oid, driver["id"], same_deadline=False)
    b = _body(client, auth)
    assert b != a
    assert client.post(f"{url}/decline/v3", headers=auth, json=a).status_code == 409

    def must_not_dispatch(*_args, **_kw):
        pytest.fail("feedback must not invoke dispatch")

    monkeypatch.setattr(isv, "try_offer_next", must_not_dispatch)
    reason_url = f"{url}/decline-feedback/v1"
    reply = client.post(reason_url, headers=auth, json={"receipt": receipt, "reason": "far"})
    assert reply.status_code == 204
    assert reply.content == b"" and reply.headers["cache-control"] == "no-store"
    assert client.post(reason_url, headers=auth, json={"receipt": receipt, "reason": "cheap"}).status_code == 204
    assert _reasons(oid) == ["far"]
    assert _body(client, auth) == b
    assert client.post(f"{url}/accept/v3", headers=auth, json=b).status_code == 200


def test_feedback_rejects_expired_or_wrong_owner_order_and_tampering(client, offered, monkeypatch):
    driver, rider, oid, a, _ = offered
    auth = driver["auth"]
    url = f"/instant/orders/{oid}"
    path = f"{url}/decline-feedback/v1"
    fake = "1999999999." + "1" * 64 + "." + "2" * 64
    assert client.post(path, headers=auth, json={"receipt": fake, "reason": "far"}).status_code == 409
    assert _body(client, auth) == a
    receipt = _skip(client, auth, url, a)
    data = {"receipt": receipt, "reason": "far"}
    assert client.post(path, json=data).status_code == 401
    assert client.post(path, headers=rider["auth"], json=data).status_code == 409
    wrong_path = f"/instant/orders/{oid + 1}/decline-feedback/v1"
    assert client.post(wrong_path, headers=auth, json=data).status_code == 409
    altered = ("a" if receipt[-1] != "a" else "b")
    assert client.post(path, headers=auth, json={**data, "receipt": receipt[:-1] + altered}).status_code == 409
    assert client.post(path, headers=auth, json={**data, "reason": "freeform"}).status_code == 422
    later = utcnow() + timedelta(minutes=10)
    monkeypatch.setattr(feedback, "utcnow", lambda: later)
    assert client.post(path, headers=auth, json=data).status_code == 409
    assert _reasons(oid) == []


def test_feedback_simultaneous_first_write_deduplicates(client, offered, monkeypatch):
    driver, _, oid, a, _ = offered
    auth = driver["auth"]
    url = f"/instant/orders/{oid}"
    receipt = _skip(client, auth, url, a)
    barrier = Barrier(2, timeout=8)
    original = feedback._slot

    def synchronized_check(*args):
        slot = original(*args)
        barrier.wait()
        return slot

    monkeypatch.setattr(feedback, "_slot", synchronized_check)

    def submit(reason):
        with closing(TestClient(client.app)) as other:
            return other.post(f"{url}/decline-feedback/v1", headers=auth,
                              json={"receipt": receipt, "reason": reason}).status_code

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(submit, ["cheap", "far"])) == [204, 204]
    reasons = _reasons(oid)
    assert len(reasons) == 1 and reasons[0] in ("cheap", "far")


def test_feedback_erased_with_driver_and_receipt_cannot_recreate_it(client, offered):
    driver, _, oid, a, _ = offered
    auth = driver["auth"]
    url = f"/instant/orders/{oid}"
    receipt = _skip(client, auth, url, a)
    data = {"receipt": receipt, "reason": "far"}
    endpoint = f"{url}/decline-feedback/v1"
    assert client.post(endpoint, headers=auth, json=data).status_code == 204
    assert _reasons(oid) == ["far"]
    with Session(engine) as s:
        delete_user_account(s, s.get(User, driver["id"]))
    assert _reasons(oid) == []
    assert client.post(endpoint, headers=auth, json=data).status_code == 401
    assert _reasons(oid) == []
