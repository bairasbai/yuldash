"""Чат попутки не должен оставаться открытым навсегда.

Такси-чат закрывается на запись после поездки (с окном 48 часов на «забыл вещь»), чат
доставки — тоже. А чат попутки не закрывался никогда: водитель мог писать пассажирке спустя
месяцы после поездки, которая давно закончилась.

Для приложения «между своими» это не мелочь. Совместная поездка — это разовая договорённость,
а не знакомство: человек согласился доехать, а не на бессрочный канал связи. Единственным
выходом оставалась блокировка, а это тяжёлый шаг — им пользуются, когда уже плохо, и он
означает «я больше никогда не хочу тебя видеть», хотя человеку нужно всего лишь «поездка
закончилась, спасибо, всё».

Правило: пока поездка идёт — пишем свободно; сразу после — ещё двое суток (забытые вещи,
«скинь номер карты, переведу»); дальше переписка остаётся, но только на чтение.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import text
from sqlmodel import Session

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Message, User, UserRole
from app.routers import chat
from app.timeutil import utcnow

from test_api import _ride


def _trip(client, user_factory, tag, **ride_fields):
    driver = user_factory(f"{tag}Drv", role=UserRole.driver)
    ride_id = _ride(client, driver, seats=3, **ride_fields)
    pax = user_factory(f"{tag}Pax")
    bid = client.post("/bookings", headers=pax["auth"],
                      json={"ride_id": ride_id, "seats": 1}).json()["id"]
    assert client.post(f"/bookings/{bid}/confirm", headers=driver["auth"]).status_code == 200
    return driver, pax, bid


def _finish(bid: int, days_ago: float) -> None:
    """Завершить поездку и отодвинуть ВРЕМЯ ВЫЕЗДА в прошлое.

    Отодвигаем именно время выезда: от него сервер и считает окно. Отметку «завершено»
    человек может не поставить вовсе, а время выезда у поездки есть всегда."""
    from app.models import Ride
    with Session(engine) as s:
        b = s.get(Booking, bid)
        b.status = BookingStatus.done
        ride = s.get(Ride, b.ride_id)
        ride.depart_at = utcnow() - timedelta(days=days_ago)
        s.add(b)
        s.add(ride)
        s.commit()


def test_во_время_поездки_пишут_свободно(client, user_factory):
    """Контроль: пока поездка идёт, чат обязан работать — иначе всё ниже ничего не доказывает."""
    driver, pax, bid = _trip(client, user_factory, "ChatLive")
    r = client.post(f"/bookings/{bid}/messages", headers=driver["auth"],
                    json={"text": "выезжаю через 10 минут"})
    assert r.status_code == 200, f"чат не работает во время поездки: {r.status_code} {r.text[:200]}"


def test_сразу_после_поездки_ещё_можно_написать(client, user_factory):
    """Забытые вещи и расчёты — это первые часы после поездки, чат тут нужен."""
    driver, pax, bid = _trip(client, user_factory, "ChatJustAfter")
    with Session(engine) as s:
        b = s.get(Booking, bid)
        b.status = BookingStatus.done
        s.add(b)
        s.commit()
    r = client.post(f"/bookings/{bid}/messages", headers=pax["auth"],
                    json={"text": "кажется, я оставила шапку"})
    assert r.status_code == 200, (
        f"сразу после поездки написать нельзя — а забытые вещи находят именно тогда: "
        f"{r.status_code} {r.text[:200]}"
    )


def test_через_месяц_после_поездки_писать_нельзя(client, user_factory):
    """Главная проверка. Поездка была разовой договорённостью, а не знакомством."""
    driver, pax, bid = _trip(client, user_factory, "ChatLongAfter")
    _finish(bid, days_ago=30)

    r = client.post(f"/bookings/{bid}/messages", headers=driver["auth"],
                    json={"text": "привет, как дела"})
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "ru": "Поездка закончилась — переписка только для чтения",
        "ba": "Сәфәр тамамланды — яҙышыу тик уҡыу өсөн",
    }


def test_переписку_после_закрытия_всё_ещё_видно(client, user_factory):
    """Закрываем на запись, но не стираем: по переписке разбирают споры, и человеку может
    понадобиться показать её."""
    driver, pax, bid = _trip(client, user_factory, "ChatReadAfter")
    assert client.post(f"/bookings/{bid}/messages", headers=pax["auth"],
                       json={"text": "буду у школы"}).status_code == 200
    _finish(bid, days_ago=30)

    r = client.get(f"/bookings/{bid}/messages", headers=pax["auth"])
    assert r.status_code == 200, f"история переписки закрылась вместе с записью: {r.status_code}"
    assert "буду у школы" in r.text, "сообщения пропали после закрытия чата"


def test_после_отменённой_поездки_тоже_нельзя_писать_вечно(client, user_factory):
    """Отменённая поездка — тем более не повод для бессрочного канала связи."""
    driver, pax, bid = _trip(client, user_factory, "ChatCancelled")
    from app.models import Ride
    with Session(engine) as s:
        b = s.get(Booking, bid)
        b.status = BookingStatus.cancelled
        ride = s.get(Ride, b.ride_id)
        ride.depart_at = utcnow() - timedelta(days=31)
        s.add(b)
        s.add(ride)
        s.commit()

    r = client.post(f"/bookings/{bid}/messages", headers=driver["auth"],
                    json={"text": "ну и зря отменила"})
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "ru": "Поездка закончилась — переписка только для чтения",
        "ba": "Сәфәр тамамланды — яҙышыу тик уҡыу өсөн",
    }


@pytest.mark.parametrize("in_transit", [False, True], ids=["before-pickup", "in-transit"])
@pytest.mark.parametrize("writer_role", ["driver", "passenger"])
def test_cancelled_chat_immediately_becomes_an_archive(client, user_factory, in_transit, writer_role):
    departing_soon = (utcnow() + timedelta(minutes=12)).isoformat() + "+00:00"
    driver, passenger, bid = _trip(client, user_factory, "CancelledArchive", depart_at=departing_soon)
    writer, peer = (driver, passenger) if writer_role == "driver" else (passenger, driver)
    booking = f"/bookings/{bid}"
    messages = f"{booking}/messages"
    if in_transit:
        assert client.post(f"{booking}/driver-status", headers=driver["auth"],
                           json={"status": "boarded"}).status_code == 200
    with client.websocket_connect(f"/ws/bookings/{bid}") as ws:
        ws.send_json({"type": "auth", "token": writer["token"]})
        original = {"type": "message", "request_id": "archive-original", "text": "saved before cancellation"}
        ws.send_json(original)
        message = ws.receive_json()
        assert message["type"] == "message" and message["text"] == original["text"]
        mid = message["id"]

        cancelled = client.post(f"{booking}/cancel", headers=driver["auth"], json={"reason": "other"})
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
        details = client.get(f"{booking}/details", headers=passenger["auth"])
        assert details.status_code == 200 and details.json()["cancelled_in_transit"] == in_transit

        assert client.post(messages, headers=writer["auth"], json={"text": "late REST message"}).status_code == 409
        ws.send_json({"type": "message", "request_id": "archive-late", "text": "late WS message"})
        rejection = ws.receive_json()
        assert rejection["type"] == "rejected" and rejection["reason"] == "chat_closed"
        ws.send_json(original)
        assert ws.receive_json()["id"] == mid

    assert client.post(f"{messages}/{mid}/edit", headers=writer["auth"], json={"text": "changed"}).status_code == 409
    assert client.delete(f"{messages}/{mid}", headers=writer["auth"]).status_code == 409
    assert client.get(messages, headers=writer["auth"]).json()[0]["id"] == mid
    assert client.delete(f"{messages}/{mid}?scope=me", headers=writer["auth"]).status_code == 200
    assert client.get(messages, headers=writer["auth"]).json() == []
    peer_history = client.get(messages, headers=peer["auth"])
    assert peer_history.status_code == 200
    assert [(row["id"], row["text"]) for row in peer_history.json()] == [(mid, original["text"])]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires isolated PostgreSQL")
def test_concurrent_personal_hides_keep_both_readers_hidden(client, user_factory, monkeypatch):
    driver, passenger, bid = _trip(client, user_factory, "ConcurrentArchiveHides")
    booking = f"/bookings/{bid}"
    messages = f"{booking}/messages"
    sent = client.post(messages, headers=driver["auth"], json={"text": "saved"})
    assert sent.status_code == 200
    mid = sent.json()["id"]
    assert client.post(f"{booking}/cancel", headers=driver["auth"],
                       json={"reason": "other"}).status_code == 200

    first_read, release_first, second_ready = Event(), Event(), Event()
    real_hidden_ids = chat._hidden_ids
    second_pid = None
    notifications = []

    def hold_first_read(message):
        ids = real_hidden_ids(message)
        if not first_read.is_set():
            first_read.set()
            assert release_first.wait(timeout=10)
        return ids

    def hide(account):
        nonlocal second_pid
        with Session(engine) as session:
            user = session.get(User, account["id"])
            if account is passenger:
                second_pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                second_ready.set()
            return chat.delete_message(bid, mid, scope="me", user=user, session=session).id

    with monkeypatch.context() as patch:
        patch.setattr(chat, "_hidden_ids", hold_first_read)
        patch.setattr(chat, "notify_chat_message", lambda *event: notifications.append(event))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(hide, driver)
            try:
                assert first_read.wait(timeout=5)
                second = pool.submit(hide, passenger)
                assert second_ready.wait(timeout=5)
                deadline = monotonic() + 5
                with Session(engine) as observer:
                    while not second.done():
                        if observer.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": second_pid}).scalar_one():
                            break
                        assert monotonic() < deadline, "Second hide neither committed nor reached the database lock"
                        sleep(0.02)
            finally:
                release_first.set()
            assert first.result(timeout=5) == second.result(timeout=5) == mid

    assert notifications == []
    assert client.get(messages, headers=driver["auth"]).json() == []
    assert client.get(messages, headers=passenger["auth"]).json() == []
    with Session(engine) as session:
        saved = session.get(Message, mid)
        assert saved.text == "saved" and not saved.deleted
        assert chat._hidden_ids(saved) == {driver["id"], passenger["id"]}


def test_message_started_before_cancellation_rechecks_booking_at_write(client, user_factory, monkeypatch):
    driver, passenger, bid = _trip(client, user_factory, "CancelledWithSendInFlight")
    messages = f"/bookings/{bid}/messages"
    read_old_booking, cancellation_committed = Event(), Event()
    replay = chat._replay_message

    def hold_first_lookup(session, booking_id, sender_id, key, digest):
        result = replay(session, booking_id, sender_id, key, digest)
        if key == "cancel-interleaving" and not read_old_booking.is_set():
            assert result is None
            read_old_booking.set()
            assert cancellation_committed.wait(timeout=10)
        return result

    monkeypatch.setattr(chat, "_replay_message", hold_first_lookup)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, messages,
                              headers={**passenger["auth"], "Idempotency-Key": "cancel-interleaving"},
                              json={"text": "in flight"})
        try:
            assert read_old_booking.wait(timeout=10)
            cancelled = client.post(f"/bookings/{bid}/cancel", headers=driver["auth"], json={"reason": "other"})
            assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
        finally:
            cancellation_committed.set()
        assert pending.result(timeout=10).status_code == 409
    assert client.get(messages, headers=driver["auth"]).json() == []


def test_окно_после_поездки_настраивается(client):
    """Срок вынесен в настройку, а не зашит числом в коде: его наверняка захотят подкрутить."""
    assert getattr(settings, "chat_after_trip_hours", None), (
        "нет настройки срока чата после поездки — значит число зашито в код"
    )
