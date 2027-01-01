# -*- coding: utf-8 -*-
"""Фоновый воркер такси (app/taxi_worker.py) — три блокера аудита 2026-07-26.

Проверяем ровно те сценарии, из-за которых людей теряли:
- бабушка заказала машину на 6:00 → предзаказ должен запуститься САМ (раньше ждал, пока
  пассажир вручную откроет экран);
- у водителя сел телефон в дороге → заказ не должен висеть вечно, блокируя обоих;
- «рядом никого» в райцентре ночью → пассажир жмёт «подождать», поиск повторяется сам;
- оффер протух при закрытом приложении → подбор всё равно двигается дальше.
"""
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

from app import models as M
from app import taxi_worker as tw
from app.db import engine
from app.models import InstantOrderStatus as S
from app.timeutil import utcnow


@pytest.fixture(autouse=True)
def _no_push(monkeypatch):
    """Пуши в тестах глушим: проверяем состояние заказов, а не доставку уведомлений."""
    monkeypatch.setattr("app.services.send_push", lambda *a, **k: None)


def _order(passenger_id, **kw):
    """Заказ с нужными полями. Координаты — Баймак, чтобы гейт города не мешал."""
    base = dict(passenger_id=passenger_id, from_lat=52.59, from_lng=58.31,
                to_lat=52.60, to_lng=58.32, from_text="Баймак", to_text="Сибай",
                price_estimate=200)
    base.update(kw)
    with Session(engine) as s:
        o = M.InstantOrder(**base)
        s.add(o); s.commit(); s.refresh(o)
        return o.id


def _get(order_id: int) -> M.InstantOrder:
    with Session(engine) as s:
        return s.get(M.InstantOrder, order_id)


# ============================ 1. Предзаказы ============================
def test_scheduled_order_activates_by_itself(client, user_factory, monkeypatch):
    """Бабушка заказала на 6:00 → воркер запускает поиск сам, без открытия приложения."""
    pax = user_factory("SchedPax")
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=utcnow() - timedelta(minutes=1))
    # Водителей нет — важен сам факт запуска поиска (статус уходит из scheduled).
    with Session(engine) as s:
        activated = tw.activate_due_scheduled(s)
    assert oid in activated
    assert _get(oid).status != S.scheduled


def test_due_orders_interleave_and_stop_before_next_slow_calculation(client, user_factory, monkeypatch):
    owner = user_factory("TwoLanes")["id"]
    due = utcnow() - timedelta(minutes=5)
    attempts = []
    clock = [0]

    def deferred(session, order, *, on_started, background):
        assert background
        attempts.append(order.id)
        clock[0] += 30
        return order

    monkeypatch.setattr(tw, "monotonic", lambda: clock[0])
    monkeypatch.setattr(tw.isv, "activate_scheduled", deferred)
    with Session(engine) as session:
        orders = [
            M.InstantOrder(passenger_id=owner, status=S.scheduled, round_trip=i < 2,
                           scheduled_at=due + timedelta(seconds=i), from_lat=52.59, from_lng=58.31,
                           to_lat=52.60, to_lng=58.32, from_text="А", to_text="Б", price_estimate=200)
            for i in range(3)
        ]
        session.add_all(orders)
        session.flush()
        first, second, ready = [o.id for o in orders]
        assert tw.activate_due_scheduled(session, dry_run=True) == [first, ready, second]
        assert tw.activate_due_scheduled(session) == []
    assert attempts == [first, ready]


def test_failed_returns_do_not_fill_next_batch(client, user_factory):
    owner = user_factory("ReturnQueue")["id"]
    due = utcnow() - timedelta(minutes=10)
    with Session(engine) as session:
        orders = [M.InstantOrder(passenger_id=owner, status=S.scheduled, round_trip=True,
                                 scheduled_at=due + timedelta(seconds=i), from_lat=52.59, from_lng=58.31,
                                 to_lat=52.60, to_lng=58.32, from_text="А", to_text="Б", price_estimate=200)
                  for i in range(201)]
        session.add_all(orders)
        session.flush()
        last = orders[-1].id
        assert last not in tw.activate_due_scheduled(session, dry_run=True)
        for row in orders[:-1]:
            row.search_round = 1
        session.flush()
        assert tw.activate_due_scheduled(session, dry_run=True)[0] == last


def test_busy_passenger_cannot_fill_entire_scheduled_batch(client, user_factory):
    busy = user_factory("BusyScheduled")["id"]
    free = user_factory("ReadyScheduled")["id"]
    due = utcnow() - timedelta(minutes=10)
    with Session(engine) as session:
        route = dict(from_lat=52.59, from_lng=58.31, to_lat=52.60, to_lng=58.32,
                     from_text="А", to_text="Б", price_estimate=200)
        session.add(M.InstantOrder(passenger_id=busy, status=S.onboard, **route))
        ready = M.InstantOrder(passenger_id=free, status=S.scheduled,
                               scheduled_at=due + timedelta(minutes=5), **route)
        session.add(ready)
        session.add_all([
            M.InstantOrder(passenger_id=busy, status=S.scheduled, scheduled_at=due + timedelta(seconds=i),
                           **route)
            for i in range(200)
        ])
        session.flush()
        chosen = tw.activate_due_scheduled(session, dry_run=True)
        assert ready.id in chosen
        assert not any(session.get(M.InstantOrder, oid).passenger_id == busy for oid in chosen)


def test_future_schedule_does_not_block_current_wait(client, user_factory):
    pax = user_factory("CurrentWaitBeforeFutureRide")
    oid = _order(pax["id"], status=S.expired)
    _order(pax["id"], status=S.scheduled, scheduled_at=utcnow() + timedelta(days=1))
    path = f"/instant/orders/{oid}"
    assert client.post(path + "/wait", headers=pax["auth"]).status_code == 200
    assert client.post(path + "/cancel", headers=pax["auth"]).status_code == 200


def test_activated_schedule_can_wait_after_an_intervening_finished_trip(client, user_factory):
    pax = user_factory("ScheduledBeforeFinishedTrip")
    now = utcnow()
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=now - timedelta(minutes=1),
                 created_at=now - timedelta(days=1))
    _order(pax["id"], status=S.done, created_at=now - timedelta(hours=1))
    activated = client.post(f"/instant/scheduled/{oid}/activate", headers=pax["auth"])
    assert activated.status_code == 200 and activated.json()["status"] == "expired"
    path = f"/instant/orders/{oid}"
    waiting = client.post(path + "/wait", headers=pax["auth"])
    assert waiting.status_code == 200 and waiting.json()["wait_until"]
    assert client.post(path + "/cancel", headers=pax["auth"]).status_code == 200


def test_wait_queue_defers_schedule_in_worker_and_api(client, user_factory):
    pax = user_factory("WaitingBeforeSchedule")
    due = utcnow() - timedelta(minutes=2)
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=due)
    wait = _order(pax["id"], status=S.expired, wait_until=utcnow() + timedelta(minutes=5))
    with Session(engine) as s:
        assert oid not in tw.activate_due_scheduled(s, dry_run=True)
    r = client.post(f"/instant/scheduled/{oid}/activate", headers=pax["auth"])
    assert r.status_code == 200 and r.json()["status"] == "scheduled"
    assert client.post(f"/instant/orders/{wait}/cancel", headers=pax["auth"]).status_code == 200
    with Session(engine) as s:
        assert oid in tw.activate_due_scheduled(s)


@pytest.mark.parametrize("source", ["wait", "schedule"])
def test_matching_rechecks_busy_after_selection(client, user_factory, source):
    passenger = user_factory("PassengerOccupiedAfterSelection")["id"]
    cutoff = utcnow() - timedelta(minutes=2)
    waiting = source == "wait"
    oid = _order(passenger, status=S.expired if waiting else S.scheduled,
                 wait_until=utcnow() + timedelta(minutes=5) if waiting else None)
    with Session(engine) as session:
        stale = session.get(M.InstantOrder, oid)
        active = _order(passenger, status=S.accepted)
        started = []
        result = tw.isv.start_matching(session, stale, scheduled_only=not waiting,
                                       waiting_cutoff=cutoff if waiting else None, on_started=started.append)
        assert not started and not result.retry_count
        assert result.status == (S.expired if waiting else S.scheduled)
        assert session.get(M.InstantOrder, active).status == S.accepted
        result.wait_until = None
        result.status = session.get(M.InstantOrder, active).status = S.cancelled
        session.commit()


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны блокировки PostgreSQL")
@pytest.mark.parametrize("source", ["wait", "retry", "schedule"])
def test_pg_passenger_lock_serializes_search_with_new_order(client, user_factory, source):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    from sqlalchemy import text

    from app import taxi_attempts

    passenger = user_factory("QueuedWhileOrdering")
    owner = passenger["id"]
    initial = S.scheduled if source == "schedule" else S.expired
    until = utcnow() + timedelta(minutes=5) if source == "retry" else None
    oid = _order(owner, status=initial, wait_until=until)

    def resume():
        if source == "wait":
            return client.post(f"/instant/orders/{oid}/wait", headers=passenger["auth"]).status_code
        with Session(engine) as worker:
            started = []
            tw.isv.start_matching(worker, worker.get(M.InstantOrder, oid),
                                  scheduled_only=source == "schedule",
                                  waiting_cutoff=utcnow() if source == "retry" else None,
                                  on_started=started.append)
            return started

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as creation:
        taxi_attempts.lock_passenger(creation, owner)
        locker = creation.execute(text("SELECT pg_backend_pid()")).scalar_one()
        new = M.InstantOrder(passenger_id=owner, status=S.created)
        creation.add(new)
        creation.flush()
        pending = pool.submit(resume)
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as monitor:
                deadline = monotonic() + 8
                while monotonic() < deadline:
                    if monitor.execute(text(
                        "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE :locker = ANY(pg_blocking_pids(pid)))"
                    ), {"locker": locker}).scalar_one():
                        break
                    assert not pending.done(), "поиск обошёл блокировку пассажира"
                    sleep(0.02)
                else:
                    pytest.fail("PostgreSQL не подтвердил ожидание блокировки пассажира")
        finally:
            creation.commit()
        assert pending.result(timeout=10) == (409 if source == "wait" else [])
        old = creation.get(M.InstantOrder, oid)
        assert old.status == initial and old.wait_until == until and not old.retry_count
        assert new.status == S.created
        old.wait_until = None
        old.status = new.status = S.cancelled
        creation.commit()


@pytest.mark.parametrize("final", [S.expired, S.cancelled, S.searching])
def test_duplicate_activation_cannot_restart_matching(client, user_factory, monkeypatch, final):
    oid = _order(user_factory("StaleActivation")["id"], status=S.scheduled)
    monkeypatch.setattr(tw.isv, "try_offer_next", lambda *a, **kw: pytest.fail("duplicate offer"))
    with Session(engine) as older, Session(engine) as newer:
        stale = older.get(M.InstantOrder, oid)
        current = newer.get(M.InstantOrder, oid)
        current.status = final
        newer.commit()
        started = []
        try:
            assert tw.isv.start_matching(older, stale, scheduled_only=True, on_started=started.append).status == final
            assert not started
        finally:
            # Не оставляем синтетический спрос для следующих тестов в общей тестовой БД.
            if final == S.searching:
                older.rollback()
                current.status = S.expired
                newer.commit()


def test_future_scheduled_order_untouched(client, user_factory):
    """Предзаказ на завтра трогать рано — иначе машина приедет на сутки раньше."""
    pax = user_factory("SchedPax2")
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=utcnow() + timedelta(hours=5))
    with Session(engine) as s:
        assert oid not in tw.activate_due_scheduled(s)
    assert _get(oid).status == S.scheduled


# ============================ 2. Зависшие заказы ============================
def test_stuck_order_is_closed_and_unblocks_both(client, user_factory):
    """У водителя сел телефон: заказ «в пути» 7 часов. Раньше висел вечно — отменить мог
    только водитель, а пассажир не мог заказать другое такси."""
    pax = user_factory("StuckPax")
    drv = user_factory("StuckDrv", role=M.UserRole.driver)
    old = utcnow() - timedelta(hours=7)
    oid = _order(pax["id"], driver_id=drv["id"], status=S.onboard,
                 created_at=old, accepted_at=old, onboard_at=old)
    with Session(engine) as s:
        closed = tw.close_stuck_orders(s)
    assert oid in closed
    o = _get(oid)
    assert o.status == S.cancelled and o.cancel_by == "system" and o.cancel_reason == "stuck_timeout"


def test_fresh_order_not_closed(client, user_factory):
    """Живой заказ (двигался только что) воркер не трогает — иначе рубил бы поездки в процессе."""
    pax = user_factory("FreshPax")
    drv = user_factory("FreshDrv", role=M.UserRole.driver)
    oid = _order(pax["id"], driver_id=drv["id"], status=S.onboard,
                 created_at=utcnow() - timedelta(hours=7), onboard_at=utcnow())
    with Session(engine) as s:
        assert oid not in tw.close_stuck_orders(s)
    assert _get(oid).status == S.onboard


def test_stuck_without_driver_becomes_expired(client, user_factory):
    """Заказ завис ДО назначения водителя → это не «отмена», а «истёк»: винить некого."""
    pax = user_factory("StuckNoDrv")
    old = utcnow() - timedelta(hours=8)
    oid = _order(pax["id"], status=S.searching, created_at=old, searching_at=old)
    with Session(engine) as s:
        assert oid in tw.close_stuck_orders(s)
    assert _get(oid).status == S.expired


# ============================ 3. Очередь «рядом никого» ============================
def test_wait_endpoint_and_retry(client, user_factory):
    """Пассажир жмёт «подождать» → воркер перезапускает поиск (тихо, без спама «рядом никого»)."""
    pax = user_factory("WaitPax")
    oid = _order(pax["id"], status=S.expired, searching_at=utcnow() - timedelta(minutes=10))
    r = client.post(f"/instant/orders/{oid}/wait", headers=pax["auth"])
    assert r.status_code == 200, r.text
    assert r.json()["wait_minutes"] >= 1 and _get(oid).wait_until is not None
    with Session(engine) as s:
        retried = tw.retry_waiting_orders(s)
    assert oid in retried
    assert (_get(oid).retry_count or 0) >= 1


def test_wait_is_owner_only_and_status_gated(client, user_factory):
    """Ждать можно только СВОЙ заказ и только пока машина не найдена."""
    pax = user_factory("WaitOwner")
    other = user_factory("WaitStranger")
    drv = user_factory("WaitDrv", role=M.UserRole.driver)
    oid = _order(pax["id"], status=S.expired)
    assert client.post(f"/instant/orders/{oid}/wait", headers=other["auth"]).status_code == 403
    done_id = _order(pax["id"], driver_id=drv["id"], status=S.done)
    assert client.post(f"/instant/orders/{done_id}/wait", headers=pax["auth"]).status_code == 409


def test_retry_respects_interval(client, user_factory):
    """Между попытками выдерживаем паузу — иначе воркер долбил бы поиск каждую минуту."""
    pax = user_factory("WaitInterval")
    oid = _order(pax["id"], status=S.expired, searching_at=utcnow(),
                 wait_until=utcnow() + timedelta(minutes=10))
    with Session(engine) as s:
        assert oid not in tw.retry_waiting_orders(s)


def test_wait_retry_filters_cooling_orders_before_batch_limit(client, user_factory, monkeypatch, request):
    now = utcnow()
    monkeypatch.setattr(tw, "utcnow", lambda: now)
    monkeypatch.setattr(tw.isv, "utcnow", lambda: now)
    monkeypatch.setattr(tw.settings, "order_retry_every_min", 2)
    owners = [user_factory("WaitingBatchSynthetic")["id"] for _ in range(200)]
    with Session(engine) as s:
        s.add_all([
            M.InstantOrder(passenger_id=owner, status=S.expired,
                           searching_at=now - timedelta(seconds=30),
                           wait_until=now + timedelta(seconds=40))
            for owner in owners
        ])
        s.commit()
    def clean():
        with Session(engine) as s:
            for order in s.exec(select(M.InstantOrder).where(M.InstantOrder.passenger_id.in_(owners))).all():
                order.wait_until = None
            s.commit()

    request.addfinalizer(clean)
    rider = user_factory("ReadyWaitSynthetic")
    ready = _order(rider["id"], status=S.expired, searching_at=now - timedelta(minutes=2),
                   wait_until=now + timedelta(seconds=50))
    owners.append(rider["id"])
    retried = []
    start_matching = tw.isv.start_matching

    def watch_matching(session, order, notify=True, **kwargs):
        retried.append((order.id, notify))
        return start_matching(session, order, notify=notify, **kwargs)

    monkeypatch.setattr(tw.isv, "start_matching", watch_matching)
    monkeypatch.setattr(tw.isv, "_redis", lambda: None)
    with Session(engine) as s:
        assert ready in tw.retry_waiting_orders(s, dry_run=True)
        assert not retried and not _get(ready).retry_count
        assert ready in tw.retry_waiting_orders(s)
        assert ready not in tw.retry_waiting_orders(s)
        waiting = s.exec(select(M.InstantOrder).where(M.InstantOrder.passenger_id.in_(owners[:-1]))).all()
        assert len(waiting) == 200 and not any(order.retry_count for order in waiting)
    assert [x for x in retried if x[0] == ready] == [(ready, False)]
    assert _get(ready).retry_count == 1


@pytest.mark.parametrize(("age", "remaining", "due"), [
    (None, 60, True), (120, 60, True), (119, 60, False),
    (121, 0, False), (121, -1, False),
])
def test_wait_retry_time_boundary(client, user_factory, monkeypatch, age, remaining, due):
    now = utcnow()
    monkeypatch.setattr(tw, "utcnow", lambda: now)
    monkeypatch.setattr(tw.settings, "order_retry_every_min", 2)
    pax = user_factory("WaitingBoundary")
    oid = _order(pax["id"], status=S.expired,
                 searching_at=None if age is None else now - timedelta(seconds=age),
                 wait_until=now + timedelta(seconds=remaining))
    with Session(engine) as s:
        assert (oid in tw.retry_waiting_orders(s, dry_run=True)) is due
        assert not s.get(M.InstantOrder, oid).retry_count
        s.get(M.InstantOrder, oid).wait_until = None
        s.commit()


def test_wait_extended_after_batch_selection_survives(client, user_factory, monkeypatch):
    pax = user_factory("WaitExtended")
    oid = _order(pax["id"], status=S.expired, wait_until=utcnow() - timedelta(minutes=1))
    with Session(engine) as s:
        execute = s.exec
        stale = execute(select(M.InstantOrder).where(M.InstantOrder.id == oid)).one()
        stale.wait_until = utcnow() + timedelta(minutes=5)
        s.commit()

        class Batch:
            def all(self):
                return [stale]

        def first_batch(*args, **kwargs):
            monkeypatch.setattr(s, "exec", execute)
            return Batch()

        monkeypatch.setattr(s, "exec", first_batch)
        assert oid not in tw.finish_expired_waits(s)
    assert _get(oid).wait_until is not None


def test_wait_expires_with_honest_message(client, user_factory):
    """Время вышло, машины так и нет → закрываем честно, а не держим человека в неведении."""
    pax = user_factory("WaitOver")
    oid = _order(pax["id"], status=S.expired, wait_until=utcnow() - timedelta(minutes=1))
    with Session(engine) as s:
        assert oid in tw.finish_expired_waits(s)
    o = _get(oid)
    assert o.status == S.expired and o.wait_until is None


# ============================ 4. Протухшие офферы ============================
@pytest.mark.parametrize("change", ["driver", "version", "deadline"])
def test_late_timeout_does_not_discard_replaced_offer(client, user_factory, monkeypatch, change):
    now = utcnow()
    first = user_factory("OfferFirst", role=M.UserRole.driver)["id"]
    other = user_factory("OfferSecond", role=M.UserRole.driver)["id"]
    oid = _order(user_factory("OfferOwner")["id"], status=S.offered, current_offer_driver_id=first,
                 offered_at=now - timedelta(minutes=2), offer_expires_at=now - timedelta(seconds=1))
    monkeypatch.setattr(tw.isv, "try_offer_next", lambda *a, **kw: pytest.fail("replaced offer"))
    with Session(engine) as older, Session(engine) as newer:
        stale = older.get(M.InstantOrder, oid)
        fresh = newer.get(M.InstantOrder, oid)
        if change == "driver":
            fresh.current_offer_driver_id = other
        elif change == "version":
            fresh.offered_at = now
        else:
            fresh.offer_expires_at = now + timedelta(minutes=1)
        newer.commit()
        assert tw.isv.reconcile_offer(older, stale).status == S.offered
        assert _get(oid).current_offer_driver_id == (other if change == "driver" else first)


def test_decline_cannot_clear_or_record_a_concurrently_replaced_offer(client, user_factory, monkeypatch):
    first = user_factory("OfferA", role=M.UserRole.driver)["id"]
    second = user_factory("OfferB", role=M.UserRole.driver)["id"]
    expires = utcnow() + timedelta(minutes=1)
    oid = _order(user_factory("OwnerAB")["id"], status=S.offered, current_offer_driver_id=first,
                 offered_at=utcnow(), offer_expires_at=expires)
    advance = tw.isv.advance_after_no_accept

    def replace_before_claim(session, order, **kwargs):
        with Session(engine) as other:
            other.get(M.InstantOrder, oid).current_offer_driver_id = second
            other.commit()
        return advance(session, order, **kwargs)

    monkeypatch.setattr(tw.isv, "advance_after_no_accept", replace_before_claim)
    with Session(engine) as session:
        with pytest.raises(HTTPException) as stale:
            tw.isv.decline_offer(session, oid, first, offer_expires_at=expires.isoformat(), track_reason=True)
        assert stale.value.status_code == 409
        result = session.get(M.InstantOrder, oid)
        assert result.status == S.offered and result.current_offer_driver_id == second
        assert session.exec(select(M.OfferDecline).where(M.OfferDecline.order_id == oid)).first() is None


@pytest.mark.parametrize("extend", [True, False])
def test_worker_rechecks_offer_after_previous_commit(client, user_factory, monkeypatch, extend):
    now = utcnow()
    ids = {
        _order(user_factory(name)["id"], status=S.offered, offered_at=now - timedelta(hours=1),
               offer_expires_at=now - timedelta(minutes=1)) for name in ("Earlier", "Later")
    }
    seen = []

    def advance(session, order, notify):
        if order.id in ids:
            seen.append(order.id)
            other = next(iter(ids - {order.id}))
            session.get(M.InstantOrder, other).offer_expires_at = now + timedelta(minutes=1 if extend else -2)
            session.commit()

    monkeypatch.setattr(tw.isv, "advance_after_no_accept", advance)
    with Session(engine) as session:
        tw.advance_stale_offers(session)
    assert len(seen) == 1


def test_only_offline_driver_skips_grace_after_expiry(client, user_factory, monkeypatch):
    now = utcnow()
    monkeypatch.setattr(tw, "utcnow", lambda: now)
    pax = user_factory("Waiting")["id"]
    ids = [user_factory(name, role=M.UserRole.driver)["id"] for name in ("Online", "Offline", "Missing")]
    with Session(engine) as s:
        for driver, online in zip(ids, [True, False]):
            s.add(M.DriverProfile(user_id=driver, online=online))
        s.commit()

    def offer(driver, age):
        return _order(pax, status=S.offered, current_offer_driver_id=driver,
                      offered_at=now - timedelta(seconds=15), offer_expires_at=now - timedelta(seconds=age))

    waiting = {offer(ids[0], 1), offer(ids[2], 1), offer(ids[1], 0)}
    due = offer(ids[1], 1)
    with Session(engine) as s:
        moved = tw.advance_stale_offers(s)
    assert due in moved and waiting.isdisjoint(moved)
    assert _get(due).status != S.offered


def test_stale_offer_moves_on(client, user_factory):
    """Оффер висит без ответа, приложение пассажира закрыто → подбор всё равно идёт дальше."""
    pax = user_factory("OfferPax")
    drv = user_factory("OfferDrv", role=M.UserRole.driver)
    oid = _order(pax["id"], status=S.offered, current_offer_driver_id=drv["id"],
                 offered_at=utcnow() - timedelta(minutes=10),
                 offer_expires_at=utcnow() - timedelta(minutes=5))
    with Session(engine) as s:
        assert oid in tw.advance_stale_offers(s)
    assert _get(oid).status != S.offered


# ============================ Общий прогон ============================
def test_run_once_is_safe_on_empty_and_dry_run(client, user_factory):
    """Полный прогон не падает на пустых данных, а --dry-run ничего не меняет."""
    pax = user_factory("DryPax")
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=utcnow() - timedelta(minutes=1))
    with Session(engine) as s:
        res = tw.run_once(s, dry_run=True)
    assert oid in res["scheduled_activated"]
    assert _get(oid).status == S.scheduled, "сухой прогон не должен менять состояние"
    with Session(engine) as s:
        res2 = tw.run_once(s)
    # parcels_handled — разбор зависших посылок: воркер обслуживает и такси, и доставку
    # (аудит 2026-08-03; детали ветки — в test_parcel_worker.py).
    # sos_escalated — повтор по непринятому сигналу SOS: он живёт здесь же, потому что этот
    # воркер крутится чаще всех, а отдельная запись в cron — ещё одно место, где её могут
    # забыть включить (волна 82; сама ветка — в test_unanswered_sos_calls_again.py).
    assert set(res2) == {"scheduled_activated", "stuck_closed", "waits_retried",
                         "waits_finished", "offers_advanced", "parcels_handled",
                         # Зимний протокол переехал в робота (волна 114): помощь молчащему
                         # человеку больше не зависит от того, открыл ли он приложение.
                         "sos_escalated", "winter_escalated",
                         # Реклама с вышедшим сроком (волна 125): гасим статус и говорим
                         # владельцу, иначе в кабинете вечно «Оплачено · показывается».
                         "ads_expired",
                         # Жалоба, на которую обвинённый не ответил за три дня (волна 175):
                         # молчание перестало быть способом похоронить разбор.
                         "incidents_escalated", "declares_reminded",
                         "people_waiting", "rideshare_requests_expired", "rideshare_seat_reviews",
                         "rideshare_schedule_expiry", "rideshare_detour_scheduled"}
    assert res["rideshare_detour_scheduled"] == res2["rideshare_detour_scheduled"] == (0, 0)
