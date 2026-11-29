"""A committed Skip must not strand the ride or undo the passenger's cancellation."""

from contextlib import closing
from datetime import timedelta

import pytest
import test_instant
import test_taxi_accept_v2
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import instant_service as isv
from app import taxi_worker
from app.config import settings
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S
from app.timeutil import utcnow

offered = test_taxi_accept_v2.offered
fake_redis = test_taxi_accept_v2.fake_redis


def _backup(client, user_factory, pickup=test_instant.ORIG):
    second = test_instant._driver_online(client, user_factory, "Backup")
    test_instant._heartbeat(client, second, pickup)
    return second


@pytest.mark.parametrize("next_candidate", [True, False])
def test_worker_recovers_after_committed_skip_without_a_second_skip(
    client, fake_redis, user_factory, monkeypatch, next_candidate,
):
    # The worker scans the shared test database. Give this pair its own pickup area
    # so a due order from another test cannot reserve the backup driver first.
    pickup = (53.9672, 57.1037)
    destination = (53.9754, 57.1151)
    driver = test_instant._driver_online(client, user_factory, "SkipOriginal")
    test_instant._heartbeat(client, driver, pickup)
    rider = user_factory("SkipPassenger")
    order = test_instant._create_order(client, rider, frm=pickup, to=destination)
    assert order["status"] == "offered"
    oid = order["id"]
    shown = client.get("/instant/driver/offer", headers=driver["auth"]).json()["offer"]
    assert shown["id"] == oid
    offer = {"offer_expires_at": shown["offer_expires_at"], "offer_revision": shown["accept_offer_revision"]}
    backup_id = _backup(client, user_factory, pickup)["id"] if next_candidate else None
    url = f"/instant/orders/{oid}"

    def interrupt(*args, **kwargs):
        raise ConnectionError("stop after release")

    with monkeypatch.context() as patch:
        patch.setattr(isv, "try_offer_next", interrupt)
        with pytest.raises(ConnectionError, match="stop after release"):
            client.post(f"{url}/decline/v2", headers=driver["auth"], json=offer)
    with Session(engine) as observer:
        row = observer.get(InstantOrder, oid)
        assert (row.status, row.current_offer_driver_id, row.wait_until, row.scheduled_at) == (
            S.searching, None, None, None,
        )
    later = utcnow() + timedelta(minutes=settings.order_retry_every_min + 1)
    monkeypatch.setattr(taxi_worker, "utcnow", lambda: later)
    with Session(engine) as restarted_worker:
        assert oid in taxi_worker.advance_stale_offers(restarted_worker, dry_run=True)
        assert restarted_worker.get(InstantOrder, oid).status == S.searching
        assert oid in taxi_worker.run_once(restarted_worker)["offers_advanced"]
        assert oid not in taxi_worker.advance_stale_offers(restarted_worker)
    with closing(TestClient(client.app)) as reopened:
        payload = reopened.get(url, headers=rider["auth"]).json()
        assert payload["status"] == ("offered" if next_candidate else "expired")
    with Session(engine) as observer:
        assert observer.get(InstantOrder, oid).current_offer_driver_id == backup_id


@pytest.mark.parametrize("next_candidate", [True, False])
def test_cancel_committed_during_rematch_wins(
    client, offered, user_factory, monkeypatch, next_candidate,
):
    driver, rider, oid, offer, _ = offered
    if next_candidate:
        _backup(client, user_factory)
    sent = []
    standby = []
    notices = []
    url = f"/instant/orders/{oid}"
    original = isv.candidates

    def cancel_before_result(*args, **kwargs):
        result = original(*args, **kwargs)
        standby.append(bool(result))
        with closing(TestClient(client.app)) as passenger:
            response = passenger.post(f"{url}/cancel", headers=rider["auth"])
            assert response.status_code == 200
            assert response.json()["status"] == "cancelled"
        return result

    monkeypatch.setattr(isv, "candidates", cancel_before_result)
    monkeypatch.setattr(isv, "_push_offer", lambda _db, order, did: sent.append((order.id, did)))
    monkeypatch.setattr(isv, "push_bilingual", lambda *_args, **kwargs: notices.append(kwargs))
    reply = client.post(f"{url}/decline/v2", headers=driver["auth"], json=offer)
    assert reply.status_code == 200
    assert standby == [next_candidate]
    assert client.get(url, headers=rider["auth"]).json()["status"] == "cancelled"
    assert sent == []
    assert not any(n.get("data", {}).get("status") == "expired" for n in notices)


def test_recovery_and_first_rematch_publish_only_one_offer(client, offered, user_factory, monkeypatch):
    driver, rider, oid, offer, _ = offered
    backup = _backup(client, user_factory)
    url = f"/instant/orders/{oid}"
    recorded = []
    original = isv.candidates
    later = utcnow() + timedelta(minutes=settings.order_retry_every_min + 1)
    monkeypatch.setattr(taxi_worker, "utcnow", lambda: later)

    def resume_before_original_result(*args, **kwargs):
        result = original(*args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(isv, "candidates", original)
            with Session(engine) as restarted_worker:
                assert oid in taxi_worker.advance_stale_offers(restarted_worker)
        return result

    monkeypatch.setattr(isv, "candidates", resume_before_original_result)
    monkeypatch.setattr(isv, "_push_offer", lambda _db, row, did: recorded.append((row.id, did)))
    reply = client.post(f"{url}/decline/v2", headers=driver["auth"], json=offer)
    assert reply.status_code == 200
    assert client.get(url, headers=rider["auth"]).json()["status"] == "offered"
    with Session(engine) as observer:
        assert observer.get(InstantOrder, oid).search_round == 2
    assert [event for event in recorded if event[0] == oid] == [(oid, backup["id"])]
