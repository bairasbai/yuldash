from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import delete, text
from sqlmodel import Session

from app import cleanup, promo_ride
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as Status, PromoCode, PromoRedemption, UserRole
from app.timeutil import utcnow


def _seed_order(passenger, driver, status, now, *, stale=True, waiting=False):
    old = now - timedelta(hours=cleanup.settings.taxi_stale_hours + 1)
    with Session(engine) as session:
        promo = PromoCode(
            code=f"NIGHT{passenger}", title="Synthetic nightly promo", kind=promo_ride.KIND, perk_value=75,
        )
        order = InstantOrder(
            passenger_id=passenger, driver_id=driver, status=status,
            created_at=old if stale and status != Status.scheduled else now,
            scheduled_at=old if status == Status.scheduled and stale else None,
            wait_until=now + timedelta(minutes=6) if waiting else None,
            price_estimate=500, promo_discount_kop=7500,
        )
        session.add_all((promo, order))
        session.flush()
        redemption = PromoRedemption(
            promo_id=promo.id, user_id=passenger, discount_kop=7500, used_order_id=order.id, used_at=old,
        )
        session.add(redemption)
        session.flush()
        ids = order.id, redemption.id, promo.id
        session.commit()
    return ids


@pytest.fixture
def seed_order():
    records = []

    def make(*args, **kwargs):
        order_id, redemption_id, promo_id = _seed_order(*args, **kwargs)
        records.append((order_id, redemption_id, promo_id))
        return order_id, redemption_id

    yield make
    # The application test client shares its database for the whole test session.
    with Session(engine) as session:
        for order_id, redemption_id, promo_id in records:
            session.execute(delete(PromoRedemption).where(PromoRedemption.id == redemption_id))
            session.execute(delete(InstantOrder).where(InstantOrder.id == order_id))
            session.execute(delete(PromoCode).where(PromoCode.id == promo_id))
        session.commit()


def snapshot(ids):
    with Session(engine) as session:
        order = session.get(InstantOrder, ids[0])
        redemption = session.get(PromoRedemption, ids[1])
        return order.status, order.promo_discount_kop, redemption.used_order_id, redemption.used_at


@pytest.mark.parametrize("status", [Status.accepted, Status.arriving, Status.scheduled])
@pytest.mark.parametrize("failure", ["exception", "unconfirmed"])
def test_cleanup_promo_failure_rolls_back_only_its_order(client, user_factory, monkeypatch, seed_order, status, failure):
    now = utcnow()
    driver = user_factory("Synthetic driver", role=UserRole.driver)["id"]
    passenger = user_factory("Synthetic passenger with failed cleanup")["id"]
    other_passenger = user_factory("Synthetic passenger with successful cleanup")["id"]
    affected = seed_order(passenger, None if status == Status.scheduled else driver, status, now)
    neighbor = seed_order(other_passenger, driver, Status.accepted, now)
    received = []
    monkeypatch.setattr(cleanup, "_notify_closed", lambda kind, pairs: received.extend((kind, *pair) for pair in pairs))
    original = promo_ride.release_locked
    before = snapshot(affected)

    def fail_after_releasing(session, order):
        released = original(session, order)
        if order.id != affected[0]:
            return released
        assert released
        if failure == "exception":
            raise RuntimeError("Synthetic failure after releasing discount")
        return False

    monkeypatch.setattr(promo_ride, "release_locked", fail_after_releasing)
    assert cleanup.close_stale_orders(now=now) == 1
    assert snapshot(affected) == before
    assert snapshot(neighbor) == (Status.cancelled, 0, None, None)
    assert received == [("order", neighbor[0], driver), ("order_pax", neighbor[0], other_passenger)]

    received.clear()
    monkeypatch.setattr(promo_ride, "release_locked", original)
    assert cleanup.close_stale_orders(now=now) == 1
    assert snapshot(affected) == (
        Status.expired if status == Status.scheduled else Status.cancelled, 0, None, None,
    )
    assert received == ([] if status == Status.scheduled else [
        ("order", affected[0], driver), ("order_pax", affected[0], passenger),
    ])
    received.clear()
    assert cleanup.close_stale_orders(now=now) == 0
    assert received == []


@pytest.mark.parametrize("status", [Status.accepted, Status.scheduled])
def test_cleanup_rechecks_a_transition_that_won_before_the_lock(client, user_factory, monkeypatch, seed_order, status):
    now = utcnow()
    passenger = user_factory("Synthetic competing transition")["id"]
    driver = user_factory("Synthetic assigned driver", role=UserRole.driver)["id"]
    ids = seed_order(passenger, None if status == Status.scheduled else driver, status, now)
    before = snapshot(ids)
    received = []
    monkeypatch.setattr(cleanup, "_notify_closed", lambda kind, pairs: received.extend((kind, *pair) for pair in pairs))
    original = promo_ride.lock_for_order_change
    won = False

    def competing_write(session, passenger_id):
        nonlocal won
        if passenger_id == passenger and not won:
            with Session(engine) as competitor:
                order = competitor.get(InstantOrder, ids[0])
                if status == Status.scheduled:
                    order.scheduled_at = now + timedelta(hours=1)
                else:
                    order.status = Status.arriving
                competitor.commit()
            won = True
        return original(session, passenger_id)

    monkeypatch.setattr(promo_ride, "lock_for_order_change", competing_write)
    assert cleanup.close_stale_orders(now=now) == 0
    assert won
    assert snapshot(ids) == (Status.arriving if status == Status.accepted else Status.scheduled, *before[1:])
    assert received == []


def test_cleanup_keeps_queue_and_releases_no_discount_unnecessarily(client, user_factory, monkeypatch, seed_order):
    now = utcnow()
    driver = user_factory("Synthetic driver", role=UserRole.driver)["id"]
    waited = seed_order(user_factory("Synthetic queue")["id"], None, Status.expired, now, waiting=True)
    scheduled = seed_order(user_factory("Synthetic stale schedule in queue")["id"], None, Status.scheduled, now, waiting=True)
    plain = seed_order(user_factory("Synthetic order without discount")["id"], driver, Status.accepted, now)
    before_waited = snapshot(waited)
    before_scheduled = snapshot(scheduled)
    with Session(engine) as session:
        order = session.get(InstantOrder, plain[0])
        redemption = session.get(PromoRedemption, plain[1])
        order.promo_discount_kop = 0
        redemption.used_order_id = None
        redemption.used_at = None
        session.commit()

    released = []
    emitted = []
    original = promo_ride.release_locked

    def record_release(session, order):
        released.append(order.id)
        return original(session, order)

    monkeypatch.setattr(promo_ride, "release_locked", record_release)
    monkeypatch.setattr(cleanup, "_notify_closed", lambda kind, pairs: emitted.extend((kind, *pair) for pair in pairs))
    assert cleanup.close_stale_orders(now=now) == 2
    assert snapshot(waited) == before_waited
    assert snapshot(scheduled) == (Status.expired, *before_scheduled[1:])
    assert snapshot(plain) == (Status.cancelled, 0, None, None)
    assert released == []
    assert all(item[1] == plain[0] for item in emitted)
    assert {item[0] for item in emitted} == {"order", "order_pax"}


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL transaction locks")
def test_cleanup_waits_for_promo_owner_and_then_rechecks_status(client, user_factory, monkeypatch, seed_order):
    now = utcnow()
    passenger = user_factory("Synthetic blocked cleanup")["id"]
    driver = user_factory("Synthetic assigned driver", role=UserRole.driver)["id"]
    ids = seed_order(passenger, driver, Status.accepted, now)
    before = snapshot(ids)
    emitted = []
    monkeypatch.setattr(cleanup, "_notify_closed", lambda kind, rows: emitted.extend((kind, *row) for row in rows))
    original = promo_ride.lock_for_order_change
    started = Event()
    waiter = []

    def observe_lock_request(session, passenger_id):
        if passenger_id == passenger:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            waiter.append(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            started.set()
        return original(session, passenger_id)

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as holder:
        original(holder, passenger)
        owner_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        monkeypatch.setattr(promo_ride, "lock_for_order_change", observe_lock_request)
        future = executor.submit(cleanup.close_stale_orders, now)
        try:
            assert started.wait(5)
            assert waiter[0] != owner_pid
            deadline = monotonic() + 4
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                while monotonic() < deadline:
                    blocking = observer.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": waiter[0]}).scalar_one()
                    if owner_pid in blocking:
                        break
                    assert not future.done()
                    sleep(0.025)
                else:
                    pytest.fail("PostgreSQL did not confirm the cleanup waited for the promo owner")
            assert snapshot(ids) == before
            order = holder.get(InstantOrder, ids[0])
            order.status = Status.arriving
            holder.commit()
        finally:
            holder.rollback()
        assert future.result(10) == 0

    assert snapshot(ids) == (Status.arriving, *before[1:])
    assert emitted == []
