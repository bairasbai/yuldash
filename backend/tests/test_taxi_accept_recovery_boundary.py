"""Server witnesses for the two sides of the guarded Taxi Accept send boundary."""
from contextlib import closing
from datetime import timedelta

import httpx
import pytest
import test_instant
from fastapi.testclient import TestClient
from sqlmodel import Session
from test_instant import _offered_order

from app import instant_service as isv
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S

fake_redis = test_instant.fake_redis


def _offer_choice(client, driver):
    response = client.get("/instant/driver/offer", headers=driver["auth"])
    assert response.status_code == 200, response.text
    offer = response.json()["offer"]
    return offer["id"], {
        "offer_expires_at": offer["offer_expires_at"],
        "offer_revision": offer["accept_offer_revision"],
    }


def _status(client, driver, oid, choice):
    response = client.get("/instant/driver/accept-status/v1", headers=driver["auth"], params={
        "order_id": oid, "offer_expires_at": choice["offer_expires_at"],
    })
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["state"]


def test_reserved_before_send_reissue_is_still_unknown_not_a_client_release(
    client, user_factory, fake_redis, monkeypatch,
):
    driver, _, _ = _offered_order(client, user_factory, fake_redis)
    oid, original = _offer_choice(client, driver)
    path = f"/instant/orders/{oid}/accept/v1"
    writes = []

    async def observe(scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST" and scope["path"] == path:
            writes.append(scope["path"])
        await client.app(scope, receive, send)

    # The marker is local to the client. This server fixture deliberately sends
    # no Accept for A; it models the matcher saving a replacement in a new session.
    with Session(engine) as editor:
        row = editor.get(InstantOrder, oid)
        row.offered_at += timedelta(seconds=20)
        row.offer_expires_at += timedelta(seconds=20)
        row.search_round += 1
        editor.commit()

    notify = []
    monkeypatch.setattr(isv, "_notify_transition", lambda _s, order, phase: notify.append((order.id, phase)))
    with closing(TestClient(observe)) as reopened:
        assert _status(reopened, driver, oid, original) == "unknown"
        new_oid, fresh = _offer_choice(reopened, driver)
        assert new_oid == oid and fresh != original
        assert writes == notify == []
        # This directly exercises the server's B endpoint, not local slot release.
        response = reopened.post(path, headers=driver["auth"], json=fresh)
        assert response.status_code == 200, response.text
        assert _status(reopened, driver, oid, fresh) == "assigned"
    assert writes == [path]
    assert notify == [(oid, S.accepted)]


def test_server_commit_survives_lost_response_and_opening_new_http_client(
    client, user_factory, fake_redis, monkeypatch,
):
    driver, _, _ = _offered_order(client, user_factory, fake_redis)
    oid, choice = _offer_choice(client, driver)
    path = f"/instant/orders/{oid}/accept/v1"
    http_codes = []
    writes = []
    notify = []
    monkeypatch.setattr(isv, "_notify_transition", lambda _s, order, phase: notify.append((order.id, phase)))

    async def drop_accept_response(scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != path:
            await client.app(scope, receive, send)
            return
        writes.append(scope["path"])

        async def discard(message):
            if message["type"] == "http.response.start":
                http_codes.append(message["status"])

        await client.app(scope, receive, discard)
        raise httpx.ReadError("synthetic response lost after server handled Accept")

    with closing(TestClient(drop_accept_response)) as interrupted, pytest.raises(httpx.ReadError, match="synthetic response lost"):
        interrupted.post(path, headers=driver["auth"], json=choice)
    assert http_codes == [200]
    with closing(TestClient(drop_accept_response)) as reopened:
        assert _status(reopened, driver, oid, choice) == "assigned"
        assert _status(reopened, driver, oid, choice) == "assigned"
    with Session(engine) as reader:
        assigned = reader.get(InstantOrder, oid)
        assert (assigned.status, assigned.driver_id) == (S.accepted, driver["id"])
    assert writes == [path]
    assert notify == [(oid, S.accepted)]
