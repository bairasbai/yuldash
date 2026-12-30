"""Помощь должна приходить как раз тогда, когда телефон замолчал.

Зимний протокол устроен так: через какое-то время после начала пути приложение спрашивает
«ты доехал(а)?». Ответил — тишина. Молчишь полчаса — тем, кому человек сам расшарил поездку,
уходит SMS «позвони, проверь, всё ли хорошо».

Что было не так (аудит 2026-08-08, волна 114). Второй шаг — «полчаса прошло, зовём близких» —
выполнялся, только когда приложение ещё раз спрашивало сервер. А спрашивает оно, пока экран
открыт. Получалось наоборот:

* Зухра едет ночью по трассе Сибай–Уфа. Телефон разрядился (или машина в кювете, или человек
  без сознания) — приложение молчит, и маме не уходит НИЧЕГО. Никогда.
* Зухра доехала, всё хорошо, утром открыла приложение — оно спрашивает сервер, срок вышел,
  и маме улетает тревога «не отметилась, позвони».

То есть сигнал приходил ровно у той, у кого всё в порядке. Проверено пробой: 45 минут молчания
и прогон всех фоновых задач — ноль SMS; один запрос из приложения — SMS уходит.

Теперь шаг эскалации делает ночной робот, а сам зов близких остался один на всех — и для
робота, и для приложения. Тот же приём, что с непринятым SOS (волна 82): то, от чего зависит
безопасность человека, не может зависеть от того, открыт ли у него экран.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlmodel import Session, select

import app.services as svc
from app.db import engine
from app.models import Booking, BookingStatus, Ride, SosEvent, UserRole
from app.timeutil import utcnow

from boarding_helpers import board
from test_api import _ride


@pytest.fixture
def смс(monkeypatch):
    """Ловим SMS, которые уходят близким."""
    поймано: list[tuple[str, str]] = []
    monkeypatch.setattr(svc, "send_text", lambda phone, text: поймано.append((phone, text)))
    import app.routers.safety as safety
    monkeypatch.setattr(safety, "send_text", lambda phone, text: поймано.append((phone, text)))
    return поймано


@pytest.fixture
def зухра_в_пути(client, user_factory, смс):
    """Пассажирка выехала и расшарила поездку маме. Спросили «доехала?» — ответа нет."""
    водитель = user_factory("ЗимаВодитель", role=UserRole.driver)
    зухра = user_factory("ЗимаЗухра")
    контакт = client.post("/trusted-contacts", headers=зухра["auth"],
                          json={"name": "Мама", "phone": "+79990000114"})
    assert контакт.status_code == 200, контакт.text
    выезд = (utcnow() + timedelta(minutes=10)).replace(microsecond=0)
    ride_id = _ride(client, водитель, comment="ночная трасса",
                    depart_at=выезд.isoformat() + "+00:00")
    бронь = client.post("/bookings", headers=зухра["auth"],
                        json={"ride_id": ride_id, "seats": 1})
    assert бронь.status_code == 200, бронь.text
    bid = бронь.json()["id"]
    подтверждение = client.post(f"/bookings/{bid}/confirm", headers=водитель["auth"])
    assert подтверждение.status_code == 200, подтверждение.text
    board(client, водитель, bid, settled=False)
    ссылка = client.post(f"/bookings/{bid}/share", headers=зухра["auth"],
                         json={"contact_id": контакт.json()["id"]})
    assert ссылка.status_code == 200, ссылка.text
    with Session(engine) as s:            # поездка уже выехала
        assert s.get(Booking, bid).status == BookingStatus.onboard
        r = s.get(Ride, ride_id)
        r.depart_at = utcnow() - timedelta(hours=3)
        s.add(r)
        s.commit()
    ответ = client.post(f"/bookings/{bid}/winter-check", headers=зухра["auth"])
    assert ответ.status_code == 200, ответ.text
    assert ответ.json()["state"] == "check_sent", ответ.text
    return зухра, bid


def _прошло_минут(booking_id: int, минут: int) -> None:
    with Session(engine) as s:
        b = s.get(Booking, booking_id)
        b.winter_check_sent_at = utcnow() - timedelta(minutes=минут)
        s.add(b)
        s.commit()


def _ночной_робот(monkeypatch, ожидается: int) -> None:
    from app import taxi_worker

    настоящая_эскалация = taxi_worker.winter_escalate.escalate_silent
    результаты: list[int] = []

    def наблюдать(session):
        результат = настоящая_эскалация(session)
        результаты.append(результат)
        return результат

    with monkeypatch.context() as patch, Session(engine) as session:
        patch.setattr(taxi_worker.winter_escalate, "escalate_silent", наблюдать)
        сводка = taxi_worker.run_once(session)

    assert результаты == [ожидается], "задача воркера должна завершиться ровно один раз"
    assert сводка["winter_escalated"] == ожидается


def _события(пассажир, booking_id):
    with Session(engine) as session:
        return session.exec(select(SosEvent.id).where(
            SosEvent.booking_id == booking_id, SosEvent.user_id == пассажир["id"],
        )).all()


def test_молчащий_телефон_поднимает_тревогу_сам(зухра_в_пути, смс, monkeypatch):
    """Человек больше ничего не нажимает, а воркер вызывает помощь."""
    зухра, bid = зухра_в_пути
    смс.clear()
    assert not _события(зухра, bid)
    _прошло_минут(bid, 45)

    _ночной_робот(monkeypatch, ожидается=1)

    assert len(смс) == 1, смс
    телефон, текст = смс[0]
    assert телефон == "+79990000114"
    assert "не отметил" in текст, текст
    assert len(_события(зухра, bid)) == 1


def test_кто_ответил_доехал_никого_не_тревожит(client, зухра_в_пути, смс, monkeypatch):
    """Ответ о прибытии гасит эскалацию."""
    зухра, bid = зухра_в_пути
    ответ = client.post(f"/bookings/{bid}/winter-check/ok", headers=зухра["auth"])
    assert ответ.status_code == 200, ответ.text
    смс.clear()
    _прошло_минут(bid, 45)

    _ночной_робот(monkeypatch, ожидается=0)

    assert not смс, f"человек отметился, что доехал, а близким ушло SMS: {смс}"
    assert not _события(зухра, bid)


def test_до_срока_никого_не_будим(зухра_в_пути, смс, monkeypatch):
    зухра, bid = зухра_в_пути
    смс.clear()
    _прошло_минут(bid, 10)

    _ночной_робот(monkeypatch, ожидается=0)

    assert not смс, f"тревога ушла раньше срока: {смс}"
    assert not _события(зухра, bid)


def test_близких_зовут_один_раз(зухра_в_пути, смс, monkeypatch):
    """Повторный прогон не создаёт ещё одну тревогу или SMS."""
    зухра, bid = зухра_в_пути
    смс.clear()
    _прошло_минут(bid, 45)
    _ночной_робот(monkeypatch, ожидается=1)
    событие, = _события(зухра, bid)

    _ночной_робот(monkeypatch, ожидается=0)
    _ночной_робот(monkeypatch, ожидается=0)

    assert len(смс) == 1, f"вместо одного зова ушло {len(смс)}: {смс}"
    assert _события(зухра, bid) == [событие]


def test_приложение_и_робот_зовут_одним_кодом():
    """Сторож: два пути к близким разойдутся текстами и правилами, если их станет два.

    Так уже было с чатом, кнопкой «застрял» и показом суммы отмены — поэтому у зимнего
    протокола зов близких намеренно один на ручку и на робота.
    """
    from pathlib import Path

    app_dir = Path(__file__).resolve().parents[1] / "app"
    safety = (app_dir / "routers" / "safety.py").read_text(encoding="utf-8")
    worker = (app_dir / "taxi_worker.py").read_text(encoding="utf-8")
    assert "escalate_now" in safety, (
        "ручка снова зовёт близких сама — значит появилась вторая копия правил эскалации"
    )
    assert "winter_escalate.escalate_silent" in worker, (
        "ночной робот перестал проверять молчащих: помощь снова зависит от того, "
        "открыл ли человек приложение"
    )
