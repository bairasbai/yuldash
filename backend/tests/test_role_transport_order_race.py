"""Два устройства одного пассажира не вызывают две машины одновременно."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import instant_service as isv, taxi_worker
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, TextFlag
from test_instant import _order_body, fake_redis  # noqa: F401


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны реальные PostgreSQL row locks")
@pytest.mark.parametrize("comment", ["", "Позвони +79991234567"], ids=["ordinary", "moderated"])
def test_two_devices_create_only_one_active_order(client, user_factory, monkeypatch, comment):
    passenger = user_factory("Два устройства пассажира")
    # Проверяем создание заказа; внешнюю диспетчеризацию оставляем на следующий шаг.
    monkeypatch.setattr(isv, "start_matching", lambda session, order: order)
    ready = threading.Barrier(2)
    first_read = threading.Event()

    def widen_empty_read_window(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lower()
        if "insert into instantorder " in sql and not first_read.is_set():
            first_read.set()
            # Второй HTTP-запрос уже запущен. При исправном lock он ждёт commit первого;
            # при преждевременном commit оба успевают прочитать пустой список.
            time.sleep(0.5)

    def create():
        ready.wait(timeout=5)
        return client.post("/instant/orders", headers=passenger["auth"], json=_order_body(comment=comment))

    event.listen(engine, "before_cursor_execute", widen_empty_read_window)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(create) for _ in range(2)]
            responses = [future.result(timeout=15) for future in futures]
    finally:
        event.remove(engine, "before_cursor_execute", widen_empty_read_window)
    assert first_read.is_set(), "Окно конкурентного чтения не было проверено"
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
    assert len(active) == 1, f"Пассажиру созданы {len(active)} активных заказа: {ids}"
    assert ids[0] == ids[1] == active[0].id
    assert len(flags) == (1 if comment else 0), "Модерация сохраняется один раз для созданного заказа"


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
