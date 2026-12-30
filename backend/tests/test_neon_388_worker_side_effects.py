"""Neon №388: dry-run leaves worker side effects untouched; real retries are idempotent."""

from collections import Counter
from unittest.mock import Mock

import pytest
from sqlmodel import Session

from app import promo_ride, taxi_worker
from app.db import engine
from app.models import InstantOrderStatus as S, UserRole
from test_audit_fix_be32 import _seed_discounted_order, _snapshot


@pytest.fixture
def orders_with_worker_deadlines(client, user_factory):
    driver = user_factory("Synthetic worker driver", role=UserRole.driver)
    stuck = _seed_discounted_order(
        user_factory("Synthetic stuck passenger")["id"], status=S.accepted,
        suffix="N388STUCK", driver_id=driver["id"], old=True,
    )
    waited = _seed_discounted_order(
        user_factory("Synthetic wait passenger")["id"], status=S.expired,
        suffix="N388WAIT", waiting_expired=True,
    )
    fresh = _seed_discounted_order(
        user_factory("Synthetic fresh passenger")["id"], status=S.accepted,
        suffix="N388FRESH", driver_id=driver["id"],
    )
    return stuck, waited, fresh, driver["id"]


def test_dry_worker_calculates_without_notifying_or_releasing(orders_with_worker_deadlines, monkeypatch):
    stuck, waited, fresh, _ = orders_with_worker_deadlines
    before = [_snapshot(*order) for order in (stuck, waited, fresh)]
    push, share, release = Mock(), Mock(), Mock(return_value=0)
    monkeypatch.setattr(taxi_worker, "push_notification", push)
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", share)
    monkeypatch.setattr(promo_ride, "release_ids", release)

    with Session(engine) as session:
        cancelled = taxi_worker.close_stuck_orders(session, dry_run=True)
        completed_waits = taxi_worker.finish_expired_waits(session, dry_run=True)

    assert cancelled.count(stuck[0]) == completed_waits.count(waited[0]) == 1
    assert fresh[0] not in cancelled and fresh[0] not in completed_waits
    push.assert_not_called()
    share.assert_not_called()
    release.assert_not_called()
    assert [_snapshot(*order) for order in (stuck, waited, fresh)] == before


def test_real_worker_notifies_expected_recipients_once_on_retry(orders_with_worker_deadlines, monkeypatch):
    stuck, waited, fresh, driver_id = orders_with_worker_deadlines
    stuck_before, waited_before, fresh_before = (_snapshot(*order) for order in (stuck, waited, fresh))
    watched = {stuck[0], waited[0], fresh[0]}
    pushes = Counter()
    shares = Counter()

    def record_push(_session, recipient_id, *_args, ref_id, **_kwargs):
        if ref_id in watched:
            pushes[ref_id, recipient_id] += 1

    def record_share(_session, order, stage):
        if order.id in watched:
            shares[order.id, stage] += 1

    monkeypatch.setattr(taxi_worker, "push_notification", record_push)
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", record_share)

    with Session(engine) as session:
        assert taxi_worker.close_stuck_orders(session).count(stuck[0]) == 1
        assert taxi_worker.finish_expired_waits(session).count(waited[0]) == 1
        processed = [_snapshot(*order) for order in (stuck, waited, fresh)]
        assert watched.isdisjoint(taxi_worker.close_stuck_orders(session))
        assert watched.isdisjoint(taxi_worker.finish_expired_waits(session))

    assert pushes == Counter({
        (stuck[0], stuck_before["order"]["passenger_id"]): 1,
        (stuck[0], driver_id): 1,
        (waited[0], waited_before["order"]["passenger_id"]): 1,
    })
    assert shares == Counter({(stuck[0], "cancelled"): 1})
    assert [_snapshot(*order) for order in (stuck, waited, fresh)] == processed
    assert processed[2] == fresh_before
