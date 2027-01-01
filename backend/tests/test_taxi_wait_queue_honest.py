# -*- coding: utf-8 -*-
"""Очередь «подожду машину» должна быть честной (аудит 2026-08-07).

Что такое эта очередь. Ночью в райцентре на линии два-три водителя, и оба заняты. Заказ
мгновенно уходит в `expired` («рядом никого»), но человек может нажать «Подожду машину» —
тогда заказу ставится `wait_until`, а фоновый воркер (`app/taxi_worker.py`) каждые пару минут
сам перезапускает поиск. Статус при этом остаётся `expired`, то есть формально терминальный,
а на деле — живой. На этом расхождении держались две дыры:

1. **Отменить такой заказ было невозможно.** `cancel_order` видит терминальный статус и молча
   возвращает заказ как есть — с HTTP 200. Человек нажал «Отмена», приложение сказало «ок»,
   а воркер через две минуты всё равно нашёл водителя и отправил его к подъезду. Пассажира
   там нет; водитель ждёт, жмёт «пассажир не вышел» — и невиновный человек получает страйк
   и сутки без такси, а водитель — пустой пробег.

2. **«Заказать заново» давало ДВА живых заказа.** Анти-дубль на создании заказа смотрел
   статусы `created/searching/offered/accepted/arriving/onboard` — заказа в очереди среди них
   нет. Кнопка «Заказать заново» на экране просто обнуляет карточку и создаёт новый заказ,
   а старый остаётся у воркера. К подъезду приезжают две машины: одну человек берёт, вторая
   уезжает пустой, и наказаны обе невиновные стороны.

Третья, тихая: счётчик офферов `search_round` не обнулялся при перезапуске поиска из очереди.
`instant_max_offers` — предохранитель «сколько раз предлагать заказ», но он копился за всю
жизнь заказа. Как только по заказу суммарно ушло 8 офферов, очередь молча умирала: человек
двадцать минут смотрит на живую полоску «ищем машину», а сервер уже не предлагает никому,
даже если свободный водитель стоит в ста метрах.
"""
from datetime import timedelta
from uuid import uuid4

import fakeredis
import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app import pricing, services, taxi_worker
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, Notification
from app.timeutil import utcnow

ORIG = (52.591, 58.317)      # Баймак
DEST = (52.716, 58.664)      # Сибай


@pytest.fixture
def fake_redis():
    """Свежий fakeredis на тест. Водителей на линии нет → любой заказ сразу «рядом никого»."""
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr("app.instant_service.send_push", lambda *a, **k: None)
    monkeypatch.setattr("app.services.send_push", lambda *a, **k: None)


def _order_body():
    return {"from_lat": ORIG[0], "from_lng": ORIG[1], "to_lat": DEST[0], "to_lng": DEST[1],
            "from_text": "Баймак", "to_text": "Сибай"}


def _order_in_queue(client, pax) -> int:
    """Реальный путь человека: заказал → «рядом никого» → нажал «Подожду машину»."""
    r = client.post("/instant/orders", headers=pax["auth"], json=_order_body())
    assert r.status_code == 200, r.text
    oid = r.json()["id"]
    assert r.json()["status"] == "expired", "для теста нужен заказ без водителей рядом"
    w = client.post(f"/instant/orders/{oid}/wait", headers=pax["auth"])
    assert w.status_code == 200, w.text
    assert w.json()["wait_until"], "заказ не встал в очередь"
    return oid


def _alive_orders(passenger_id: int) -> list:
    """Заказы пассажира, по которым система ЕЩЁ БУДЕТ искать водителя: живые статусы плюс
    очередь ожидания (`expired` + непросроченный `wait_until` — воркер их перезапускает)."""
    now = utcnow()
    with Session(engine) as s:
        rows = s.exec(select(InstantOrder).where(InstantOrder.passenger_id == passenger_id)).all()
        return [o.id for o in rows
                if o.status in (S.created, S.searching, S.offered, S.accepted, S.arriving, S.onboard)
                or (o.status == S.expired and o.wait_until is not None and o.wait_until > now)]


def _dispatched_drivers(passenger_id: int) -> set:
    """Кому из водителей прямо сейчас едет/предложен заказ этого пассажира."""
    with Session(engine) as s:
        rows = s.exec(select(InstantOrder).where(InstantOrder.passenger_id == passenger_id)).all()
        return {o.driver_id or o.current_offer_driver_id for o in rows
                if o.status in (S.offered, S.accepted, S.arriving, S.onboard)} - {None}


def _driver_online(client, user_factory, name, *, at=ORIG):
    """Водитель на линии, по умолчанию рядом с точкой подачи."""
    from app.models import UserRole
    d = user_factory(name, role=UserRole.driver)
    assert client.post("/driver/online", headers=d["auth"], json={"online": True}).status_code == 200
    assert client.post("/instant/presence", headers=d["auth"],
                       json={"lat": at[0], "lng": at[1]}).status_code == 200
    return d


def _let_worker_retry(order_id: int):
    """Воркер перезапускает поиск не чаще order_retry_every_min — отматываем прошлый круг назад."""
    with Session(engine) as s:
        o = s.get(InstantOrder, order_id)
        o.searching_at = utcnow() - timedelta(minutes=isv.settings.order_retry_every_min + 1)
        s.add(o)
        s.commit()


# ============== 1. Отмена из очереди ==============
def test_cancel_from_wait_queue_really_cancels(client, user_factory, fake_redis):
    """Нажал «Отмена» — значит машину больше не ждём. Раньше сервер отвечал «ок» и продолжал
    искать: к человеку всё равно приезжал водитель, а «пассажир не вышел» вешало страйк."""
    pax = user_factory("ОчередьОтмена")
    oid = _order_in_queue(client, pax)

    r = client.post(f"/instant/orders/{oid}/cancel", headers=pax["auth"],
                    json={"reason": "передумал"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "cancelled", f"отмена не сработала: {r.json()['status']}"

    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
        assert o.status == S.cancelled
        assert o.wait_until is None, "заказ остался в очереди — воркер продолжит искать"


def test_worker_does_not_revive_cancelled_wait(client, user_factory, fake_redis):
    """Тот же случай глазами воркера: после отмены он не должен трогать заказ вообще."""
    pax = user_factory("ОчередьВоркер")
    oid = _order_in_queue(client, pax)
    client.post(f"/instant/orders/{oid}/cancel", headers=pax["auth"], json={"reason": "передумал"})

    with Session(engine) as s:
        assert oid not in taxi_worker.retry_waiting_orders(s), "воркер снова ищет машину отменившему"
        assert oid not in taxi_worker.finish_expired_waits(s)
    with Session(engine) as s:
        assert s.get(InstantOrder, oid).status == S.cancelled, "воркер переписал отменённый заказ"


# ============== 2. «Заказать заново» из очереди ==============
def test_new_order_replaces_the_queued_one(client, user_factory, fake_redis):
    """«Заказать заново» = человек больше не ждёт старый заказ. Иначе к подъезду приедут
    две машины: одну он возьмёт, вторая уедет пустой и получит страйк ни за что.

    Ровно живая история: ночью машин нет → «подожду» → не дождался → «заказать заново» →
    как раз освободились двое водителей."""
    pax = user_factory("ОчередьДубль")
    first = _order_in_queue(client, pax)

    _driver_online(client, user_factory, "ДубльВодитель1")
    _driver_online(client, user_factory, "ДубльВодитель2")

    r = client.post("/instant/orders", headers=pax["auth"], json=_order_body())
    assert r.status_code == 200, r.text
    second = r.json()["id"]
    assert second != first, "новый заказ не создался"
    assert r.json()["status"] == "offered", "для теста нужен найденный водитель на новый заказ"

    _let_worker_retry(first)
    with Session(engine) as s:
        taxi_worker.retry_waiting_orders(s)

    with Session(engine) as s:
        assert s.get(InstantOrder, first).wait_until is None, (
            "старый заказ остался в очереди у воркера — он найдёт вторую машину"
        )
    alive = _alive_orders(pax["id"])
    assert len(alive) == 1, f"у одного пассажира сразу несколько живых заказов: {alive}"
    drivers = _dispatched_drivers(pax["id"])
    assert len(drivers) <= 1, f"к одному пассажиру отправлено двое водителей: {drivers}"


def test_worker_rechecks_wait_queue_after_versioned_replacement(client, user_factory, fake_redis, monkeypatch):
    passenger = user_factory("ОчередьПараллельно")
    old_order_id = _order_in_queue(client, passenger)
    _let_worker_retry(old_order_id)
    _driver_online(client, user_factory, "ДубльВоркер1")
    _driver_online(client, user_factory, "ДубльВоркер2")
    start_matching = isv.start_matching
    replacement_ids = []

    def create_between_selection_and_update(session, order, *args, **kwargs):
        if order.id == old_order_id:
            response = client.post("/instant/orders/attempt/v1", headers=passenger["auth"],
                                   json={**_order_body(), "request_key": str(uuid4())})
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "offered"
            replacement_ids.append(response.json()["id"])
        return start_matching(session, order, *args, **kwargs)

    monkeypatch.setattr(isv, "start_matching", create_between_selection_and_update)
    with Session(engine) as session:
        retried = taxi_worker.retry_waiting_orders(session)

    assert len(replacement_ids) == 1
    assert _alive_orders(passenger["id"]) == replacement_ids
    assert len(_dispatched_drivers(passenger["id"])) == 1
    assert old_order_id not in retried
    with Session(engine) as session:
        old_order = session.get(InstantOrder, old_order_id)
        assert old_order.status == S.expired and old_order.wait_until is None and not old_order.retry_count


@pytest.mark.parametrize("replacement", ["offered", "queue", "expired"])
def test_late_wait_cannot_revive_a_replaced_queue(client, user_factory, fake_redis, replacement):
    passenger = user_factory("ПоздняяОчередь")
    auth = passenger["auth"]
    old = _order_in_queue(client, passenger)
    if replacement == "offered":
        _driver_online(client, user_factory, "ПервыйСвободный")
        _driver_online(client, user_factory, "ВторойСвободный")
    result = client.post("/instant/orders/attempt/v2", headers=auth, json={
        **_order_body(), "request_key": str(uuid4()), "max_price_kop": 1_000_000,
    })
    assert result.status_code == 200, result.text
    new = result.json()["id"]
    assert old != new
    if replacement == "queue":
        assert client.post(f"/instant/orders/{new}/wait", headers=auth).status_code == 200
    elif replacement == "offered":
        assert result.json()["status"] == "offered"
    else:
        assert result.json()["status"] == "expired"

    late = client.post(f"/instant/orders/{old}/wait", headers=auth)
    _let_worker_retry(old)
    with Session(engine) as session:
        assert old not in taxi_worker.retry_waiting_orders(session)
        assert session.get(InstantOrder, old).wait_until is None
    assert late.status_code == 409
    assert _alive_orders(passenger["id"]) == ([] if replacement == "expired" else [new])
    assert client.post(f"/instant/orders/{new}/cancel", headers=auth).status_code == 200


def test_explicit_v2_order_replaces_both_legacy_queues(client, user_factory, fake_redis):
    passenger = user_factory("ДвеСтарыеОчереди")
    now = utcnow()
    with Session(engine) as session:
        old = [InstantOrder(passenger_id=passenger["id"], status=S.expired, **_order_body(),
                            searching_at=now - timedelta(hours=1), wait_until=now + timedelta(minutes=5))
               for _ in range(2)]
        session.add_all(old)
        session.commit()
        ids = {order.id for order in old}
        assert ids.isdisjoint(taxi_worker.retry_waiting_orders(session, dry_run=True))
        assert ids.isdisjoint(taxi_worker.retry_waiting_orders(session))
    _driver_online(client, user_factory, "ОднаМашина")
    result = client.post("/instant/orders/attempt/v2", headers=passenger["auth"], json={
        **_order_body(), "request_key": str(uuid4()), "max_price_kop": 1_000_000,
    })
    assert result.status_code == 200 and result.json()["status"] == "offered"
    oid = result.json()["id"]
    assert oid not in ids and _alive_orders(passenger["id"]) == [oid]
    with Session(engine) as session:
        for old_id in ids:
            order = session.get(InstantOrder, old_id)
            assert order.status == S.expired and order.wait_until is None and not order.retry_count
    assert client.post(f"/instant/orders/{oid}/cancel", headers=passenger["auth"]).status_code == 200


def test_wait_retry_does_not_announce_driver_before_accept(client, user_factory, fake_redis, monkeypatch):
    passenger = user_factory("ЖдуПринятия")
    oid = _order_in_queue(client, passenger)
    _let_worker_retry(oid)
    driver = _driver_online(client, user_factory, "ПокаНеПринял")
    notices = []
    monkeypatch.setattr(taxi_worker, "push_notification",
                        lambda *args, **kwargs: notices.append(kwargs.get("ref_id")))
    with Session(engine) as session:
        assert oid in taxi_worker.retry_waiting_orders(session)
        assert session.get(InstantOrder, oid).status == S.offered
    path = f"/instant/orders/{oid}"
    assert client.post(path + "/decline", headers=driver["auth"]).status_code == 200
    assert client.get(path, headers=passenger["auth"]).json()["status"] == "expired"
    assert oid not in notices
    assert client.post(path + "/cancel", headers=passenger["auth"]).status_code == 200


# ============== 3. Очередь не должна умирать молча ==============
def test_wait_queue_resets_offer_counter(client, user_factory, fake_redis, request):
    """`instant_max_offers` — потолок «сколько раз предлагаем заказ ЗА КРУГ». Он копился за всю
    жизнь заказа, и очередь ожидания после 8 отказов замолкала: полоска «ищем машину» живая,
    а сервер уже никому не предлагает."""
    pax = user_factory("ОчередьСчётчик")
    oid = _order_in_queue(client, pax)

    def clear_wait():
        with Session(engine) as session:
            order = session.get(InstantOrder, oid)
            order.wait_until = None
            session.commit()

    request.addfinalizer(clear_wait)
    with Session(engine) as s:                       # доводим счётчик до потолка
        o = s.get(InstantOrder, oid)
        o.search_round = isv.settings.instant_max_offers
        s.add(o)
        s.commit()

    _let_worker_retry(oid)
    with Session(engine) as s:
        assert oid in taxi_worker.retry_waiting_orders(s)

    with Session(engine) as s:
        assert s.get(InstantOrder, oid).search_round < isv.settings.instant_max_offers, (
            "счётчик офферов не обнулился — следующий круг поиска не начнётся никогда"
        )


def test_wait_queue_survives_until_time_is_up(client, user_factory, fake_redis):
    """Заказ в очереди живёт, пока не вышло время: воркер перезапускает поиск, а не хоронит."""
    pax = user_factory("ОчередьЖивая")
    oid = _order_in_queue(client, pax)
    _let_worker_retry(oid)
    with Session(engine) as s:
        assert oid in taxi_worker.retry_waiting_orders(s), "воркер не увидел заказ в очереди"
    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
        assert o.wait_until is not None and o.wait_until > utcnow()

    with Session(engine) as s:                       # время вышло → честно закрываем
        o = s.get(InstantOrder, oid)
        o.wait_until = utcnow() - timedelta(minutes=1)
        s.add(o)
        s.commit()
    with Session(engine) as s:
        assert oid in taxi_worker.finish_expired_waits(s)
    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
        assert o.status == S.expired and o.wait_until is None


def _pending_pickup_offer(client, user_factory, monkeypatch, *, far=True):
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(35, 30))
    pax = user_factory("PendingNoticePax")
    oid = _order_in_queue(client, pax)
    path = f"/instant/orders/{oid}"
    waiting = client.get(path, headers=pax["auth"])
    assert waiting.status_code == 200
    before = waiting.json()
    assert before["pickup_pending"] and before["pickup_fee_kop"] == 0

    point = (ORIG[0] + 0.081, ORIG[1]) if far else ORIG
    d = _driver_online(client, user_factory, "PendingNoticeDrv", at=point)
    _let_worker_retry(oid)
    with Session(engine) as s:
        assert oid in taxi_worker.retry_waiting_orders(s)
    return pax, d, path, before


def _pickup_notices(client, pax, oid):
    inbox = client.get("/notifications", headers=pax["auth"])
    assert inbox.status_code == 200
    return [n for n in inbox.json()["items"]
            if n["ref_kind"] == "instant" and n["ref_id"] == oid
            and n["title_ru"] == "Машина едет издалека"]


def test_pickup_notice_opened_late_anchors_free_cancel_to_assignment(
    client, user_factory, fake_redis, monkeypatch,
):
    """Пассажир читает уведомление без пуша уже после прибытия водителя."""
    pushes = []
    monkeypatch.setattr(services, "_is_quiet_hour", lambda: True)
    monkeypatch.setattr(services, "send_push", lambda s, uid, title, body, *args, **kw: pushes.append(title))
    pax, d, path, before = _pending_pickup_offer(client, user_factory, monkeypatch)
    oid = before["id"]
    accept = client.post(f"{path}/accept", headers=d["auth"])
    assert accept.status_code == 200, accept.text
    assigned = accept.json()
    extra = assigned["pickup_fee_kop"]
    assert extra > 0 and not assigned["pickup_pending"]
    assert assigned["price_estimate"] == before["price_estimate"] + extra // 100

    with Session(engine) as s:
        accepted_at = s.get(InstantOrder, oid).accepted_at
    minutes = isv.settings.cancel_free_minutes
    later = accepted_at + timedelta(minutes=minutes, seconds=1)
    monkeypatch.setattr(isv, "utcnow", lambda: later)
    on_way = client.get(path, headers=pax["auth"])
    assert on_way.status_code == 200 and on_way.json()["cancel_fee_now_kop"] == 0
    arrived = client.post(f"{path}/arrived", headers=d["auth"])
    assert arrived.status_code == 200, arrived.text
    assert arrived.json()["cancel_fee_now_kop"] == 0
    assert arrived.json()["waiting_started_at"] is None
    confirmed = client.post(f"{path}/arrived", headers=d["auth"], json={
        "lat": assigned["from_lat"], "lng": assigned["from_lng"], "reassigns": assigned["reassigns"],
        "measured_at": later.isoformat() + "Z",
    })
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["waiting_started_at"] == later.isoformat()
    current = client.get(path, headers=pax["auth"])
    assert current.status_code == 200 and current.json()["cancel_fee_now_kop"] > 0
    assert current.json()["price_estimate"] == assigned["price_estimate"]

    notes = _pickup_notices(client, pax, oid)
    assert len(notes) == 1 and notes[0]["title_ru"] not in pushes
    ru, ba = notes[0]["body_ru"], notes[0]["body_ba"]
    assert f"{extra // 100} ₽" in ru and f"{extra // 100} һум" in ba
    assert f"{minutes} мин после назначения водителя" in ru
    assert f"тәғәйенләнгәндән һуң тәүге {minutes} минутта" in ba.lower()
    assert "Условия отмены смотри в заказе" in ru
    assert "Кире алыу шарттарын заказда ҡара" in ba


@pytest.mark.parametrize("failure", ["post_commit", "pre_commit"])
def test_pickup_notice_and_price_survive_or_roll_back_together(
    client, user_factory, fake_redis, monkeypatch, failure,
):
    pax, d, path, before = _pending_pickup_offer(client, user_factory, monkeypatch)
    oid = before["id"]
    assert _pickup_notices(client, pax, oid) == []
    with monkeypatch.context() as interrupted:
        if failure == "post_commit":
            def stop_after_assignment(_s, order, phase):
                assert order.id == oid and phase == S.accepted
                raise RuntimeError("after assignment commit")
            interrupted.setattr(isv, "_notify_transition", stop_after_assignment)
            error = "after assignment commit"
        else:
            real_stage = services.stage_notification

            def stop_after_insert(session, *args, **kwargs):
                note = real_stage(session, *args, **kwargs)
                assert note.ref_kind == "instant" and note.ref_id == oid
                session.flush()  # SQL executed, but still not committed.
                raise RuntimeError("before assignment commit")
            interrupted.setattr(services, "stage_notification", stop_after_insert)
            error = "before assignment commit"
        with pytest.raises(RuntimeError, match=error):
            client.post(f"{path}/accept", headers=d["auth"])

    snapshot = client.get(path, headers=pax["auth"])
    assert snapshot.status_code == 200
    state = snapshot.json()
    if failure == "pre_commit":
        assert state["status"] == "offered" and state["pickup_pending"]
        assert state["price_estimate"] == before["price_estimate"] and state["pickup_fee_kop"] == 0
        assert _pickup_notices(client, pax, oid) == []
        assert client.post(f"{path}/accept", headers=d["auth"]).status_code == 200
        state = client.get(path, headers=pax["auth"]).json()
    assert state["status"] == "accepted" and state["pickup_fee_kop"] > 0
    extra_rub = state["pickup_fee_kop"] // 100
    assert state["price_estimate"] == before["price_estimate"] + extra_rub
    notes = _pickup_notices(client, pax, oid)
    assert len(notes) == 1
    assert f"+{extra_rub} ₽" in notes[0]["body_ru"] and f"+{extra_rub} һум" in notes[0]["body_ba"]
    assert client.post(f"{path}/accept", headers=d["auth"]).status_code == 409
    assert [n["id"] for n in _pickup_notices(client, pax, oid)] == [notes[0]["id"]]


@pytest.mark.parametrize("case", ["storm", "ordinary", "no_extra"])
def test_recorded_pickup_notice_keeps_push_guard_and_does_not_invent_fee(
    client, user_factory, fake_redis, monkeypatch, case,
):
    pax, d, path, before = _pending_pickup_offer(client, user_factory, monkeypatch, far=case != "no_extra")
    oid = before["id"]
    if case == "storm":
        with Session(engine) as s:
            for _ in range(services._NOTIFY_STORM_PER_MIN):
                s.add(Notification(user_id=pax["id"], type="ride", title_ru="Контроль",
                                   title_ba="Контроль", ref_kind="instant", ref_id=oid))
            s.commit()
    pushes = []
    monkeypatch.setattr(services, "send_push", lambda s, uid, title, body, *args, **kw: pushes.append(title))
    accepted = client.post(f"{path}/accept", headers=d["auth"])
    assert accepted.status_code == 200
    assert (accepted.json()["pickup_fee_kop"] > 0) == (case != "no_extra")
    assert len(_pickup_notices(client, pax, oid)) == int(case != "no_extra")
    assert pushes.count("Машина едет издалека") == int(case == "ordinary")
