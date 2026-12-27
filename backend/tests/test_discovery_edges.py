"""Regression tests for discovery/feed/geocode/media endpoints."""

import base64
from unittest.mock import Mock

import httpx
import pytest

from app.config import settings
from app.models import UserRole

from test_flows import _book, _publish


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def test_popular_routes_and_feed_return_cache_hits(client, monkeypatch):
    def fake_cache_get(key):
        if key == "popular_routes:v3":
            return [{"from_city": "CachedA", "to_city": "CachedB", "count": 9}]
        if key == "feed:v3":
            return {"today": 1, "week": 2, "month": 3, "year": 4, "drivers": 5, "top_route": None, "donations_total": 6}
        return None

    monkeypatch.setattr("app.routers.discovery.cache_get_json", fake_cache_get)
    monkeypatch.setattr("app.routers.discovery.cache_set_json", lambda *_args, **_kwargs: None)

    assert client.get("/popular-routes").json() == [{"from_city": "CachedA", "to_city": "CachedB", "count": 9}]
    assert client.get("/feed").json()["donations_total"] == 6


_GEOCODE_REQUEST = httpx.Request("GET", "https://geocoder.example.test/")


def _geocode_provider_reply(members, status=200):
    return httpx.Response(status, request=_GEOCODE_REQUEST, json={
        "response": {"GeoObjectCollection": {"featureMember": members}},
    })


def test_geocode_uses_cache_and_parses_remote_response(client, monkeypatch, user_factory):
    auth = user_factory("ГеоКеш")["auth"]
    monkeypatch.setattr(settings, "yandex_geocoder_key", "key")
    monkeypatch.setattr("app.routers.discovery.cache_get_json", lambda key: {"items": [{"title": "Cached", "lat": 1, "lon": 2}]} if key.endswith("cached") else None)
    provider = Mock(side_effect=AssertionError("cache hit must not call the provider"))
    monkeypatch.setattr(httpx, "get", provider)
    cached = client.get("/geocode", headers=auth, params={"q": "cached"}).json()
    provider.assert_not_called()
    assert cached == {"items": [{"title": "Cached", "lat": 1, "lon": 2}]}

    saved = {}

    def fake_set(key, value, ttl):
        saved["key"] = key
        saved["value"] = value
        saved["ttl"] = ttl

    reply = _geocode_provider_reply([
        {"GeoObject": {"name": "Ufa", "description": "Bashkortostan", "Point": {"pos": "55.958 54.735"}}},
        None,
        {"GeoObject": {"name": "Bad", "Point": {"pos": "broken"}}},
        {"GeoObject": {"name": "Out of range", "Point": {"pos": "181 54.735"}}},
        {"GeoObject": {"name": "", "Point": {"pos": "58.664 52.716"}}},
    ])
    monkeypatch.setattr("app.routers.discovery.cache_set_json", fake_set)
    monkeypatch.setattr(httpx, "get", Mock(return_value=reply))
    body = client.get("/geocode", headers=auth, params={"q": "remote"}).json()
    assert body == {"items": [{"title": "Ufa, Bashkortostan", "lat": 54.735, "lon": 55.958}]}
    assert saved["key"] == "geocode:v1:remote"
    assert saved["ttl"] == 86400


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("synthetic network failure"),
        _geocode_provider_reply([], status=503),
        httpx.Response(200, request=_GEOCODE_REQUEST, content=b"{"),
        _geocode_provider_reply({"invalid": "shape"}),
        _geocode_provider_reply([None, {"GeoObject": {"Point": []}}]),
        _geocode_provider_reply([{"GeoObject": {"name": "Broken", "Point": {"pos": "NaN 45"}}}]),
    ],
    ids=["connect", "http", "json", "container", "members", "coordinates"],
)
def test_geocode_failure_is_not_cached_and_the_same_query_can_recover(client, monkeypatch, user_factory, failure):
    auth = user_factory("ГеоПовтор")["auth"]
    monkeypatch.setattr(settings, "yandex_geocoder_key", "synthetic-geocoder")
    provider = Mock(side_effect=[failure, _geocode_provider_reply([])])
    monkeypatch.setattr(httpx, "get", provider)
    cached = {}

    def save(key, value, ttl):
        assert ttl == 86400
        cached[key] = value

    monkeypatch.setattr("app.routers.discovery.cache_get_json", cached.get)
    monkeypatch.setattr("app.routers.discovery.cache_set_json", save)
    params = {"q": "retry test address"}

    failed = client.get("/geocode", headers=auth, params=params)
    assert failed.status_code == 502
    assert failed.json()["detail"] == {
        "code": "geocode_unavailable",
        "ru": "Поиск адресов временно недоступен. Попробуй ещё раз.",
        "ba": "Адрес эҙләү ваҡытлыса эшләмәй. Ҡабатлап ҡара.",
    }
    assert cached == {}

    recovered = client.get("/geocode", headers=auth, params=params)
    assert recovered.status_code == 200
    assert recovered.json() == {"items": []}
    assert cached == {"geocode:v1:retry test address": {"items": []}}
    assert client.get("/geocode", headers=auth, params=params).json() == {"items": []}
    assert provider.call_count == 2


def test_my_routes_counts_passenger_history(client, user_factory):
    driver = user_factory("MyRoutesDriver", role=UserRole.driver)
    passenger = user_factory("MyRoutesPassenger")
    # Две поездки по одному маршруту, но РАЗНЫЕ (комментарий свой): байт-в-байт одинаковые
    # схлопываются как двойной тап (2026-08-06), а тут нужны именно две настоящие поездки.
    ride_a = _publish(client, driver, frm="RouteA", to="RouteB", comment="рейс 1")
    ride_b = _publish(client, driver, frm="RouteA", to="RouteB", comment="рейс 2")
    ride_c = _publish(client, driver, frm="RouteC", to="RouteD")
    _book(client, passenger, ride_a["id"])
    _book(client, passenger, ride_b["id"])
    _book(client, passenger, ride_c["id"])

    routes = client.get("/my-routes", headers=passenger["auth"]).json()
    assert routes[0] == {"from_city": "RouteA", "to_city": "RouteB", "count": 2}
    assert {"from_city": "RouteC", "to_city": "RouteD", "count": 1} in routes


def test_chat_photo_upload_accepts_real_image_and_rejects_fake_image(client, user_factory):
    user = user_factory("ChatPhotoUser")
    png = base64.b64encode(b"\x89PNG\r\n\x1a\nimage-bytes").decode()
    ok = client.post("/upload/chat-photo", headers=user["auth"], json={"photo_b64": png, "ext": "png"})
    assert ok.status_code == 200
    assert "/media/chat/" in ok.json()["url"]
    assert ok.json()["url"].endswith(".png")

    fake = base64.b64encode(b"not-a-jpeg").decode()
    bad = client.post("/upload/chat-photo", headers=user["auth"], json={"photo_b64": fake, "ext": "jpg"})
    assert bad.status_code == 400


def test_reverse_geocode_returns_house_address(client, monkeypatch, user_factory):
    """Пин на карте превращается в «улица, дом».

    Без этого в заказ уходило безымянное «Точка на карте»: водитель в списке заказов
    не отличал одну такую точку от другой, а пассажир через месяц не понимал, куда ездил.
    """
    auth = user_factory("ГеоОбратный")["auth"]
    monkeypatch.setattr(settings, "yandex_geocoder_key", "key")
    monkeypatch.setattr("app.routers.discovery.cache_get_json", lambda _key: None)

    saved = {}
    monkeypatch.setattr("app.routers.discovery.cache_set_json",
                        lambda key, value, ttl: saved.update(key=key, value=value, ttl=ttl))

    sent = {}

    def fake_get(url, params, timeout):
        sent.update(params)
        return FakeResponse({
            "response": {"GeoObjectCollection": {"featureMember": [
                {"GeoObject": {"name": "Ленина, 12", "description": "Баймак, Башкортостан"}},
            ]}},
        })

    monkeypatch.setattr(httpx, "get", fake_get)
    body = client.get("/geocode/reverse", headers=auth, params={"lat": 52.5905, "lng": 58.314}).json()

    assert body == {"title": "Ленина, 12"}
    # Яндексу координаты идут «долгота,широта» — обратным порядком. Перепутать легко,
    # а результат будет правдоподобным: адрес найдётся, но в другой точке мира.
    assert sent["geocode"] == "58.314,52.5905"
    assert saved["ttl"] == 86400
    assert saved["key"] == "revgeo:v2:52.5905,58.3140"   # ~11 м: соседние пины делят кеш


def test_reverse_geocode_shares_cache_between_neighbouring_pins(client, monkeypatch, user_factory):
    """Два пина в нескольких метрах друг от друга — ОДИН платный запрос, а не два.

    Каждый промах кеша стоит 0,39 ₽ (тариф геокодера Яндекса). Ключ округлён до 4 знаков
    (~11 метров): человек, который подвинул точку на пару шагов, и его сосед по подъезду
    попадают в одну запись кеша. Раньше округляли до ~1 метра, и почти каждый новый пин
    был новым платным вызовом.
    """
    auth = user_factory("ГеоСосед")["auth"]
    monkeypatch.setattr(settings, "yandex_geocoder_key", "key")

    store: dict = {}
    monkeypatch.setattr("app.routers.discovery.cache_get_json", store.get)
    monkeypatch.setattr("app.routers.discovery.cache_set_json",
                        lambda key, value, ttl: store.__setitem__(key, value))

    calls = []

    def fake_get(url, params, timeout):
        calls.append(params)
        return FakeResponse({
            "response": {"GeoObjectCollection": {"featureMember": [
                {"GeoObject": {"name": "Ленина, 12", "description": "Баймак, Башкортостан"}},
            ]}},
        })

    monkeypatch.setattr(httpx, "get", fake_get)
    first = client.get("/geocode/reverse", headers=auth,
                       params={"lat": 52.59050, "lng": 58.31400}).json()
    # Сдвиг ~5 метров — в масштабе дома это та же дверь.
    second = client.get("/geocode/reverse", headers=auth,
                        params={"lat": 52.59054, "lng": 58.31404}).json()

    assert first == second == {"title": "Ленина, 12"}
    assert len(calls) == 1, f"соседние пины сходили к Яндексу {len(calls)} раза вместо одного"
    assert list(store) == ["revgeo:v2:52.5905,58.3140"]


def test_reverse_geocode_survives_network_failure(client, monkeypatch, user_factory):
    """Сеть отвалилась — отвечаем пустым, а не пятисотим и не кешируем ошибку.

    Пустой ответ клиент показывает как прежнее «Точка на карте»: координаты у водителя
    есть, заказ из-за адреса ломать нельзя. В деревне связь пропадает, а ехать надо сейчас.
    """
    auth = user_factory("ГеоСбой")["auth"]
    monkeypatch.setattr(settings, "yandex_geocoder_key", "key")
    monkeypatch.setattr("app.routers.discovery.cache_get_json", lambda _key: None)

    written = []
    monkeypatch.setattr("app.routers.discovery.cache_set_json",
                        lambda *a, **k: written.append(a))
    monkeypatch.setattr(httpx, "get",
                        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("network")))

    r = client.get("/geocode/reverse", headers=auth, params={"lat": 52.59, "lng": 58.31})
    assert r.status_code == 200 and r.json() == {"title": ""}
    assert written == [], "ошибку сети кешировать нельзя — в следующий раз надо попробовать снова"


def test_reverse_geocode_rejects_impossible_coordinates(client, monkeypatch, user_factory):
    """Координаты вне глобуса — не запрос, а мусор. Платный вызов на них не тратим."""
    auth = user_factory("ГеоМусор")["auth"]
    monkeypatch.setattr(settings, "yandex_geocoder_key", "key")
    called = []
    monkeypatch.setattr(httpx, "get", lambda *_a, **_k: called.append(1))

    assert client.get("/geocode/reverse", headers=auth,
                      params={"lat": 999, "lng": 0}).json() == {"title": ""}
    assert client.get("/geocode/reverse", headers=auth,
                      params={"lat": 0, "lng": -900}).json() == {"title": ""}
    assert called == [], "до Яндекса такие координаты доходить не должны"
