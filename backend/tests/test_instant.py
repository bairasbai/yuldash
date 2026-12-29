"""Тесты «Быстрого заказа» (Фаза 2) — ядро продукта, покрываем плотно:
тариф (сервер считает, клиент не влияет), presence, matcher (ближайший/радиус/фильтры/пусто),
полная машина состояний + запрет неверных переходов, гонка двух accept (→409),
таймаут оффера, отмены обеих сторон, приватность (телефон только после accept),
presence/заказ без Redis не падает.
"""
import threading
from uuid import UUID, uuid4

import fakeredis
import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import WatchError
from sqlmodel import Session, select

from app.db import engine
from app import antifraud, cleanup, instant_service as isv, workday
from app.models import DriverProfile, InstantOrder, InstantOrderStatus as S, User, UserRole

# Координаты (lat, lng): Баймак — точка А; Сибай — точка Б; FAR10 — ~10 км от А.
ORIG = (52.591, 58.317)
DEST = (52.716, 58.664)
FAR10 = (52.681, 58.317)


@pytest.fixture
def fake_redis():
    """Свежий fakeredis на тест + подмена клиента presence/matcher. После — сброс на None."""
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


# ------------------------------ helpers ------------------------------
def _driver_online(client, user_factory, name="Drv"):
    d = user_factory(name, role=UserRole.driver)
    assert client.post("/driver/online", headers=d["auth"], json={"online": True}).status_code == 200
    return d


def _heartbeat(client, d, coord):
    r = client.post("/instant/presence", headers=d["auth"], json={"lat": coord[0], "lng": coord[1]})
    assert r.status_code == 200, r.text
    return r.json()


def _order_body(frm=ORIG, to=DEST, **extra):
    return {"from_lat": frm[0], "from_lng": frm[1], "to_lat": to[0], "to_lng": to[1],
            "from_text": "Баймак", "to_text": "Сибай", **extra}


def _create_order(client, pax, **extra):
    r = client.post("/instant/orders", headers=pax["auth"], json=_order_body(**extra))
    assert r.status_code == 200, r.text
    return r.json()


# ============================ Тариф ============================
def test_estimate_server_computes(client, user_factory):
    pax = user_factory("EstPax")
    r = client.post("/instant/estimate", headers=pax["auth"], json=_order_body())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["price"] % 10 == 0            # округление до 10 ₽
    assert body["price"] >= 100               # не ниже min_price города (новый тариф)
    assert body["distance_km"] > 0 and body["eta_min"] > 0
    assert body["zone"] == "city"
    assert body["pricing_version"] == "v2"
    assert body["base_price"] <= body["price"]
    assert 1.0 <= body["dynamic_k"] <= body["pricing_cap_k"]
    assert body["price_factors"][0]["code"] == "route"
    assert body["route_source"] in {"fallback", "yandex"}


def test_estimate_ignores_client_price(client, user_factory):
    """Сервер считает сам: подсунутая клиентом цена не влияет на результат."""
    pax = user_factory("EstPax2")
    honest = client.post("/instant/estimate", headers=pax["auth"], json=_order_body()).json()["price"]
    cheated = client.post("/instant/estimate", headers=pax["auth"],
                          json=_order_body(price=1, price_estimate=1, price_final=1)).json()["price"]
    assert cheated == honest                  # лишние поля цены проигнорированы


def test_estimate_zone_intercity(client, user_factory):
    """Дальняя поездка попадает в зону межгород (другой тариф)."""
    pax = user_factory("EstPax3")
    ufa = (54.735, 55.958)
    body = client.post("/instant/estimate", headers=pax["auth"], json=_order_body(to=ufa)).json()
    assert body["zone"] == "intercity"
    assert body["price"] >= 150               # не ниже min_price межгорода (новый тариф)


def test_seed_tariff_values_are_new():
    """Стартовые тарифы засеены актуальными числами (город/межгород, ₽).

    Пересмотр 2026-08-21: минута в городе 3 → 5 ₽ (у Яндекса в Уфе 7,5 ₽ — водитель стоял
    в пробке почти бесплатно), межгород 9 → 12 ₽/км (у Максима 15 ₽). Ниже конкурентов
    остаёмся, но уже не в полтора раза.
    """
    from app.models import Tariff
    from sqlmodel import select
    with Session(engine) as s:
        city = s.exec(select(Tariff).where(
            Tariff.zone == "city", Tariff.category == "standard", Tariff.active == True)).first()  # noqa: E712
        inter = s.exec(select(Tariff).where(
            Tariff.zone == "intercity", Tariff.category == "standard", Tariff.active == True)).first()  # noqa: E712
    assert (city.base, city.per_km, city.per_min, city.min_price, city.k) == (70, 11.5, 5.0, 100, 1.0)
    assert (inter.base, inter.per_km, inter.per_min, inter.min_price, inter.k) == (80, 24.0, 2.0, 150, 1.0)


def test_estimate_matches_new_tariff_formula(client, user_factory):
    """estimate считает по НОВЫМ числам тарифа: price = max(min, base+per_km·dist+per_min·eta)·k."""
    from app.services import haversine_km
    from app.config import settings
    pax = user_factory("EstFormula")
    body = client.post("/instant/estimate", headers=pax["auth"], json=_order_body()).json()
    dist = max(haversine_km(ORIG[0], ORIG[1], DEST[0], DEST[1]) * settings.instant_road_k, 0.5)
    eta = dist / settings.instant_avg_speed_kmh * 60
    expected = max(100, isv.round_to_10((70 + 11.5 * dist + 5.0 * eta) * 1.0))  # город
    assert body["zone"] == "city"
    assert body["price"] == expected


def test_estimate_city_min_price_binds_on_tiny_trip(client, user_factory):
    """Крошечная поездка упирается в min_price города = 100 ₽ (детерминированно)."""
    pax = user_factory("EstTiny")
    tiny = (ORIG[0] + 0.0005, ORIG[1] + 0.0005)   # ~70 м → floor 0.5 км
    body = client.post("/instant/estimate", headers=pax["auth"], json=_order_body(to=tiny)).json()
    assert body["zone"] == "city"
    assert body["price"] == 100


# ============================ Presence ============================
def test_presence_requires_online(client, user_factory, fake_redis):
    d = user_factory("PresDrv", role=UserRole.driver)   # НЕ на линии
    r = client.post("/instant/presence", headers=d["auth"], json={"lat": ORIG[0], "lng": ORIG[1]})
    assert r.status_code == 409


def test_presence_writes_geo(client, user_factory, fake_redis):
    d = _driver_online(client, user_factory, "PresOK")
    assert _heartbeat(client, d, ORIG)["ok"] is True
    assert fake_redis.exists(f"presence:hb:{d['id']}") == 1


def test_presence_no_redis_graceful(client, user_factory):
    """Без Redis heartbeat не падает — просто возвращает ok=False."""
    d = _driver_online(client, user_factory, "PresNoRedis")
    r = client.post("/instant/presence", headers=d["auth"], json={"lat": ORIG[0], "lng": ORIG[1]})
    assert r.status_code == 200 and r.json()["ok"] is False


def _open_publication(client, driver):
    resp = client.post("/instant/presence/publication", headers=driver["auth"], json={})
    assert resp.status_code == 200, resp.text
    publication = resp.json()["publication_id"]
    assert UUID(publication).version == 4
    return publication


def _scoped_heartbeat(client, driver, publication):
    return client.post("/instant/presence", headers=driver["auth"],
                       json={"lat": ORIG[0], "lng": ORIG[1], "publication_id": publication})


def _revoke_publication(client, driver, publication):
    return client.post("/instant/presence/revoke", headers=driver["auth"],
                       json={"publication_id": publication})


def _assert_publication_expired(response):
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "presence_publication_expired"


def test_presence_publication_requires_online_but_revoke_does_not(client, user_factory, fake_redis):
    driver = user_factory("PresOffline", role=UserRole.driver)
    response = client.post("/instant/presence/publication", headers=driver["auth"], json={})
    assert response.status_code == 409
    response = _revoke_publication(client, driver, str(uuid4()))
    assert response.status_code == 200 and response.json() == {"ok": True}


def test_presence_publication_revoke_clears_only_publication_and_stops_late_heartbeat(
    client, user_factory, fake_redis, monkeypatch,
):
    driver = _driver_online(client, user_factory, "PresRevoke")
    did = driver["id"]
    publication = _open_publication(client, driver)
    for _ in range(2):
        response = _scoped_heartbeat(client, driver, publication)
        assert response.status_code == 200 and response.json()["ok"] is True
    assert fake_redis.get(f"presence:hb:{did}") == publication
    assert fake_redis.exists(f"presence:prev:{did}") == 1
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is not None

    def unexpected_shift_heartbeat(*_args):
        pytest.fail("Отзыв и отклонённый пинг не обновляют смену")

    monkeypatch.setattr(workday, "record_heartbeat", unexpected_shift_heartbeat)
    for _ in range(2):
        response = _revoke_publication(client, driver, publication)
        assert response.status_code == 200 and response.json() == {"ok": True}

    response = client.post(
        "/instant/presence", headers=driver["auth"],
        json={"lat": ORIG[0], "lng": ORIG[1], "publication_id": publication, "shift_only": True},
    )
    assert response.status_code == 422, response.text
    _assert_publication_expired(_scoped_heartbeat(client, driver, publication))
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is None
    assert fake_redis.exists(f"presence:hb:{did}", f"presence:prev:{did}", f"presence:owner:{did}") == 0
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == did)).one()
        assert profile.online is True


@pytest.mark.parametrize("new_source", ["publication", "legacy"])
def test_presence_publication_revoke_preserves_newer_source(client, user_factory, fake_redis, new_source):
    driver = _driver_online(client, user_factory, "PresSources")
    did = driver["id"]
    first = _open_publication(client, driver)
    for _ in range(2):
        assert _scoped_heartbeat(client, driver, first).json()["ok"] is True
    assert fake_redis.exists(f"presence:prev:{did}") == 1

    if new_source == "publication":
        second = _open_publication(client, driver)
        assert _scoped_heartbeat(client, driver, second).json()["ok"] is True
    else:
        second = "1"
        assert _heartbeat(client, driver, ORIG)["ok"] is True
        assert fake_redis.exists(f"presence:owner:{did}") == 0

    assert fake_redis.get(f"presence:hb:{did}") == second
    assert fake_redis.exists(f"presence:prev:{did}") == 0
    response = _revoke_publication(client, driver, first)
    assert response.status_code == 200 and response.json() == {"ok": True}
    _assert_publication_expired(_scoped_heartbeat(client, driver, first))
    assert fake_redis.get(f"presence:hb:{did}") == second
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is not None


def test_presence_publication_cannot_be_used_or_revoked_by_another_user(client, user_factory, fake_redis):
    owner = _driver_online(client, user_factory, "PresOwner")
    other = _driver_online(client, user_factory, "PresOther")
    publication = _open_publication(client, owner)
    assert _scoped_heartbeat(client, owner, publication).json()["ok"] is True
    response = _revoke_publication(client, other, publication)
    assert response.status_code == 200 and response.json() == {"ok": True}

    _assert_publication_expired(_scoped_heartbeat(client, other, publication))
    assert fake_redis.get(f"presence:hb:{owner['id']}") == publication
    assert fake_redis.exists(f"presence:hb:{other['id']}") == 0
    assert _scoped_heartbeat(client, owner, publication).json()["ok"] is True


def test_presence_publication_rejects_expired_permit_and_can_clean_expired_heartbeat(
    client, user_factory, fake_redis, monkeypatch,
):
    driver = _driver_online(client, user_factory, "PresExpired")
    did = driver["id"]
    publication = _open_publication(client, driver)
    assert _scoped_heartbeat(client, driver, publication).json()["ok"] is True
    # Явная дата в прошлом не зависит от точности часов FakeRedis.
    assert fake_redis.expireat(f"presence:publication:{did}:{publication}", 1)
    assert fake_redis.expireat(f"presence:hb:{did}", 1)
    assert fake_redis.ttl(f"presence:owner:{did}") == -1

    def unexpected_shift_heartbeat(*_args):
        pytest.fail("Истёкшая публикация не обновляет смену")

    monkeypatch.setattr(workday, "record_heartbeat", unexpected_shift_heartbeat)
    _assert_publication_expired(_scoped_heartbeat(client, driver, publication))
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is not None
    response = _revoke_publication(client, driver, publication)
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is None
    assert fake_redis.exists(f"presence:owner:{did}") == 0


def test_presence_publication_does_not_restore_prev_from_expired_heartbeat(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "PresNoOldTrack")
    did = driver["id"]
    publication = _open_publication(client, driver)
    for _ in range(2):
        assert _scoped_heartbeat(client, driver, publication).json()["ok"] is True
    assert fake_redis.exists(f"presence:prev:{did}") == 1
    assert fake_redis.expireat(f"presence:hb:{did}", 1)
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is not None

    assert _scoped_heartbeat(client, driver, publication).json()["ok"] is True
    assert fake_redis.exists(f"presence:prev:{did}") == 0


def test_presence_publication_offline_resets_owner(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "PresOfflineClears")
    did = driver["id"]
    publication = _open_publication(client, driver)
    assert _scoped_heartbeat(client, driver, publication).json()["ok"] is True
    assert fake_redis.get(f"presence:owner:{did}") == publication

    response = client.post("/driver/online", headers=driver["auth"], json={"online": False})
    assert response.status_code == 200, response.text
    assert fake_redis.exists(f"presence:hb:{did}", f"presence:prev:{did}", f"presence:owner:{did}") == 0
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is None
    response = _revoke_publication(client, driver, publication)
    assert response.status_code == 200 and response.json() == {"ok": True}


def test_presence_publication_revoked_between_watch_and_execute(client, user_factory, fake_redis, monkeypatch):
    driver = _driver_online(client, user_factory, "PresWatch")
    did = driver["id"]
    publication = _open_publication(client, driver)
    assert _scoped_heartbeat(client, driver, publication).json()["ok"] is True
    pipeline = type(fake_redis.pipeline())
    execute = pipeline.execute
    revoked = False

    def revoke_then_execute(pipe, *args, **kwargs):
        nonlocal revoked
        if not revoked and any(args[0] == "GEOADD" for args, _ in pipe.command_stack):
            revoked = True
            isv.revoke_presence_publication(did, UUID(publication))
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline, "execute", revoke_then_execute)
    _assert_publication_expired(_scoped_heartbeat(client, driver, publication))
    assert revoked is True
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is None
    assert fake_redis.exists(f"presence:hb:{did}", f"presence:prev:{did}") == 0


def test_presence_publication_rechecks_owner_when_concurrent_heartbeat_wins(
    client, user_factory, fake_redis, monkeypatch,
):
    driver = _driver_online(client, user_factory, "PresWatchOwner")
    did = driver["id"]
    first = _open_publication(client, driver)
    second = _open_publication(client, driver)
    assert _scoped_heartbeat(client, driver, first).json()["ok"] is True
    pipeline = type(fake_redis.pipeline())
    execute = pipeline.execute
    replaced = False

    def publish_then_execute(pipe, *args, **kwargs):
        nonlocal replaced
        if not replaced and any(args[0] == "ZREM" for args, _ in pipe.command_stack):
            replaced = True
            assert isv.presence_heartbeat(did, *ORIG, UUID(second)) is True
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline, "execute", publish_then_execute)
    response = _revoke_publication(client, driver, first)
    assert response.status_code == 200 and response.json() == {"ok": True}
    assert replaced is True
    assert fake_redis.get(f"presence:hb:{did}") == second
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is not None


def test_presence_publication_redis_failure_preserves_shift_accounting(
    client, user_factory, fake_redis, monkeypatch,
):
    driver = _driver_online(client, user_factory, "PresRedisDown")
    publication = _open_publication(client, driver)
    credited = []
    record = workday.record_heartbeat

    def record_shift(session, driver_id):
        credited.append(driver_id)
        return record(session, driver_id)

    def redis_down(*_args, **_kwargs):
        raise RedisConnectionError("synthetic Redis outage")

    monkeypatch.setattr(workday, "record_heartbeat", record_shift)
    monkeypatch.setattr(fake_redis, "set", redis_down)
    monkeypatch.setattr(fake_redis, "pipeline", redis_down)
    monkeypatch.setattr(fake_redis, "exists", redis_down)
    assert client.post("/instant/presence/publication", headers=driver["auth"], json={}).status_code == 503
    assert _revoke_publication(client, driver, publication).status_code == 503
    assert credited == []
    response = _scoped_heartbeat(client, driver, publication)
    assert response.status_code == 200 and response.json()["ok"] is False
    assert credited == [driver["id"]]
    assert _heartbeat(client, driver, ORIG)["ok"] is False
    assert credited == [driver["id"], driver["id"]]


@pytest.mark.parametrize("execute_error", [WatchError, RedisConnectionError])
def test_presence_publication_rechecks_permit_after_failed_exec(
    client, user_factory, fake_redis, monkeypatch, execute_error,
):
    driver = _driver_online(client, user_factory, "PresFailedExec")
    publication = _open_publication(client, driver)
    pipeline = type(fake_redis.pipeline())
    execute = pipeline.execute
    attempts = 0
    attempts_before_revoke = isv._PRESENCE_WRITE_ATTEMPTS if execute_error is WatchError else 1

    def revoke_on_last_failure(pipe, *args, **kwargs):
        nonlocal attempts
        if any(command[0] == "GEOADD" for command, _ in pipe.command_stack):
            attempts += 1
            if attempts == attempts_before_revoke:
                isv.revoke_presence_publication(driver["id"], UUID(publication))
            raise execute_error("synthetic EXEC failure")
        return execute(pipe, *args, **kwargs)

    def unexpected_shift_heartbeat(*_args):
        pytest.fail("Отзыв до отказа EXEC не обновляет смену")

    monkeypatch.setattr(pipeline, "execute", revoke_on_last_failure)
    monkeypatch.setattr(workday, "record_heartbeat", unexpected_shift_heartbeat)
    _assert_publication_expired(_scoped_heartbeat(client, driver, publication))
    assert attempts == attempts_before_revoke


def test_presence_shift_only_uses_normal_gates_and_updates_shift_without_redis(
    client, user_factory, monkeypatch,
):
    driver = _driver_online(client, user_factory, "PresShiftOnly")
    offline = user_factory("PresShiftOffline", role=UserRole.driver)
    credited = []
    record = workday.record_heartbeat

    def record_shift(session, driver_id):
        credited.append(driver_id)
        return record(session, driver_id)

    def unexpected_location_access(*_args):
        pytest.fail("Отметка смены не публикует координаты и не пишет в антифрод")

    monkeypatch.setattr(workday, "record_heartbeat", record_shift)
    monkeypatch.setattr(isv, "_redis", unexpected_location_access)
    monkeypatch.setattr(antifraud, "teleport_filter", unexpected_location_access)
    body = {"lat": ORIG[0], "lng": ORIG[1], "shift_only": True}
    response = client.post("/instant/presence", headers=offline["auth"], json=body)
    assert response.status_code == 409
    response = client.post("/instant/presence", headers=driver["auth"], json={**body, "shift_only": "true"})
    assert response.status_code == 422
    assert credited == []
    response = client.post("/instant/presence", headers=driver["auth"], json=body)
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is False
    assert response.json()["shift_seconds_online"] >= 0
    assert credited == [driver["id"]]


def test_presence_cleanup_removes_expired_owner_and_preserves_dry_run(client, user_factory, fake_redis, monkeypatch):
    driver = _driver_online(client, user_factory, "PresCleanup")
    did = driver["id"]
    publication = _open_publication(client, driver)
    for _ in range(2):
        assert _scoped_heartbeat(client, driver, publication).json()["ok"] is True
    assert fake_redis.expireat(f"presence:hb:{did}", 1)
    assert fake_redis.expireat(f"presence:publication:{did}:{publication}", 1)
    fake_redis.geoadd("presence", (ORIG[1], ORIG[0], "garbage"))
    member = f"driver:{did}"

    monkeypatch.setattr(cleanup, "DRY", True)
    cleanup._clean_stale_presence()
    assert fake_redis.exists(f"presence:owner:{did}", f"presence:prev:{did}") == 2
    assert set(fake_redis.zrange("presence", 0, -1)) == {member, "garbage"}

    monkeypatch.setattr(cleanup, "DRY", False)
    cleanup._clean_stale_presence()
    assert fake_redis.exists(f"presence:owner:{did}", f"presence:prev:{did}") == 0
    assert fake_redis.zrange("presence", 0, -1) == []


def test_presence_cleanup_preserves_a_heartbeat_arriving_before_exec(client, user_factory, fake_redis, monkeypatch):
    driver = _driver_online(client, user_factory, "PresCleanupRace")
    did = driver["id"]
    first = _open_publication(client, driver)
    second = _open_publication(client, driver)
    assert _scoped_heartbeat(client, driver, first).json()["ok"] is True
    assert fake_redis.expireat(f"presence:hb:{did}", 1)
    pipeline = type(fake_redis.pipeline())
    execute = pipeline.execute
    refreshed = False

    def publish_then_execute(pipe, *args, **kwargs):
        nonlocal refreshed
        if not refreshed and any(command[0] == "ZREM" for command, _ in pipe.command_stack):
            refreshed = True
            assert isv.presence_heartbeat(did, *ORIG, UUID(second)) is True
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline, "execute", publish_then_execute)
    monkeypatch.setattr(cleanup, "DRY", False)
    cleanup._clean_stale_presence()
    assert refreshed is True
    assert fake_redis.get(f"presence:owner:{did}") == second
    assert fake_redis.get(f"presence:hb:{did}") == second
    assert fake_redis.geopos("presence", f"driver:{did}")[0] is not None


# ============================ Matcher ============================
def test_matcher_offers_nearest(client, user_factory, fake_redis):
    """Ближайший водитель получает оффер (скоринг по подаче)."""
    near = _driver_online(client, user_factory, "Near")
    far = _driver_online(client, user_factory, "Far")
    _heartbeat(client, near, ORIG)
    _heartbeat(client, far, FAR10)
    pax = user_factory("MatchPax")
    order = _create_order(client, pax)
    assert order["status"] == "offered"
    # оффер ушёл ближайшему — проверяем в БД, т.к. payload не раскрывает оффер пассажиру
    with Session(engine) as s:
        o = s.get(InstantOrder, order["id"])
        assert o.current_offer_driver_id == near["id"]


def test_matcher_expands_radius(client, user_factory, fake_redis):
    """Круг 3 км пуст → расширяемся до 15 км и находим водителя в ~10 км."""
    d = _driver_online(client, user_factory, "Radius")
    _heartbeat(client, d, FAR10)              # ~10 км: вне 3 и 7, внутри 15
    pax = user_factory("RadiusPax")
    order = _create_order(client, pax)
    assert order["status"] == "offered"
    with Session(engine) as s:
        assert s.get(InstantOrder, order["id"]).current_offer_driver_id == d["id"]


def test_matcher_nobody_expires(client, user_factory, fake_redis):
    """Никого рядом → заказ expired («рядом никого»)."""
    pax = user_factory("EmptyPax")
    order = _create_order(client, pax)
    assert order["status"] == "expired"


def test_matcher_skips_unverified(client, user_factory, fake_redis):
    """Неверифицированный водитель не подходит → заказ expired."""
    d = _driver_online(client, user_factory, "Unverif")
    _heartbeat(client, d, ORIG)
    with Session(engine) as s:
        u = s.get(User, d["id"]); u.verified = False; s.add(u); s.commit()
    pax = user_factory("UnverifPax")
    assert _create_order(client, pax)["status"] == "expired"


def test_matcher_skips_busy(client, user_factory, fake_redis):
    """Занятый другим заказом водитель исключается → expired, если он один рядом."""
    d = _driver_online(client, user_factory, "Busy")
    _heartbeat(client, d, ORIG)
    pax0 = user_factory("BusyPax0")
    # искусственно делаем водителя занятым (активный заказ в accepted)
    with Session(engine) as s:
        o = InstantOrder(passenger_id=pax0["id"], from_lat=ORIG[0], from_lng=ORIG[1],
                         to_lat=DEST[0], to_lng=DEST[1], status=S.accepted, driver_id=d["id"])
        s.add(o); s.commit()
    pax = user_factory("BusyPax")
    assert _create_order(client, pax)["status"] == "expired"


def test_matcher_skips_blocked(client, user_factory, fake_redis):
    """Водитель в чёрном списке пассажира исключается → expired."""
    d = _driver_online(client, user_factory, "Blocked")
    _heartbeat(client, d, ORIG)
    pax = user_factory("BlockPax")
    from app.models import Block
    with Session(engine) as s:
        s.add(Block(user_id=pax["id"], blocked_user_id=d["id"])); s.commit()
    assert _create_order(client, pax)["status"] == "expired"


# ============================ Машина состояний ============================
def _offered_order(client, user_factory, fake_redis, dname="SmDrv", pname="SmPax"):
    d = _driver_online(client, user_factory, dname)
    _heartbeat(client, d, ORIG)
    pax = user_factory(pname)
    order = _create_order(client, pax)
    assert order["status"] == "offered"
    return d, pax, order


def test_state_machine_full_path(client, user_factory, fake_redis):
    d, pax, order = _offered_order(client, user_factory, fake_redis, "FullDrv", "FullPax")
    oid = order["id"]
    assert client.post(f"/instant/orders/{oid}/accept", headers=d["auth"]).json()["status"] == "accepted"
    assert client.post(f"/instant/orders/{oid}/arrived", headers=d["auth"]).json()["status"] == "arriving"
    assert client.post(f"/instant/orders/{oid}/onboard", headers=d["auth"]).json()["status"] == "onboard"
    done = client.post(f"/instant/orders/{oid}/done", headers=d["auth"]).json()
    assert done["status"] == "done"
    assert done["price_final"] == order["price_estimate"]
    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
        assert o.driver_id == d["id"] and o.accepted_at and o.done_at


def test_invalid_transition_rejected(client, user_factory, fake_redis):
    """onboard до arriving нельзя; accept не тем водителем нельзя."""
    d, pax, order = _offered_order(client, user_factory, fake_redis, "InvDrv", "InvPax")
    oid = order["id"]
    # onboard пока offered — 409
    assert client.post(f"/instant/orders/{oid}/onboard", headers=d["auth"]).status_code == 409
    # чужой водитель принять не может — 403
    other = _driver_online(client, user_factory, "InvOther")
    assert client.post(f"/instant/orders/{oid}/accept", headers=other["auth"]).status_code == 403
    # пассажир не «принимает» (нет такого действия у пассажира) — accept ждёт водителя
    client.post(f"/instant/orders/{oid}/accept", headers=d["auth"])
    # done сразу после accept (минуя arriving/onboard) — 409
    assert client.post(f"/instant/orders/{oid}/done", headers=d["auth"]).status_code == 409


def test_terminal_no_exit(client, user_factory, fake_redis):
    """Из done выхода нет: повторные переходы отклоняются."""
    d, pax, order = _offered_order(client, user_factory, fake_redis, "TermDrv", "TermPax")
    oid = order["id"]
    for path in ("accept", "arrived", "onboard", "done"):
        client.post(f"/instant/orders/{oid}/{path}", headers=d["auth"])
    assert client.get(f"/instant/orders/{oid}", headers=d["auth"]).json()["status"] == "done"
    assert client.post(f"/instant/orders/{oid}/arrived", headers=d["auth"]).status_code == 409


def test_double_accept_race_second_409_sequential(client, user_factory, fake_redis):
    """Детерминированно: второй accept (source уже не offered) получает 409."""
    d, pax, order = _offered_order(client, user_factory, fake_redis, "RaceDrv", "RacePax")
    oid = order["id"]
    with Session(engine) as s1:
        o1 = isv.transition(s1, oid, isv.Actor.driver, S.accepted, d["id"], idempotent=False)
        assert o1.status == S.accepted
    with Session(engine) as s2, pytest.raises(HTTPException) as e:
        isv.transition(s2, oid, isv.Actor.driver, S.accepted, d["id"], idempotent=False)
    assert e.value.status_code == 409


def test_double_accept_race_threads(client, user_factory, fake_redis):
    """Под реальной гонкой два accept одного оффера → ровно один 200, один 409 (условный UPDATE)."""
    d, pax, order = _offered_order(client, user_factory, fake_redis, "TRaceDrv", "TRacePax")
    oid = order["id"]
    results, lock = [], threading.Lock()

    def attempt():
        code = client.post(f"/instant/orders/{oid}/accept", headers=d["auth"]).status_code
        with lock:
            results.append(code)

    ts = [threading.Thread(target=attempt) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert results.count(200) == 1, results
    assert results.count(409) == 1, results


def test_offer_timeout_advances(client, user_factory, fake_redis):
    """Протухший оффер (единственный водитель) → заказ expired при следующем чтении."""
    d, pax, order = _offered_order(client, user_factory, fake_redis, "ToDrv", "ToPax")
    oid = order["id"]
    from app.timeutil import utcnow
    from datetime import timedelta
    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
        o.offer_expires_at = utcnow() - timedelta(seconds=1)
        s.add(o); s.commit()
    # чтение заказа запускает ленивый reconcile таймаута
    body = client.get(f"/instant/orders/{oid}", headers=pax["auth"]).json()
    assert body["status"] == "expired"


def test_decline_moves_to_next(client, user_factory, fake_redis):
    """Отклонение оффера → matcher предлагает следующему кандидату."""
    d1 = _driver_online(client, user_factory, "Dec1")
    d2 = _driver_online(client, user_factory, "Dec2")
    _heartbeat(client, d1, ORIG)              # ближе — оффер ему первым
    _heartbeat(client, d2, FAR10)
    pax = user_factory("DecPax")
    order = _create_order(client, pax)
    first = order["id"]
    with Session(engine) as s:
        offered_to = s.get(InstantOrder, first).current_offer_driver_id
    decliner = d1 if offered_to == d1["id"] else d2
    other = d2 if decliner is d1 else d1
    released = client.post(f"/instant/orders/{first}/decline", headers=decliner["auth"])
    assert released.status_code == 200
    assert released.json() == {
        "id": first, "role": "driver", "status": "cancelled", "driver_released": True,
        "from_text": "", "to_text": "",
    }
    with Session(engine) as s:
        assert s.get(InstantOrder, first).current_offer_driver_id == other["id"]


# ============================ Отмены ============================
def test_passenger_cancel(client, user_factory, fake_redis):
    d, pax, order = _offered_order(client, user_factory, fake_redis, "CanDrv", "CanPax")
    oid = order["id"]
    r = client.post(f"/instant/orders/{oid}/cancel", headers=pax["auth"], json={"reason": "передумал"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert r.json()["cancel_by"] == "passenger"
    # идемпотентно
    assert client.post(f"/instant/orders/{oid}/cancel", headers=pax["auth"]).json()["status"] == "cancelled"


def test_driver_cancel_after_accept(client, user_factory, fake_redis):
    """Водитель снимается с принятого заказа — и заказ идёт искать машину дальше.

    Раньше здесь стояло `status == "cancelled"`: заказ хоронили вместе с отменой, и пассажир
    начинал всё заново. С 2026-08-29 заказ возвращается в поиск с теми же адресами и ценой
    (`test_dropped_order_keeps_looking.py`), поэтому «отменён» тут проверять больше нечего —
    проверяем то, что действительно должно случиться: водителя с заказа сняли.
    """
    d, pax, order = _offered_order(client, user_factory, fake_redis, "DCanDrv", "DCanPax")
    oid = order["id"]
    client.post(f"/instant/orders/{oid}/accept", headers=d["auth"])
    r = client.post(f"/instant/orders/{oid}/cancel", headers=d["auth"], json={"reason": "поломка"})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "id": oid, "role": "driver", "status": "cancelled", "driver_released": True,
        "from_text": "", "to_text": "",
    }
    actual = client.get(f"/instant/orders/{oid}", headers=pax["auth"])
    assert actual.status_code == 200
    assert actual.json()["status"] == "expired", "нет замены — поиск завершён без машины"
    with Session(engine) as s:
        o = s.get(InstantOrder, oid)
    assert o.driver_id is None, "бросивший всё ещё числится водителем"
    assert o.reassigns == 1


def test_driver_cannot_cancel_before_accept(client, user_factory, fake_redis):
    """Водитель, которому только предложен оффер, не «отменяет» заказ (у него decline)."""
    d, pax, order = _offered_order(client, user_factory, fake_redis, "NoCanDrv", "NoCanPax")
    oid = order["id"]
    # оффер отправлен, но driver_id ещё не назначен → cancel от этого водителя = 403 (не его заказ)
    assert client.post(f"/instant/orders/{oid}/cancel", headers=d["auth"]).status_code == 403


# ============================ Приватность ============================
def test_phone_hidden_until_accept(client, user_factory, fake_redis):
    d, pax, order = _offered_order(client, user_factory, fake_redis, "PrivDrv", "PrivPax")
    oid = order["id"]
    # до accept пассажир не видит телефон водителя
    before = client.get(f"/instant/orders/{oid}", headers=pax["auth"]).json()
    assert before["driver_phone"] == "" and before["driver_name"] == ""
    # после accept — телефон/имя водителя раскрыты пассажиру
    client.post(f"/instant/orders/{oid}/accept", headers=d["auth"])
    after = client.get(f"/instant/orders/{oid}", headers=pax["auth"]).json()
    with Session(engine) as s:
        drv_phone = s.get(User, d["id"]).phone
    assert after["driver_phone"] == drv_phone and after["driver_name"]
    # водитель видит телефон пассажира только после accept
    drv_view = client.get(f"/instant/orders/{oid}", headers=d["auth"]).json()
    with Session(engine) as s:
        pax_phone = s.get(User, pax["id"]).phone
    assert drv_view["passenger_phone"] == pax_phone
    # Комиссию и net считает сервер; пассажир их не видит.
    assert drv_view["driver_gross_kop"] == drv_view["price_estimate"] * 100
    assert drv_view["driver_fee_kop"] + drv_view["driver_net_kop"] == drv_view["driver_gross_kop"]
    assert drv_view["driver_fee_percent"] >= 0
    assert after["driver_gross_kop"] == 0
    assert after["driver_fee_kop"] == 0
    assert after["driver_net_kop"] == 0


def test_order_access_forbidden_for_outsider(client, user_factory, fake_redis):
    d, pax, order = _offered_order(client, user_factory, fake_redis, "OutDrv", "OutPax")
    outsider = user_factory("Outsider")
    assert client.get(f"/instant/orders/{order['id']}", headers=outsider["auth"]).status_code == 403


# ============================ Без Redis не падает ============================
def test_create_order_no_redis_graceful(client, user_factory):
    """Заказ без Redis не крашится — просто expired (matcher никого не находит)."""
    pax = user_factory("NoRedisPax")
    order = _create_order(client, pax)
    assert order["status"] == "expired"
