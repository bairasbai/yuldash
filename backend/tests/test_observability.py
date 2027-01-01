"""Тесты наблюдаемости: /health компоненты, /health/ready гейт,
Sentry no-op без DSN, алерт при всплеске 5xx."""
import logging

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import app.routers.health as health_mod
from app import services
from app.observability import init_sentry, sentry_enabled


# ----------------------------- /health -----------------------------
def test_health_reports_components(client):
    body = client.get("/health").json()
    # Совместимость со старым парсингом (monitor.sh / старые тесты).
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    # Новые поля компонентов.
    assert body["redis"] in ("ok", "fail", "off")
    assert body["fcm"] in ("configured", "not")
    assert body["components"]["db"] == "ok"
    assert set(body["components"]) == {"db", "redis", "fcm"}


def test_health_redis_off_by_default(client):
    # В тестах REDIS_URL не задан → компонент помечен 'off', проба не падает.
    assert client.get("/health").json()["redis"] == "off"


# --------------------------- /health/ready ---------------------------
def test_ready_ok_when_db_up(client):
    r = client.get("/health/ready")
    assert r.status_code == 200
    assert r.json()["ready"] is True


def test_ready_503_when_db_down(client, monkeypatch):
    # Подменяем проверку БД на «упала» → гейт должен вернуть 503 (не пускать трафик).
    monkeypatch.setattr(health_mod, "_check_db", lambda: False)
    r = client.get("/health/ready")
    assert r.status_code == 503
    assert r.json()["ready"] is False


# ----------------------------- Sentry -----------------------------
def test_sentry_noop_without_dsn(client):
    # Без SENTRY_DSN init — полный no-op: возвращает False, приложение работает.
    from app.config import settings
    saved = settings.sentry_dsn
    settings.sentry_dsn = ""
    try:
        assert init_sentry() is False
        assert sentry_enabled() is False
        # Приложение живо и отвечает как раньше.
        assert client.get("/health").json()["status"] == "ok"
    finally:
        settings.sentry_dsn = saved


# ------------------- Алерт при всплеске 5xx -------------------
def test_error_alert_fires_once_on_threshold(monkeypatch):
    from app.config import settings
    calls = {"n": 0}
    monkeypatch.setattr(services, "notify_admin_telegram",
                        lambda *a, **k: calls.__setitem__("n", calls["n"] + 1))
    saved_thr = settings.error_alert_threshold
    saved_cd = settings.error_alert_cooldown_sec
    settings.error_alert_threshold = 3
    settings.error_alert_cooldown_sec = 900
    services.reset_error_counter()
    try:
        services.record_server_error("/rides")   # 1 — тихо
        services.record_server_error("/rides")   # 2 — тихо
        assert calls["n"] == 0
        services.record_server_error("/rides")   # 3 — порог → один алерт
        assert calls["n"] == 1
        # Ещё ошибки в пределах cooldown — новых сообщений нет (анти-спам).
        for _ in range(5):
            services.record_server_error("/rides")
        assert calls["n"] == 1
    finally:
        settings.error_alert_threshold = saved_thr
        settings.error_alert_cooldown_sec = saved_cd
        services.reset_error_counter()


def test_error_alert_silent_below_threshold(monkeypatch):
    from app.config import settings
    calls = {"n": 0}
    monkeypatch.setattr(services, "notify_admin_telegram",
                        lambda *a, **k: calls.__setitem__("n", calls["n"] + 1))
    saved_thr = settings.error_alert_threshold
    settings.error_alert_threshold = 10
    services.reset_error_counter()
    try:
        for _ in range(9):
            services.record_server_error("/x")
        assert calls["n"] == 0   # порог не достигнут → тишина
    finally:
        settings.error_alert_threshold = saved_thr
        services.reset_error_counter()


@pytest.mark.parametrize(
    ("status", "route", "prefix", "alerts"),
    [
        (200, "/t/{token}", "registered", 0),
        (404, "<unmatched>", "unmatched", 0),
        (404, "/t/{token}", "registered", 0),
        (503, "/t/{token}", "registered", 1),
        (500, "/t/{token}", "registered", 1),
        (503, "/health/ready", "health", 0),
    ],
)
def test_http_diagnostics_use_the_route_template(caplog, monkeypatch, status, route, prefix, alerts):
    from app import observability
    from app.config import settings
    from app.middleware import AccessLogMiddleware, unhandled_exception_handler

    app = FastAPI()
    app.add_middleware(AccessLogMiddleware)
    app.add_exception_handler(Exception, unhandled_exception_handler)

    @app.get("/t/{token}")
    def registered(token: str):
        if status == 500:
            raise RuntimeError("fixture failure")
        return JSONResponse({}, status_code=status)

    @app.get("/health/ready")
    def readiness():
        return JSONResponse({}, status_code=503)

    received = []
    monkeypatch.setattr(observability, "capture", lambda exc: None)
    monkeypatch.setattr(services, "notify_admin_telegram", lambda text, *args, **kwargs: received.append(text))
    monkeypatch.setattr(settings, "error_alert_threshold", 1)
    monkeypatch.setattr(settings, "error_alert_cooldown_sec", 0)
    private_path = "fixture-private-path"
    private_query = "fixture-private-query"
    request_path = {
        "registered": f"/t/{private_path}",
        "unmatched": f"/not-registered/{private_path}",
        "health": "/health/ready",
    }[prefix]

    services.reset_error_counter()
    try:
        with caplog.at_level(logging.INFO, logger="yuldash"):
            with TestClient(app, raise_server_exceptions=False) as client:
                response = client.get(request_path, params={"note": private_query})

        assert response.status_code == status
        recorded = [
            record.getMessage() for record in caplog.records
            if record.getMessage().startswith(("[REQ]", "[ERR]"))
        ]
        assert len(recorded) == 1
        if status == 500:
            assert recorded[0].startswith(f"[ERR] GET {route}: RuntimeError")
        else:
            assert recorded[0].startswith(f"[REQ] GET {route} -> {status} ")
        assert len(received) == alerts
        if received:
            assert f"Последний путь: {route}." in received[0]
        assert all(private_path not in line and private_query not in line for line in recorded + received)
    finally:
        services.reset_error_counter()
