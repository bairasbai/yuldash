# -*- coding: utf-8 -*-
"""Брошенный водителем заказ ищет машину дальше, а не умирает (2026-08-29).

БЫЛО. Водитель принимал заказ и отменял — заказ уходил в `cancelled` навсегда. Пассажиру
при этом приходил бодрый пуш «Водитель отменил заказ. Ищем другого?», а экран приложения
отвечал прямо противоположное: «Попробуй заказать снова». Никто ничего не искал. Женщина
с ребёнком у подъезда в мороз вбивала адреса заново, теряя и зафиксированную цену, и очередь.
Обещание в интерфейсе и поведение кода разъехались — та же болезнь, что уже в `lessons.md`.

СТАЛО. Заказ сам возвращается в поиск: те же адреса, тот же класс, та же цена, тот же
промокод. Бросивший попадает в «уже предлагали», чтобы круг не вернул заказ ему же.

ГЛАВНАЯ ЛОВУШКА, которую здесь стерегут. Наказание за брошенные заказы (пауза офферов)
читалось прямо с заказа: `status == cancelled AND cancel_by == 'driver'`. У переназначенного
заказа эти поля перезаписывает СЛЕДУЮЩИЙ водитель — почини мы переназначение наивно, и
страйки исчезли бы: бросай сколько хочешь. Поэтому поступок пишется отдельным событием
(`DriverCancel`), и тест ниже это стережёт.

Три границы переназначения — каждая про человека, а не про технику:
  • из `onboard` не возвращаем: пассажир уже в машине, «тот же заказ» от старой точки А — ложь;
  • `no_show` не возвращаем: пассажира на месте нет, следующий приедет к пустому подъезду;
  • не больше `taxi_reassign_limit` кругов: заказ, который перекидывают, честнее закрыть.
"""
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import DriverCancel, InstantOrder, InstantOrderStatus as S, Notification
from app.taxi_worker import retry_waiting_orders
from app.timeutil import utcnow


@pytest.fixture(autouse=True)
def _taxi_on():
    prev = settings.taxi_enabled
    settings.taxi_enabled = True
    yield
    settings.taxi_enabled = prev


from test_money_rules import (  # noqa: E402,F401 — общие помощники живого прогона
    fake_redis, _db_order, _driver_online, _heartbeat, _order_body, _shift,
)


def _accepted(client, user_factory, dname, pname, **extra):
    """Заказ принят живым водителем: полный путь, без посева в обход матчера."""
    d = _driver_online(client, user_factory, dname)
    _heartbeat(client, d)
    pax = user_factory(pname)
    order = client.post("/instant/orders", headers=pax["auth"],
                        json=_order_body(**extra)).json()
    assert order["status"] == "offered", order
    r = client.post(f"/instant/orders/{order['id']}/accept", headers=d["auth"])
    assert r.status_code == 200, r.text
    return d, pax, order["id"]


def _отменил_водитель(client, d, oid, reason=""):
    r = client.post(f"/instant/orders/{oid}/cancel", headers=d["auth"],
                    json={"reason": reason} if reason else {})
    assert r.status_code == 200, r.text
    return r.json()


def _события(driver_id: int) -> list:
    with Session(engine) as s:
        return list(s.exec(select(DriverCancel).where(DriverCancel.driver_id == driver_id)).all())


# ==================== 1. Заказ не умирает ====================
def test_driver_drop_publishes_search_and_event_together(client, user_factory, fake_redis):
    from sqlalchemy import event

    driver, _, oid = _accepted(client, user_factory, "ОтказАтом", "ЖдуАтом")
    seen = []

    def observe_commit(_):
        with Session(engine) as reader:
            status = reader.get(InstantOrder, oid).status
            events = reader.exec(select(DriverCancel).where(DriverCancel.order_id == oid)).all()
            seen.append((status, len(events)))

    with Session(engine) as writer:
        event.listen(writer, "after_commit", observe_commit)
        isv.cancel_order(writer, oid, isv.Actor.driver, driver["id"])
    assert seen[0] == (S.searching, 1)
    assert all(status != S.cancelled and count == 1 for status, count in seen)


@pytest.mark.parametrize("has_candidate", [True, False])
def test_passenger_cancel_during_rematch_cannot_be_overwritten(
    client, user_factory, fake_redis, monkeypatch, has_candidate,
):
    driver, pax, oid = _accepted(client, user_factory, "ПередумалВезти", "ПередумалЖдать")
    other = _driver_online(client, user_factory, "СледующийПослеОтказа")
    sent = []

    def racing_candidates(*args, **kwargs):
        with Session(engine) as passenger:
            assert passenger.get(InstantOrder, oid).status == S.searching
            stopped = isv.cancel_order(passenger, oid, isv.Actor.passenger, pax["id"])
            assert stopped.status == S.cancelled
        monkeypatch.setattr(isv, "push_bilingual", lambda *a, **kw: sent.append("expired"))
        return [other["id"]] if has_candidate else []

    monkeypatch.setattr(isv, "candidates", racing_candidates)
    monkeypatch.setattr(isv, "_push_offer", lambda *a, **kw: sent.append("offer"))
    with Session(engine) as writer:
        result = isv.cancel_order(writer, oid, isv.Actor.driver, driver["id"])
        assert result.status == S.cancelled
    order = _db_order(oid)
    assert order.status == S.cancelled and order.cancel_by == "passenger"
    assert order.current_offer_driver_id is None
    assert sent == []


def test_a_dropped_order_goes_to_the_next_driver(client, user_factory, fake_redis):
    """Водитель бросил принятый заказ — заказ уходит следующему, а не закрывается.

    Второй водитель на линии здесь обязателен: это и есть проверяемый сценарий. Без него
    тест доказывал бы только «заказ не похоронили», но не «человек получил машину».
    """
    d, pax, oid = _accepted(client, user_factory, "БросилВодитель", "ЖдётПассажир")
    сосед = _driver_online(client, user_factory, "СоседнийВодитель")
    _heartbeat(client, сосед)

    released = _отменил_водитель(client, d, oid)
    assert released == {
        "id": oid, "role": "driver", "status": "cancelled", "driver_released": True,
        "from_text": "", "to_text": "",
    }
    assert client.post(f"/instant/orders/{oid}/cancel", headers=d["auth"]).status_code == 403
    assert client.get(f"/instant/orders/{oid}", headers=d["auth"]).status_code == 403

    o = _db_order(oid)
    assert o.status != S.cancelled, "заказ похоронили — человек начинает всё заново"
    assert o.status == S.offered, f"заказ не предложили следующему: {o.status}"
    assert o.current_offer_driver_id == сосед["id"], "предложили не тому, кто рядом"
    assert o.driver_id is None, "бросивший всё ещё числится водителем заказа"
    assert o.reassigns == 1
    assert client.post(f"/instant/orders/{oid}/accept", headers=сосед["auth"]).status_code == 200
    assert client.get(f"/instant/orders/{oid}", headers=pax["auth"]).json()["status"] == "accepted"
    assert client.post(f"/instant/orders/{oid}/decline", headers=d["auth"]).status_code == 403


def test_passenger_waits_for_a_new_driver_on_the_same_dropped_order(client, user_factory, fake_redis):
    driver, passenger, order_id = _accepted(client, user_factory, "ЕдинственныйВод", "ОдинокийПассажир")
    _отменил_водитель(client, driver, order_id)
    dropped = _db_order(order_id)
    assert (dropped.status, dropped.current_offer_driver_id, dropped.wait_until, dropped.reassigns) == (
        S.expired, None, None, 1,
    )

    wait = client.post(f"/instant/orders/{order_id}/wait", headers=passenger["auth"])
    assert wait.status_code == 200, wait.text
    assert wait.json()["order"]["id"] == order_id

    def retry_wait():
        _shift(order_id, searching_at=utcnow() - timedelta(minutes=settings.order_retry_every_min + 1))
        with Session(engine) as session:
            assert order_id in retry_waiting_orders(session)

    for _ in range(2):
        retry_wait()
        queued = _db_order(order_id)
        assert queued.status == S.expired and queued.wait_until > utcnow()
        assert queued.current_offer_driver_id is None, "отказавшемуся водителю снова показали заказ"

    replacement = _driver_online(client, user_factory, "НовыйВодительВОчереди")
    _heartbeat(client, replacement)
    retry_wait()
    offered = _db_order(order_id)
    assert (offered.status, offered.current_offer_driver_id) == (S.offered, replacement["id"]), (driver["id"], replacement["id"], offered.current_offer_driver_id)
    accepted = client.post(f"/instant/orders/{order_id}/accept", headers=replacement["auth"])
    assert accepted.status_code == 200, accepted.text
    details = client.get(f"/instant/orders/{order_id}", headers=passenger["auth"])
    assert details.status_code == 200, details.text
    assert (details.json()["id"], details.json()["status"]) == (order_id, "accepted")


def test_the_passenger_keeps_his_price_and_his_route(client, user_factory, fake_redis):
    """Возвращаем ТОТ ЖЕ заказ: адреса, класс и цена не меняются на ровном месте."""
    d, pax, oid = _accepted(client, user_factory, "БросилЦена", "ЦенаПассажир")
    было = _db_order(oid)
    цена, откуда, куда, класс = (было.price_estimate, было.from_lat, было.to_lat, было.category)

    _отменил_водитель(client, d, oid)

    стало = _db_order(oid)
    assert стало.price_estimate == цена, "цена уехала, хотя заказ тот же"
    assert (стало.from_lat, стало.to_lat) == (откуда, куда)
    assert стало.category == класс


def test_the_one_who_dropped_it_is_not_offered_it_again(client, user_factory, fake_redis):
    """Бросивший не получает этот же заказ обратно через минуту.

    Круг подбора начинается заново, и без пометки «этому уже предлагали» заказ вернулся бы
    ровно тому, кто от него только что отказался, — а пассажир увидел бы ту же машину.
    """
    d, pax, oid = _accepted(client, user_factory, "БросилИЖдёт", "ОпятьПассажир")
    сосед = _driver_online(client, user_factory, "ЗапаснойВодитель")
    _heartbeat(client, сосед)

    _отменил_водитель(client, d, oid)

    o = _db_order(oid)
    assert o.current_offer_driver_id != d["id"], "заказ вернулся тому, кто его бросил"
    assert int(d["id"]) in isv._tried_set(isv._redis(), oid)


@pytest.mark.parametrize("has_replacement", [False, True])
def test_cancelled_driver_is_released_without_redis_history(
    client, user_factory, fake_redis, monkeypatch, has_replacement,
):
    driver, _, order_id = _accepted(client, user_factory, "ОтменившийВодитель", "ОжидающийПассажир")
    replacement = None
    if has_replacement:
        replacement = _driver_online(client, user_factory, "ВодительНаЗамену")
        _heartbeat(client, replacement)
    monkeypatch.setattr(isv, "_tried_set", lambda *_: set())

    release = _отменил_водитель(client, driver, order_id)

    assert release == {"id": order_id, "status": "cancelled", "role": "driver",
                       "driver_released": True, "from_text": "", "to_text": ""}
    order = _db_order(order_id)
    assert order.reassigns == 1
    if replacement is None:
        assert order.status == S.expired and order.current_offer_driver_id is None
    else:
        assert order.status == S.offered and order.current_offer_driver_id == replacement["id"]


def test_wait_retry_cannot_reoffer_while_decline_advances(client, user_factory, fake_redis, monkeypatch, request):
    driver = _driver_online(client, user_factory, "ОтказавшийсяВодитель")
    _heartbeat(client, driver)
    passenger = user_factory("ПассажирВОчереди")
    creation = client.post("/instant/orders", headers=passenger["auth"], json=_order_body())
    assert creation.status_code == 200
    payload = creation.json()
    assert payload["status"] == "offered"
    order_id = payload["id"]
    # В общей тестовой БД заявка не должна попасть в очередь следующего теста.
    request.addfinalizer(lambda: _shift(order_id, wait_until=None))
    wait_until = utcnow() + timedelta(minutes=5)
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        assert order.current_offer_driver_id == driver["id"]
        order.wait_until = wait_until
        order.searching_at = utcnow() - timedelta(minutes=settings.order_retry_every_min + 1)
        session.commit()
    monkeypatch.setattr(isv, "_tried_set", lambda *_: set())
    real_commit = Session.commit
    worker_ran = False
    retried_orders = []

    def commit_and_run_wait_retry(session):
        nonlocal worker_ran
        real_commit(session)
        if worker_ran:
            return
        with Session(engine) as worker:
            fresh = worker.get(InstantOrder, order_id)
            if fresh.status == S.searching:
                worker_ran = True
                retried_orders.extend(retry_waiting_orders(worker))

    with monkeypatch.context() as race:
        race.setattr(Session, "commit", commit_and_run_wait_retry)
        decline = client.post(f"/instant/orders/{order_id}/decline", headers=driver["auth"],
                              json={"offer_expires_at": payload["offer_expires_at"], "track_reason": True})
    assert decline.status_code == 200
    assert worker_ran
    assert order_id not in retried_orders
    assert decline.json()["driver_released"] is True
    order = _db_order(order_id)
    assert (order.status, order.current_offer_driver_id, order.wait_until) == (S.expired, None, wait_until)


# ==================== 2. Наказание не потерялось ====================
def test_the_strike_survives_the_reassignment(client, user_factory, fake_redis):
    """Главное: заказ ушёл дальше, а поступок водителя записан.

    Наивная починка стёрла бы след — `driver_id` и `cancelled_at` на заказе перезапишет
    следующий водитель, — и бросать заказы стало бы бесплатно.
    """
    d, pax, oid = _accepted(client, user_factory, "СтрайкВодитель", "СтрайкПассажир")
    _отменил_водитель(client, d, oid)

    события = _события(d["id"])
    assert len(события) == 1, "поступок не записан — наказание потерялось"
    assert события[0].order_id == oid and события[0].no_show is False

    with Session(engine) as s:
        strikes = isv.driver_cancel_times(s, d["id"], utcnow() - timedelta(days=7))
    assert len(strikes) == 1, "счётчик страйков не видит брошенный заказ"


def test_repeated_drops_still_pause_the_driver(client, user_factory, fake_redis):
    """Несколько брошенных заказов подряд по-прежнему ставят офферы на паузу."""
    d = _driver_online(client, user_factory, "ПаузаПослеБросков")
    _heartbeat(client, d)
    for i in range(int(settings.driver_cancel_limit)):
        pax = user_factory(f"ПаузаПас{i}")
        order = client.post("/instant/orders", headers=pax["auth"], json=_order_body()).json()
        if order.get("status") != "offered":
            continue
        client.post(f"/instant/orders/{order['id']}/accept", headers=d["auth"])
        client.post(f"/instant/orders/{order['id']}/cancel", headers=d["auth"], json={})

    with Session(engine) as s:
        assert isv.driver_pause_until(s, d["id"]) is not None, (
            "водитель бросил лимит заказов и не получил паузу"
        )


# ==================== 3. Границы ====================
def test_a_passenger_already_in_the_car_is_not_re_searched(client, user_factory, fake_redis):
    """Из «пассажир в машине» заказ не возвращаем: половина дороги позади.

    Такое высаживание посреди пути — отдельный разговор со своей ценой, а не работа матчера:
    «тот же заказ» от старой точки А был бы неправдой.
    """
    d, pax, oid = _accepted(client, user_factory, "ВысадилВодитель", "ВысаженПассажир")
    for path in ("arrived", "onboard"):
        assert client.post(f"/instant/orders/{oid}/{path}", headers=d["auth"]).status_code == 200

    result = _отменил_водитель(client, d, oid)
    assert result["role"] == "driver" and result["status"] == "cancelled"
    assert result["cancel_by"] == "driver" and result["reassigns"] == 0
    o = _db_order(oid)
    assert o.status == S.cancelled, "заказ ушёл в поиск, хотя пассажир был в машине"
    assert o.reassigns == 0
    repeated = _отменил_водитель(client, d, oid)
    assert repeated["status"] == "cancelled" and repeated["reassigns"] == 0
    with Session(engine) as session:
        notices = session.exec(select(Notification).where(
            Notification.user_id == pax["id"], Notification.ref_kind == "instant", Notification.ref_id == oid,
            Notification.title_ru.in_(("Заказ отменён", "Поездка прервана")),
        )).all()
        assert [(notice.title_ru, notice.title_ba, notice.body_ru, notice.body_ba) for notice in notices] == [(
            "Поездка прервана", "Сәфәр өҙөлдө",
            "Водитель прервал поездку. Новый заказ не создан. Если нужна помощь, обратись в поддержку.",
            "Йөрөтөүсе сәфәрҙе өҙҙө. Яңы заказ булдырылманы. Ярзам кәрәкһә, ярҙам хеҙмәтенә мөрәжәғәт ит.",
        )]
    url = f"/instant/orders/{oid}"
    for role, actor in (("driver", d), ("passenger", pax)):
        details = client.get(url, headers=actor["auth"])
        assert details.status_code == 200, details.text
        body = details.json()
        assert (body["role"], body["status"], body["my_stars"]) == (role, "cancelled", 0)
        assert body["can_rate"] is False

        receipt = client.get(url + "/receipt", headers=actor["auth"])
        assert receipt.status_code == 409, receipt.text
        assert "amount_kop" not in receipt.json()

        rating = client.post(url + "/rate", headers=actor["auth"], json={"stars": 4})
        assert rating.status_code == 409, rating.text


def test_no_show_does_not_send_anyone_to_an_empty_porch(client, user_factory, fake_redis):
    """«Пассажир не вышел» — не переназначаем: следующий приехал бы к пустому подъезду."""
    d, pax, oid = _accepted(client, user_factory, "НеВышелВодитель", "НеВышелПассажир")
    assert client.post(f"/instant/orders/{oid}/arrived", headers=d["auth"]).status_code == 200
    # Отматываем ожидание назад, чтобы «пассажир не вышел» стал доступен по таймингу.
    _shift(oid, waiting_started_at=utcnow() - timedelta(minutes=30),
           arriving_at=utcnow() - timedelta(minutes=30))

    r = client.post(f"/instant/orders/{oid}/cancel", headers=d["auth"],
                    json={"reason": isv.NO_SHOW_REASON})
    assert r.status_code == 200, r.text
    assert r.json()["no_show"] and r.json()["role"] == "driver"

    o = _db_order(oid)
    assert o.status == S.cancelled and o.no_show is True
    assert o.reassigns == 0, "поехали искать машину человеку, которого нет на месте"
    # И это по-прежнему НЕ страйк водителю: он всё сделал правильно.
    with Session(engine) as s:
        assert isv.driver_cancel_times(s, d["id"], utcnow() - timedelta(days=7)) == []


def test_an_order_does_not_bounce_forever(client, user_factory, fake_redis):
    """Круги переназначения кончаются: заказ честнее закрыть, чем держать в поиске час."""
    d, pax, oid = _accepted(client, user_factory, "КругПервый", "КругПассажир")
    _shift(oid, reassigns=int(settings.taxi_reassign_limit))

    result = _отменил_водитель(client, d, oid)
    assert result["cancel_by"] == "driver" and result["reassigns"] == int(settings.taxi_reassign_limit)
    o = _db_order(oid)
    assert o.status == S.cancelled, "заказ скачет по кругу сверх предела"
    assert o.reassigns == int(settings.taxi_reassign_limit)


def test_a_passenger_cancel_is_still_just_a_cancel(client, user_factory, fake_redis):
    """Пассажир отменил сам — никакого поиска, заказ закрыт. Не сломали обычный путь."""
    d, pax, oid = _accepted(client, user_factory, "ПассОтменилВод", "ПассОтменилСам")
    r = client.post(f"/instant/orders/{oid}/cancel", headers=pax["auth"], json={})
    assert r.status_code == 200, r.text

    o = _db_order(oid)
    assert o.status == S.cancelled and o.reassigns == 0
    assert _события(d["id"]) == [], "пассажирскую отмену записали как поступок водителя"
