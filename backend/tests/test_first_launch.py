"""Первый запуск: у человека ещё ничего нет — и всё должно работать.

Самый частый первый опыт: человек скачал приложение, вошёл по номеру и открывает вкладки.
Поездок нет, броней нет, заявок нет, уведомлений нет, рейтинга нет. Каждый личный список
обязан ответить «пусто» — спокойно и успешно.

Почему это не мелочь. Ошибка вместо пустого списка на первом же экране читается как
«приложение сломано», и человек уходит навсегда — он ещё ничего не вложил, чтобы разбираться.
А написать список так, что он падает на пустоте, легче всего: разработчик всегда смотрит
на свои данные, у него-то поездки есть.

Тест сам находит личные списки (адреса без номера внутри, требующие входа) и зовёт каждый
от имени человека, у которого нет вообще ничего.
"""
from __future__ import annotations

import pytest
from fastapi import APIRouter, Depends, Query
from fastapi.routing import APIRoute

from app.main import app
from app.models import UserRole
from app.security import current_user, current_user_optional
from test_api import _ride

# Явные ответы для вошедшего новичка без специальных полномочий или заявки.
_FRESH_USER_REFUSALS = {
    "/ads/stats": 403,
    "/courier/available": 403,
    "/courier/earnings": 403,
    "/courier/me": 403,
    "/courier/priority": 403,
    "/driver/bank-recipient": 403,
    "/instant/demand": 403,
    "/taxi/application": 404,
}


def _walk(routes, prefix: str = ""):
    for r in routes:
        path = getattr(r, "path", None)
        if path:
            yield prefix + path, r
        original = getattr(r, "original_router", None)
        if original is not None:
            ctx = getattr(r, "include_context", None)
            yield from _walk(original.routes, prefix + (getattr(ctx, "prefix", "") or ""))


def _dependencies(node):
    yield node
    for dependency in node.dependencies:
        yield from _dependencies(dependency)


def _personal_lists() -> list[str]:
    """Личные GET, которые можно вызвать с одной авторизацией и без иных входных данных."""
    paths: set[str] = set()
    for path, route in _walk(app.routes):
        if not isinstance(route, APIRoute) or "GET" not in route.methods:
            continue
        bare = path.removeprefix("/api/v1")
        if bare.startswith("/admin") or "{" in bare:
            continue
        dependencies = list(_dependencies(route.dependant))
        if not any(node.call is current_user for node in dependencies):
            continue
        if any(
            field.field_info.is_required()
            for node in dependencies
            for field in node.query_params + node.header_params + node.cookie_params + node.body_params
        ):
            continue
        paths.add(bare)
    return sorted(paths)


PERSONAL = _personal_lists()


def test_отбор_личных_экранов_учитывает_дерево_зависимостей(monkeypatch):
    router = APIRouter()
    strict_user = current_user

    def verified_session(user=Depends(strict_user)):
        return user

    def needs_query(value: str = Query(...)):
        return value

    @router.get("/alias")
    def alias(user=Depends(strict_user)):
        return None

    @router.get("/wrapped")
    def wrapped(user=Depends(verified_session)):
        return None

    @router.get("/optional")
    def optional(user=Depends(current_user_optional)):
        return None

    @router.get("/needs-query")
    def required_query(value: str = Query(...), user=Depends(current_user)):
        return None

    @router.get("/needs-nested-query", dependencies=[Depends(needs_query)])
    def nested_query(user=Depends(current_user)):
        return None

    monkeypatch.setattr(app.router, "routes", router.routes)
    assert _personal_lists() == ["/alias", "/wrapped"]


def test_основные_личные_экраны_остались_защищёнными():
    required = {
        "/bookings/mine", "/requests/mine", "/notifications", "/me",
        "/driver/rides", "/driver/status", *_FRESH_USER_REFUSALS,
    }
    missing = required - set(PERSONAL)
    assert not missing, f"Пропали личные GET: {sorted(missing)}"


@pytest.mark.parametrize("path", PERSONAL, ids=lambda p: p)
def test_новичку_личный_экран_не_ломается(client, user_factory, path):
    """Для каждого личного экрана различаем успешный ответ и конкретный отказ."""
    newbie = user_factory("FirstLaunch")
    r = client.get(path, headers=newbie["auth"])
    expected = _FRESH_USER_REFUSALS.get(path, 200)
    assert r.status_code == expected, f"{path}: ожидался {expected}, получен {r.status_code} {r.text[:200]}"


def test_уведомления_пусты_и_профиль_принадлежит_новичку(client, user_factory):
    newbie = user_factory("FirstLaunchMain")
    notifications = client.get("/notifications", headers=newbie["auth"])
    assert notifications.status_code == 200
    assert notifications.json() == {"unread": 0, "items": []}

    profile = client.get("/me", headers=newbie["auth"])
    assert profile.status_code == 200
    assert profile.json()["id"] == newbie["id"]


def test_новичок_водитель_тоже_не_ломается(client, user_factory):
    """Роль водителя без единой поездки и без заявки таксиста — тоже первый запуск."""
    driver = user_factory("FirstLaunchDrv", role=UserRole.driver, taxi_approved=False)
    for path in ("/driver/rides", "/driver/status", "/notifications"):
        r = client.get(path, headers=driver["auth"])
        assert r.status_code == 200, f"{path} у нового водителя: {r.status_code} {r.text[:200]}"


def test_у_новичка_нет_чужих_данных(client, user_factory):
    """Проверяем пустые личные списки при существующих записях другого пассажира."""
    owner = user_factory("FirstLaunchOtherPassenger")
    driver = user_factory("FirstLaunchOtherDriver", role=UserRole.driver)
    ride_id = _ride(client, driver, comment="Проверка первого запуска")
    booking = client.post("/bookings", headers=owner["auth"], json={"ride_id": ride_id, "seats": 1})
    assert booking.status_code == 200, booking.text
    request = client.post("/requests", headers=owner["auth"], json={
        "from_city": "Учалы", "to_city": "Магнитогорск", "seats": 1,
    })
    assert request.status_code == 200, request.text

    newbie = user_factory("FirstLaunchClean")
    for path, created in (("/bookings/mine", booking), ("/requests/mine", request)):
        mine = client.get(path, headers=owner["auth"])
        assert mine.status_code == 200, mine.text
        assert any(item["id"] == created.json()["id"] for item in mine.json())

        new_session = client.get(path, headers=newbie["auth"])
        assert new_session.status_code == 200, new_session.text
        assert new_session.json() == [], f"{path}: ожидался пустой список"
        assert client.get(path).status_code == 401
