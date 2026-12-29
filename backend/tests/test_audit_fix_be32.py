"""BE32: dry-run фонового робота не расходует и не возвращает промоскидку."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlmodel import Session

from app import promo_ride, taxi_worker
from app.db import engine
from app.models import (
    InstantOrder,
    InstantOrderStatus as S,
    PromoCode,
    PromoRedemption,
    UserRole,
)
from app.timeutil import utcnow


def _seed_discounted_order(
    passenger_id: int,
    *,
    status: S,
    suffix: str,
    driver_id: int | None = None,
    old: bool = False,
    waiting_expired: bool = False,
) -> tuple[int, int, int]:
    now = utcnow()
    moved_at = now - timedelta(days=2) if old else now
    with Session(engine) as session:
        promo = PromoCode(
            code=f"BE32{suffix}{passenger_id}".upper(),
            title="BE32",
            kind=promo_ride.KIND,
            perk_value=100,
        )
        session.add(promo)
        session.commit()
        session.refresh(promo)

        order = InstantOrder(
            passenger_id=passenger_id,
            driver_id=driver_id,
            status=status,
            created_at=moved_at,
            accepted_at=moved_at if status == S.accepted else None,
            searching_at=moved_at,
            wait_until=(now - timedelta(minutes=1)) if waiting_expired else None,
            price_estimate=500,
            promo_discount_kop=10_000,
        )
        session.add(order)
        session.commit()
        session.refresh(order)

        redemption = PromoRedemption(
            promo_id=promo.id,
            user_id=passenger_id,
            discount_kop=10_000,
            used_order_id=order.id,
            used_at=now - timedelta(hours=1),
        )
        session.add(redemption)
        session.commit()
        session.refresh(redemption)
        return order.id, redemption.id, promo.id


def _row_snapshot(model, row_id: int) -> dict:
    """Все колонки, чтобы dry-run не спрятал побочное изменение в соседнем поле."""
    with Session(engine) as session:
        row = session.get(model, row_id)
        assert row is not None
        return {column.name: getattr(row, column.name) for column in model.__table__.columns}


def _snapshot(order_id: int, redemption_id: int, promo_id: int) -> dict:
    return {
        "order": _row_snapshot(InstantOrder, order_id),
        "redemption": _row_snapshot(PromoRedemption, redemption_id),
        "promo": _row_snapshot(PromoCode, promo_id),
    }


def test_dry_run_keeps_every_order_and_promo_field(
    client, user_factory, monkeypatch,
):
    passenger = user_factory("BE32 dry passenger")
    driver = user_factory("BE32 dry driver", role=UserRole.driver)
    stuck = _seed_discounted_order(
        passenger["id"], status=S.accepted, suffix="DRYA", driver_id=driver["id"], old=True,
    )
    waited = _seed_discounted_order(
        user_factory("BE32 dry wait")["id"], status=S.expired, suffix="DRYW",
        waiting_expired=True,
    )
    before = {"stuck": _snapshot(*stuck), "waited": _snapshot(*waited)}

    lock = Mock()
    release_locked = Mock()
    release_ids = Mock(return_value=0)
    push = Mock()
    share = Mock()
    monkeypatch.setattr(promo_ride, "lock_for_order_change", lock)
    monkeypatch.setattr(promo_ride, "release_locked", release_locked)
    monkeypatch.setattr(promo_ride, "release_ids", release_ids)
    monkeypatch.setattr(taxi_worker, "push_notification", push)
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", share)
    with Session(engine) as session:
        assert taxi_worker.close_stuck_orders(session, dry_run=True).count(stuck[0]) == 1
        assert taxi_worker.finish_expired_waits(session, dry_run=True).count(waited[0]) == 1

    push.assert_not_called()
    share.assert_not_called()
    lock.assert_not_called()
    release_locked.assert_not_called()
    release_ids.assert_not_called()

    after = {"stuck": _snapshot(*stuck), "waited": _snapshot(*waited)}
    assert after == before


@pytest.mark.parametrize("entrypoint", ["release", "release_ids"])
def test_release_refuses_an_active_order_even_if_its_id_is_passed_by_mistake(
    client, user_factory, entrypoint,
):
    passenger = user_factory(f"BE32 active {entrypoint}")
    ids = _seed_discounted_order(
        passenger["id"], status=S.accepted, suffix=entrypoint.upper(),
    )
    before = _snapshot(*ids)

    if entrypoint == "release":
        with Session(engine) as session:
            changed = promo_ride.release(session, session.get(InstantOrder, ids[0]))
        assert changed is False
    else:
        assert promo_ride.release_ids([ids[0]]) == 0

    assert _snapshot(*ids) == before


def test_real_worker_releases_only_orders_it_really_closed_and_is_idempotent(
    client, user_factory, monkeypatch,
):
    driver = user_factory("BE32 real driver", role=UserRole.driver)
    stuck = _seed_discounted_order(
        user_factory("BE32 real stuck")["id"], status=S.accepted, suffix="REALA",
        driver_id=driver["id"], old=True,
    )
    waited = _seed_discounted_order(
        user_factory("BE32 real wait")["id"], status=S.expired, suffix="REALW",
        waiting_expired=True,
    )
    fresh = _seed_discounted_order(
        user_factory("BE32 real fresh")["id"], status=S.accepted, suffix="REALF",
        driver_id=driver["id"], old=False,
    )
    fresh_before = _snapshot(*fresh)

    watched_order_ids = {stuck[0], waited[0], fresh[0]}
    pushes = Counter()
    shared = Counter()

    def record_push(_session, recipient_id, *_args, ref_id, **_kwargs):
        if ref_id in watched_order_ids:
            pushes[ref_id, recipient_id] += 1

    def record_share(_session, order, stage):
        if order.id in watched_order_ids:
            shared[order.id, stage] += 1

    monkeypatch.setattr(taxi_worker, "push_notification", record_push)
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", record_share)
    with Session(engine) as session:
        closed = taxi_worker.close_stuck_orders(session)
        finished = taxi_worker.finish_expired_waits(session)
        assert not watched_order_ids.intersection(taxi_worker.close_stuck_orders(session))
        assert not watched_order_ids.intersection(taxi_worker.finish_expired_waits(session))

    with Session(engine) as session:
        stuck_passenger = session.get(InstantOrder, stuck[0]).passenger_id
        waited_passenger = session.get(InstantOrder, waited[0]).passenger_id
    assert pushes == Counter({
        (stuck[0], stuck_passenger): 1,
        (stuck[0], driver["id"]): 1,
        (waited[0], waited_passenger): 1,
    })
    assert shared == Counter({(stuck[0], "cancelled"): 1})

    assert stuck[0] in closed
    assert waited[0] in finished
    assert _snapshot(*stuck)["order"]["status"] == S.cancelled
    assert _snapshot(*waited)["order"]["status"] == S.expired
    for ids in (stuck, waited):
        state = _snapshot(*ids)
        assert state["order"]["promo_discount_kop"] == 0
        assert state["redemption"]["used_order_id"] is None
        assert state["redemption"]["used_at"] is None

    assert fresh[0] not in closed
    assert _snapshot(*fresh) == fresh_before

    # Повтор не возвращает уже возвращённую скидку и не трогает живой контроль.
    assert promo_ride.release_ids([stuck[0], waited[0], fresh[0]]) == 0
    assert _snapshot(*fresh) == fresh_before


@pytest.fixture(params=["stuck", "waited"])
def discounted_worker_order(request, client, user_factory):
    passenger = user_factory("BE32 atomic passenger")
    if request.param == "stuck":
        driver = user_factory("BE32 atomic driver", role=UserRole.driver)
        ids = _seed_discounted_order(
            passenger["id"], status=S.accepted, suffix="ATOMICSTUCK", driver_id=driver["id"], old=True,
        )
        return taxi_worker.close_stuck_orders, ids, S.cancelled
    ids = _seed_discounted_order(passenger["id"], status=S.expired, suffix="ATOMICWAIT", waiting_expired=True)
    return taxi_worker.finish_expired_waits, ids, S.expired


def test_worker_commits_close_and_discount_release_together(discounted_worker_order, monkeypatch):
    run_worker, ids, expected_status = discounted_worker_order
    order_id = ids[0]
    before = _snapshot(*ids)
    observed = []
    notified = []
    release = promo_ride.release_locked

    def observe_release(session, order):
        if order.id == order_id:
            observed.append(_snapshot(*ids))
        return release(session, order)

    def observe_notification(_session, _recipient, *_args, ref_id, **_kwargs):
        if ref_id == order_id:
            notified.append(_snapshot(*ids))

    monkeypatch.setattr(promo_ride, "release_locked", observe_release)
    monkeypatch.setattr(taxi_worker, "push_notification", observe_notification)
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", Mock())
    with Session(engine) as session:
        assert run_worker(session).count(order_id) == 1

    after = _snapshot(*ids)
    assert observed == [before]
    assert notified and all(state == after for state in notified)
    assert after["order"]["status"] == expected_status
    assert after["order"]["wait_until"] is None
    assert after["order"]["promo_discount_kop"] == 0
    assert after["redemption"]["used_order_id"] is None
    assert after["redemption"]["used_at"] is None
    assert after["promo"] == before["promo"]


def test_worker_continues_after_failed_discount_release(discounted_worker_order, user_factory, monkeypatch):
    run_worker, first_ids, expected_status = discounted_worker_order
    stuck = expected_status == S.cancelled
    driver = user_factory("BE32 retry driver", role=UserRole.driver) if stuck else None
    second_ids = _seed_discounted_order(
        user_factory("BE32 second passenger")["id"],
        status=S.accepted if stuck else S.expired, suffix="ATOMICSECOND",
        driver_id=driver["id"] if driver else None, old=stuck, waiting_expired=not stuck,
    )
    records = {ids[0]: ids for ids in (first_ids, second_ids)}
    before = {oid: _snapshot(*ids) for oid, ids in records.items()}
    release = promo_ride.release_locked
    attempted = []
    notified = Counter()
    shared = []

    def fail_first_after_release(session, order):
        changed = release(session, order)
        if order.id in records:
            assert changed
            attempted.append(order.id)
            if len(attempted) == 1:
                raise RuntimeError("synthetic error after writing the promo release")
        return changed

    def capture(_session, _recipient, *_args, ref_id, **_kwargs):
        if ref_id in records:
            notified[ref_id] += 1

    def capture_share(_session, order, _stage):
        if order.id in records:
            shared.append(order.id)

    monkeypatch.setattr(promo_ride, "release_locked", fail_first_after_release)
    monkeypatch.setattr(taxi_worker, "push_notification", capture)
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", capture_share)
    with Session(engine) as session:
        closed = run_worker(session)
        failed_id, closed_id = attempted
        assert set(closed).intersection(records) == {closed_id}
        assert _snapshot(*records[failed_id]) == before[failed_id]
        assert notified[failed_id] == 0
        assert failed_id not in shared
        assert run_worker(session).count(failed_id) == 1
        assert set(run_worker(session)).isdisjoint(records)

    assert attempted == [failed_id, closed_id, failed_id]
    assert notified == Counter({oid: 2 if stuck else 1 for oid in records})
    assert shared == ([closed_id, failed_id] if stuck else [])
    for ids in records.values():
        after = _snapshot(*ids)
        assert after["order"]["status"] == expected_status
        assert after["order"]["promo_discount_kop"] == 0
        assert after["redemption"]["used_order_id"] is None


def test_worker_rechecks_order_after_acquiring_promo_lock(discounted_worker_order, monkeypatch):
    run_worker, ids, expected_status = discounted_worker_order
    order_id = ids[0]
    before = _snapshot(*ids)
    passenger_id = before["order"]["passenger_id"]
    lock = promo_ride.lock_for_order_change
    competing_changes = []

    def change_before_lock(session, user_id):
        if user_id == passenger_id:
            with Session(engine) as other:
                order = other.get(InstantOrder, order_id)
                if expected_status == S.cancelled:
                    order.status = S.done
                    order.done_at = utcnow()
                else:
                    order.wait_until = utcnow() + timedelta(minutes=5)
                other.add(order)
                other.commit()
            competing_changes.append(_snapshot(*ids))
        return lock(session, user_id)

    monkeypatch.setattr(promo_ride, "lock_for_order_change", change_before_lock)
    push = Mock()
    monkeypatch.setattr(taxi_worker, "push_notification", push)
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", Mock())
    with Session(engine) as session:
        assert order_id not in run_worker(session)

    assert len(competing_changes) == 1
    assert _snapshot(*ids) == competing_changes[0]
    assert competing_changes[0]["redemption"] == before["redemption"]
    assert competing_changes[0]["order"]["promo_discount_kop"] == before["order"]["promo_discount_kop"]
    assert not any(kw.get("ref_id") == order_id for _, kw in push.call_args_list)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL transaction locks")
def test_worker_waits_for_promo_transaction_before_closing(discounted_worker_order, monkeypatch):
    run_worker, ids, expected_status = discounted_worker_order
    order_id = ids[0]
    before = _snapshot(*ids)
    passenger_id = before["order"]["passenger_id"]
    lock = promo_ride.lock_for_order_change
    starting = Event()
    worker_pids = []

    def observe_lock(session, user_id):
        if user_id == passenger_id:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            worker_pids.append(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            starting.set()
        return lock(session, user_id)

    def run():
        with Session(engine) as session:
            return run_worker(session)

    monkeypatch.setattr(promo_ride, "lock_for_order_change", observe_lock)
    monkeypatch.setattr(taxi_worker, "push_notification", Mock())
    monkeypatch.setattr(taxi_worker.isv, "_notify_order_shares", Mock())
    with ThreadPoolExecutor(max_workers=1) as executor:
        with Session(engine) as holder:
            holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
            lock(holder, passenger_id)
            future = executor.submit(run)
            try:
                assert starting.wait(5), "worker did not ask for the passenger promo lock"
                assert worker_pids[0] != holder_pid
                deadline = monotonic() + 4
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                    while monotonic() < deadline:
                        blockers = observer.execute(
                            text("SELECT pg_blocking_pids(:pid)"), {"pid": worker_pids[0]},
                        ).scalar_one()
                        if holder_pid in blockers:
                            break
                        assert not future.done(), "worker finished without waiting on the promo transaction"
                        sleep(0.025)
                    else:
                        pytest.fail("PostgreSQL did not confirm that the worker waited")
                assert _snapshot(*ids) == before
            finally:
                holder.rollback()
            assert future.result(10).count(order_id) == 1

    after = _snapshot(*ids)
    assert after["order"]["status"] == expected_status
    assert after["order"]["promo_discount_kop"] == 0
    assert after["redemption"]["used_order_id"] is None
