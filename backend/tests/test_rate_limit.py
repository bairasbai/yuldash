"""Глобальный rate limit (Фаза 1.4): общий бюджет на IP, строгий на чувствительные
ручки, 429 с телом и Retry-After, освобождение health/вебхуков, работа без Redis.

Лимитер выключен глобально в conftest (RATE_LIMIT_ENABLED=false) — каждый тест
включает его локально через фикстуру и берёт УНИКАЛЬНЫЙ X-Real-IP, чтобы счётчики
не пересекались между тестами (middleware держит окна по IP в одном инстансе)."""
import pytest


@pytest.fixture
def rl_settings():
    """Правит настройки лимитера на время теста и откатывает после."""
    from app.config import settings
    keys = ("rate_limit_enabled", "rate_limit_per_min", "rate_limit_auth_per_min",
            "rate_limit_estimate_per_min", "rate_limit_estimate_per_user_per_min")
    saved = {k: getattr(settings, k) for k in keys}
    yield settings
    for k, v in saved.items():
        setattr(settings, k, v)


def test_general_limit_returns_429_with_retry_after(client, rl_settings):
    """Превышение общего лимита на IP → 429 с телом и заголовком Retry-After."""
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 3
    rl_settings.rate_limit_auth_per_min = 10_000   # не мешаем строгим бюджетом
    ip = {"X-Real-IP": "203.0.113.10"}

    codes = [client.get("/rides", headers=ip).status_code for _ in range(6)]
    assert codes[0] != 429, codes          # под лимитом — проходит
    assert 429 in codes, codes             # после порога — отбой

    r = client.get("/rides", headers=ip)
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1        # подсказка «когда повторить»
    body = r.json()
    assert body["detail"]                            # понятное тело
    assert body["retry_after"] >= 1


def test_under_limit_all_ok(client, rl_settings):
    """Под лимитом ни один запрос не режется."""
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 50
    rl_settings.rate_limit_auth_per_min = 50
    ip = {"X-Real-IP": "203.0.113.11"}

    codes = [client.get("/rides", headers=ip).status_code for _ in range(5)]
    assert all(c != 429 for c in codes), codes


def test_strict_budget_tighter_than_general(client, rl_settings):
    """Чувствительная ручка (/auth/*) режется своим строгим бюджетом,
    даже когда общий бюджет ещё далёк."""
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 10_000        # общий заведомо не мешает
    rl_settings.rate_limit_auth_per_min = 3
    ip = {"X-Real-IP": "203.0.113.12"}

    codes = [client.post("/auth/vk-callback", headers=ip).status_code for _ in range(6)]
    assert codes[0] != 429, codes
    assert 429 in codes, codes


def test_health_not_hard_limited(client, rl_settings):
    """/health — проба мониторинга, освобождена от жёсткого лимита даже при лимите 1."""
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 1
    rl_settings.rate_limit_auth_per_min = 1
    ip = {"X-Real-IP": "203.0.113.13"}

    codes = [client.get("/health", headers=ip).status_code for _ in range(10)]
    assert all(c == 200 for c in codes), codes      # ни одного 429


def test_webhook_not_hard_limited(client, rl_settings):
    """Вебхук Telegram освобождён от лимита — иначе активного бота резало бы 429.

    Адрес вебхука — «/telegram/webhook» (routers/auth.py). Раньше и код, и этот тест ходили
    на «/auth/telegram/webhook», которого в приложении нет: тест проверял исключение на
    несуществующем маршруте и потому был зелёным, пока настоящий вебхук считался обычным
    трафиком (аудит 2026-08-08). Отсюда первая проверка: маршрут вообще существует.
    """
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 1
    rl_settings.rate_limit_auth_per_min = 1
    ip = {"X-Real-IP": "203.0.113.14"}

    codes = [client.post("/telegram/webhook", json={}, headers=ip).status_code for _ in range(10)]
    assert 404 not in codes, codes      # проверяем НАСТОЯЩИЙ маршрут, а не опечатку
    assert 429 not in codes, codes


def test_estimate_has_its_own_tight_budget(client, rl_settings, user_factory):
    """Оценка цены режется своим бюджетом, пока общий ещё далёк.

    Почему отдельный: за каждым /instant/estimate может стоять платный запрос в Yandex
    Routing и Weather, а кэш обходится чуть сдвинутыми координатами — один клиент с одного
    IP превращался в усилитель расхода платного API (аудит 2026-08-03).
    """
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 10_000        # общий заведомо не мешает
    rl_settings.rate_limit_auth_per_min = 10_000   # строгий тоже
    rl_settings.rate_limit_estimate_per_min = 3
    rl_settings.rate_limit_estimate_per_user_per_min = 10_000   # проверяем именно IP-бюджет
    u = user_factory("ОценщикЦены")
    ip = {"X-Real-IP": "203.0.113.20", **u["auth"]}
    body = {"from_lat": 54.73, "from_lng": 55.95, "to_lat": 53.63, "to_lng": 55.95}

    codes = [client.post("/instant/estimate", json=body, headers=ip).status_code for _ in range(6)]
    assert codes[0] != 429, codes
    assert 429 in codes, codes

    # Обычная ручка с того же IP при этом работает — режем только дорогую.
    assert client.get("/rides", headers=ip).status_code != 429


def test_courier_estimate_is_limited_too(client, rl_settings, user_factory):
    """У курьерской оценки тот же бюджет — она стоит рядом в клиенте и в лимитере."""
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 10_000
    rl_settings.rate_limit_auth_per_min = 10_000
    rl_settings.rate_limit_estimate_per_min = 3
    rl_settings.rate_limit_estimate_per_user_per_min = 10_000
    u = user_factory("ОценщикДоставки")
    ip = {"X-Real-IP": "203.0.113.21", **u["auth"]}
    q = "?from_lat=54.73&from_lng=55.95&to_lat=53.63&to_lng=55.95"

    codes = [client.get(f"/courier/estimate{q}", headers=ip).status_code for _ in range(6)]
    assert 429 in codes, codes


def test_estimate_limited_per_user_even_when_ip_changes(client, rl_settings, user_factory):
    """Смена IP через прокси не помогает: у аккаунта свой потолок.

    IP — расходник, аккаунт — нет. Без персонального бюджета один пользователь с пулом прокси
    спокойно качал бы нам счёт за платный внешний API.
    """
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 10_000
    rl_settings.rate_limit_auth_per_min = 10_000
    rl_settings.rate_limit_estimate_per_min = 10_000     # IP-бюджет заведомо не мешает
    rl_settings.rate_limit_estimate_per_user_per_min = 3
    u = user_factory("ОценщикСПрокси")
    body = {"from_lat": 54.73, "from_lng": 55.95, "to_lat": 53.63, "to_lng": 55.95}

    codes = []
    for i in range(6):                                    # каждый запрос — с нового IP
        headers = {"X-Real-IP": f"198.51.100.{i}", **u["auth"]}
        codes.append(client.post("/instant/estimate", json=body, headers=headers).status_code)
    assert 429 in codes, codes
    # Отказ — понятный и на двух языках (это видит живой человек, а не бот).
    last = client.post("/instant/estimate", json=body,
                       headers={"X-Real-IP": "198.51.100.200", **u["auth"]})
    assert last.status_code == 429
    detail = last.json()["detail"]
    assert detail["ru"] and detail["ba"] and detail["ru"] != detail["ba"]


def test_works_without_redis(client, rl_settings):
    """Без Redis (тестовое окружение) лимитер работает in-memory и не роняет запрос."""
    assert not rl_settings.redis_url          # окружение без Redis
    rl_settings.rate_limit_enabled = True
    rl_settings.rate_limit_per_min = 5
    rl_settings.rate_limit_auth_per_min = 5
    ip = {"X-Real-IP": "203.0.113.15"}

    r = client.get("/rides", headers=ip)
    assert r.status_code != 500               # не падает, отвечает нормально


@pytest.fixture
def local_ip_policy(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from starlette.requests import Request
    from starlette.responses import Response

    from app import middleware

    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(middleware, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(middleware, "_LOCAL_IP_KEYS_PER_BUCKET", 2)
    monkeypatch.setattr(middleware.settings, "rate_limit_enabled", True)
    monkeypatch.setattr(middleware.settings, "redis_url", "")
    monkeypatch.setattr(middleware.settings, "rate_limit_per_min", 2)
    monkeypatch.setattr(middleware.settings, "rate_limit_sos_per_min", 1)

    async def reply(_request):
        return Response(status_code=200)

    policy = middleware.RateLimitMiddleware(reply)

    def send(ip, path="/rides"):
        request = Request({"type": "http", "path": path, "headers": [], "client": (ip, 1)})
        return asyncio.run(policy.dispatch(request, reply))

    return policy, clock, send


def test_local_ip_capacity_preserves_active_windows(local_ip_policy):
    policy, clock, send = local_ip_policy
    first, second, new = "192.0.2.1", "192.0.2.2", "192.0.2.3"
    assert send(first).status_code == 200
    clock.now = 101
    assert send(second).status_code == 200
    clock.now = 102
    assert send(first).status_code == 200
    clock.now = 130
    blocked = send(new)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "31"  # Последняя отметка второго IP + 60 - 130.
    assert list(policy._hits) == [second, first]
    assert send(first).status_code == 429

    clock.now = 161.5
    assert send(new).status_code == 200
    assert list(policy._hits) == [first, new]
    assert send(first).status_code == 200
    assert list(policy._hits[first]) == [102, 161.5]


def test_sos_local_overflow_is_independent_and_keeps_active_budget(local_ip_policy):
    policy, clock, send = local_ip_policy
    first, second, new = "192.0.2.1", "192.0.2.2", "192.0.2.3"
    assert send(first).status_code == send(second).status_code == 200
    assert send(first, "/sos").status_code == send(second, "/sos").status_code == 200

    clock.now = 101
    assert send(new).status_code == 429
    assert send(new, "/api/v1/sos").status_code == 200
    assert send(first, "/sos").status_code == 429
    assert list(policy._hits_sos) == [first, second]

    clock.now = 160.5
    blocked = send(new, "/sos")
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "1"
    assert not policy._hits_sos  # Именованные окна прошли, резерв ещё активен.

    clock.now = 161.5
    assert send(new, "/sos").status_code == 200
    assert list(policy._hits_sos) == [new]
    assert not policy._sos_overflow


@pytest.fixture
def local_user_policy(monkeypatch):
    from types import SimpleNamespace

    from app import middleware

    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(middleware, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(middleware, "_LOCAL_USER_KEYS_PER_BUCKET", 2)
    monkeypatch.setattr(middleware, "_user_hits", {})
    monkeypatch.setattr(middleware.settings, "rate_limit_enabled", True)
    return middleware, clock


def test_user_capacity_expires_only_whole_windows_per_bucket(local_user_policy):
    middleware, clock = local_user_policy
    over = middleware.user_over_limit

    assert not over("geocode", 1, 2)
    assert not over("ad_event", 1, 2, window_sec=3600)
    assert not over("ad_event", 2, 2, window_sec=3600)
    clock.now = 101
    assert not over("geocode", 2, 2)
    clock.now = 102
    assert not over("geocode", 1, 2)  # Уже допущенный пользователь продолжает работу.
    assert over("geocode", 3, 2)
    assert over("geocode", 1, 2)
    assert not over("chat_media_upload", 3, 2)

    clock.now = 161
    assert over("geocode", 3, 2)  # У второго пользователя ещё действует отметка на границе.
    clock.now = 161.5
    assert not over("geocode", 3, 2)
    assert not over("geocode", 1, 2)  # Первая отметка истекла, вторая ещё действует.
    assert over("geocode", 1, 2)
    assert over("ad_event", 3, 2, window_sec=3600)

    clock.now = 3700.5
    assert not over("ad_event", 3, 2, window_sec=3600)


def test_user_disabled_and_mismatched_window_preserve_budget(local_user_policy):
    middleware, clock = local_user_policy
    over = middleware.user_over_limit

    middleware.settings.rate_limit_enabled = False
    assert not over("ad_event", 1, 1)
    middleware.settings.rate_limit_enabled = True
    assert not over("ad_event", 1, 0)
    assert not over("ad_event", 1, 1, window_sec=3600)

    clock.now = 161
    assert over("ad_event", 1, 1)
    assert over("ad_event", 1, 1, window_sec=3600)
    assert not over("ad_event", 2, 1, window_sec=3600)

    clock.now = 3761
    assert over("ad_event", 1, 1)  # Последняя часовая отметка ещё действует.
    clock.now = 3761.5
    assert not over("ad_event", 1, 1)
    assert over("ad_event", 1, 1, window_sec=3600)


def test_redis_initialization_diagnostic_stays_private(rl_settings, monkeypatch, caplog):
    from redis import asyncio as aioredis

    from app.middleware import RateLimitMiddleware

    def fail(_url, **_kwargs):
        raise ValueError("synthetic private initialization detail")

    middleware = RateLimitMiddleware(lambda *_: None)
    monkeypatch.setattr(rl_settings, "redis_url", "redis://127.0.0.1:0")
    monkeypatch.setattr(aioredis, "from_url", fail)

    assert middleware._get_redis() is None
    assert "[RATELIMIT] redis init failed, fallback in-memory" in caplog.messages
    assert "synthetic private initialization detail" not in caplog.text


@pytest.mark.parametrize("redis_fails", [False, True])
def test_sos_handler_runs_once_on_application_error(monkeypatch, rl_settings, caplog, redis_fails):
    import asyncio

    from starlette.requests import Request

    from app.middleware import RateLimitMiddleware

    class RedisStub:
        def __init__(self):
            self.closed = False
            self.keys = []

        async def eval(self, _script, _key_count, key, *_args):
            self.keys.append(key)
            if redis_fails:
                raise ConnectionError("test Redis outage")
            return 1, 60

        async def aclose(self):
            self.closed = True

    seen = []

    async def handler(request):
        seen.append(request)
        raise RuntimeError("test handler error")

    redis = RedisStub()
    middleware = RateLimitMiddleware(handler)
    middleware._redis = redis
    monkeypatch.setattr(rl_settings, "redis_url", "")
    monkeypatch.setattr(rl_settings, "rate_limit_sos_per_min", 1)
    rl_settings.rate_limit_enabled = True
    request = Request({"type": "http", "path": "/sos", "headers": [], "client": ("127.0.0.1", 9000)})

    with pytest.raises(RuntimeError, match="test handler error"):
        asyncio.run(middleware.dispatch(request, handler))
    assert redis.keys == ["rl:sos:127.0.0.1"]
    assert seen == [request]
    assert redis.closed is redis_fails

    if redis_fails:
        assert middleware._redis is None
        assert "[RATELIMIT] redis error, fallback in-memory" in caplog.messages
        assert "test Redis outage" not in caplog.text
        assert len(middleware._hits_sos["127.0.0.1"]) == 1
        blocked = asyncio.run(middleware.dispatch(request, handler))
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) >= 1
        assert seen == [request]
        assert redis.keys == ["rl:sos:127.0.0.1"]
    else:
        assert middleware._redis is redis
        assert not middleware._hits_sos
