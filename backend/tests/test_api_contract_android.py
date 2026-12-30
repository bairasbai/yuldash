"""Контракт «приложение ↔ сервер»: адреса и известные HTTP-методы Android есть на бэкенде.

Зачем этот тест существует.

Клиент и сервер живут в одном репозитории, но собираются раздельно: Kotlin ничего не знает
про FastAPI. Если ручку на сервере переименовали (`/parcels/{id}/release` → `/parcels/{id}/handover`),
а в приложении строку забыли поправить — **всё соберётся и все тесты позеленеют**. Пользователь
узнает об этом первым: кнопка молча вернёт 404. Живой пример класса ошибки: приложение уже
однажды показывало «Заявок пока нет» вместо «сервер недоступен».

Тест читает `ApiClient.kt` и сверяет вызовы с маршрутами FastAPI. Для литеральных
HTTP-вызовов сравниваются метод и путь, для динамически собранных — известный путь.
WebSocket-пути читаются из Android-файлов сокетов и сверяются отдельно. Kotlin `/rides/$id` и FastAPI `/rides/{ride_id}` нормализуются одинаково.

Если Android-исходников рядом нет (бэкенд выкачен отдельно) — тест пропускается, а не падает.
"""
from __future__ import annotations

import pathlib
import re
from collections.abc import Iterable
from typing import NamedTuple

import pytest
from starlette.routing import Route, WebSocketRoute

# backend/tests/test_api_contract_android.py → корень репозитория на два уровня выше backend/
_REPO = pathlib.Path(__file__).resolve().parents[2]
_API_CLIENT = _REPO / "android" / "app" / "src" / "main" / "java" / "com" / "yuldash" / "app" / "data" / "ApiClient.kt"

# Адреса, которых на бэкенде нет намеренно (внешние сервисы, заглушки).
_ALLOWED_MISSING: set[str] = set()


def _normalize(path: str) -> str:
    """`/rides/$id` и `/rides/{ride_id}` → `/rides/{}` — сравниваем форму, а не имена переменных."""
    path = path.split("?", 1)[0].rstrip("/")
    path = re.sub(r"\$\{[^}]*\}", "{}", path)   # ${bookingId}
    path = re.sub(r"\$[A-Za-z_]\w*", "{}", path)  # $id
    path = re.sub(r"\{[^}]*\}", "{}", path)      # {ride_id} со стороны FastAPI
    # Хвост запроса, приклеенный к последнему сегменту: в Kotlin строку строят как
    # "/driver/rides$q", где $q — это "?limit=10". После замены получается "/driver/rides{}",
    # хотя адрес — "/driver/rides". Отличаем по слэшу: подстановка id всегда идёт после "/".
    path = re.sub(r"(?<=[^/]){}$", "", path)
    return path or "/"


class _AndroidRoutes(NamedTuple):
    http: set[tuple[str, str]]
    path_only: set[str]
    websocket: set[str]


def _kotlin_code(src: str) -> str:
    # Пропускаем комментарии и raw strings, сохраняя обычные строковые аргументы.
    return re.sub(
        r'"""[\s\S]*?"""|("(?:\\.|[^"\\\r\n])*"|\'(?:\\.|[^\'\\\r\n])*\')|/\*[\s\S]*?\*/|//[^\r\n]*',
        lambda match: match.group(1) or " ",
        src,
    )

def _android_routes(src: str, socket_sources: Iterable[str] = ()) -> _AndroidRoutes:
    src = _kotlin_code(src)
    http: set[tuple[str, str]] = set()
    path_only = {
        _normalize(m[1]) for m in re.finditer(r'\bval\s+path\s*=\s*"(/[^"\r\n]*)"', src)
    }
    # call(method, ...) прокидывает метод вызывающего без изменений. Если метода нет
    # в самом вызове либо путь дополняется выражением, сверяем только его известную часть.
    for match in re.finditer(r'\bcall\(\s*(?:"([A-Z]+)"|[A-Za-z_]\w*)\s*,\s*"(/[^"\r\n]*)"', src):
        method, path = match.groups()
        if method and re.match(r"\s*[,)]", src[match.end():]):
            http.add((method, _normalize(path)))
        else:
            path_only.add(_normalize(path))

    # callMultipart(path, ...) не принимает метод: в реализации requestMethod = "POST".
    for match in re.finditer(r'\bcallMultipart\(\s*"(/[^"\r\n]*)"', src):
        path = _normalize(match[1])
        if re.match(r"\s*[,)]", src[match.end():]):
            http.add(("POST", path))
        else:
            path_only.add(path)
    # Пути бывают отдельными аргументами и суффиксами Kotlin-шаблона с wsBase().
    ws_path = re.compile(r'(?:"|\$\{(?:ApiClient\.)?wsBase\(\)\})(/ws/[^"\\\s]+)"')
    websocket = {
        _normalize(path) for socket in socket_sources for path in ws_path.findall(_kotlin_code(socket))
    }
    return _AndroidRoutes(http, path_only, websocket)


def _walk_routes(routes, prefix: str = ""):
    """Обходит маршруты FastAPI вглубь.

    С версии 0.135 `include_router` не копирует маршруты сразу, а кладёт в `app.routes`
    обёртку `_IncludedRouter` — у неё нет своего `path`. Поэтому идём внутрь и по дороге
    накапливаем префикс (у нас каждый роутер подключён дважды: на корень и под `/api/v1`).
    """
    for r in routes:
        path = getattr(r, "path", None)
        if path:
            yield _normalize(prefix + path), r
        original = getattr(r, "original_router", None)
        if original is not None:
            ctx = getattr(r, "include_context", None)
            yield from _walk_routes(original.routes, prefix + (getattr(ctx, "prefix", "") or ""))


def _missing_routes(android: _AndroidRoutes, routes) -> list[str]:
    http: set[tuple[str, str]] = set()
    websocket: set[str] = set()
    for path, route in _walk_routes(routes):
        if isinstance(route, WebSocketRoute):
            websocket.add(path)
        else:
            http.update((method, path) for method in (getattr(route, "methods", None) or ()))
    http_paths = {path for _, path in http}
    return sorted(
        [f"{method} {path}" for method, path in android.http - http if path not in _ALLOWED_MISSING]
        + [f"HTTP {path} (метод не определён)" for path in android.path_only - http_paths - _ALLOWED_MISSING]
        + [f"WS {path}" for path in android.websocket - websocket - _ALLOWED_MISSING]
    )


requires_android = pytest.mark.skipif(
    not _API_CLIENT.exists(),
    reason="Android-исходников рядом нет — контракт проверять не по чему",
)


def _read_android_routes() -> _AndroidRoutes:
    sources = (path.read_text(encoding="utf-8") for path in sorted(_API_CLIENT.parent.glob("*Socket.kt")))
    return _android_routes(_API_CLIENT.read_text(encoding="utf-8"), sources)


@requires_android
def test_каждый_адрес_из_приложения_есть_на_сервере():
    """Проверяем наличие ручки и известного метода в зарегистрированных маршрутах."""
    from app.main import app

    missing = _missing_routes(_read_android_routes(), app.routes)
    assert not missing, (
        "Вызовы Android без подходящего маршрута сервера:\n  "
        + "\n  ".join(missing)
    )


@requires_android
def test_разбор_адресов_вообще_работает():
    """Страховка от «зелено, потому что ничего не нашли»: если регулярка перестанет
    цеплять вызовы, первый тест позеленеет на пустом множестве и мы этого не заметим."""
    android = _read_android_routes()
    paths = {path for _, path in android.http} | android.path_only
    assert len(paths) > 150, f"Из ApiClient.kt вынули всего {len(paths)} адресов — разбор сломался"
    known_sockets = {
        "/ws/bookings/{}",
        "/ws/instant/{}/chat",
        "/ws/instant/{}/location",
        "/ws/map",
        "/ws/parcel/{}/chat",
        "/ws/parcel/{}/location",
        "/ws/trip/{}/location",
    }
    assert not (known_sockets - android.websocket), sorted(known_sockets - android.websocket)


def test_нормализация_приводит_подстановки_к_одному_виду():
    assert _normalize("/rides/$id") == "/rides/{}"
    assert _normalize("/bookings/${bookingId}/confirm") == "/bookings/{}/confirm"
    assert _normalize("/rides/{ride_id}") == "/rides/{}"
    assert _normalize("/coupons?city=%D0%A3%D1%84%D0%B0") == "/coupons"


def test_совпадение_пути_не_заменяет_метод_или_транспорт():
    async def handler(_request):
        pass

    android = _android_routes("""
        call("GET", "/same")
        call("POST", "/same")
        callMultipart("/upload?kind=photo", data)
        call(method, "/with-dynamic-method")
        call("GET", "/with-dynamic-path" + query)
        val path = "/with-dynamic-path" + query
        call("GET", "/ws/only-ws")
        // call("DELETE", "/ignored")
    """, (
        'val url = "${ApiClient.wsBase()}/ws/only-http"',
        'val url = "${ApiClient.wsBase()}${path ?: "/ws/only-ws"}"',
        '// val unused = "/ws/ignored"',
    ))
    routes = [
        Route("/same", handler, methods=["GET"]),
        Route("/upload", handler, methods=["GET"]),
        Route("/with-dynamic-method", handler, methods=["PUT"]),
        Route("/with-dynamic-path", handler, methods=["GET"]),
        Route("/ws/only-http", handler, methods=["GET"]),
        WebSocketRoute("/ws/only-ws", handler),
    ]
    assert _missing_routes(android, routes) == [
        "GET /ws/only-ws",
        "POST /same",
        "POST /upload",
        "WS /ws/only-http",
    ]
