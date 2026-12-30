"""Авто-подбор водителя для заявок «за пожилого» — крайние случаи.

Что это. Обычную заявку пассажир закрывает сам: видит отклики водителей и выбирает.
Но заявку, созданную по телефону за человека без смартфона, выбрать некому. Раньше это
делал Александр руками в Telegram, теперь система берёт лучший отклик сама.

Здесь проверено то, что обычными сценариями не задевается: выключенный подбор, сухой
прогон (посмотреть, что было бы, ничего не меняя), и главное — что сбой на ОДНОЙ заявке
не останавливает проход. Иначе одна закрывшаяся в последний момент заявка оставила бы
без машины всех остальных бабушек в очереди.
"""
from __future__ import annotations

import pytest
from sqlmodel import Session

from app import automatch
from app.config import settings
from app.db import engine
from app.models import RequestResponse, RideRequest
from app.timeutil import utcnow


@pytest.fixture
def matching_on(monkeypatch):
    monkeypatch.setattr(settings, "automatch_enabled", True, raising=False)
    monkeypatch.setattr(settings, "automatch_grace_sec", 0, raising=False)
    yield


def _ripe_request(session: Session, passenger_id: int, driver_id: int) -> tuple[int, int]:
    """Заявка пассажира без приложения + отклик водителя, готовые к подбору."""
    req = RideRequest(
        passenger_id=passenger_id, from_city="Сибай", to_city="Уфа",
        depart_at=utcnow(), seats=1, status="active",
    )
    session.add(req)
    session.commit()
    session.refresh(req)
    resp = RequestResponse(
        request_id=req.id, driver_id=driver_id, price=500, status="offered",
        created_at=utcnow(),
    )
    session.add(resp)
    session.commit()
    session.refresh(resp)
    return req.id, resp.id


def test_выключенный_подбор_ничего_не_трогает(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "automatch_enabled", False, raising=False)
    with Session(engine) as s:
        assert automatch.automatch_once(s) == []


def test_сухой_прогон_показывает_но_не_меняет(client, user_factory, matching_on):
    from app.models import UserRole
    passenger = user_factory(role=UserRole.passenger)
    driver = user_factory(role=UserRole.driver)
    with Session(engine) as s:
        req_id, resp_id = _ripe_request(s, passenger["id"], driver["id"])
        matched = automatch.automatch_once(s, dry_run=True)
        assert (req_id, resp_id) in matched, "сухой прогон обязан показать, кого бы выбрал"
    with Session(engine) as s:
        assert s.get(RideRequest, req_id).status == "active", "сухой прогон не имеет права менять заявку"


def test_сбой_на_одной_заявке_не_останавливает_проход(client, user_factory, matching_on, monkeypatch):
    from app.models import UserRole
    from app.routers import requests as req_router

    passengers = [user_factory(role=UserRole.passenger) for _ in range(2)]
    driver = user_factory(role=UserRole.driver)
    with Session(engine) as s:
        expected = {_ripe_request(s, passenger["id"], driver["id"]) for passenger in passengers}
    attempted = []

    def accept_or_fail(_session, response):
        pair = (response.request_id, response.id)
        if pair not in expected:
            return
        attempted.append(pair)
        # Очерёдность не задана. Задаём сбой первой из двух заявок этого теста.
        if len(attempted) == 1:
            raise RuntimeError("заявку уже закрыли")

    monkeypatch.setattr(req_router, "accept_request_response", accept_or_fail)
    monkeypatch.setattr(automatch, "notify_admin_telegram", lambda _message: None)

    with Session(engine) as s:
        matched = [pair for pair in automatch.automatch_once(s) if pair in expected]

    assert sorted(attempted) == sorted(expected)
    assert matched == attempted[1:]


def test_automatch_waits_for_named_request_owner_without_creating_booking(client, user_factory, matching_on, monkeypatch):
    from app.models import Booking, UserRole
    from sqlmodel import select

    passenger = user_factory()
    driver = user_factory(role=UserRole.driver)
    announced = []
    monkeypatch.setattr(automatch, "notify_admin_telegram", announced.append)
    with Session(engine) as s:
        request_id, response_id = _ripe_request(s, passenger["id"], driver["id"])
        request = s.get(RideRequest, request_id)
        request.traveler_origin = "other"
        request.for_relative_name = "Тест Пассажир"
        s.commit()

        assert (request_id, response_id) not in automatch.automatch_once(s, dry_run=True)
        s.refresh(request)
        response = s.get(RequestResponse, response_id)
        assert response.traveler_owner_waiting is None
        assert (request_id, response_id) not in automatch.automatch_once(s)
        s.refresh(response)
        pending_version = response.traveler_owner_waiting
        assert pending_version and response.status == "offered" and response.booking_id is None
        assert (request_id, response_id) not in automatch.automatch_once(s)
        s.refresh(request)
        s.refresh(response)
        assert request.status == "active" and response.traveler_owner_waiting == pending_version
        assert s.exec(select(Booking).where(Booking.passenger_id == passenger["id"])).first() is None
    assert not any(f"заявке #{request_id}" in text for text in announced)


def test_заявка_без_откликов_пропускается(client, user_factory, matching_on):
    from app.models import UserRole
    passenger = user_factory(role=UserRole.passenger)
    with Session(engine) as s:
        req = RideRequest(
            passenger_id=passenger["id"], from_city="Баймак", to_city="Сибай",
            depart_at=utcnow(), seats=1, status="active",
        )
        s.add(req)
        s.commit()
        s.refresh(req)
        assert all(r[0] != req.id for r in automatch.automatch_once(s, dry_run=True))


def test_пассажиру_с_приложением_подбор_не_нужен(client, user_factory, matching_on):
    from app.models import DeviceToken, UserRole
    passenger = user_factory(role=UserRole.passenger)
    driver = user_factory(role=UserRole.driver)
    with Session(engine) as s:
        s.add(DeviceToken(user_id=passenger["id"], token="fcm-token-test", platform="android"))
        s.commit()
        req_id, _ = _ripe_request(s, passenger["id"], driver["id"])
        # У человека есть приложение — он выбирает водителя сам, вмешиваться нельзя.
        assert all(r[0] != req_id for r in automatch.automatch_once(s, dry_run=True))


def test_свежий_отклик_ждёт_паузу(client, user_factory, monkeypatch):
    """Пауза нужна, чтобы выбрать лучшего водителя, а не первого нажавшего."""
    from app.models import UserRole
    monkeypatch.setattr(settings, "automatch_enabled", True, raising=False)
    monkeypatch.setattr(settings, "automatch_grace_sec", 600, raising=False)
    passenger = user_factory(role=UserRole.passenger)
    driver = user_factory(role=UserRole.driver)
    with Session(engine) as s:
        req_id, _ = _ripe_request(s, passenger["id"], driver["id"])
        assert all(r[0] != req_id for r in automatch.automatch_once(s, dry_run=True))


def test_запуск_из_командной_строки_не_падает(monkeypatch, capsys):
    """`python -m app.automatch --dry-run` — то, что реально крутится по таймеру на сервере."""
    monkeypatch.setattr(automatch.sys, "argv", ["automatch", "--dry-run"], raising=False)
    monkeypatch.setattr(settings, "automatch_enabled", False, raising=False)
    automatch.main()
    out = capsys.readouterr().out
    assert "выключено" in out, "при выключенном подборе запуск обязан честно об этом сказать"


def test_запуск_с_включённым_подбором_печатает_итог(monkeypatch, capsys, client):
    monkeypatch.setattr(automatch.sys, "argv", ["automatch", "--dry-run"], raising=False)
    monkeypatch.setattr(settings, "automatch_enabled", True, raising=False)
    automatch.main()
    out = capsys.readouterr().out
    assert "Итог" in out
