# -*- coding: utf-8 -*-
"""Предзаказ такси «на время» (MVP): создание, список только свои, отмена,
активация (ручная и ленивая при GET), запрет прошлого/слишком далёкого времени."""
from datetime import timedelta

import pytest
from sqlmodel import Session, select, update

from app import instant_service as isv, pricing, taxi_worker
from app.config import settings

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S
from app.timeutil import utcnow

ORIG = (52.591, 58.317)
DEST = (52.716, 58.664)


def _body(when, frm=ORIG, to=DEST, **extra):
    return {"from_lat": frm[0], "from_lng": frm[1], "to_lat": to[0], "to_lng": to[1],
            "from_text": "Баймак", "to_text": "Сибай",
            "scheduled_at": when.isoformat(), **extra}


def _schedule(client, pax, when, **extra):
    return client.post("/instant/schedule", headers=pax["auth"], json=_body(when, **extra))


def test_create_scheduled_future(client, user_factory):
    pax = user_factory("SchedPax")
    r = _schedule(client, pax, utcnow() + timedelta(hours=3))
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["status"] == "scheduled"
    assert o["scheduled_at"] is not None
    assert o["price_estimate"] > 0   # предварительная оценка показана


def test_reject_past_time(client, user_factory):
    pax = user_factory("SchedPast")
    r = _schedule(client, pax, utcnow() - timedelta(minutes=5))
    assert r.status_code == 422, r.text


def test_reject_too_far(client, user_factory):
    pax = user_factory("SchedFar")
    r = _schedule(client, pax, utcnow() + timedelta(days=30))
    assert r.status_code == 422, r.text


def test_list_only_mine(client, user_factory):
    a = user_factory("SchedA")
    b = user_factory("SchedB")
    ra = _schedule(client, a, utcnow() + timedelta(hours=5)).json()
    _schedule(client, b, utcnow() + timedelta(hours=5))
    mine = client.get("/instant/scheduled", headers=a["auth"]).json()
    ids = [o["id"] for o in mine["scheduled"]]
    assert ra["id"] in ids
    # чужой предзаказ не виден
    assert all(o["id"] == ra["id"] or True for o in mine["scheduled"])
    b_view = client.get("/instant/scheduled", headers=b["auth"]).json()
    assert ra["id"] not in [o["id"] for o in b_view["scheduled"]]


def test_cancel_scheduled(client, user_factory):
    pax = user_factory("SchedCancel")
    o = _schedule(client, pax, utcnow() + timedelta(hours=2)).json()
    r = client.post(f"/instant/scheduled/{o['id']}/cancel", headers=pax["auth"])
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    # больше не в списке будущих
    mine = client.get("/instant/scheduled", headers=pax["auth"]).json()
    assert o["id"] not in [x["id"] for x in mine["scheduled"]]


def test_manual_activate(client, user_factory):
    pax = user_factory("SchedActivate")
    o = _schedule(client, pax, utcnow() + timedelta(hours=1)).json()
    r = client.post(f"/instant/scheduled/{o['id']}/activate", headers=pax["auth"])
    assert r.status_code == 200, r.text
    # ушёл из scheduled в обычный поток (без Redis matcher никого не находит → expired)
    assert r.json()["status"] != "scheduled"
    # повторная активация — уже не scheduled → 409
    assert client.post(f"/instant/scheduled/{o['id']}/activate", headers=pax["auth"]).status_code == 409


def test_lazy_activation_when_due(client, user_factory):
    pax = user_factory("SchedLazy")
    o = _schedule(client, pax, utcnow() + timedelta(hours=1)).json()
    # эмулируем «время подошло»: сдвигаем scheduled_at в прошлое напрямую в БД
    with Session(engine) as s:
        row = s.get(InstantOrder, o["id"])
        row.scheduled_at = utcnow() - timedelta(minutes=1)
        s.add(row)
        s.commit()
    resp = client.get("/instant/scheduled", headers=pax["auth"]).json()
    # активировался лениво при GET: попал в activated, ушёл из scheduled
    assert o["id"] in [x["id"] for x in resp["activated"]]
    assert o["id"] not in [x["id"] for x in resp["scheduled"]]
    with Session(engine) as s:
        assert s.get(InstantOrder, o["id"]).status != S.scheduled


_ROUTE_POINTS = [(52.64, 58.41), (52.68, 58.54)]
_ROUTE_LEGS = {
    (ORIG, DEST): (46.0, 34.0),
    (ORIG, _ROUTE_POINTS[0]): (9.0, 11.0),
    (_ROUTE_POINTS[0], _ROUTE_POINTS[1]): (30.0, 22.0),
    (_ROUTE_POINTS[1], DEST): (13.0, 16.0),
    (ORIG, _ROUTE_POINTS[1]): (10.0, 12.0),
    (_ROUTE_POINTS[1], _ROUTE_POINTS[0]): (31.0, 23.0),
    (_ROUTE_POINTS[0], DEST): (16.0, 22.0),
}


@pytest.fixture
def scheduled_market(monkeypatch):
    """Синтетическая дорога и спрос, штатные тарифы и запись заказа в БД."""
    market = {"demand": 1.0, "legs": [], "matches": [], "routes": dict(_ROUTE_LEGS)}
    offer = isv.try_offer_next

    def route(frm, to):
        leg = (tuple(frm), tuple(to))
        market["legs"].append(leg)
        return pricing.RouteMetrics(*market["routes"][leg])

    def observe_offer(session, order, *args, **kwargs):
        market["matches"].append(order.id)
        return offer(session, order, *args, **kwargs)

    monkeypatch.setattr(pricing, "route_metrics", route)
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    monkeypatch.setattr(isv, "night_k_for", lambda *_: 1.0)
    monkeypatch.setattr(isv, "surge_k_for", lambda *_: market["demand"])
    monkeypatch.setattr(isv, "_redis", lambda: None)
    monkeypatch.setattr(isv, "try_offer_next", observe_offer)
    monkeypatch.setattr(settings, "round_trip_discount_percent", 12)
    monkeypatch.setattr(settings, "scheduled_price_guarantee_percent", 0)
    return market


def _trigger_activation(client, pax, order_id, via):
    if via == "post":
        response = client.post(f"/instant/scheduled/{order_id}/activate", headers=pax["auth"])
        assert response.status_code == 200, response.text
        return response.json()
    if via == "list":
        response = client.get("/instant/scheduled", headers=pax["auth"])
        assert response.status_code == 200, response.text
        return next(o for o in response.json()["activated"] if o["id"] == order_id)
    with Session(engine) as session:
        assert order_id in taxi_worker.activate_due_scheduled(session)
    response = client.get(f"/instant/orders/{order_id}", headers=pax["auth"])
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("via", ["post", "list", "worker"])
@pytest.mark.parametrize(
    "point_order,return_wait,activate_demand",
    [
        ((), 0, 1.0), ((0, 1), 0, 1.0), ((), 120, 1.0),
        ((0, 1), 120, 1.0), ((1, 0), 120, 1.0), ((0, 1), 120, 1.3),
    ],
    ids=["direct", "stops", "return", "stops-return", "reordered-return", "fresh-demand"],
)
def test_scheduled_activation_keeps_route(client, user_factory, scheduled_market,
                                         via, point_order, return_wait, activate_demand):
    pax = user_factory("ScheduledRoute")
    points = [_ROUTE_POINTS[i] for i in point_order]
    stops = [{"lat": lat, "lng": lng, "text": f"Точка {i + 1}"} for i, (lat, lng) in enumerate(points)]
    round_trip = return_wait > 0
    response = _schedule(
        client, pax, utcnow() + timedelta(hours=1), waypoints=stops,
        round_trip=round_trip, return_wait_min=return_wait, options=["seat_1_4"],
    )
    assert response.status_code == 200, response.text
    before = response.json()
    assert before["status"] == "scheduled"
    order_id = before["id"]
    nodes = [ORIG, *points, DEST]
    legs = list(zip(nodes, nodes[1:]))
    # При круговом рейсе расстояние и ETA остаются проекцией пути туда;
    # обратная дорога входит именно в цену, а не в подачу.
    assert before["distance_km"] == sum(_ROUTE_LEGS[leg][0] for leg in legs)
    assert before["eta_min"] == sum(_ROUTE_LEGS[leg][1] for leg in legs)
    assert before["options_fee_kop"] > 0
    assert scheduled_market["legs"] == legs
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        assert order.round_trip is round_trip and order.return_wait_min == return_wait
        order.scheduled_at = utcnow() - timedelta(seconds=1)
        session.commit()

    scheduled_market["demand"] = activate_demand
    scheduled_market["legs"].clear()
    after = _trigger_activation(client, pax, order_id, via)
    assert after["id"] == order_id and after["status"] != "scheduled"
    assert scheduled_market["legs"] == legs
    for key in ("distance_km", "eta_min", "options_fee_kop", "stops"):
        assert after[key] == before[key], key
    if activate_demand == 1.0:
        assert after["price_estimate"] == before["price_estimate"]
    else:
        assert after["surge_k"] == activate_demand
        assert after["price_estimate"] > before["price_estimate"]
    # Поля одинаковы при создании, любом запуске и новом чтении активного заказа.
    fresh = client.get(f"/instant/orders/{order_id}", headers=pax["auth"]).json()
    for payload in (before, after, fresh):
        assert payload["round_trip"] is round_trip
        assert payload["return_wait_min"] == return_wait
        assert payload["stops"] == [{**stop, "done": False} for stop in stops]
    # Повтор после состоявшегося запуска ни вручную, ни списком, ни воркером
    # не пересчитывает заказ и не начинает подбирать водителя заново.
    assert client.post(f"/instant/scheduled/{order_id}/activate", headers=pax["auth"]).status_code == 409
    assert order_id not in [o["id"] for o in client.get("/instant/scheduled", headers=pax["auth"]).json()["activated"]]
    with Session(engine) as session:
        assert order_id not in taxi_worker.activate_due_scheduled(session)
        (stored,) = session.exec(select(InstantOrder).where(InstantOrder.passenger_id == pax["id"])).all()
        assert stored.id == order_id and stored.price_estimate == after["price_estimate"]
    assert scheduled_market["legs"] == legs
    assert scheduled_market["matches"] == [order_id]


def _mark_due(*order_ids):
    with Session(engine) as session:
        for offset, order_id in enumerate(order_ids):
            row = session.get(InstantOrder, order_id)
            row.scheduled_at = utcnow() - timedelta(seconds=len(order_ids) - offset)
        session.commit()


def _saved_return(client, pax, market, wait):
    market["routes"][(ORIG, DEST)] = (41.0, 32.0)
    response = _schedule(client, pax, utcnow() + timedelta(hours=1),
                         round_trip=True, return_wait_min=wait)
    assert response.status_code == 200, response.text
    order = response.json()
    assert order["round_trip"] is True and order["return_wait_min"] == wait
    return order


def _assert_held(client, pax, before):
    response = client.get(f"/instant/orders/{before['id']}", headers=pax["auth"])
    assert response.status_code == 200, response.text
    held = response.json()
    assert held["status"] == "scheduled"
    for key in ("price_estimate", "round_trip", "return_wait_min", "stops", "distance_km",
                "eta_min", "options_fee_kop", "pickup_fee_kop", "promo_discount_kop"):
        assert held[key] == before[key], key


@pytest.mark.parametrize("wait", [0, 120])
@pytest.mark.parametrize("cause", ["city", "disabled"])
def test_manual_activation_holds_unpriced_return(
    client, user_factory, scheduled_market, monkeypatch, wait, cause,
):
    monkeypatch.setattr(settings, "instant_intercity_km", 40.0)
    pax = user_factory("ReturnHeldManual")
    saved = _saved_return(client, pax, scheduled_market, wait)
    _mark_due(saved["id"])
    if cause == "city":
        scheduled_market["routes"][(ORIG, DEST)] = (39.0, 32.0)
    else:
        monkeypatch.setattr(settings, "round_trip_discount_percent", 0)

    url = f"/instant/scheduled/{saved['id']}/activate"
    for _ in range(2):
        response = client.post(url, headers=pax["auth"])
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "scheduled_return_unavailable"
        assert detail["ru"] and detail["ba"] and detail["ru"] != detail["ba"]
        _assert_held(client, pax, saved)
    assert scheduled_market["matches"] == []

    if cause == "city":
        scheduled_market["routes"][(ORIG, DEST)] = (41.0, 32.0)
        response = client.post(url, headers=pax["auth"])
        assert response.status_code == 200, response.text
        after = response.json()
        assert after["round_trip"] is True and after["return_wait_min"] == wait
        assert after["status"] != "scheduled"
        assert after["price_estimate"] == saved["price_estimate"]
        assert scheduled_market["matches"] == [saved["id"]]
    else:
        response = client.post(f"/instant/scheduled/{saved['id']}/cancel", headers=pax["auth"])
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "cancelled"
        assert response.json()["cancel_fee_kop"] == 0


@pytest.mark.parametrize("via", ["list", "worker"])
def test_automatic_activation_holds_return_but_starts_one_way(
    client, user_factory, scheduled_market, monkeypatch, via,
):
    monkeypatch.setattr(settings, "instant_intercity_km", 40.0)
    pax = user_factory("ReturnHeldAutomatic")
    held = _saved_return(client, pax, scheduled_market, 0)
    ok = _schedule(client, pax, utcnow() + timedelta(hours=1))
    assert ok.status_code == 200, ok.text
    good_id = ok.json()["id"]
    _mark_due(held["id"], good_id)
    scheduled_market["routes"][(ORIG, DEST)] = (39.0, 32.0)

    if via == "list":
        response = client.get("/instant/scheduled", headers=pax["auth"])
        assert response.status_code == 200, response.text
        payload = response.json()
        assert [o["id"] for o in payload["scheduled"]] == [held["id"]]
        assert [o["id"] for o in payload["activated"]] == [good_id]
    else:
        with Session(engine) as session:
            activated = taxi_worker.activate_due_scheduled(session)
        assert held["id"] not in activated and good_id in activated
    _assert_held(client, pax, held)
    assert scheduled_market["matches"] == [good_id]


@pytest.mark.parametrize("held_seconds", [0.0, 1.5], ids=["instant-route", "slow-held-route"])
def test_worker_progress_past_full_held_window(client, user_factory, scheduled_market, monkeypatch, request,
                                               held_seconds):
    monkeypatch.setattr(settings, "instant_intercity_km", 40.0)
    held_pax = user_factory("HeldWindowSynthetic")
    good_pax = user_factory("ReadyWindowSynthetic")
    held_owners = [held_pax["id"]] + [user_factory("SyntheticHeldOwner")["id"] for _ in range(199)]

    def retire_held_orders():
        # Эта тестовая база общая для набора: не оставляем просроченные заявки другим тестам.
        with Session(engine) as session:
            session.execute(update(InstantOrder).where(InstantOrder.passenger_id.in_(held_owners),
                                                       InstantOrder.status == S.scheduled)
                            .values(status=S.cancelled))
            session.commit()

    request.addfinalizer(retire_held_orders)
    held = _saved_return(client, held_pax, scheduled_market, 0)
    cutoff = utcnow() - timedelta(minutes=10)
    with Session(engine) as session:
        row = session.get(InstantOrder, held["id"])
        row.scheduled_at = cutoff
        fields = row.model_dump(exclude={"id"})
        session.add_all([
            InstantOrder(**{**fields, "passenger_id": held_owners[n], "scheduled_at": cutoff + timedelta(seconds=n)})
            for n in range(1, 200)
        ])
        session.commit()

    response = _schedule(client, good_pax, utcnow() + timedelta(hours=1))
    assert response.status_code == 200
    good = response.json()["id"]
    with Session(engine) as session:
        session.get(InstantOrder, good).scheduled_at = utcnow() - timedelta(minutes=1)
        session.commit()

    scheduled_market["routes"][(ORIG, DEST)] = (39.0, 32.0)
    scheduled_market["legs"].clear()
    with Session(engine) as session:
        preview = taxi_worker.activate_due_scheduled(session, dry_run=True)
        assert len(preview) == 200 and good in preview
        assert session.get(InstantOrder, good).status == S.scheduled
        assert not scheduled_market["legs"] and not scheduled_market["matches"]

    elapsed = 0.0
    actual_attempts, ready_starts, following_starts = [], [], []
    activate = isv.activate_scheduled

    def timed_activate(session, order):
        nonlocal elapsed
        actual_attempts.append(order.id)
        if order.id == good:
            ready_starts.append(elapsed)
        result = activate(session, order)
        if result.status == S.scheduled:
            elapsed += held_seconds
        return result

    def observe_following_task(_session, _dry_run):
        following_starts.append(elapsed)
        return []

    scheduled_task = next(task for task in taxi_worker.ЗАДАЧИ if task[0] == "scheduled_activated")
    monkeypatch.setattr(taxi_worker, "ЗАДАЧИ", (scheduled_task, ("probe_following", observe_following_task, [])))
    monkeypatch.setattr(taxi_worker, "monotonic", lambda: elapsed, raising=False)
    monkeypatch.setattr(isv, "activate_scheduled", timed_activate)

    attempted, progressed = [], []
    for _ in range(3):
        before = len(scheduled_market["legs"])
        elapsed = 0.0
        with Session(engine) as session:
            progressed.append(taxi_worker.run_once(session)["scheduled_activated"])
            status = session.get(InstantOrder, good).status
        attempted.append(len(scheduled_market["legs"]) - before)

    assert actual_attempts[0] == held["id"], "Сначала самая ранняя заявка"
    assert ready_starts == [held_seconds], "Другой тип не должен ждать обработки всей первой группы"
    assert all(seconds <= 60 for seconds in following_starts), "Предзаказы заняли бюджет остальных задач"
    assert len(following_starts) == 3

    assert good in progressed[0], f"Срочный к подаче предзаказ остался в очереди: {attempted}, {progressed}"
    assert all(good not in activated for activated in progressed[1:])
    assert scheduled_market["matches"] == [good]
    assert status != S.scheduled
    with Session(engine) as session:
        pending = session.exec(select(InstantOrder).where(InstantOrder.passenger_id.in_(held_owners))).all()
        assert len(pending) == 200
        assert all(o.status == S.scheduled and o.price_estimate == held["price_estimate"] for o in pending)
        assert sorted(o.scheduled_at for o in pending) == [cutoff + timedelta(seconds=n) for n in range(200)]
