from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, SupportMessage, SupportTicket, User, UserRole
from app.rideshare_replacement import OriginalSegment
from app.routers import bookings, support
from test_rideshare_replacement import get_replacement, publish, reserved


@pytest.fixture
def disrupted(user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_replacement_enabled", True)
    monkeypatch.setattr(settings, "rideshare_replacement_support_enabled", True)
    driver = user_factory("Тестовый водитель для поддержки", role=UserRole.driver, taxi_approved=False)
    owner = user_factory("Тестовый заказчик для поддержки")
    with Session(engine) as session:
        latest_departure = session.exec(
            select(Ride.depart_at).where(Ride.depart_at.is_not(None)).order_by(Ride.depart_at.desc()).limit(1)
        ).first()
    # PostgreSQL reuses one synthetic database across the suite. Future rides
    # from other tests must not become candidates when this test expects none.
    now = max(datetime(2080, 1, 1), latest_departure or datetime.min) + timedelta(days=1)
    monkeypatch.setattr(bookings, "utcnow", lambda: now)
    route = ("Сибай", "Акъяр")
    departure = now + timedelta(hours=1)
    ride_id = publish(driver, departure, route)
    bid = reserved(owner, ride_id, now, status=BookingStatus.cancelled, traveler_name="Тестовый попутчик")
    segment = OriginalSegment(
        from_city=route[0], to_city=route[1], pickup_at=departure, seats=2, category="regular",
        women_only=False, front_seat=False, large_baggage=False, for_other=True, minor=False,
    )
    save_snapshot(bid, segment.model_dump_json())
    return owner, driver, bid, route, departure, segment


def save_snapshot(bid, snapshot):
    with Session(engine) as session:
        session.get(Booking, bid).replacement_snapshot_json = snapshot
        session.commit()


def ticket_rows(owner):
    with Session(engine) as session:
        return session.exec(select(SupportTicket).where(SupportTicket.user_id == owner["id"])).all()


def post_support(client, bid, actor=None, **kwargs):
    return client.post(f"/bookings/{bid}/replacement-support", headers=actor["auth"] if actor else None, **kwargs)


def created_ticket(client, bid, owner):
    result = post_support(client, bid, owner)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    payload = result.json()
    assert set(payload) == {"ticket_id"}
    assert type(payload["ticket_id"]) is int
    return payload["ticket_id"]


def test_only_exact_owner_can_create_and_read_private_standard_thread(client, user_factory, monkeypatch, disrupted):
    owner, driver, bid, _, _, _ = disrupted
    other = user_factory("Посторонний тестовый пассажир")
    admin = user_factory("Тестовый администратор", role=UserRole.admin)

    def unexpected_call(*args, **kwargs):
        pytest.fail("A linked replacement ticket called the generic rate limiter or Telegram")

    monkeypatch.setattr(support, "notify_admin_telegram", unexpected_call)
    monkeypatch.setattr(support, "user_over_limit", unexpected_call)
    assert get_replacement(client, owner, bid) == {
        "state": "ready", "seats": 2, "items": [], "can_create_support_ticket": True,
    }
    assert ticket_rows(owner) == []
    assert post_support(client, bid).status_code == 401
    ticket_id = created_ticket(client, bid, owner)
    for actor in (driver, other, admin):
        denied = post_support(client, bid, actor)
        assert denied.status_code == 404
        assert client.get(f"/bookings/{bid}/replacement-rides", headers=actor["auth"]).status_code == 404
    for actor in (driver, other):
        assert client.get(f"/support/tickets/{ticket_id}", headers=actor["auth"]).status_code == 404
    assert ticket_rows(driver) == ticket_rows(other) == ticket_rows(admin) == []

    private_text = "Координаты 52.750000 58.666667, телефон 79990000000, Тестовый попутчик"
    replay = post_support(client, bid, owner, json={"body": private_text})
    assert replay.json() == {"ticket_id": ticket_id}
    assert get_replacement(client, owner, bid) == {
        "state": "ready", "seats": 2, "items": [], "support_ticket_id": ticket_id,
        "can_create_support_ticket": False,
    }
    thread = client.get(f"/support/tickets/{ticket_id}", headers=owner["auth"]).json()
    assert thread["subject"] == "Помощь с заменой поездки"
    assert thread["status"] == "open"
    assert [(row["sender"], row["body"]) for row in thread["messages"]] == [
        ("user", "Мою бронь отменили, а приложение не предложило замену. Нужна помощь с поиском рейса."),
    ]
    rows = ticket_rows(owner)
    assert [(row.id, row.replacement_booking_id) for row in rows] == [(ticket_id, bid)]


@pytest.mark.parametrize("reason", ["unknown_time", "invalid_snapshot", "missing_snapshot", "active", "pilot_off"])
def test_eligibility_comes_from_current_booking_and_server_search(client, disrupted, monkeypatch, reason):
    owner, _, bid, _, _, segment = disrupted
    if reason == "unknown_time":
        segment.pickup_at = None
        save_snapshot(bid, segment.model_dump_json())
    elif reason == "invalid_snapshot":
        save_snapshot(bid, "{")
    elif reason == "missing_snapshot":
        save_snapshot(bid, None)
    elif reason == "active":
        with Session(engine) as session:
            session.get(Booking, bid).status = BookingStatus.confirmed
            session.commit()
    else:
        monkeypatch.setattr(settings, "rideshare_replacement_support_enabled", False)

    result = get_replacement(client, owner, bid)
    if reason in ("unknown_time", "invalid_snapshot"):
        assert result == {"state": "unknown_pickup", "seats": 2, "items": [], "can_create_support_ticket": True}
        assert ticket_rows(owner) == []
        created_ticket(client, bid, owner)
        return
    if reason == "pilot_off":
        assert result == {"state": "ready", "seats": 2, "items": []}
    else:
        assert result == {"state": "unavailable", "seats": 0, "items": [], "can_create_support_ticket": False}
    denied = post_support(client, bid, owner)
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "replacement_support_unavailable"
    assert ticket_rows(owner) == []


def test_new_option_prevents_creation_but_never_replaces_an_existing_ticket(client, disrupted, user_factory):
    owner, _, bid, route, departure, _ = disrupted
    substitute = user_factory("Тестовый водитель замены", role=UserRole.driver, taxi_approved=False)
    assert get_replacement(client, owner, bid)["can_create_support_ticket"]
    candidate_id = publish(substitute, departure, route)
    assert post_support(client, bid, owner).status_code == 409
    result = get_replacement(client, owner, bid)
    assert [item["ride_id"] for item in result["items"]] == [candidate_id]
    assert result["can_create_support_ticket"] is False
    assert ticket_rows(owner) == []

    with Session(engine) as session:
        session.delete(session.get(Ride, candidate_id))
        session.get(User, owner["id"]).language = "ba"
        session.commit()
    ticket_id = created_ticket(client, bid, owner)
    closer = client.post(f"/support/tickets/{ticket_id}/close", headers=owner["auth"])
    assert closer.status_code == 200
    replacement_id = publish(substitute, departure, route)
    result = get_replacement(client, owner, bid)
    assert [item["ride_id"] for item in result["items"]] == [replacement_id]
    assert result["support_ticket_id"] == ticket_id and result["can_create_support_ticket"] is False
    assert created_ticket(client, bid, owner) == ticket_id
    assert ticket_rows(owner)[0].status == "closed"
    save_snapshot(bid, None)
    assert get_replacement(client, owner, bid) == {
        "state": "unavailable", "seats": 0, "items": [], "support_ticket_id": ticket_id,
        "can_create_support_ticket": False,
    }
    thread = client.get(f"/support/tickets/{ticket_id}", headers=owner["auth"]).json()
    assert thread["subject"] == "Сәфәргә алмаш табыу"
    assert [(row["sender"], row["body"]) for row in thread["messages"]] == [
        ("user", "Бронымды ғәмәлдән сығарҙылар, ә ҡушымта алмаш рейс тәҡдим итмәне. Рейс эҙләүҙә ярҙам кәрәк."),
    ]
    assert created_ticket(client, bid, owner) == ticket_id


def test_two_simultaneous_requests_return_the_same_ticket_and_first_message(client, disrupted, monkeypatch):
    owner, _, bid, _, _, _ = disrupted
    gate = Barrier(2, timeout=10)
    lock_author = bookings.lock_authenticated_user

    def lock_together(*args, **kwargs):
        gate.wait()
        return lock_author(*args, **kwargs)

    monkeypatch.setattr(bookings, "lock_authenticated_user", lock_together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(created_ticket, client, bid, owner)
        second = pool.submit(created_ticket, client, bid, owner)
        ticket_id = first.result(timeout=15)
        assert second.result(timeout=15) == ticket_id
    assert [row.id for row in ticket_rows(owner)] == [ticket_id]
    thread = client.get(f"/support/tickets/{ticket_id}", headers=owner["auth"]).json()
    assert len(thread["messages"]) == 1


def test_first_message_failure_rolls_back_ticket_and_retry_creates_it(client, disrupted):
    owner, _, bid, _, _, _ = disrupted

    def fail_message(*_):
        raise RuntimeError("synthetic failure writing first support message")

    event.listen(SupportMessage, "before_insert", fail_message)
    try:
        request = TestClient(client.app, raise_server_exceptions=False)
        assert post_support(request, bid, owner).status_code == 500
    finally:
        event.remove(SupportMessage, "before_insert", fail_message)
    assert ticket_rows(owner) == []
    ticket_id = created_ticket(client, bid, owner)
    assert [row.id for row in ticket_rows(owner)] == [ticket_id]


@pytest.mark.parametrize("deleted_role", ["driver", "passenger"])
def test_account_deletion_detaches_drivers_booking_and_removes_authors_thread(client, disrupted, deleted_role):
    owner, driver, bid, _, _, _ = disrupted
    ticket_id = created_ticket(client, bid, owner)
    actor = driver if deleted_role == "driver" else owner
    result = client.post("/me/delete", headers=actor["auth"])
    assert result.status_code == 200, result.text
    with Session(engine) as session:
        assert session.get(Booking, bid) is None
        ticket = session.get(SupportTicket, ticket_id)
        messages = session.exec(select(SupportMessage).where(SupportMessage.ticket_id == ticket_id)).all()
        if deleted_role == "driver":
            assert ticket.user_id == owner["id"] and ticket.replacement_booking_id is None
            assert len(messages) == 1
        else:
            assert ticket is None and messages == []
