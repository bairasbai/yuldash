"""Забытая вещь: выход есть и у такси, и у попутки.

Аудит 2026-08-06. Эта дыра — наша собственная: закрыв чат попутки через сутки после поездки
(правило скопировали у такси), мы не скопировали спасательный выход. Телефон второй стороны
после поездки не виден, чат на чтение — значит забытый на заднем сиденье телефон было бы
не вернуть.

Правило файла: если чат закрывается, «забыл вещь» обязан открывать его снова — в обоих
сценариях, обеим сторонам, и только после завершения поездки.
"""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import services
from app.db import engine
from app.models import Block, Booking, BookingStatus, Notification, Ride, RideStatus, User, UserRole
from app.routers.chat import _booking_chat_closed
from app.visibility import booking_contacts_open
from app.timeutil import utcnow


def _done_ride_with_booking(driver_id: int, passenger_id: int, *, days_ago: int = 3):
    """Поездка, которая точно уехала давно → чат уже закрыт по общему правилу."""
    with Session(engine) as s:
        r = Ride(
            driver_id=driver_id, from_city="Сибай", to_city="Уфа",
            depart_at=utcnow() - timedelta(days=days_ago),
            seats_total=3, seats_left=2, price=500, status=RideStatus.done,
        )
        s.add(r)
        s.commit()
        s.refresh(r)
        b = Booking(ride_id=r.id, passenger_id=passenger_id, seats=1,
                    price=500, status=BookingStatus.done)
        s.add(b)
        s.commit()
        s.refresh(b)
        return r, b


def test_chat_is_closed_after_the_trip(client, user_factory):
    """Контроль: без «забыл вещь» переписка действительно закрыта — иначе тест ниже пустой."""
    drv = user_factory("LostDrv0", role=UserRole.driver)
    pax = user_factory("LostPax0")
    _r, b = _done_ride_with_booking(drv["id"], pax["id"])

    r = client.post(f"/bookings/{b.id}/messages", headers=pax["auth"], json={"text": "ау"})
    assert r.status_code == 409, f"чат должен быть закрыт, а он открыт: {r.status_code}"


def test_passenger_can_reopen_chat_for_a_lost_thing(client, user_factory):
    drv = user_factory("LostDrv1", role=UserRole.driver)
    pax = user_factory("LostPax1")
    _r, b = _done_ride_with_booking(drv["id"], pax["id"])

    ok = client.post(f"/bookings/{b.id}/lost-item", headers=pax["auth"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["chat_open_until"]

    sent = client.post(f"/bookings/{b.id}/messages", headers=pax["auth"],
                       json={"text": "забыл телефон на заднем сиденье"})
    assert sent.status_code in (200, 201), f"чат не открылся: {sent.text}"


def test_driver_can_reopen_it_too(client, user_factory):
    """Водитель тоже находит вещи и ищет, чьи они."""
    drv = user_factory("LostDrv2", role=UserRole.driver)
    pax = user_factory("LostPax2")
    _r, b = _done_ride_with_booking(drv["id"], pax["id"])

    ok = client.post(f"/bookings/{b.id}/lost-item", headers=drv["auth"])
    assert ok.status_code == 200, ok.text
    sent = client.post(f"/bookings/{b.id}/messages", headers=drv["auth"],
                       json={"text": "нашёл перчатки, твои?"})
    assert sent.status_code in (200, 201), sent.text


def test_stranger_cannot_reopen_someone_elses_chat(client, user_factory):
    drv = user_factory("LostDrv3", role=UserRole.driver)
    pax = user_factory("LostPax3")
    stranger = user_factory("LostStranger")
    _r, b = _done_ride_with_booking(drv["id"], pax["id"])

    r = client.post(f"/bookings/{b.id}/lost-item", headers=stranger["auth"])
    assert r.status_code in (403, 404), f"посторонний открыл чужой чат: {r.status_code}"


@pytest.mark.parametrize("actor_is_driver", [True, False])
@pytest.mark.parametrize("blocked_by_actor", [True, False])
@pytest.mark.parametrize("already_open", [True, False])
def test_contact_block_prevents_reopening_lost_item_chat(
    client, user_factory, monkeypatch, actor_is_driver, blocked_by_actor, already_open,
):
    monkeypatch.setattr(services, "_send_notification_push", lambda *args, **kwargs: None)
    driver = user_factory("LostBlockDriver", role=UserRole.driver)
    passenger = user_factory("LostBlockPassenger")
    actor, peer = (driver, passenger) if actor_is_driver else (passenger, driver)
    blocker, blocked = (actor, peer) if blocked_by_actor else (peer, actor)
    _, booking = _done_ride_with_booking(driver["id"], passenger["id"])
    previous_until = utcnow() + timedelta(hours=1) if already_open else None
    previous_count = int(already_open)

    with Session(engine) as session:
        stored = session.get(Booking, booking.id)
        stored.lost_item_until = previous_until
        stored.lost_item_calls = previous_count
        session.add(Block(user_id=blocker["id"], blocked_user_id=blocked["id"]))
        session.commit()

    response = client.post(f"/bookings/{booking.id}/lost-item", headers=actor["auth"])
    assert response.status_code == 403, response.text
    with Session(engine) as session:
        stored = session.get(Booking, booking.id)
        assert stored.lost_item_until == previous_until
        assert stored.lost_item_calls == previous_count
        notice = session.exec(select(Notification.id).where(
            Notification.ref_kind == "booking", Notification.ref_id == booking.id,
        )).first()
        assert notice is None


def test_contact_block_committed_during_lost_item_update(client, user_factory, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires a second transaction during the booking update")

    monkeypatch.setattr(services, "_send_notification_push", lambda *args, **kwargs: None)
    driver = user_factory("LostRaceDriver", role=UserRole.driver)
    passenger = user_factory("LostRacePassenger")
    _, booking = _done_ride_with_booking(driver["id"], passenger["id"])
    inserted = False

    def add_block_before_update(connection, cursor, statement, parameters, context, executemany):
        nonlocal inserted
        if inserted or not statement.startswith("UPDATE booking SET") or "lost_item_until" not in statement:
            return
        with Session(engine) as session:
            session.add(Block(user_id=driver["id"], blocked_user_id=passenger["id"]))
            session.commit()
        inserted = True

    event.listen(engine, "before_cursor_execute", add_block_before_update)
    try:
        response = client.post(f"/bookings/{booking.id}/lost-item", headers=passenger["auth"])
    finally:
        event.remove(engine, "before_cursor_execute", add_block_before_update)

    assert inserted
    assert response.status_code == 403, response.text
    with Session(engine) as session:
        stored = session.get(Booking, booking.id)
        assert stored.lost_item_until is None
        assert not stored.lost_item_calls
        assert session.exec(select(Notification.id).where(
            Notification.ref_kind == "booking", Notification.ref_id == booking.id,
        )).first() is None


@pytest.mark.parametrize("viewer_is_driver", [True, False])
def test_completed_contact_shares_phone_only_on_request_and_while_open(
    client, user_factory, monkeypatch, viewer_is_driver,
):
    monkeypatch.setattr(services, "_send_notification_push", lambda *args, **kwargs: None)
    driver = user_factory("ReceiptContactDriver", role=UserRole.driver)
    passenger = user_factory("ReceiptContactPassenger")
    stranger = user_factory("ReceiptContactStranger")
    viewer, peer = (driver, passenger) if viewer_is_driver else (passenger, driver)
    _, booking = _done_ride_with_booking(driver["id"], passenger["id"])
    path = f"/bookings/{booking.id}/completed-contact"
    expected_phone = f"+790{peer['id']:08d}"
    with Session(engine) as session:
        contact = session.get(User, peer["id"])
        contact.phone = expected_phone
        session.add(contact)
        session.commit()

    outside = client.get(path, params={"include_phone": True}, headers=stranger["auth"])
    assert outside.status_code in (403, 404)
    expired = client.get(path, params={"include_phone": True}, headers=viewer["auth"])
    assert expired.status_code == 200
    assert expired.headers["cache-control"] == "no-store"
    assert expired.json()["can_send_message"] is False
    assert expired.json()["phone"] is None

    reopened = client.post(f"/bookings/{booking.id}/lost-item", headers=viewer["auth"])
    assert reopened.status_code == 200, reopened.text
    status = client.get(path, headers=viewer["auth"]).json()
    assert status["booking_id"] == booking.id
    assert status["can_send_message"] is True
    assert status["phone"] is None
    assert 47 * 3600 * 1000 < status["completed_contact_remaining_ms"] <= 48 * 3600 * 1000
    details = client.get(path, params={"include_phone": True}, headers=viewer["auth"]).json()
    assert details["phone"] == expected_phone
    assert set(details) == {"booking_id", "role", "can_send_message", "completed_contact_remaining_ms", "phone"}

    with Session(engine) as session:
        contact = session.get(User, peer["id"])
        contact.phone = f"released:{expected_phone}:{peer['id']}"
        session.add(contact)
        session.commit()
    released = client.get(path, params={"include_phone": True}, headers=viewer["auth"]).json()
    assert released["can_send_message"] is True
    assert released["phone"] is None

    with Session(engine) as session:
        live_peer = session.get(User, peer["id"])
        live_peer.phone = expected_phone
        session.add(live_peer)
        session.commit()
    peer_phone_key = "passenger_phone" if viewer_is_driver else "driver_phone"
    details_path = f"/bookings/{booking.id}/details"
    assert client.get(details_path, headers=viewer["auth"]).json()[peer_phone_key] == expected_phone
    with Session(engine) as session:
        session.add(Block(user_id=peer["id"], blocked_user_id=viewer["id"]))
        session.commit()
    blocked = client.get(path, params={"include_phone": True}, headers=viewer["auth"]).json()
    assert blocked["can_send_message"] is False
    assert blocked["completed_contact_remaining_ms"] is None
    assert blocked["phone"] is None
    old_details = client.get(details_path, headers=viewer["auth"]).json()
    assert old_details["driver_phone"] == ""
    assert old_details["passenger_phone"] == ""


@pytest.mark.parametrize("grant_delta", [None, -1, 1])
def test_undated_completed_booking_needs_a_current_lost_item_grant(grant_delta):
    now = utcnow()
    lost_until = now + timedelta(hours=grant_delta) if grant_delta is not None else None
    booking = SimpleNamespace(status=BookingStatus.done, lost_item_until=lost_until)
    ride = SimpleNamespace(depart_at=None, status=RideStatus.done, review_session_id=None)
    allowed = grant_delta is not None and grant_delta > 0
    assert booking_contacts_open(booking, ride, now) is allowed
    assert _booking_chat_closed(booking, ride) == (not allowed)


def test_completed_minor_contact_does_not_expose_guardian_after_block(client, user_factory):
    driver = user_factory("LostGuardianDriver", role=UserRole.driver)
    passenger = user_factory("LostGuardianPassenger")
    _, booking = _done_ride_with_booking(driver["id"], passenger["id"], days_ago=1)
    guardian = "+79000009996"
    with Session(engine) as session:
        stored = session.get(Booking, booking.id)
        stored.minor_passenger = True
        stored.minor_guardian_name = "Синтетический взрослый"
        stored.minor_guardian_phone = guardian
        session.add(stored)
        session.commit()

    details_path = f"/bookings/{booking.id}/details"
    visible = client.get(details_path, headers=driver["auth"])
    assert visible.status_code == 200
    assert (visible.json()["minor_guardian_name"], visible.json()["minor_guardian_phone"]) == (
        "Синтетический взрослый", guardian,
    )
    with Session(engine) as session:
        session.add(Block(user_id=passenger["id"], blocked_user_id=driver["id"]))
        session.commit()
    details = client.get(details_path, headers=driver["auth"]).json()
    assert details["minor_guardian_name"] == details["minor_guardian_phone"] == ""
    bounded = client.get(f"/bookings/{booking.id}/completed-contact",
                         params={"include_phone": True}, headers=driver["auth"]).json()
    assert bounded["phone"] is None


@pytest.mark.parametrize("blocked", [True, False])
def test_completed_chat_keeps_history_when_changes_for_both_participants_close(client, user_factory, monkeypatch, blocked):
    monkeypatch.setattr(services, "_send_notification_push", lambda *args, **kwargs: None)
    driver = user_factory("FinishedHistoryDriver", role=UserRole.driver)
    passenger = user_factory("FinishedHistoryPassenger")
    _, booking = _done_ride_with_booking(driver["id"], passenger["id"])
    path = f"/bookings/{booking.id}"
    assert client.post(f"{path}/lost-item", headers=passenger["auth"]).status_code == 200
    original = "В машине осталась сумка."
    sent = client.post(f"{path}/messages", json={"text": original}, headers=passenger["auth"])
    assert sent.status_code == 200, sent.text
    message_path = f"{path}/messages/{sent.json()['id']}"
    with Session(engine) as session:
        if blocked:
            session.add(Block(user_id=driver["id"], blocked_user_id=passenger["id"]))
        else:
            stored = session.get(Booking, booking.id)
            stored.lost_item_until = utcnow() - timedelta(seconds=1)
            session.add(stored)
        session.commit()
    expected = 403 if blocked else 409
    assert client.post(f"{message_path}/edit", json={"text": "Поздняя правка"}, headers=passenger["auth"]).status_code == expected
    assert client.delete(message_path, headers=passenger["auth"]).status_code == expected
    history = f"{path}/message-page"
    for actor in (driver, passenger):
        page = client.get(history, headers=actor["auth"])
        assert page.status_code == 200, page.text
        assert page.headers["cache-control"] == "private, no-store"
        assert [message["text"] for message in page.json()["messages"]] == [original]
    assert client.delete(message_path, params={"scope": "me"}, headers=passenger["auth"]).status_code == 200
    assert client.get(history, headers=passenger["auth"]).json()["messages"] == []
    assert [message["text"] for message in client.get(history, headers=driver["auth"]).json()["messages"]] == [original]


def test_not_available_before_the_trip_is_over(client, user_factory):
    """До завершения поездки чат и так открыт — «забыл вещь» тут бессмыслен."""
    drv = user_factory("LostDrv4", role=UserRole.driver)
    pax = user_factory("LostPax4")
    with Session(engine) as s:
        r = Ride(driver_id=drv["id"], from_city="Сибай", to_city="Уфа",
                 depart_at=utcnow() + timedelta(days=1), seats_total=3, seats_left=2,
                 price=500, status=RideStatus.active)
        s.add(r); s.commit(); s.refresh(r)
        b = Booking(ride_id=r.id, passenger_id=pax["id"], seats=1, price=500,
                    status=BookingStatus.confirmed)
        s.add(b); s.commit(); s.refresh(b)
        bid = b.id

    resp = client.post(f"/bookings/{bid}/lost-item", headers=pax["auth"])
    assert resp.status_code == 409, f"открыли «забыл вещь» до конца поездки: {resp.status_code}"


def test_taxi_still_has_the_same_exit(client):
    """Симметрия: выход «забыл вещь» есть в обоих сценариях. Смотрим схему API —
    роутеры FastAPI подключаются лениво, и обход app.routes их не видит."""
    paths = client.get("/openapi.json").json()["paths"]
    assert "/instant/orders/{order_id}/lost-item" in paths, "у такси пропал выход «забыл вещь»"
    assert "/bookings/{booking_id}/lost-item" in paths, "у попутки нет выхода «забыл вещь»"
