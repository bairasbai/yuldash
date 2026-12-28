"""Два устройства одного пассажира не вызывают две машины одновременно."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, select

from app import instant_service as isv, taxi_worker
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, TaxiOrderAttempt, TextFlag
from test_instant import _order_body, fake_redis  # noqa: F401


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны реальные PostgreSQL row locks")
@pytest.mark.parametrize("comment", ["", "Позвони +79991234567"], ids=["ordinary", "moderated"])
@pytest.mark.parametrize("keyed", [False, True], ids=["legacy", "attempt-v2"])
def test_two_devices_create_only_one_active_order(client, user_factory, monkeypatch, comment, keyed):
    passenger = user_factory("Два устройства пассажира")
    # Проверяем создание заказа; внешнюю диспетчеризацию оставляем на следующий шаг.
    monkeypatch.setattr(isv, "try_offer_next", lambda session, order, notify: order)
    inserting = threading.Event()
    resume_insert = threading.Event()
    blockers = []
    keys = [str(uuid4()), str(uuid4())] if keyed else []

    def pause_first_insert(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        if "insert into instantorder " in sql and not inserting.is_set():
            blockers.append(cursor.connection.get_backend_pid())
            inserting.set()
            assert resume_insert.wait(15), "Первое создание не отпустили"

    def create(device):
        payload = _order_body(comment=comment)
        path = "/instant/orders"
        if keyed:
            path = "/instant/orders/attempt/v2"
            payload.update(request_key=keys[device], max_price_kop=1_000_000)
        return client.post(path, headers=passenger["auth"], json=payload)

    blocking_query = text("SELECT query FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid))")
    waiting_sql = ""
    event.listen(engine, "before_cursor_execute", pause_first_insert)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                first = pool.submit(create, 0)
                assert inserting.wait(5), "Первый POST не дошёл до создания заказа"
                second = pool.submit(create, 1)
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                    deadline = time.monotonic() + 5
                    while not second.done() and time.monotonic() < deadline:
                        waiting_sql = observer.execute(blocking_query, {"blocker": blockers[0]}).scalar() or ""
                        if waiting_sql:
                            break
                        time.sleep(0.02)
            finally:
                resume_insert.set()
            responses = [future.result(timeout=10) for future in (first, second)]
    finally:
        event.remove(engine, "before_cursor_execute", pause_first_insert)
    assert 'from "user"' in " ".join(waiting_sql.lower().split()), waiting_sql
    assert [response.status_code for response in responses] == [200, 200]
    ids = [response.json()["id"] for response in responses]
    with Session(engine) as session:
        active = session.exec(select(InstantOrder).where(
            InstantOrder.passenger_id == passenger["id"],
            InstantOrder.status.in_(isv.LIVE_ORDER_STATUSES),
        )).all()
        flags = session.exec(select(TextFlag).where(
            TextFlag.user_id == passenger["id"], TextFlag.place == "order_comment",
        )).all()
        attempts = session.exec(select(TaxiOrderAttempt).where(
            TaxiOrderAttempt.passenger_id == passenger["id"],
        )).all()
    assert len(active) == 1, f"Пассажиру созданы {len(active)} активных заказа: {ids}"
    assert ids[0] == ids[1] == active[0].id
    assert len(flags) == (1 if comment else 0), "Модерация сохраняется один раз для созданного заказа"
    assert {attempt.request_key: attempt.order_id for attempt in attempts} == dict.fromkeys(keys, ids[0])


def test_delayed_creation_cannot_restart_an_order_closed_by_worker(client, user_factory, fake_redis, monkeypatch):
    passenger = user_factory("Два устройства после закрытия заказа")
    first_entered = threading.Event()
    resume_first = threading.Event()
    original_ids = []
    start_matching = isv.start_matching
    first_comment = "Первое устройство"

    def delay_first_start(session, order, *args, **kwargs):
        if order.comment == first_comment:
            original_ids.append(order.id)
            first_entered.set()
            assert resume_first.wait(15), "Первый поиск не отпустили"
        return start_matching(session, order, *args, **kwargs)

    monkeypatch.setattr(isv, "start_matching", delay_first_start)
    # Подбор оставляем видимым в БД. Геосервисы и уведомления в этой гонке не нужны.
    monkeypatch.setattr(isv, "try_offer_next", lambda session, order, notify: order)
    monkeypatch.setattr(isv, "_notify_order_shares", lambda *args, **kwargs: None)
    monkeypatch.setattr(taxi_worker, "push_notification", lambda *args, **kwargs: None)

    def create(comment):
        return client.post("/instant/orders", headers=passenger["auth"], json=_order_body(comment=comment))

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(create, first_comment)
        try:
            assert first_entered.wait(5), "Первый POST не сохранил заказ"
            old_id = original_ids[0]
            with Session(engine) as session:
                old = session.get(InstantOrder, old_id)
                assert old.status == S.created
                old.created_at = taxi_worker.utcnow() - timedelta(hours=taxi_worker.settings.order_stuck_hours + 1)
                session.commit()
                assert old_id in taxi_worker.close_stuck_orders(session)
            second = create("Второе устройство")
            assert second.status_code == 200, second.text
            new_id = second.json()["id"]
            assert new_id != old_id
        finally:
            resume_first.set()
        delayed = first.result(timeout=10)

    assert delayed.status_code == 200, delayed.text
    assert (delayed.json()["id"], delayed.json()["status"]) == (old_id, "expired")
    with Session(engine) as session:
        active = session.exec(select(InstantOrder.id).where(
            InstantOrder.passenger_id == passenger["id"], InstantOrder.status.in_(isv.LIVE_ORDER_STATUSES),
        )).all()
    assert active == [new_id]
