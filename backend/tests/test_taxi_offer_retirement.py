"""Proven, expired v2 attempts can be sealed without declining the offer."""

from datetime import timedelta

import pytest
import test_instant
import test_taxi_accept_v2
from sqlalchemy import literal
from sqlmodel import Session, select
from test_taxi_accept_v2 import _outcome

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S
from app.taxi_accept_attempt import offer_attempt, offer_proof
from app.taxi_accept_attempt_models import TaxiAcceptAttempt
from app.timeutil import utcnow

fake_redis = test_instant.fake_redis
offered = test_taxi_accept_v2.offered


def _retire(client, oid, auth, body, proof, *, version="v2"):
    result = client.post(f"/instant/orders/{oid}/accept-retirement/{version}",
                         headers=auth, json={**body, "offer_proof": proof})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


@pytest.mark.parametrize("version", ["v2", "v3"])
def test_no_retirement_of_live_offer_and_committed_result_is_not_overwritten(client, offered, version):
    driver, rider, oid, body, key = offered
    auth = driver["auth"]
    proof = offer_proof(key, settings.jwt_secret.encode())
    assert _retire(client, oid, rider["auth"], body, proof, version=version) == {"state": "unknown"}
    assert _retire(client, oid, auth, body, proof, version=version) == {"state": "unknown"}
    assert _outcome(client, auth, oid, body).json() == {"state": "unknown"}
    r = client.post(f"/instant/orders/{oid}/accept/{version}", headers=auth, json=body)
    assert r.status_code == 200, r.text
    assert _retire(client, oid, auth, body, proof, version=version) == {"state": "committed"}


def test_expired_attempt_seals_without_touching_dispatch_or_fresh_same_order(client, offered):
    driver, rider, oid, _body, _key = offered
    auth = driver["auth"]
    secret = settings.jwt_secret.encode()
    # Test-only snapshot and proof for A as it looked before it expired.
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.offer_expires_at = utcnow() - timedelta(seconds=2)
        session.commit()
        deadline = order.offer_expires_at.isoformat()
        revision = isv.accept_offer_revision(isv.capture_offer_for_accept(order))
        round_a = order.search_round
    body = {"offer_expires_at": deadline, "offer_revision": revision}
    proof = offer_proof(offer_attempt(secret, driver["id"], oid, deadline, revision), secret)
    assert _retire(client, oid, auth, body, "0" * 64) == {"state": "unknown"}
    assert _retire(client, oid, rider["auth"], body, proof) == {"state": "unknown"}
    assert _retire(client, oid, auth, body, proof) == {"state": "retired"}
    assert _retire(client, oid, auth, body, proof) == {"state": "retired"}
    assert _outcome(client, auth, oid, body).json() == {"state": "retired"}
    assert client.post(f"/instant/orders/{oid}/accept/v2", headers=auth, json=body).status_code == 409
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert (order.status, order.driver_id, order.search_round, order.offer_expires_at.isoformat()) == (
            S.offered, None, round_a, deadline,
        )
        order.offer_expires_at = utcnow() + timedelta(seconds=30)
        order.to_text = "Новое предложение"
        session.commit()
    b = client.get("/instant/driver/offer", headers=auth).json()["offer"]
    body_b = {"offer_expires_at": b["offer_expires_at"], "offer_revision": b["accept_offer_revision"]}
    assert client.post(f"/instant/orders/{oid}/accept/v2", headers=auth, json=body_b).status_code == 200
    assert _outcome(client, auth, oid, body).json() == {"state": "retired"}


def test_long_offline_cutoff_is_v3_only_and_fences_its_write_without_new_receipt(client, offered, monkeypatch):
    driver, rider, oid, _body, _key = offered
    auth = driver["auth"]
    secret = settings.jwt_secret.encode()
    deadline = utcnow() - timedelta(hours=25)
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.offer_expires_at = deadline
        session.commit()
        revision = isv.accept_offer_revision(isv.capture_offer_for_accept(order))
    body = {"offer_expires_at": deadline.isoformat(), "offer_revision": revision}
    proof = offer_proof(offer_attempt(secret, driver["id"], oid, deadline.isoformat(), revision), secret)
    assert _retire(client, oid, auth, body, proof) == {"state": "unknown"}
    with Session(engine) as session:
        assert session.get(InstantOrder, oid).accept_v2_closed_through is None
    assert _retire(client, oid, rider["auth"], body, proof, version="v3") == {"state": "unknown"}
    with Session(engine) as session:
        assert session.get(InstantOrder, oid).accept_v2_closed_through is None
    assert _retire(client, oid, auth, body, proof, version="v3") == {"state": "obsolete"}
    assert _retire(client, oid, auth, body, proof, version="v3") == {"state": "obsolete"}
    assert _retire(client, oid, auth, body, proof) == {"state": "unknown"}
    assert _outcome(client, auth, oid, body).json() == {"state": "unknown"}

    with monkeypatch.context() as patch:
        # Even if both deadline clocks regress, the durable cutoff still fences the v3 write.
        earlier = deadline - timedelta(seconds=5)
        patch.setattr(isv, "utcnow", lambda: earlier)
        patch.setattr(isv, "_accept_write_clock", lambda _: literal(earlier))
        from app.routers import instant

        patch.setattr(instant, "utcnow", lambda: earlier)
        delayed = client.post(f"/instant/orders/{oid}/accept/v3", headers=auth, json=body)
        assert delayed.status_code == 409, delayed.text

    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert (order.status, order.driver_id, order.accept_v2_closed_through) == (S.offered, None, deadline)
        assert session.exec(select(TaxiAcceptAttempt).where(TaxiAcceptAttempt.order_id == oid)).first() is None
        older = deadline - timedelta(hours=1)
        older_body = {**body, "offer_expires_at": older.isoformat()}
        older_proof = offer_proof(offer_attempt(secret, driver["id"], oid, older.isoformat(), revision), secret)
        assert _retire(client, oid, auth, older_body, older_proof, version="v3") == {"state": "obsolete"}
        session.refresh(order)
        assert order.accept_v2_closed_through == deadline
        order.offer_expires_at = utcnow() + timedelta(seconds=30)
        order.to_text = "Новое предложение"
        session.commit()
    fresh = client.get("/instant/driver/offer", headers=auth).json()["offer"]
    fresh_body = {"offer_expires_at": fresh["offer_expires_at"], "offer_revision": fresh["accept_offer_revision"]}
    accepted = client.post(f"/instant/orders/{oid}/accept/v3", headers=auth, json=fresh_body)
    assert accepted.status_code == 200 and accepted.headers["cache-control"] == "no-store"
    assert _outcome(client, auth, oid, fresh_body).json() == {"state": "committed"}
    assert client.post(f"/instant/orders/{oid}/accept/v3", headers=auth, json=fresh_body).status_code == 409
