"""Closing enrolment leaves the existing ride and its reservations intact."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlmodel import Session

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, UserRole
from test_booking_segments import book, seed_route, state
from test_manual_ride_booking import _manual_pending
from test_request_bound_segments import accept, offer, stored


def _close(client, driver, ride_id):
    return client.post(f"/rides/{ride_id}/close-boarding", headers=driver["auth"])


def _assert_closed(response):
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "ride_boarding_closed"


@pytest.fixture
def route(client, user_factory):
    driver = user_factory("Водитель рейса", role=UserRole.driver)
    passenger = user_factory("Пассажир рейса")
    ride_id, request_id = seed_route(driver, passenger)
    return driver, passenger, ride_id, request_id


def test_close_preserves_legacy_reservation_and_cancellation_does_not_reopen(client, user_factory, route):
    driver, passenger, ride_id, _ = route
    other = user_factory("Другой пассажир")
    first = book(client, passenger, ride_id, seats=1)
    assert first.status_code == 200, first.text
    bid = first.json()["id"]
    assert book(client, other, ride_id, seats=0).status_code == 400
    assert _close(client, other, ride_id).status_code == 403
    before = state(ride_id)

    closed = _close(client, driver, ride_id)
    assert closed.status_code == 200 and closed.json()["boarding_closed"], closed.text
    assert _close(client, driver, ride_id).json()["boarding_closed"]
    assert state(ride_id) == before

    listing = client.get("/rides", headers=other["auth"])
    assert listing.status_code == 200, listing.text
    assert ride_id not in [r["id"] for r in listing.json()]
    detail = client.get(f"/rides/{ride_id}", headers=other["auth"])
    assert detail.status_code == 200, detail.text
    assert detail.json()["boarding_closed"] and detail.json()["seats_left"] == 0
    assert all(count == 0 for count in detail.json()["seats_by_leg"])

    same = book(client, passenger, ride_id, seats=1)
    assert same.status_code == 200 and same.json()["id"] == bid, same.text
    _assert_closed(book(client, other, ride_id, seats=1))

    confirmed = client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200, confirmed.text
    details = client.get(f"/bookings/{bid}/details", headers=passenger["auth"])
    assert details.status_code == 200 and details.json()["status"] == "confirmed", details.text
    cancelled = client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"])
    assert cancelled.status_code == 200, cancelled.text
    assert state(ride_id)[0] == 3
    _assert_closed(book(client, other, ride_id, seats=1))


def test_closed_ride_rejects_unreserved_manual_confirm_and_replays_refusal(client, route):
    driver, passenger, ride_id, _ = route
    bid = _manual_pending(ride_id, passenger["id"], front=True)
    assert _close(client, driver, ride_id).status_code == 200

    headers = {**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}
    for _ in range(2):
        _assert_closed(client.post(f"/bookings/{bid}/commands/v1/confirm", headers=headers))
    with Session(engine) as session:
        assert session.get(Booking, bid).status == BookingStatus.pending
        assert session.get(Ride, ride_id).seats_left == 3


@pytest.mark.parametrize("accepted_first", [False, True])
def test_existing_offer_does_not_allocate_after_closing_but_accepted_offer_reopens(client, route, accepted_first):
    driver, passenger, ride_id, request_id = route
    reply_id = offer(client, driver, request_id, ride_id)
    if accepted_first:
        accepted = accept(client, passenger, reply_id)
        assert accepted.status_code == 200, accepted.text
    before = stored(ride_id, request_id, reply_id)

    assert _close(client, driver, ride_id).status_code == 200
    result = accept(client, passenger, reply_id)
    if accepted_first:
        assert result.status_code == 200, result.text
        assert result.json()["booking_id"] == accepted.json()["booking_id"]
    else:
        _assert_closed(result)
    assert stored(ride_id, request_id, reply_id) == before


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
@pytest.mark.parametrize("entry", ["direct", "manual_create", "manual_confirm", "offer", "cancel"])
def test_close_and_last_seat_serialize(client, user_factory, monkeypatch, entry):
    driver = user_factory("Водитель одного места", role=UserRole.driver)
    passenger = user_factory("Пассажир одного места")
    ride_id, request_id = seed_route(driver, passenger, seats=1)
    bid = _manual_pending(ride_id, passenger["id"], front=True) if entry == "manual_confirm" else None
    reply_id = offer(client, driver, request_id, ride_id) if entry == "offer" else None
    if entry == "manual_create":
        monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    if entry == "cancel":
        initial = book(client, passenger, ride_id, seats=1)
        assert initial.status_code == 200, initial.text
        bid = initial.json()["id"]
    gate = Barrier(2)

    def close():
        gate.wait(timeout=5)
        return _close(client, driver, ride_id)

    def other_action():
        gate.wait(timeout=5)
        if entry == "cancel":
            return client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"])
        if entry == "manual_create":
            return book(client, passenger, ride_id, seats=1, pickup_stop="Сибай", large_baggage=True)
        if entry == "manual_confirm":
            return client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
        if entry == "offer":
            return accept(client, passenger, reply_id)
        return book(client, passenger, ride_id, seats=1, front_seat=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        closing = pool.submit(close)
        acting = pool.submit(other_action)
        closed, result = closing.result(timeout=15), acting.result(timeout=15)

    assert closed.status_code == 200 and closed.json()["boarding_closed"], closed.text
    if entry == "cancel":
        assert result.status_code == 200, result.text
        assert state(ride_id)[0] == 1
    else:
        if result.status_code != 200:
            _assert_closed(result)
        elif entry == "manual_create":
            created = result.json()
            assert created["status"] == "pending"
            assert created["pickup_stop"] == ""
            assert created["manual_request_expires_at"]
        claims_seat = result.status_code == 200 and entry != "manual_create"
        assert state(ride_id)[0] == (0 if claims_seat else 1)
    _assert_closed(book(client, user_factory("Опоздавший к закрытию"), ride_id, seats=1))


def test_closing_ride_hides_it_even_with_an_old_cache_entry(client, route, monkeypatch):
    driver, passenger, ride_id, _ = route
    preview = client.get(f"/rides/{ride_id}", headers=passenger["auth"])
    assert preview.status_code == 200, preview.text
    # Model a cache page captured earlier, regardless of the current feed's size and order.
    cached = {"rides:active:v3": [preview.json()]}
    monkeypatch.setattr("app.routers.rides.cache_get_json", cached.get)
    monkeypatch.setattr("app.routers.rides.cache_set_json", lambda key, value, _ttl: cached.__setitem__(key, value))
    path = "/rides"
    original = client.get(path, headers=passenger["auth"])
    assert original.status_code == 200 and any(row["id"] == ride_id for row in original.json())
    assert any(row["id"] == ride_id for row in cached["rides:active:v3"])

    assert _close(client, driver, ride_id).status_code == 200
    assert any(row["id"] == ride_id for row in cached["rides:active:v3"])
    current = client.get(path, headers=passenger["auth"])
    assert current.status_code == 200 and all(row["id"] != ride_id for row in current.json())
