"""The additive v2/v3 HTTP routes record the exact guarded assignment."""

from contextlib import closing
from dataclasses import replace

import pytest
import test_instant
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from test_instant import _offered_order

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S
from app.taxi_accept_attempt import Outcome, offer_attempt, read, stage
from app.taxi_accept_attempt_models import TaxiAcceptAttempt

fake_redis = test_instant.fake_redis


@pytest.fixture
def offered(client, user_factory, fake_redis):
    driver, rider, order = _offered_order(client, user_factory, fake_redis)
    oid = order["id"]
    shown = client.get("/instant/driver/offer", headers=driver["auth"]).json()["offer"]
    body = {"offer_expires_at": shown["offer_expires_at"], "offer_revision": shown["accept_offer_revision"]}
    key = offer_attempt(settings.jwt_secret.encode(), driver["id"], oid,
                        body["offer_expires_at"], body["offer_revision"])
    return driver, rider, oid, body, key


@pytest.mark.parametrize("version", ["v2", "v3"])
def test_commit_survives_interrupted_reply_and_duplicate_does_not_write(
    client, offered, monkeypatch, version,
):
    driver, _rider, oid, body, key = offered
    events = []

    def interrupt(_session, row, phase):
        events.append((row.id, phase))
        raise ConnectionError("interrupted after commit")

    monkeypatch.setattr(isv, "_notify_transition", interrupt)
    endpoint = f"/instant/orders/{oid}/accept/{version}"
    with pytest.raises(ConnectionError, match="interrupted after commit"):
        client.post(endpoint, headers=driver["auth"], json=body)
    with Session(engine) as reader:
        row = reader.get(InstantOrder, oid)
        assert (row.status, row.driver_id) == (S.accepted, driver["id"])
        assert read(reader, key, settings.jwt_secret.encode()) == Outcome.committed
        assert read(reader, replace(key, revision="1" * 64), settings.jwt_secret.encode()) is None
    with closing(TestClient(client.app)) as reopened:
        current = reopened.get("/instant/driver/current-order", headers=driver["auth"])
        assert current.json() == {"order_id": oid}
        recovered = reopened.get(f"/instant/orders/{oid}", headers=driver["auth"]).json()
        assert (recovered["id"], recovered["role"], recovered["driver_id"], recovered["status"]) == (
            oid, "driver", driver["id"], S.accepted,
        )
        assert _outcome(reopened, driver["auth"], oid, body).json() == {"state": "committed"}
        assert reopened.post(endpoint, headers=driver["auth"], json=body).status_code == 409
    assert events == [(oid, S.accepted)]
    with Session(engine) as reader:
        rows = reader.exec(select(TaxiAcceptAttempt).where(TaxiAcceptAttempt.order_id == oid)).all()
        assert len(rows) == 1 and rows[0].attempt_id == key.attempt_id


def test_v2_requires_exact_driver_and_displayed_terms(client, offered):
    driver, rider, oid, body, key = offered
    endpoint = f"/instant/orders/{oid}/accept/v2"
    assert client.post(endpoint, json=body).status_code == 401
    assert client.post(endpoint, headers=rider["auth"], json=body).status_code == 409
    altered = {**body, "offer_expires_at": body["offer_expires_at"] + "Z"}
    assert client.post(endpoint, headers=driver["auth"], json=altered).status_code == 409
    missing = {"offer_expires_at": body["offer_expires_at"]}
    assert client.post(endpoint, headers=driver["auth"], json=missing).status_code == 422
    with Session(engine) as reader:
        assert reader.get(InstantOrder, oid).status == S.offered
        assert read(reader, key, settings.jwt_secret.encode()) is None
    response = client.post(endpoint, headers=driver["auth"], json=body)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"



def test_v3_accept_response_and_late_skip_use_the_same_exact_offer(client, offered):
    driver, _rider, oid, body, _key = offered
    auth = driver["auth"]
    base = f"/instant/orders/{oid}"
    shown = client.get("/instant/driver/offer", headers=auth).json()["offer"]
    assert len(shown["accept_offer_proof"]) == 64
    assert client.get("/instant/driver/current-order", headers=auth).json() == {"order_id": None}

    response = client.post(f"{base}/accept/v3", headers=auth, json=body)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    accepted = response.json()
    assert (accepted["id"], accepted["role"], accepted["driver_id"], accepted["status"]) == (
        oid, "driver", driver["id"], S.accepted,
    )
    late_skip = client.post(f"{base}/decline/v3", headers=auth, json=body)
    assert late_skip.status_code == 409
    assert late_skip.json()["detail"]["code"] == "taxi_offer_changed"
    assert "feedback_receipt" not in late_skip.json()
    assert client.get("/instant/driver/current-order", headers=auth).json() == {"order_id": oid}
    assert _outcome(client, auth, oid, body).json() == {"state": "committed"}


def test_v1_remains_compatible_without_claiming_v2_evidence(client, offered):
    driver, _rider, oid, body, key = offered
    response = client.post(f"/instant/orders/{oid}/accept/v1", headers=driver["auth"], json=body)
    assert response.status_code == 200, response.text
    with Session(engine) as reader:
        assert read(reader, key, settings.jwt_secret.encode()) is None


def _outcome(client, auth, oid, body):
    return client.get("/instant/driver/accept-status/v2", headers=auth, params={"order_id": oid, **body})


def test_exact_read_is_private_and_survives_detachment(client, offered):
    driver, rider, oid, body, _key = offered
    auth = driver["auth"]
    assert _outcome(client, {}, oid, body).status_code == 401
    assert _outcome(client, auth, oid, body).json() == {"state": "unknown"}
    assert client.post(f"/instant/orders/{oid}/accept/v2", headers=auth, json=body).status_code == 200
    recorded = _outcome(client, auth, oid, body)
    assert recorded.headers["cache-control"] == "no-store"
    assert recorded.json() == {"state": "committed"}
    other = _outcome(client, rider["auth"], oid, body)
    missing = _outcome(client, auth, 2**31 - 1, body)
    changed = _outcome(client, auth, oid, {**body, "offer_revision": "a" * 64})
    deadline = _outcome(client, auth, oid, {**body, "offer_expires_at": body["offer_expires_at"] + "Z"})
    assert all(r.status_code == 200 and r.headers["cache-control"] == "no-store"
               and r.json() == {"state": "unknown"} for r in (other, missing, changed, deadline))
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.status = S.searching
        order.driver_id = None
        session.add(order)
        session.commit()
    assert _outcome(client, auth, oid, body).json() == {"state": "committed"}
    assert client.get("/instant/driver/current-order", headers=auth).json() == {"order_id": None}


def test_old_client_can_assign_without_new_evidence(client, offered):
    driver, _rider, oid, body, _key = offered
    auth = driver["auth"]
    assert client.post(f"/instant/orders/{oid}/accept/v1", headers=auth, json=body).status_code == 200
    assert _outcome(client, auth, oid, body).json() == {"state": "unknown"}
    assert client.get("/instant/driver/current-order", headers=auth).json() == {"order_id": oid}


def test_seeded_retirement_shares_the_exact_http_slot_and_read_does_not_clear_it(client, offered):
    # Storage-level setup only: no endpoint is allowed to retire a live offer yet.
    driver, _rider, oid, body, key = offered
    auth = driver["auth"]
    with Session(engine) as session:
        assert stage(session, key, settings.jwt_secret.encode(), Outcome.retired)
        session.commit()
    assert _outcome(client, auth, oid, body).json() == {"state": "retired"}
    assert client.post(f"/instant/orders/{oid}/accept/v2", headers=auth, json=body).status_code == 409
    assert _outcome(client, auth, oid, body).json() == {"state": "retired"}
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert (order.status, order.driver_id) == (S.offered, None)
