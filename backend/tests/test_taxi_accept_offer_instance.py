"""The confirmed driver decision must address the offer that was displayed."""
from datetime import UTC, timedelta

import pytest
import test_instant
from sqlmodel import Session
from test_instant import _offered_order

from app import instant_service as isv
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S

fake_redis = test_instant.fake_redis


def _state(oid):
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        return (order.status, order.driver_id, order.current_offer_driver_id,
                order.offer_expires_at, order.search_round, order.price_estimate)


def _reissue(oid):
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.offered_at += timedelta(seconds=20)
        order.offer_expires_at += timedelta(seconds=20)
        order.search_round += 1
        order.price_estimate += 42
        session.commit()


@pytest.mark.parametrize("when", ["before_request", "before_lock", "after_lock"])
def test_old_accept_never_accepts_same_driver_reissue(client, user_factory, fake_redis, monkeypatch, when):
    if when == "after_lock" and engine.dialect.name != "sqlite":
        pytest.skip("PostgreSQL prevents replacing an offer under the row lock")
    driver, _, offer = _offered_order(client, user_factory, fake_redis)
    oid = offer["id"]
    old_deadline = _state(oid)[3]
    accepted = []
    cleanup = []
    monkeypatch.setattr(isv, "_notify_transition", lambda _s, order, phase: accepted.append((order.id, phase)))
    monkeypatch.setattr(isv, "_cleanup_tried", cleanup.append)

    if when == "before_request":
        _reissue(oid)
    else:
        target = "driver_pause_until" if when == "before_lock" else "_settle_pickup_fee"
        original = getattr(isv, target)

        def replace_then_continue(*args, **kwargs):
            _reissue(oid)
            monkeypatch.setattr(isv, target, original)
            return original(*args, **kwargs)

        monkeypatch.setattr(isv, target, replace_then_continue)

    path = f"/instant/orders/{oid}/accept"
    expired_choice = client.post(
        path, headers=driver["auth"], json={"offer_expires_at": old_deadline.isoformat()},
    )
    assert expired_choice.status_code == 409, expired_choice.text
    assert expired_choice.json()["detail"]["code"] == "taxi_offer_changed"
    status, assigned, recipient, new_deadline, _round, price = _state(oid)
    assert (status, assigned, recipient) == (S.offered, None, driver["id"])
    assert new_deadline == old_deadline + timedelta(seconds=20)
    assert accepted == cleanup == []

    new_choice = {"offer_expires_at": new_deadline.replace(tzinfo=UTC).isoformat()}
    assert client.post(path, headers=driver["auth"], json=new_choice).status_code == 200
    assert client.post(path, headers=driver["auth"], json=new_choice).status_code == 409
    assert _state(oid) == (S.accepted, driver["id"], None, None, _round, price)
    assert accepted == [(oid, S.accepted)]
    assert cleanup == [oid]


@pytest.mark.parametrize("body", [None, {}])
def test_unversioned_clients_can_still_accept(client, user_factory, fake_redis, body):
    driver, _, offer = _offered_order(client, user_factory, fake_redis)
    response = client.post(f"/instant/orders/{offer['id']}/accept", headers=driver["auth"], json=body)
    assert response.status_code == 200, response.text


def test_changed_terms_after_admission_are_rejected_without_extending_offer(
    client, user_factory, fake_redis, monkeypatch,
):
    driver, _, offer = _offered_order(client, user_factory, fake_redis)
    oid = offer["id"]
    previous = _state(oid)
    real_pause = isv.driver_pause_until

    def change_terms(session, driver_id):
        with Session(engine) as editor:
            order = editor.get(InstantOrder, oid)
            order.price_estimate += 42
            editor.commit()
        return real_pause(session, driver_id)

    monkeypatch.setattr(isv, "driver_pause_until", change_terms)
    response = client.post(
        f"/instant/orders/{oid}/accept", headers=driver["auth"],
        json={"offer_expires_at": previous[3].isoformat()},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "taxi_offer_changed"
    assert _state(oid) == (*previous[:-1], previous[-1] + 42)


def test_nonempty_unparseable_deadline_cannot_fall_back_to_legacy(client, user_factory, fake_redis):
    driver, _, offer = _offered_order(client, user_factory, fake_redis)
    oid = offer["id"]
    previous = _state(oid)
    response = client.post(
        f"/instant/orders/{oid}/accept", headers=driver["auth"], json={"offer_expires_at": "invalid"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "taxi_offer_changed"
    assert _state(oid) == previous
