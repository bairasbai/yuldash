# -*- coding: utf-8 -*-
"""Предзаказ такси «на время» (MVP): создание, список только свои, отмена,
активация (ручная и ленивая при GET), запрет прошлого/слишком далёкого времени."""
from datetime import timedelta

import httpx
import pytest
from sqlmodel import Session, select

from app import instant_service as isv, pricing, taxi_worker
from app.config import settings

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S
from app.timeutil import utcnow

ORIG = (52.591, 58.317)
DEST = (52.716, 58.664)
_provider_route = pricing.route_metrics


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
    when = utcnow() + timedelta(hours=5)
    a_response = _schedule(client, a, when)
    b_response = _schedule(client, b, when)
    assert a_response.status_code == 200, a_response.text
    assert b_response.status_code == 200, b_response.text
    ra, rb = a_response.json(), b_response.json()
    assert ra["id"] != rb["id"]
    # Проверяем обе стороны: чужой заказ запрещён, собственный не потерян.
    for passenger, own, other in ((a, ra, rb), (b, rb, ra)):
        response = client.get("/instant/scheduled", headers=passenger["auth"])
        assert response.status_code == 200, response.text
        view = response.json()
        ids = [order["id"] for order in view["scheduled"]]
        assert ids == [own["id"]]
        assert other["id"] not in ids
        assert view["activated"] == []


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
    assert client.post(f"/instant/scheduled/{held['id']}/cancel", headers=pax["auth"]).status_code == 200


def test_return_failure_then_timeout_does_not_start_search(client, user_factory, scheduled_market, monkeypatch):
    monkeypatch.setattr(settings, "instant_intercity_km", 40.0)
    pax = user_factory("ReverseRetry")
    saved = _saved_return(client, pax, scheduled_market, 120)
    oid = saved["id"]
    _mark_due(oid)
    monkeypatch.setattr(settings, "taxi_external_pricing_enabled", True)
    monkeypatch.setattr(settings, "yandex_router_key", "synthetic")
    monkeypatch.setattr(pricing, "route_metrics", _provider_route)
    monkeypatch.setattr(pricing, "_cache", {})
    attempts = []

    def provider(url, *, params, timeout):
        direction = params["waypoints"]
        leg = {"status": "OK", "steps": [{"length": 41000, "duration": 1920}]}
        if direction == f"{DEST[0]:.6f},{DEST[1]:.6f}|{ORIG[0]:.6f},{ORIG[1]:.6f}":
            attempts.append(direction)
            if len(attempts) == 2:
                leg = {"status": "FAIL"}
            if len(attempts) in (3, 4):
                raise httpx.ReadTimeout("synthetic")
        return httpx.Response(200, request=httpx.Request("GET", url), json={"route": {"legs": [leg]}})

    monkeypatch.setattr(pricing.httpx, "get", provider)
    assert pricing.route_metrics(DEST, ORIG).source == "yandex"  # устаревший успех
    response = client.post(f"/instant/scheduled/{oid}/activate", headers=pax["auth"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "scheduled_return_unavailable"
    listed = client.get("/instant/scheduled", headers=pax["auth"]).json()
    assert [o["id"] for o in listed["scheduled"]] == [oid]
    with Session(engine) as session:
        assert oid not in taxi_worker.activate_due_scheduled(session)
        assert session.get(InstantOrder, oid).search_round == 1
    _assert_held(client, pax, saved)
    assert scheduled_market["matches"] == [] and len(attempts) == 4
    assert _trigger_activation(client, pax, oid, "post")["status"] != "scheduled"
    assert scheduled_market["matches"] == [oid] and len(attempts) == 5
    with Session(engine) as session:
        assert session.get(InstantOrder, oid).search_round == 0
