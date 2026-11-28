"""The additive v2 HTTP route records the exact guarded assignment."""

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
from app.taxi_accept_attempt import Outcome, offer_attempt, read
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


def test_v2_commit_survives_interrupted_reply_and_duplicate_does_not_write(
    client, offered, monkeypatch,
):
    driver, _rider, oid, body, key = offered
    events = []

    def interrupt(_session, row, phase):
        events.append((row.id, phase))
        raise ConnectionError("interrupted after commit")

    monkeypatch.setattr(isv, "_notify_transition", interrupt)
    endpoint = f"/instant/orders/{oid}/accept/v2"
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


def test_v1_remains_compatible_without_claiming_v2_evidence(client, offered):
    driver, _rider, oid, body, key = offered
    response = client.post(f"/instant/orders/{oid}/accept/v1", headers=driver["auth"], json=body)
    assert response.status_code == 200, response.text
    with Session(engine) as reader:
        assert read(reader, key, settings.jwt_secret.encode()) is None
