"""Срок предзаказа и согласия цены на двух клиентах и в фоне."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event

import pytest
from app import (
    cleanup,
    services,
    taxi_attempts,
    taxi_consent,
    taxi_preorder,
    taxi_worker,
)
from app import instant_service as isv
from app.db import engine
from app.models import InstantOrder, Notification
from app.models import InstantOrderStatus as S
from app.routers import instant
from app.timeutil import utcnow
from fastapi import HTTPException
from sqlalchemy import event
from sqlmodel import Session, select
from test_instant_scheduled import _body, scheduled_market  # noqa: F401


def book(client, passenger, when):
    response = client.post("/instant/scheduled/v2", headers=passenger["auth"],
                           json=_body(when, max_price_kop=10000000))
    assert response.status_code == 200, response.text
    return response.json()


def move_pickup(oid, when, **changes):
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.scheduled_at = when
        for name, value in changes.items():
            setattr(order, name, value)
        session.commit()


@pytest.mark.parametrize("entry", ["activate", "list", "busy-worker", "details", "history"])
def test_deadline_terminal_once(client, user_factory, scheduled_market, monkeypatch, entry):  # noqa: F811
    pax = user_factory("Пассажир срока")
    headers = pax["auth"]
    order = book(client, pax, utcnow() + timedelta(hours=1))
    oid = order["id"]
    now = utcnow()
    move_pickup(oid, now - taxi_preorder.window())
    monkeypatch.setattr(taxi_preorder, "utcnow", lambda: now)
    sends = []
    monkeypatch.setattr(services, "send_recorded_notification", lambda _, note: sends.append(note.ref_id))
    if entry == "busy-worker":
        other = book(client, pax, now + timedelta(hours=2))
        move_pickup(other["id"], None, status=S.searching)
        with Session(engine) as session:
            assert oid not in taxi_worker.activate_due_scheduled(session)
            assert session.get(InstantOrder, other["id"]).status == S.searching
    elif entry == "list":
        assert client.get("/instant/scheduled", headers=headers).json()["activated"] == []
    elif entry == "history":
        assert client.get("/instant/orders/mine", headers=headers).json()[0]["status"] == "expired"
    else:
        response = (client.post(f"/instant/scheduled/{oid}/activate", headers=headers)
                    if entry == "activate" else client.get(f"/instant/orders/{oid}", headers=headers))
        assert response.status_code == 200 and response.json()["status"] == "expired"

    assert client.post(f"/instant/scheduled/{oid}/activate", headers=headers).json()["status"] == "expired"
    listing = client.get("/instant/scheduled", headers=headers).json()
    assert listing["scheduled"] == listing["activated"] == []
    closed, = listing["closed"]
    assert closed["id"] == oid and closed["cancel_reason"] == taxi_preorder.TIMEOUT_REASON
    assert closed["cancel_fee_kop"] == 0
    assert datetime.fromisoformat(closed["scheduled_pickup_deadline"]) == now
    assert not scheduled_market["matches"]
    assert sends == [oid]
    with Session(engine) as session:
        assert session.get(InstantOrder, oid).searching_at is None
        assert len(session.exec(select(Notification).where(
            Notification.ref_kind == "instant", Notification.ref_id == oid,
            Notification.title_ru == taxi_preorder.TIMEOUT_TITLE[0],
        )).all()) == 1


def test_slow_requote_cannot_offer_a_price_after_deadline(client, user_factory, scheduled_market, monkeypatch):  # noqa: F811
    pax = user_factory("Пассажир новой цены")
    order = book(client, pax, utcnow() + timedelta(hours=1))
    oid = order["id"]
    now = utcnow()
    move_pickup(oid, now - taxi_preorder.window() + timedelta(seconds=1))
    clock = [now]
    monkeypatch.setattr(taxi_preorder, "utcnow", lambda: clock[0])
    monkeypatch.setattr(services, "send_recorded_notification", lambda *_: None)
    scheduled_market["demand"] = 2.0
    estimate = isv.estimate

    def slow_estimate(*args, **kwargs):
        result = estimate(*args, **kwargs)
        clock[0] += timedelta(seconds=2)
        return result

    monkeypatch.setattr(isv, "estimate", slow_estimate)
    result = client.post(f"/instant/scheduled/{oid}/activate", headers=pax["auth"])
    assert result.status_code == 200, result.text
    assert result.json()["cancel_reason"] == taxi_preorder.TIMEOUT_REASON
    assert "price_consent" not in result.json()
    assert not scheduled_market["matches"]


def test_late_price_approval_and_wait_cannot_restart_preorder(client, user_factory, scheduled_market, monkeypatch):  # noqa: F811
    pax = user_factory("Пассажир с просроченной ценой")
    order = book(client, pax, utcnow() + timedelta(hours=1))
    oid = order["id"]
    now = utcnow()
    move_pickup(oid, now - timedelta(minutes=1))
    monkeypatch.setattr(services, "send_recorded_notification", lambda *_: None)
    scheduled_market["demand"] = 2.0
    proposed = client.post(f"/instant/scheduled/{oid}/activate", headers=pax["auth"]).json()["price_consent"]
    move_pickup(oid, now - taxi_preorder.window())
    for _ in range(2):
        late = client.post(f"/instant/orders/{oid}/price-consent", headers=pax["auth"],
                           json={"proposal_id": proposed["id"], "max_price_kop": proposed["total_kop"]})
        assert late.status_code == 200 and late.json()["status"] == "expired"
        wait = client.post(f"/instant/orders/{oid}/wait", headers=pax["auth"])
        assert wait.status_code == 409 and wait.json()["detail"]["code"] == taxi_preorder.TIMEOUT_REASON
    assert not scheduled_market["matches"]
    with Session(engine) as session:
        assert taxi_consent.current(session.get(InstantOrder, oid)) is None


@pytest.mark.parametrize("status", [S.searching, S.offered, S.accepted])
def test_worker_closes_search_and_offer_and_preserves_assignment(
    client, user_factory, scheduled_market, monkeypatch, status,  # noqa: F811
):
    pax = user_factory("Пассажир с машиной на линии")
    driver = user_factory("Водитель")
    oid = book(client, pax, utcnow() + timedelta(hours=1))["id"]
    now = utcnow()
    move_pickup(oid, now - taxi_preorder.window(), status=status,
                driver_id=driver["id"] if status == S.accepted else None,
                current_offer_driver_id=driver["id"] if status == S.offered else None,
                offer_expires_at=now + timedelta(seconds=10) if status == S.offered else None,
                wait_until=now + timedelta(seconds=10) if status == S.searching else None)
    monkeypatch.setattr(services, "send_recorded_notification", lambda *_: None)
    with Session(engine) as session:
        taxi_worker.activate_due_scheduled(session)
        row = session.get(InstantOrder, oid)
        if status == S.accepted:
            assert row.status == S.accepted and row.driver_id == driver["id"]
        else:
            assert row.status == S.expired and row.cancel_reason == taxi_preorder.TIMEOUT_REASON
            assert row.wait_until is row.current_offer_driver_id is row.offer_expires_at is None


@pytest.mark.parametrize("parallel", [False, True])
def test_two_clients_retry_same_preorder_before_and_after_time(
    client, user_factory, scheduled_market, monkeypatch, parallel,  # noqa: F811
):
    if parallel and engine.dialect.name != "postgresql":
        pytest.skip("Параллельные транзакции проверяет PostgreSQL")
    pax = user_factory("Пассажир с двумя клиентами")
    now = utcnow()
    when = (now + timedelta(minutes=10)).replace(tzinfo=timezone.utc)
    other_zone = when.astimezone(timezone(timedelta(hours=5)))
    if parallel:
        barrier = Barrier(2, timeout=10)

        def send(at):
            barrier.wait()
            return book(client, pax, at)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(send, (when, other_zone)))
    else:
        first, second = book(client, pax, when), book(client, pax, other_zone)
    assert first["id"] == second["id"]
    assert first["scheduled_at"] == second["scheduled_at"]
    late = when.replace(tzinfo=None) + taxi_preorder.window()
    monkeypatch.setattr(instant, "utcnow", lambda: late)
    monkeypatch.setattr(taxi_preorder, "utcnow", lambda: late)
    monkeypatch.setattr(services, "send_recorded_notification", lambda *_: None)
    result = book(client, pax, other_zone)
    assert result["id"] == first["id"] and result["status"] == "expired"
    different = client.post("/instant/scheduled/v2", headers=pax["auth"],
                            json=_body(when, max_price_kop=10000000, comment="Другая заявка"))
    assert different.status_code == 422, different.text
    with Session(engine) as session:
        assert len(session.exec(select(InstantOrder).where(InstantOrder.passenger_id == pax["id"])).all()) == 1


@pytest.mark.parametrize("old_status", [S.searching, S.expired, S.offered])
def test_new_order_preserves_timeout_of_the_old_preorder(
    client, user_factory, scheduled_market, monkeypatch, old_status,  # noqa: F811
):
    pax = user_factory("Пассажир заново заказывает")
    old_id = book(client, pax, utcnow() + timedelta(hours=1))["id"]
    now = utcnow()
    move_pickup(old_id, now - taxi_preorder.window(), status=old_status,
                wait_until=now + timedelta(seconds=30) if old_status == S.expired else None)
    sends = []
    monkeypatch.setattr(services, "send_recorded_notification", lambda _, note: sends.append(note.ref_id))
    body = _body(now)
    del body["scheduled_at"]
    response = client.post("/instant/orders", headers=pax["auth"], json=body)
    assert response.status_code == 200 and response.json()["id"] != old_id
    assert sends == [old_id]
    with Session(engine) as session:
        old = session.get(InstantOrder, old_id)
        assert old.status == S.expired and old.cancel_reason == taxi_preorder.TIMEOUT_REASON
        assert old.wait_until is None


@pytest.mark.parametrize("status", [S.accepted, S.arriving, S.onboard])
def test_housekeeping_keeps_fresh_assignment_of_a_booked_earlier_order(
    client, user_factory, scheduled_market, status,  # noqa: F811
):
    pax = user_factory("Пассажир старого предзаказа")
    driver = user_factory("Водитель назначен недавно")
    oid = book(client, pax, utcnow() + timedelta(hours=1))["id"]
    now = utcnow()
    move_pickup(oid, now - timedelta(hours=1), status=status, driver_id=driver["id"],
                created_at=now - timedelta(days=1), accepted_at=now - timedelta(minutes=2),
                arriving_at=now - timedelta(minutes=1) if status != S.accepted else None,
                onboard_at=now if status == S.onboard else None)
    cleanup.close_stale_orders(now)
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert order.status == status and order.driver_id == driver["id"]
        assert order.cancelled_at is order.done_at is None


@pytest.mark.parametrize(("path", "payload"), [
    ("alternatives", {"category": "comfort"}),
    ("destination", {"to_lat": 52.716, "to_lng": 58.664, "to_text": "Другой адрес"}),
    ("waypoints", {"waypoints": []}),
])
def test_order_changes_cannot_apply_after_expiry(
    client, user_factory, scheduled_market, monkeypatch, path, payload,  # noqa: F811
):
    pax = user_factory("Пассажир меняет просроченный заказ")
    order = book(client, pax, utcnow() + timedelta(hours=1))
    oid = order["id"]
    move_pickup(oid, utcnow() - taxi_preorder.window(), status=S.searching)
    monkeypatch.setattr(services, "send_recorded_notification", lambda *_: None)
    response = client.post(f"/instant/orders/{oid}/{path}", headers=pax["auth"], json=payload)
    assert response.status_code == 409 and response.json()["detail"]["code"] == taxi_preorder.TIMEOUT_REASON
    with Session(engine) as session:
        fresh = session.get(InstantOrder, oid)
        assert fresh.status == S.expired
        assert not fresh.fallback_categories and fresh.destination_changes == 0
        assert fresh.to_text == order["to_text"] and fresh.price_estimate == order["price_estimate"]


def test_late_cancel_reports_expiry_without_voiding_it(client, user_factory, scheduled_market, monkeypatch):  # noqa: F811
    pax = user_factory("Пассажир поздно отменяет")
    oid = book(client, pax, utcnow() + timedelta(hours=1))["id"]
    move_pickup(oid, utcnow() - taxi_preorder.window())
    sends = []
    monkeypatch.setattr(services, "send_recorded_notification", lambda _, note: sends.append(note.ref_id))
    for _ in range(2):
        response = client.post(f"/instant/scheduled/{oid}/cancel", headers=pax["auth"])
        assert response.status_code == 200 and response.json()["cancel_reason"] == taxi_preorder.TIMEOUT_REASON
    assert sends == [oid]


def test_live_old_offer_cannot_assign_after_pickup_deadline(client, user_factory, scheduled_market, monkeypatch):  # noqa: F811
    pax = user_factory("Пассажир со старым предложением")
    driver = user_factory("Водитель позднего предложения")
    oid = book(client, pax, utcnow() + timedelta(hours=1))["id"]
    now = utcnow()
    move_pickup(oid, now - taxi_preorder.window(), status=S.offered,
                current_offer_driver_id=driver["id"], offered_at=now - timedelta(seconds=2),
                offer_expires_at=now + timedelta(seconds=30))
    monkeypatch.setattr(services, "send_recorded_notification", lambda *_: None)
    with Session(engine) as session:
        with pytest.raises(HTTPException) as error:
            isv.transition(session, oid, isv.Actor.driver, S.accepted, driver["id"], idempotent=False)
        assert error.value.detail["code"] == taxi_preorder.TIMEOUT_REASON
        order = session.get(InstantOrder, oid)
        assert order.status == S.expired
        assert order.driver_id is order.accepted_at is None


def test_exact_legacy_time_repr_retry_and_following_utc_retry_share_order(client, user_factory, scheduled_market):  # noqa: F811
    pax = user_factory("Пассажир старой версии")
    when = (utcnow() + timedelta(hours=1)).replace(tzinfo=timezone.utc)
    raw = when.astimezone(timezone(timedelta(hours=5)))
    body = _body(raw, max_price_kop=10000000)
    legacy_order = client.post("/instant/schedule", headers=pax["auth"], json=body)
    assert legacy_order.status_code == 200, legacy_order.text
    oid = legacy_order.json()["id"]
    exact = instant.PricedScheduleIn.model_validate(body).model_copy(update={"max_price_kop": 0})
    digest = taxi_attempts.fingerprint(exact)
    key = "sch:" + digest[:32]
    with Session(engine) as session:
        assert taxi_attempts.reserve(session, pax["id"], key, digest)
        taxi_attempts.read(session, pax["id"], key).order_id = oid
        session.commit()
    assert book(client, pax, raw)["id"] == oid
    assert book(client, pax, when)["id"] == oid


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужна блокировка строки PostgreSQL")
@pytest.mark.parametrize("transition", ["requote", "no_drivers"])
def test_write_after_postgres_row_lock_uses_current_deadline(
    client, user_factory, scheduled_market, monkeypatch, transition,  # noqa: F811
):
    pax = user_factory("Пассажир на границе срока")
    oid = book(client, pax, utcnow() + timedelta(hours=1))["id"]
    end = utcnow() + timedelta(seconds=20)
    clock = [end - timedelta(seconds=1)]
    status = S.scheduled if transition == "requote" else S.searching
    move_pickup(oid, end - taxi_preorder.window(), status=status, searching_at=clock[0])
    for module in (taxi_preorder, taxi_consent, instant, isv):
        monkeypatch.setattr(module, "utcnow", lambda: clock[0])
    monkeypatch.setattr(services, "send_recorded_notification", lambda *_: None)
    monkeypatch.setattr(isv, "push_bilingual", lambda *_args, **_kwargs: None)
    scheduled_market["demand"] = 2.0
    update_waiting = Event()
    expected_update = ("update instantorder set fare_consent" if transition == "requote"
                       else "update instantorder set status")

    def before_update(_conn, _cursor, statement, *_args):
        if statement.lower().startswith(expected_update):
            update_waiting.set()

    def attempt():
        if transition == "requote":
            response = client.get("/instant/scheduled", headers=pax["auth"])
            assert response.status_code == 200, response.text
            assert response.json()["scheduled"] == response.json()["activated"] == []
        else:
            with Session(engine) as session:
                order = session.get(InstantOrder, oid)
                result = isv._expire_no_drivers(session, order, True,
                                                search_round=order.search_round, searching_at=order.searching_at)
                assert result.cancel_reason == taxi_preorder.TIMEOUT_REASON

    event.listen(engine, "before_cursor_execute", before_update)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as locker:
            locker.exec(select(InstantOrder).where(InstantOrder.id == oid).with_for_update()).one()
            future = pool.submit(attempt)
            assert update_waiting.wait(10), "Конкурентный запрос не дошёл до заблокированной записи"
            clock[0] = end
            locker.commit()
            future.result(timeout=15)
    finally:
        event.remove(engine, "before_cursor_execute", before_update)
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert order.status == S.expired and order.cancel_reason == taxi_preorder.TIMEOUT_REASON
        assert session.exec(select(Notification.title_ru).where(
            Notification.ref_kind == "instant", Notification.ref_id == oid,
        )).all() == [taxi_preorder.TIMEOUT_TITLE[0]]
