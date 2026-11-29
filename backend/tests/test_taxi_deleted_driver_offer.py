"""Deleting an offered driver releases the ride without waiting for that driver."""

from datetime import timedelta

import pytest
import test_instant
from sqlmodel import Session

from app import instant_service as isv
from app import taxi_worker
from app.db import engine
from app.models import InstantOrder, User
from app.models import InstantOrderStatus as S

fake_redis = test_instant.fake_redis


@pytest.mark.parametrize("outcome", ["backup", "no_backup", "cancelled", "polled", "cancel_during_match"])
def test_deleted_driver_releases_offer(client, user_factory, fake_redis, monkeypatch, outcome):
    old, passenger, order = test_instant._offered_order(client, user_factory, fake_redis)
    order_id = order["id"]
    url = f"/instant/orders/{order_id}"
    with Session(engine) as reader:
        original = reader.get(InstantOrder, order_id)
        tick = original.offered_at + timedelta(seconds=1)
        assert tick < original.offer_expires_at

    backup = None
    if outcome != "no_backup":
        backup = test_instant._driver_online(client, user_factory, "Replacement")
        test_instant._heartbeat(client, backup, test_instant.ORIG)
    sent = []
    monkeypatch.setattr(isv, "_push_offer", lambda _db, row, driver_id: sent.append((row.id, driver_id)))
    monkeypatch.setattr(isv, "utcnow", lambda: tick)
    monkeypatch.setattr(taxi_worker, "utcnow", lambda: tick)

    assert client.post("/me/delete", headers=old["auth"]).json() == {"ok": True}
    with Session(engine) as reader:
        assert reader.get(User, old["id"]) is None
        released = reader.get(InstantOrder, order_id)
        assert (released.status, released.current_offer_driver_id, released.offer_expires_at) == (
            S.searching, None, None,
        )
        assert released.search_round == 1

    if outcome == "cancelled":
        response = client.post(f"{url}/cancel", headers=passenger["auth"])
        assert response.status_code == 200
    if outcome == "polled":
        assert client.get(url, headers=passenger["auth"]).json()["status"] == "offered"

    if outcome == "cancel_during_match":
        pick = isv.candidates

        def cancel_after_pick(*args, **kwargs):
            found = pick(*args, **kwargs)
            assert found and found[0] == backup["id"]
            response = client.post(f"{url}/cancel", headers=passenger["auth"])
            assert response.status_code == 200
            return found

        monkeypatch.setattr(isv, "candidates", cancel_after_pick)

    # Fresh session, no remembered deletion request. Repeated ticks cannot publish twice.
    with Session(engine) as worker:
        moved = taxi_worker.advance_stale_offers(worker)
        assert (order_id in moved) == (outcome in {"backup", "no_backup", "cancel_during_match"})
        assert order_id not in taxi_worker.advance_stale_offers(worker)
    with Session(engine) as reader:
        result = reader.get(InstantOrder, order_id)
        if outcome in {"backup", "polled"}:
            assert (result.status, result.current_offer_driver_id, result.search_round) == (
                S.offered, backup["id"], 2,
            )
            assert result.offer_expires_at > tick
            assert sent == [(order_id, backup["id"])]
        else:
            assert result.status == (S.cancelled if outcome.startswith("cancel") else S.expired)
            assert result.current_offer_driver_id is None
            assert sent == []
