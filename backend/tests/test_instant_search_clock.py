# -*- coding: utf-8 -*-
"""Часы поиска в заказе такси: created_at и searching_at.

Зачем: экран «ищем машину» показывает «ищем уже 3:20». Свой таймер на клиенте врёт —
свернул приложение, вернулся, и отсчёт начался заново. Честная цифра считается от меток
сервера, поэтому они обязаны быть в каждом ответе про заказ.

Правила, которые тут закреплены:
* created_at — момент, когда человек нажал «Заказать». Перезапуск поиска из очереди
  «рядом никого» его НЕ сдвигает: пассажир ждёт с самого начала.
* searching_at — начало текущего круга подбора. У предзаказа «на время» это активация,
  а не бронирование (иначе на экране будет «ищем уже 2 дня»).
"""
from datetime import datetime, timedelta

from sqlmodel import Session

from app.db import engine
from app import taxi_worker
from app.models import InstantOrder, InstantOrderStatus as S
from app.timeutil import utcnow

ORIG = (52.591, 58.317)
DEST = (52.716, 58.664)


def _order_body(frm=ORIG, to=DEST, **extra):
    return {"from_lat": frm[0], "from_lng": frm[1], "to_lat": to[0], "to_lng": to[1],
            "from_text": "Баймак", "to_text": "Сибай", **extra}


def _create(client, pax, **extra):
    r = client.post("/instant/orders", headers=pax["auth"], json=_order_body(**extra))
    assert r.status_code == 200, r.text
    return r.json()


def test_payload_has_both_clocks(client, user_factory):
    pax = user_factory("ClockPax")
    o = _create(client, pax)
    assert o["created_at"], "без created_at экран поиска не может честно считать время"
    assert o["searching_at"], "обычный заказ уходит в поиск сразу — метка должна быть"


def test_get_order_keeps_clocks(client, user_factory):
    """Клиент опрашивает заказ, а не только создаёт: метки нужны в КАЖДОМ ответе."""
    pax = user_factory("ClockGet")
    o = _create(client, pax)
    got = client.get(f"/instant/orders/{o['id']}", headers=pax["auth"])
    assert got.status_code == 200, got.text
    current = got.json()
    assert datetime.fromisoformat(current["created_at"]) == datetime.fromisoformat(o["created_at"])
    assert datetime.fromisoformat(current["searching_at"]) == datetime.fromisoformat(o["searching_at"])


def test_created_at_survives_search_restart(client, user_factory, request):
    """Очередь «рядом никого»: воркер перезапускает подбор. Пассажир ждёт с самого начала,
    поэтому created_at обязан остаться прежним, а searching_at — сдвинуться."""
    pax = user_factory("ClockRetry")
    o = _create(client, pax)

    def clear_wait():
        with Session(engine) as session:
            order = session.get(InstantOrder, o["id"])
            order.wait_until = None
            session.commit()

    # Чужие проверки не должны подбирать водителя синтетическому заказу часов.
    request.addfinalizer(clear_wait)
    now = utcnow()
    first_round = now - timedelta(minutes=taxi_worker.settings.order_retry_every_min + 1)
    with Session(engine) as s:
        order = s.get(InstantOrder, o["id"])
        order.created_at = first_round
        order.searching_at = first_round
        order.status = S.searching
        order.wait_until = now + timedelta(minutes=10)
        s.add(order)
        s.commit()
        assert o["id"] in taxi_worker.retry_waiting_orders(s)

    response = client.get(f"/instant/orders/{o['id']}", headers=pax["auth"])
    assert response.status_code == 200, response.text
    again = response.json()
    assert datetime.fromisoformat(again["created_at"]) == first_round, (
        "created_at сдвинулся при перезапуске поиска"
    )
    assert datetime.fromisoformat(again["searching_at"]) >= now, "новый круг подбора не отметился"


def test_scheduled_has_no_search_clock_until_activation(client, user_factory):
    """Предзаказ «на время» ещё не ищет: searching_at пуст, иначе экран покажет «ищем уже 2 дня»."""
    pax = user_factory("ClockSched")
    when = utcnow() + timedelta(hours=3)
    r = client.post("/instant/schedule", headers=pax["auth"], json=_order_body(scheduled_at=when.isoformat()))
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["status"] == "scheduled"
    assert o["created_at"], "момент бронирования всё равно известен"
    assert o["searching_at"] is None, "поиск ещё не начинался — метки быть не должно"
