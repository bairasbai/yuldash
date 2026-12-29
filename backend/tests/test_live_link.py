"""B7c «Live-ссылка для близких»: публичная страница /t/{token} + /t/{token}/state.json.

Покрываем: токен в share + SMS со ссылкой; страница/state по валидному токену; невалидный
токен 404; после done — «завершена» БЕЗ координат; телефоны/фамилии не текут; кэш-позиция
пишется при WS-приёме кадра водителя (fakeredis) и отдаётся в state.json; без Redis
car=null и ничего не падает; отзыв share гасит токен; ленивый токен для строк до миграции.
"""
import json
import re
from datetime import datetime, timedelta
from threading import Event

import pytest
from sqlmodel import Session, select

from app.db import engine
from app.livepos import LIVEPOS_TTL_SEC, livepos_set, taxi_family_position_kind
from app.models import Booking, InstantOrder, InstantOrderStatus as S, Ride, TripShare, User, UserRole
from app.routers import location
from app.timeutil import utcnow

from test_api import _ride
from test_instant import fake_redis  # noqa: F401 — fixture реэкспорт
from test_parcels import _create_parcel
from test_taxi_polish import _accepted_order
from test_taxi_polish2 import _contact


def _share(client, pax, order_id, cid):
    r = client.post(f"/instant/orders/{order_id}/share", headers=pax["auth"], json={"contact_id": cid})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Как проверять «координат в ответе нет»
#
# Раньше тут стояло `assert "52.6" not in st.text and "58.3" not in st.text` — поиск подстроки
# по СЫРОМУ тексту ответа. Это была не проверка, а лотерея: в ответе есть `updated_at`, а
# `datetime.isoformat()` пишет секунды с долями — «…T10:33:52.612345». Подстрока «52.6»
# появляется там, когда секунда равна 52, а микросекунды начинаются с 6, то есть РОВНО
# 1 прогон из 600 (то же для «58.3»). Продукт при этом чист: координат в теле нет вообще.
#
# Доказано заморозкой часов на 10:33:52.612345 — старая строка падала, а `body` не содержал
# ни одной координаты (аудит 2026-08-08). Урок — в docs/lessons.md: прибор, который умеет
# сказать «утекло» на пустом месте, не измеряет ничего.
#
# Правильный прибор смотрит ЗНАЧЕНИЯ, а не текст, и знает, что время — не место.
# ---------------------------------------------------------------------------

#: Полный набор полей завершённой поездки (см. share._finished). Закрытый список — чтобы
#: новое поле с гео нельзя было добавить незаметно: тест упадёт на самом факте появления ключа.
_FINISHED_KEYS = {"kind", "status", "outcome", "phase_text", "car", "passenger_first_name", "updated_at"}

#: Ключи, где числа с точкой — это НЕ координата (время и версии). Их не смотрим.
_NOT_A_PLACE = {"updated_at", "created_at", "ts"}

#: Широта/долгота в наших краях: две цифры, точка, ещё минимум три знака (52.5915 / 58.3175).
_COORD_RE = re.compile(r"\b\d{2}\.\d{3,}")


def coord_like_values(body, *, key=None):
    """Значения ответа, похожие на координату. Пусто → гео не утекло.

    Смотрим и числа (диапазон Башкортостана), и строки. Ключи из `_NOT_A_PLACE` пропускаем:
    там лежит время, и его дробные секунды не имеют отношения к месту.
    """
    if key in _NOT_A_PLACE:
        return []
    if isinstance(body, dict):
        return [x for k, v in body.items() for x in coord_like_values(v, key=k)]
    if isinstance(body, (list, tuple)):
        return [x for v in body for x in coord_like_values(v, key=key)]
    if isinstance(body, bool):
        return []
    if isinstance(body, (int, float)):
        return [(key, body)] if 40.0 <= abs(float(body)) <= 80.0 else []
    if isinstance(body, str) and _COORD_RE.search(body):
        return [(key, body)]
    return []


# ============================ Токен + SMS со ссылкой ============================
@pytest.mark.parametrize("name", ["LnkPax ПриватнаяФамилия", ""])
def test_share_returns_token_and_sms_contains_link(client, user_factory, fake_redis, monkeypatch, name):
    """Share выдаёт случайный токен (≥16 байт → ≥22 симв. urlsafe), SMS близкому — ссылку /t/{token}."""
    sent = []
    from app.routers import family as family_router
    monkeypatch.setattr(family_router, "send_text", lambda phone, text: sent.append((phone, text)))
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "LnkDrv", name)
    with Session(engine) as db:
        passenger_phone = db.get(User, pax["id"]).phone
    _set_taxi_share_stage(order["id"], S.accepted, d["id"])
    cid = _contact(client, pax, phone="+79990001001")
    share = _share(client, pax, order["id"], cid)
    token = share["token"]
    assert token and len(token) >= 22
    assert len(sent) == 1
    assert f"https://yulbash.ru/t/{token}" in sent[0][1]
    assert all(private not in sent[0][1] for private in ("Скрытая", "ПриватнаяФамилия", passenger_phone))
    # Дедуп: повторный share возвращает ТОТ ЖЕ токен (ссылка у близкого не протухает).
    assert _share(client, pax, order["id"], cid)["token"] == token


def _set_taxi_share_stage(order_id, status, driver_id=None):
    with Session(engine) as db:
        order = db.get(InstantOrder, order_id)
        order.status = status
        order.driver_id = driver_id
        order.from_text, order.to_text = "Скрытая посадка", "Скрытая высадка"
        db.commit()


@pytest.fixture
def finish_fixture_taxi_searches():
    order_ids = []
    yield order_ids.append
    with Session(engine) as db:
        for order_id in order_ids:
            order = db.get(InstantOrder, order_id)
            if order.status in (S.created, S.searching):
                order.status = S.expired
        db.commit()


def test_taxi_public_link_only_shows_route_with_confirmed_driver(
    client, user_factory, fake_redis, monkeypatch, finish_fixture_taxi_searches,
):
    monkeypatch.setattr("app.routers.family.send_text", lambda *_: True)
    driver, pax, order = _accepted_order(client, user_factory, fake_redis, "ShareStateDrv", "ShareStatePax")
    order_id = order["id"]
    finish_fixture_taxi_searches(order_id)
    cid = _contact(client, pax, phone="+79990001001")
    token = _share(client, pax, order_id, cid)["token"]
    url = f"/t/{token}/state.json"

    for status, driver_id in (
        (S.searching, None), (S.offered, driver["id"]), (S.accepted, None), (S.accepted, driver["id"]),
        (S.arriving, driver["id"]), (S.onboard, driver["id"]), (S.searching, None),
        (S.done, driver["id"]),
    ):
        _set_taxi_share_stage(order_id, status, driver_id)
        response = client.get(url)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        state = response.json()
        if driver_id is not None and status in (S.accepted, S.arriving, S.onboard):
            assert state["from"]["text"] == "Скрытая посадка"
            assert state["to"]["text"] == "Скрытая высадка"
        else:
            assert state["car"] is None
            assert not state.get("from") and not state.get("to")
            assert not coord_like_values(state)


def test_revoked_taxi_link_cannot_open_route_during_assignment(
    client, user_factory, fake_redis, monkeypatch, finish_fixture_taxi_searches,
):
    from app.routers import share as share_router

    monkeypatch.setattr("app.routers.family.send_text", lambda *_: True)
    driver, pax, order = _accepted_order(client, user_factory, fake_redis, "ShareRevokeDrv", "ShareRevokePax")
    order_id = order["id"]
    finish_fixture_taxi_searches(order_id)
    cid = _contact(client, pax, phone="+79990001001")
    _set_taxi_share_stage(order_id, S.searching)
    token = _share(client, pax, order_id, cid)["token"]
    resolve = share_router._resolve_share

    def revoke_before_order_read(session, link_token):
        share = resolve(session, link_token)
        with Session(engine) as other:
            other.delete(other.get(TripShare, share.id))
            current = other.get(InstantOrder, order_id)
            current.status, current.driver_id = S.accepted, driver["id"]
            other.commit()
        return share

    monkeypatch.setattr(share_router, "_resolve_share", revoke_before_order_read)
    response = client.get(f"/t/{token}/state.json")
    assert response.status_code == 404
    assert "Скрытая" not in response.text


def test_taxi_share_sms_excludes_unconfirmed_route(
    client, user_factory, fake_redis, monkeypatch, finish_fixture_taxi_searches,
):
    sent = []
    monkeypatch.setattr("app.routers.family.send_text", lambda _phone, text: sent.append(text))
    _, pax, order = _accepted_order(client, user_factory, fake_redis, "SearchShareDrv", "SearchSharePax")
    finish_fixture_taxi_searches(order["id"])
    cid = _contact(client, pax, phone="+79990001001")
    _set_taxi_share_stage(order["id"], S.searching)
    token = _share(client, pax, order["id"], cid)["token"]
    assert _share(client, pax, order["id"], cid)["token"] == token
    assert len(sent) == 1
    assert f"/t/{token}" in sent[0] and "Скрытая" not in sent[0]


@pytest.mark.parametrize("status", [S.done, S.cancelled, S.expired])
def test_closed_taxi_order_cannot_issue_new_share(client, user_factory, fake_redis, monkeypatch, status):
    sent = []
    monkeypatch.setattr("app.routers.family.send_text", lambda *_: sent.append(True))
    driver, pax, order = _accepted_order(client, user_factory, fake_redis, "ClosedShareDrv", "ClosedSharePax")
    order_id = order["id"]
    cid = _contact(client, pax, phone="+79990001001")
    _set_taxi_share_stage(order_id, status, driver["id"])

    response = client.post(f"/instant/orders/{order_id}/share", headers=pax["auth"], json={"contact_id": cid})
    assert response.status_code == 409
    assert sent == []
    assert client.get(f"/instant/orders/{order_id}/shares", headers=pax["auth"]).json() == []


def test_rejected_taxi_share_remains_rejected_on_retry(client, user_factory, fake_redis, monkeypatch):
    from app.services import family_sms_sent_today

    sent = []
    monkeypatch.setattr("app.routers.family.send_text", lambda *_: sent.append(True))
    _, pax, order = _accepted_order(client, user_factory, fake_redis, "LimitedShareDrv", "LimitedSharePax")
    order_id = order["id"]
    cid = _contact(client, pax, phone="+79990001001")

    with monkeypatch.context() as denied:
        denied.setattr("app.services.FAMILY_SMS_PER_DAY", 0)
        for _ in range(2):
            response = client.post(f"/instant/orders/{order_id}/share", headers=pax["auth"], json={"contact_id": cid})
            assert response.status_code == 429
            assert client.get(f"/instant/orders/{order_id}/shares", headers=pax["auth"]).json() == []
    assert sent == []
    with Session(engine) as db:
        assert family_sms_sent_today(db, pax["id"]) == 0
    share = _share(client, pax, order_id, cid)
    assert _share(client, pax, order_id, cid)["token"] == share["token"]
    assert sent == [True]
    with Session(engine) as db:
        assert family_sms_sent_today(db, pax["id"]) == 1


@pytest.mark.parametrize(("transition", "has_phone"), [
    ("revoked", True), ("revoked", False), ("closed", True), ("searching", True),
])
def test_taxi_share_rechecks_after_commit(
    client, user_factory, fake_redis, monkeypatch, finish_fixture_taxi_searches, transition, has_phone,
):
    from app.services import family_sms_sent_today

    sent = []
    monkeypatch.setattr("app.routers.family.send_text", lambda _phone, text: sent.append(text))
    _, pax, order = _accepted_order(client, user_factory, fake_redis, "ShareCommitDrv", "ShareCommitPax")
    order_id = order["id"]
    finish_fixture_taxi_searches(order_id)
    cid = _contact(client, pax, phone="+79990001001" if has_phone else "")
    commit = Session.commit
    issued = []

    def commit_then_change(session):
        share = session.exec(select(TripShare).where(TripShare.order_id == order_id)).first()
        commit(session)
        if share is None or issued:
            return
        issued.append(share.token)
        with Session(engine) as other:
            if transition == "revoked":
                other.delete(other.get(TripShare, share.id))
            else:
                current = other.get(InstantOrder, order_id)
                current.status = S.done if transition == "closed" else S.searching
                if transition == "searching":
                    current.driver_id = None
            commit(other)

    monkeypatch.setattr(Session, "commit", commit_then_change)
    response = client.post(f"/instant/orders/{order_id}/share", headers=pax["auth"], json={"contact_id": cid})
    assert len(issued) == 1
    if transition == "revoked":
        assert response.status_code == 404
        assert client.get(f"/t/{issued[0]}/state.json").status_code == 404
        assert sent == []
        with Session(engine) as db:
            assert family_sms_sent_today(db, pax["id"]) == int(has_phone)
    else:
        assert response.status_code == 200 and response.json()["token"] == issued[0]
        if transition == "closed":
            assert sent == []
        else:
            assert len(sent) == 1 and "делится поездкой" in sent[0] and f"/t/{issued[0]}" in sent[0]


def test_booking_share_sms_contains_link(client, user_factory, fake_redis, monkeypatch):
    """Попутка: share брони тоже шлёт близкому SMS со ссылкой, state отвечает по токену."""
    sent = []
    from app.routers import family as family_router
    monkeypatch.setattr(family_router, "send_text", lambda phone, text: sent.append((phone, text)))
    drv = user_factory("LnkBkDrv", role=UserRole.driver)
    pax = user_factory("LnkBkPax")
    ride_id = _ride(client, drv)
    bid = client.post("/bookings", headers=pax["auth"], json={"ride_id": ride_id, "seats": 1}).json()["id"]
    cid = _contact(client, pax, phone="+79990001002")
    r = client.post(f"/bookings/{bid}/share", headers=pax["auth"], json={"contact_id": cid})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert token and f"/t/{token}" in sent[0][1]
    assert "var taxiPage = false;" in client.get(f"/t/{token}").text
    st = client.get(f"/t/{token}/state.json")
    assert st.status_code == 200
    body = st.json()
    assert body["status"] == "wait"                      # бронь pending — поездка ещё не началась
    assert body["from"]["text"] == "Баймак" and body["to"]["text"] == "Сибай"
    assert body["car"] is None


# ============================ Страница и state по валидному токену ============================
def test_live_page_and_state_valid_token(client, user_factory, fake_redis):
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "PgDrv", "PgPax")
    cid = _contact(client, pax, phone="+79990001003")
    token = _share(client, pax, order["id"], cid)["token"]

    page = client.get(f"/t/{token}")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert page.headers["cache-control"] == "no-store"
    assert "Юлдаш" in page.text and "state.json" in page.text
    assert "var taxiPage = true;" in page.text and "__TAXI_SHARE__" not in page.text

    st = client.get(f"/t/{token}/state.json")
    assert st.status_code == 200
    body = st.json()
    assert body["status"] == "to_pickup"                          # accepted → машина едет к посадке
    assert body["phase_text"]["ru"] and body["phase_text"]["ba"]  # два языка всегда
    assert body["from"]["lat"] and body["to"]["lat"]
    assert body["car"] is None                                    # водитель ещё не слал координаты
    assert body["passenger_first_name"] == "PgPax"
    assert body["updated_at"]


def test_no_phone_or_lastname_leak(client, user_factory, fake_redis):
    """Наружу — ТОЛЬКО имя пассажира: ни фамилии, ни телефонов, ни внутренних id участников."""
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "LeakDrv", "Гульнара Фамилиева")
    cid = _contact(client, pax, phone="+79990001004")
    token = _share(client, pax, order["id"], cid)["token"]
    for resp in (client.get(f"/t/{token}"), client.get(f"/t/{token}/state.json")):
        assert resp.status_code == 200
        assert "Фамилиева" not in resp.text          # фамилия не течёт
        assert "tg-test-" not in resp.text           # телефоны участников (user_factory) не текут
        assert "+7999" not in resp.text              # телефон доверенного контакта не течёт
    body = client.get(f"/t/{token}/state.json").json()
    assert body["passenger_first_name"] == "Гульнара"
    assert "passenger_id" not in body and "driver_id" not in body


# ============================ Невалидный токен ============================
def test_invalid_token_404(client):
    for path in ("/t/nonexistent-token-1234567890", "/t/nonexistent-token-1234567890/state.json",
                 "/t/x", "/t/x/state.json"):    # короткий токен даже не ищем (анти-перебор)
        assert client.get(path).status_code == 404


# ============================ Кэш позиции: WS-приём → state.json ============================
def test_ws_driver_location_cached_and_served(client, user_factory, fake_redis):
    """Кадр координат водителя в /ws/instant/{id}/location пишет livepos-кэш (fakeredis),
    state.json отдаёт машину близкому."""
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "WsCchDrv", "WsCchPax")
    oid = order["id"]
    cid = _contact(client, pax, phone="+79990001005")
    token = _share(client, pax, oid, cid)["token"]
    with client.websocket_connect(f"/ws/instant/{oid}/location") as pax_ws:
        pax_ws.send_text(json.dumps({"type": "auth", "token": pax["token"]}))
        with client.websocket_connect(f"/ws/instant/{oid}/location") as drv_ws:
            drv_ws.send_text(json.dumps({"type": "auth", "token": d["token"]}))
            drv_ws.send_text(json.dumps({"type": "loc", "lat": 52.60, "lng": 58.32, "bearing": 45}))
            got = pax_ws.receive_json()          # пассажир получил ретрансляцию → кэш уже записан
            assert got["lat"] == 52.60
    assert fake_redis.get(f"livepos:order:{oid}") is not None
    body = client.get(f"/t/{token}/state.json").json()
    assert body["car"] == {"lat": 52.60, "lng": 58.32, "bearing": 45}


def test_state_without_redis_car_null(client, user_factory, fake_redis):
    """Без Redis (car-кэша нет) state.json не падает: car=null, статусы работают."""
    from app import instant_service as isv
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "NoRDrv", "NoRPax")
    cid = _contact(client, pax, phone="+79990001006")
    token = _share(client, pax, order["id"], cid)["token"]
    isv._redis_override = None      # выключаем Redis (fixture в teardown всё равно сбросит)
    try:
        st = client.get(f"/t/{token}/state.json")
        assert st.status_code == 200 and st.json()["car"] is None
    finally:
        isv._redis_override = fake_redis


@pytest.mark.parametrize("known_accept_time", [True, False])
def test_taxi_public_link_ignores_position_without_assignment(
    client, user_factory, fake_redis, known_accept_time,
):
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "LegacyCchDrv", "LegacyCchPax")
    oid = order["id"]
    cid = _contact(client, pax, phone="+79990001015")
    token = _share(client, pax, oid, cid)["token"]
    if not known_accept_time:
        with Session(engine) as db:
            db.get(InstantOrder, oid).accepted_at = None
            db.commit()

    with client.websocket_connect(f"/ws/instant/{oid}/location") as pax_ws:
        pax_ws.send_json({"type": "auth", "token": pax["token"]})
        if known_accept_time:
            livepos_set("order", oid, 52.60, 58.32)
        else:
            with client.websocket_connect(f"/ws/instant/{oid}/location") as drv_ws:
                drv_ws.send_json({"type": "auth", "token": d["token"]})
                drv_ws.send_json({"type": "loc", "lat": 52.60, "lng": 58.32})
                assert pax_ws.receive_json()["lat"] == 52.60

    assert fake_redis.get(f"livepos:order:{oid}") is not None
    state = client.get(f"/t/{token}/state.json").json()
    assert state["status"] == "to_pickup" and state["from"] and state["to"]
    assert state["car"] is None
    assert all(value not in (52.60, 58.32) for _, value in coord_like_values(state))


def test_taxi_family_position_ignores_legacy_unknown_reassignment_count():
    assert taxi_family_position_kind(1, datetime(2026, 12, 17), None) is None


@pytest.mark.parametrize("assignment_change", ["driver", "accepted_at", "reassigns"])
def test_taxi_public_link_only_reads_the_current_assignment(
    client, user_factory, fake_redis, monkeypatch, assignment_change,
):
    old_driver, pax, order = _accepted_order(client, user_factory, fake_redis, "SwapCchDrv", "SwapCchPax")
    new_driver = user_factory("NextCchDrv", role=UserRole.driver) if assignment_change == "driver" else old_driver
    oid = order["id"]
    cid = _contact(client, pax, phone="+79990001016")
    token = _share(client, pax, oid, cid)["token"]
    url = f"/ws/instant/{oid}/location"
    state_url = f"/t/{token}/state.json"
    old_point = {"lat": 52.60, "lng": 58.32, "bearing": 20}
    new_point = {"lat": 52.61, "lng": 58.33, "bearing": 30}
    late_processed = Event()
    broadcast = location.manager.broadcast

    async def observe_location_broadcast(key, data):
        await broadcast(key, data)
        if data.get("bearing") == 40:
            late_processed.set()

    monkeypatch.setattr(location.manager, "broadcast", observe_location_broadcast)
    with Session(engine) as db:
        accepted_at = db.get(InstantOrder, oid).accepted_at

    with client.websocket_connect(url) as pax_ws, client.websocket_connect(url) as old_ws:
        pax_ws.send_json({"type": "auth", "token": pax["token"]})
        old_ws.send_json({"type": "auth", "token": old_driver["token"]})
        old_ws.send_json({"type": "loc", **old_point})
        assert pax_ws.receive_json()["bearing"] == old_point["bearing"]
        assert client.get(state_url).json()["car"] == old_point

        with Session(engine) as db:
            row = db.get(InstantOrder, oid)
            row.status, row.driver_id, row.accepted_at = S.searching, None, None
            db.commit()
        searching = client.get(state_url).json()
        assert searching["car"] is None and coord_like_values(searching) == []
        with Session(engine) as db:
            row = db.get(InstantOrder, oid)
            row.status = S.accepted
            row.driver_id = new_driver["id"]
            row.accepted_at = accepted_at
            if assignment_change == "accepted_at":
                row.accepted_at += timedelta(microseconds=1)
            if assignment_change == "reassigns":
                row.reassigns += 1
            db.commit()

        awaiting_position = client.get(state_url).json()
        assert awaiting_position["car"] is None
        assert all(value not in (52.60, 58.32) for _, value in coord_like_values(awaiting_position))
        with client.websocket_connect(url) as new_pax_ws, client.websocket_connect(url) as new_ws:
            new_pax_ws.send_json({"type": "auth", "token": pax["token"]})
            new_ws.send_json({"type": "auth", "token": new_driver["token"]})
            new_ws.send_json({"type": "loc", **new_point})
            assert new_pax_ws.receive_json()["bearing"] == new_point["bearing"]
            assert client.get(state_url).json()["car"] == new_point
            old_ws.send_json({"type": "loc", **old_point, "bearing": 40})
            # #642 закрывает доставку старого кадра пассажиру. Ждём обработки на сервере.
            assert late_processed.wait(5)
            latest = client.get(state_url).json()
            assert latest["car"] == new_point
            assert all(value not in (52.60, 58.32) for _, value in coord_like_values(latest))
            assert "driver_id" not in latest and "accepted_at" not in latest and "reassigns" not in latest

    shared_keys = set(fake_redis.scan_iter(match=f"livepos:*:{oid}")) - {f"livepos:order:{oid}"}
    assert len(shared_keys) == 2
    assert all(0 < fake_redis.ttl(key) <= LIVEPOS_TTL_SEC for key in shared_keys)
    fake_redis.delete(*shared_keys)
    assert fake_redis.get(f"livepos:order:{oid}") is not None
    assert client.get(state_url).json()["car"] is None


@pytest.mark.parametrize("during_read", ["next_assignment", "search", "done", "revoke", "remove_deadline", "reach_deadline"])
def test_taxi_public_link_rechecks_access_and_assignment_after_cache_read(
    client, user_factory, fake_redis, monkeypatch, during_read, finish_fixture_taxi_searches,
):
    _, pax, order = _accepted_order(client, user_factory, fake_redis, "RaceCchDrv", "RaceCchPax")
    oid = order["id"]
    finish_fixture_taxi_searches(oid)
    cid = _contact(client, pax, phone="+79990001017")
    token = _share(client, pax, oid, cid)["token"]
    new_driver = user_factory("NextRaceCchDrv", role=UserRole.driver)
    late_point = {"lat": 52.60, "lng": 58.32, "bearing": 20}
    now = utcnow()
    monkeypatch.setattr("app.routers.share.utcnow", lambda: now)

    def late_position(_kind, _order_id):
        with Session(engine) as db:
            row = db.get(InstantOrder, oid)
            if during_read == "next_assignment":
                row.driver_id = new_driver["id"]
                row.accepted_at += timedelta(microseconds=1)
            elif during_read == "search":
                row.status, row.driver_id, row.accepted_at = S.searching, None, None
            elif during_read == "done":
                row.status = S.done
            else:
                link = db.exec(select(TripShare).where(TripShare.token == token)).one()
                if during_read == "revoke":
                    db.delete(link)
                else:
                    link.expires_at = None if during_read == "remove_deadline" else now
            db.commit()
        return late_point

    monkeypatch.setattr("app.routers.share.livepos_get", late_position)
    result = client.get(f"/t/{token}/state.json")
    if during_read in ("revoke", "remove_deadline", "reach_deadline"):
        assert result.status_code == 404
    else:
        assert result.status_code == 200
        body = result.json()
        expected = {"next_assignment": "to_pickup", "search": "search", "done": "finished"}
        assert body["status"] == expected[during_read]
        assert body["car"] is None
        assert all(value not in (52.60, 58.32) for _, value in coord_like_values(body))


# ============================ После done — «завершена» БЕЗ координат ============================
def test_finished_hides_coordinates(client, user_factory, fake_redis):
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "FinDrv", "FinPax")
    oid = order["id"]
    cid = _contact(client, pax, phone="+79990001007")
    token = _share(client, pax, oid, cid)["token"]
    # Водитель успел прислать позицию — она в кэше. Точка — у подачи: следующим шагом он жмёт
    # «Я на месте», а эта кнопка теперь сверяется с последней позицией из трека (аудит 2026-08-07).
    with client.websocket_connect(f"/ws/instant/{oid}/location") as pax_ws:
        pax_ws.send_text(json.dumps({"type": "auth", "token": pax["token"]}))
        with client.websocket_connect(f"/ws/instant/{oid}/location") as drv_ws:
            drv_ws.send_text(json.dumps({"type": "auth", "token": d["token"]}))
            drv_ws.send_text(json.dumps({"type": "loc", "lat": 52.5915, "lng": 58.3175}))
            pax_ws.receive_json()
    for step in ("arrived", "onboard", "done"):
        assert client.post(f"/instant/orders/{oid}/{step}", headers=d["auth"]).status_code == 200
    st = client.get(f"/t/{token}/state.json")
    assert st.status_code == 200
    body = st.json()
    assert body["status"] == "finished" and body["car"] is None
    assert "from" not in body and "to" not in body               # координат нет вообще
    assert set(body) == _FINISHED_KEYS                           # и никаких новых полей с гео
    assert coord_like_values(body) == []
    assert "завершена" in body["phase_text"]["ru"] and body["phase_text"]["ba"]
    assert client.get(f"/t/{token}").status_code == 200          # страница живёт, покажет «завершена»


# ============================ Прибор проверки: не врёт и не слеп ============================
# Мигающий тест — это почти всегда сломанный прибор, а не сломанный продукт. Прошлый прибор
# («подстрока 52.6 в тексте ответа») умел кричать «утекло» на пустом месте. Новый обязан
# уметь ОБА ответа, и это проверяется здесь — иначе через полгода никто не вспомнит, почему
# проверка написана именно так, и вернёт «проще, через .text».

def test_coord_check_survives_the_timestamp_that_used_to_break_it(client, user_factory, fake_redis, monkeypatch):
    """Часы на «секунда 52, микросекунды с 6» — ровно тот момент, что ронял старую проверку."""
    from datetime import datetime

    d, pax, order = _accepted_order(client, user_factory, fake_redis, "TsDrv", "TsPax")
    oid = order["id"]
    cid = _contact(client, pax, phone="+79990001099")
    token = _share(client, pax, oid, cid)["token"]
    for step in ("arrived", "onboard", "done"):
        assert client.post(f"/instant/orders/{oid}/{step}", headers=d["auth"]).status_code == 200

    monkeypatch.setattr("app.routers.share.utcnow", lambda: datetime(2026, 8, 8, 10, 33, 52, 612345))
    st = client.get(f"/t/{token}/state.json")
    body = st.json()

    assert "52.6" in st.text                      # подстрока в тексте ЕСТЬ — это время, не широта
    assert body["updated_at"] == "2026-08-08T10:33:52.612345"
    assert coord_like_values(body) == []          # ...и прибор это понимает
    assert set(body) == _FINISHED_KEYS


def test_coord_check_still_catches_a_real_leak():
    """И обратная сторона: настоящую координату прибор обязан находить, иначе он бесполезен."""
    leaked = {"status": "finished", "updated_at": "2026-08-08T10:33:52.612345",
              "from": {"lat": 52.5915, "lng": 58.3175}}
    found = coord_like_values(leaked)
    assert ("lat", 52.5915) in found and ("lng", 58.3175) in found
    # И строкой тоже — координата умеет приехать в текстовом поле.
    assert coord_like_values({"note": "я на 52.5915, 58.3175"}) != []


# ============================ Отзыв share гасит токен ============================
def test_revoke_share_kills_token(client, user_factory, fake_redis):
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "RevDrv", "RevPax")
    oid = order["id"]
    cid = _contact(client, pax, phone="+79990001008")
    share = _share(client, pax, oid, cid)
    token = share["token"]
    assert client.get(f"/t/{token}").status_code == 200
    # Чужак и водитель отозвать не могут.
    outsider = user_factory("RevOutsider")
    assert client.delete(f"/instant/orders/{oid}/share/{share['id']}", headers=outsider["auth"]).status_code == 403
    assert client.delete(f"/instant/orders/{oid}/share/{share['id']}", headers=d["auth"]).status_code == 403
    # Пассажир отзывает → токен «сгорает» (страница и state — 404), шаринг пропадает из списка.
    r = client.delete(f"/instant/orders/{oid}/share/{share['id']}", headers=pax["auth"])
    assert r.status_code == 200
    assert client.get(f"/t/{token}").status_code == 404
    assert client.get(f"/t/{token}/state.json").status_code == 404
    assert client.get(f"/instant/orders/{oid}/shares", headers=pax["auth"]).json() == []


def test_revoke_booking_share(client, user_factory, fake_redis):
    drv = user_factory("RevBkDrv", role=UserRole.driver)
    pax = user_factory("RevBkPax")
    ride_id = _ride(client, drv)
    bid = client.post("/bookings", headers=pax["auth"], json={"ride_id": ride_id, "seats": 1}).json()["id"]
    cid = _contact(client, pax, phone="+79990001009")
    share = client.post(f"/bookings/{bid}/share", headers=pax["auth"], json={"contact_id": cid}).json()
    assert client.delete(f"/bookings/{bid}/share/{share['id']}", headers=pax["auth"]).status_code == 200
    assert client.get(f"/t/{share['token']}").status_code == 404


# ============================ Строки до миграции: токен лениво ============================
def test_legacy_share_without_token_gets_one_on_reshare(client, user_factory, fake_redis):
    """Share, созданный до w2_livelink (token=NULL), получает токен при следующем share."""
    d, pax, order = _accepted_order(client, user_factory, fake_redis, "LegDrv", "LegPax")
    cid = _contact(client, pax, phone="+79990001010")
    share = _share(client, pax, order["id"], cid)
    with Session(engine) as s:      # имитируем строку до миграции
        row = s.get(TripShare, share["id"])
        row.token = None
        s.add(row)
        s.commit()
    again = _share(client, pax, order["id"], cid)
    assert again["id"] == share["id"] and again["token"] and len(again["token"]) >= 22


@pytest.mark.parametrize(("kind", "missing_token"), [
    ("booking", False), ("parcel", False), ("parcel", True),
])
def test_non_taxi_legacy_link_requires_a_deadline(client, user_factory, monkeypatch, kind, missing_token):
    from app.routers import family, share

    sent = []
    monkeypatch.setattr(family, "send_text", lambda *_: sent.append("sms"))
    owner = user_factory("LegacyLinkOwner")
    if kind == "booking":
        driver = user_factory("LegacyLinkRideDriver", role=UserRole.driver)
        ride_id = _ride(client, driver)
        booking = client.post("/bookings", headers=owner["auth"], json={"ride_id": ride_id, "seats": 1})
        assert booking.status_code == 200
        booking_id = booking.json()["id"]
        endpoint = f"/bookings/{booking_id}/share"
        params = {"json": {"contact_id": _contact(client, owner, phone="+79990001011")}}
        stranger = driver
    else:
        parcel = _create_parcel(client, owner, receiver_phone="+79990001011")
        assert parcel.status_code == 200
        endpoint = f"/parcels/{parcel.json()['id']}/track-link"
        params = {}
        stranger = user_factory("LegacyLinkStranger")

    created = client.post(endpoint, headers=owner["auth"], **params)
    assert created.status_code == 200
    previous_token = created.json()["token"]
    assert client.get(f"/t/{previous_token}/state.json").status_code == 200
    sent.clear()
    now = utcnow().replace(microsecond=0)
    monkeypatch.setattr(family, "utcnow", lambda: now)
    monkeypatch.setattr(share, "utcnow", lambda: now)

    with Session(engine) as session:
        row = session.exec(select(TripShare).where(TripShare.token == previous_token)).one()
        share_id = row.id
        row.expires_at = None
        if missing_token:
            row.token = None
        session.commit()
        if kind == "booking":
            expected = max(now, session.get(Ride, ride_id).depart_at) + timedelta(hours=24)
        else:
            expected = now + timedelta(hours=72)

    refused = client.post(endpoint, headers=stranger["auth"], **params)
    assert refused.status_code == (403 if kind == "booking" else 404)
    if kind == "booking":
        listed = client.get(f"/bookings/{booking_id}/shares", headers=owner["auth"])
        assert listed.status_code == 200
        assert listed.json()[0]["expires_at"] is None

    def public_statuses(token):
        return [client.get(f"/t/{token}{suffix}").status_code for suffix in ("", "/state.json")]

    assert public_statuses(previous_token) == [404, 404]
    reissued = client.post(endpoint, headers=owner["auth"], **params)
    assert reissued.status_code == 200
    token = reissued.json()["token"]
    if missing_token:
        assert token and token != previous_token
    else:
        assert token == previous_token
    same = client.post(endpoint, headers=owner["auth"], **params)
    assert same.status_code == 200 and same.json()["token"] == token
    assert sent == []
    with Session(engine) as session:
        record = session.get(TripShare, share_id)
        assert record.token == token and record.expires_at == expected

    monkeypatch.setattr(share, "utcnow", lambda: expected - timedelta(seconds=1))
    assert public_statuses(token) == [200, 200]
    monkeypatch.setattr(share, "utcnow", lambda: expected)
    assert public_statuses(token) == [404, 404]


@pytest.mark.parametrize("missing_deadline", [False, True])
def test_taxi_inactive_link_can_be_reissued_without_reopening_the_old_url(
    client, user_factory, fake_redis, monkeypatch, missing_deadline,
):
    from app.routers import family, share
    from app.timeutil import utcnow

    sent = []
    monkeypatch.setattr(family, "send_text", lambda *_: sent.append("sms"))
    driver, owner, order = _accepted_order(client, user_factory, fake_redis, "LegacyLinkDriver", "LegacyLinkPax")
    params = {"json": {"contact_id": _contact(client, owner, phone="+79990001011")}}
    endpoint = f"/instant/orders/{order['id']}/share"
    created = client.post(endpoint, headers=owner["auth"], **params)
    assert created.status_code == 200
    token = created.json()["token"]
    assert client.get(f"/t/{token}/state.json").status_code == 200
    sent.clear()

    now = utcnow().replace(microsecond=0)
    monkeypatch.setattr(family, "utcnow", lambda: now)
    monkeypatch.setattr(share, "utcnow", lambda: now)
    with Session(engine) as session:
        record = session.exec(select(TripShare).where(TripShare.token == token)).one()
        share_id = record.id
        record.expires_at = None if missing_deadline else now
        session.commit()

    assert client.post(endpoint, headers=driver["auth"], **params).status_code in (403, 404)
    listed = client.get(f"/instant/orders/{order['id']}/shares", headers=owner["auth"])
    assert listed.json() == []
    assert [client.get(f"/t/{token}{suffix}").status_code for suffix in ("", "/state.json")] == [404, 404]
    reissued = client.post(endpoint, headers=owner["auth"], **params)
    assert reissued.status_code == 200
    new_share = reissued.json()
    assert new_share["id"] != share_id
    assert new_share["token"] != token
    assert sent == []
    deadline = now + timedelta(hours=24)
    with Session(engine) as session:
        assert session.get(TripShare, new_share["id"]).expires_at == deadline
    assert client.get(f"/t/{token}/state.json").status_code == 404
    assert client.delete(f"{endpoint}/{share_id}", headers=owner["auth"]).status_code == 404
    assert client.get(f"/t/{new_share['token']}/state.json").status_code == 200
    monkeypatch.setattr(family, "utcnow", lambda: now + timedelta(minutes=1))
    repeated = client.post(endpoint, headers=owner["auth"], **params)
    assert repeated.json() == new_share
    assert sent == []
    monkeypatch.setattr(share, "utcnow", lambda: deadline)
    assert [client.get(f"/t/{new_share['token']}{suffix}").status_code for suffix in ("", "/state.json")] == [404, 404]
