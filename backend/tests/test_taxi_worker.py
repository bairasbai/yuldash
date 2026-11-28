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
from sqlalchemy import delete
from sqlmodel import Session, select

from app import models as M
from app import taxi_worker as tw
from app.db import engine
from app.models import InstantOrderStatus as S
from app.timeutil import utcnow

from test_instant import ORIG, _driver_online, _heartbeat, fake_redis  # noqa: F401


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


def test_future_scheduled_order_untouched(client, user_factory):
    """Предзаказ на завтра трогать рано — иначе машина приедет на сутки раньше."""
    pax = user_factory("SchedPax2")
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=utcnow() + timedelta(hours=5))
    with Session(engine) as s:
        assert oid not in tw.activate_due_scheduled(s)
    assert _get(oid).status == S.scheduled


def test_due_order_for_busy_passenger_is_not_reported_as_started(client, user_factory):
    pax = user_factory("SchedBusyWorker")
    active = _order(pax["id"], status=S.onboard)
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=utcnow() - timedelta(minutes=1))

    with Session(engine) as s:
        assert oid not in tw.activate_due_scheduled(s)
    waiting = _get(oid)
    assert waiting.status == S.scheduled and waiting.searching_at is None

    with Session(engine) as s:
        trip = s.get(M.InstantOrder, active)
        trip.status = S.done
        s.commit()
        assert oid in tw.activate_due_scheduled(s)
    assert _get(oid).searching_at is not None


def test_ready_preorder_is_not_hidden_behind_a_full_batch_of_busy_bookings(client, user_factory):
    busy = user_factory("SchedBatchBusy")
    ready = user_factory("SchedBatchReady")
    _order(busy["id"], status=S.onboard)
    now = utcnow()
    with Session(engine) as s:
        for _ in range(200):
            s.add(M.InstantOrder(
                passenger_id=busy["id"], status=S.scheduled, price_estimate=200,
                scheduled_at=now - timedelta(minutes=2),
                from_lat=52.59, from_lng=58.31, to_lat=52.60, to_lng=58.32,
            ))
        s.commit()
    ready_id = _order(ready["id"], status=S.scheduled, scheduled_at=now - timedelta(minutes=1))

    try:
        with Session(engine) as s:
            assert ready_id in tw.activate_due_scheduled(s)
            held = s.exec(select(M.InstantOrder).where(
                M.InstantOrder.passenger_id == busy["id"], M.InstantOrder.status == S.scheduled,
            )).all()
            assert len(held) == 200
        assert _get(ready_id).searching_at is not None
    finally:
        with Session(engine) as s:
            s.execute(delete(M.InstantOrder).where(M.InstantOrder.passenger_id == busy["id"]))
            s.commit()


def test_failed_booking_flush_does_not_block_the_next_booking(client, user_factory, monkeypatch):
    first = user_factory("SchedFlushFirst")
    second = user_factory("SchedFlushSecond")
    now = utcnow()
    bad_id = _order(first["id"], status=S.scheduled, scheduled_at=now - timedelta(minutes=2))
    good_id = _order(second["id"], status=S.scheduled, scheduled_at=now - timedelta(minutes=1))
    activate = tw.isv.activate_scheduled
    attempted = []

    def with_failed_flush(session, order):
        attempted.append(order.id)
        if order.id == bad_id:
            session.add(M.InstantOrder(from_lat=52.59, from_lng=58.31, to_lat=52.60, to_lng=58.32))
            session.flush()  # NOT NULL: SQLAlchemy требует rollback перед дальнейшей работой.
        return activate(session, order)

    monkeypatch.setattr(tw.isv, "activate_scheduled", with_failed_flush)
    with Session(engine) as s:
        activated = tw.activate_due_scheduled(s)
    assert attempted.index(bad_id) < attempted.index(good_id)
    assert bad_id not in activated and good_id in activated
    assert _get(bad_id).status == S.scheduled
    assert _get(good_id).searching_at is not None


def test_preorder_search_resumes_after_commit_without_repricing(
    client, user_factory, fake_redis, monkeypatch,
):
    pax = user_factory("SchedResumePax")
    driver = _driver_online(client, user_factory, "SchedResumeDriver")
    _heartbeat(client, driver, ORIG)
    now = utcnow()
    oid = _order(pax["id"], status=S.scheduled, scheduled_at=now - timedelta(minutes=1),
                 from_lat=ORIG[0], from_lng=ORIG[1])
    matching = tw.isv.try_offer_next

    def interrupted(*_args, **_kwargs):
        raise RuntimeError("synthetic process interruption after commit")

    monkeypatch.setattr(tw.isv, "try_offer_next", interrupted)
    with Session(engine) as s:
        with pytest.raises(RuntimeError, match="synthetic process interruption"):
            tw.isv.activate_scheduled(s, s.get(M.InstantOrder, oid))
    pending = _get(oid)
    assert pending.status == S.searching and pending.current_offer_driver_id is None
    assert pending.search_round == 0
    price = pending.price_estimate

    monkeypatch.setattr(tw.isv, "try_offer_next", matching)
    activate = tw.isv.activate_scheduled

    def reject_reactivation(session, order):
        assert order.id != oid, "recovery entered the repricing path"
        return activate(session, order)

    monkeypatch.setattr(tw.isv, "activate_scheduled", reject_reactivation)
    monkeypatch.setattr(tw, "utcnow", lambda: now + timedelta(minutes=3))
    offers = []

    def capture_offer(_session, order, did):
        if order.id == oid:
            offers.append((order.id, did))

    monkeypatch.setattr(tw.isv, "_push_offer", capture_offer)
    with Session(engine) as s:
        assert oid in tw.activate_due_scheduled(s)
        assert oid not in tw.activate_due_scheduled(s)

    result = _get(oid)
    assert result.price_estimate == price
    assert result.search_round == 1 and result.status == S.offered
    assert offers == [(oid, driver["id"])]


def test_preorder_recovery_ignores_unsaved_offer_but_not_committed_offer(
    client, user_factory, fake_redis, monkeypatch,
):
    pax = user_factory("SchedTriedPax")
    driver = _driver_online(client, user_factory, "SchedTriedDriver")
    _heartbeat(client, driver, ORIG)
    now = utcnow()
    started = now - timedelta(minutes=5)
    oid = _order(pax["id"], status=S.searching, scheduled_at=started, searching_at=started,
                 from_lat=ORIG[0], from_lng=ORIG[1], price_estimate=420)
    # Остаток прерванной попытки: Redis записан, SQL-оффера ещё нет.
    key = tw.isv._tried_key(oid)
    fake_redis.sadd(key, driver["id"], driver["id"] + 1000000)
    pushed = []

    def capture_offer(_session, order, did):
        if order.id == oid:
            pushed.append(did)

    monkeypatch.setattr(tw.isv, "_push_offer", capture_offer)
    with Session(engine) as s:
        assert oid in tw.activate_due_scheduled(s)
        assert oid not in tw.activate_due_scheduled(s)
        order = s.get(M.InstantOrder, oid, populate_existing=True)
        assert (order.status, order.current_offer_driver_id, order.search_round) == (S.offered, driver["id"], 1)
        assert order.price_estimate == 420
        assert tw.isv._tried_set(fake_redis, oid) == {driver["id"]}
        assert tw.isv.advance_after_no_accept(s, order, notify=False).status == S.expired
    assert pushed == [driver["id"]]


@pytest.mark.parametrize("new_status", [S.cancelled, S.offered])
def test_preorder_recovery_rechecks_status_after_selecting_id(client, user_factory, monkeypatch, new_status):
    pax = user_factory("SchedResumeStale")
    driver = user_factory("SchedResumeAlreadyOffered", role=M.UserRole.driver)
    started = utcnow() - timedelta(minutes=5)
    oid = _order(pax["id"], status=S.searching, scheduled_at=started, searching_at=started)
    finish = tw.isv.finish_scheduled_first_search

    def changed_before_lock(session, order_id, stamp, **kwargs):
        if order_id == oid:
            row = session.get(M.InstantOrder, oid)
            row.status = new_status
            if new_status == S.offered:
                row.current_offer_driver_id = driver["id"]
                row.offered_at = utcnow()
                row.offer_expires_at = utcnow() + timedelta(seconds=20)
                row.search_round = 1
            session.commit()
        return finish(session, order_id, stamp, **kwargs)

    def unexpected_match(_session, order, *_args, **_kwargs):
        if order.id == oid:
            pytest.fail("recovery must not run matching after cancellation or a newer offer")
        return order

    monkeypatch.setattr(tw.isv, "finish_scheduled_first_search", changed_before_lock)
    monkeypatch.setattr(tw.isv, "try_offer_next", unexpected_match)
    with Session(engine) as s:
        assert oid not in tw.activate_due_scheduled(s)
    fresh = _get(oid)
    assert fresh.status == new_status
    if new_status == S.offered:
        assert fresh.current_offer_driver_id == driver["id"] and fresh.search_round == 1


def test_preorder_recovery_ignores_fresh_and_stuck_searches(client, user_factory):
    pax = user_factory("SchedResumeBounds")
    now = utcnow()
    old = now - timedelta(hours=tw.settings.order_stuck_hours + 1)
    stale = _order(pax["id"], status=S.searching, scheduled_at=old, searching_at=old, created_at=old)
    fresh = _order(pax["id"], status=S.searching, scheduled_at=now, searching_at=now)
    try:
        with Session(engine) as s:
            selected = tw.activate_due_scheduled(s, dry_run=True)
            assert stale not in selected and fresh not in selected
            assert stale in tw.close_stuck_orders(s, dry_run=True)
    finally:
        # The shared test DB otherwise counts the fresh synthetic order as live demand.
        with Session(engine) as s:
            for order_id in (stale, fresh):
                s.delete(s.get(M.InstantOrder, order_id))
            s.commit()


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


def test_wait_expires_with_honest_message(client, user_factory):
    """Время вышло, машины так и нет → закрываем честно, а не держим человека в неведении."""
    pax = user_factory("WaitOver")
    oid = _order(pax["id"], status=S.expired, wait_until=utcnow() - timedelta(minutes=1))
    with Session(engine) as s:
        assert oid in tw.finish_expired_waits(s)
    o = _get(oid)
    assert o.status == S.expired and o.wait_until is None


# ============================ 4. Протухшие офферы ============================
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


@pytest.mark.usefixtures("fake_redis")
@pytest.mark.parametrize("first", ["worker", "lazy"])
@pytest.mark.parametrize("same_driver", [False, True])
def test_expiring_same_offer_twice_preserves_replacement(client, user_factory, monkeypatch, first, same_driver):
    now = utcnow()
    pax = user_factory("ExpiryPassenger")
    old = user_factory("ExpiryOld", role=M.UserRole.driver)
    next_driver = old if same_driver else user_factory("ExpiryNext", role=M.UserRole.driver)
    extra = user_factory("ExpiryExtra", role=M.UserRole.driver)
    oid = _order(
        pax["id"], status=S.offered, current_offer_driver_id=old["id"], search_round=3,
        offered_at=now - timedelta(minutes=10), offer_expires_at=now - timedelta(minutes=9),
    )
    drivers = iter([next_driver["id"], extra["id"]])
    notices = []
    monkeypatch.setattr(tw.isv, "utcnow", lambda: now)
    monkeypatch.setattr(tw, "utcnow", lambda: now)
    monkeypatch.setattr(tw.isv, "candidates", lambda *_a, **_kw: [next(drivers)])
    monkeypatch.setattr(tw.isv, "_push_offer", lambda _s, order, did: notices.append((order.id, did)))

    with Session(engine, expire_on_commit=False) as stale, Session(engine) as fresh:
        if first == "worker":
            old_snapshot = stale.get(M.InstantOrder, oid)
            stale.commit()
            assert tw.advance_stale_offers(fresh) == [oid]
            tw.isv.reconcile_offer(stale, old_snapshot)
        else:
            # Pause the worker after its qualifying read, before it processes the batch.
            original_exec = stale.exec

            def after_scan(*args, **kwargs):
                picked = original_exec(*args, **kwargs).all()
                monkeypatch.setattr(stale, "exec", original_exec)
                stale.commit()
                tw.isv.reconcile_offer(fresh, fresh.get(M.InstantOrder, oid))

                class Snapshot:
                    def all(self):
                        return picked

                return Snapshot()

            monkeypatch.setattr(stale, "exec", after_scan)
            assert tw.advance_stale_offers(stale) == []

    current = _get(oid)
    assert current.status == S.offered
    assert current.current_offer_driver_id == next_driver["id"]
    assert current.offer_expires_at == now + timedelta(seconds=tw.settings.instant_offer_ttl_sec)
    assert current.search_round == 4
    assert notices == [(oid, next_driver["id"])]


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
                         "ads_expired", "taxi_checkouts_polled",
                         # Жалоба, на которую обвинённый не ответил за три дня (волна 175):
                         # молчание перестало быть способом похоронить разбор.
                         "incidents_escalated", "declares_reminded",
                         "people_waiting", "auto_commissions_recovered"}
