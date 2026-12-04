from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest
from sqlmodel import Session, select

from app import ride_seats, ride_stop_edit
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Notification, RequestResponse, Ride, RideRequest, UserRole
from app.route_watch_models import RouteWatchEvent
from app.routers import bookings as bookings_api
from app.routers import requests as requests_api
from app.routers import rides as rides_api
from app.timeutil import local_date, utcnow
from offer_consent_support import displayed_offer_body
from test_booking_segments import seed_route
from test_request_bound_segments import accept, offer
from test_route_watch_stops import published_notices, subscribe


@pytest.fixture
def stops_enabled(monkeypatch):
    monkeypatch.setattr(settings, "rideshare_edit_stops_enabled", True)


@pytest.fixture
def editable(client, user_factory, stops_enabled):
    driver = user_factory(role=UserRole.driver)
    depart = utcnow() + timedelta(days=18)
    reply = client.post("/rides", headers=driver["auth"], json={
        "from_city": "Сибай", "to_city": "Акъяр", "waypoints": "Ургаза",
        "depart_at": depart.isoformat() + "Z", "seats_total": 2, "price": 500,
        "stop_prices": [200], "stop_boarding_minutes": [20],
    })
    assert reply.status_code == 200, reply.text
    return driver, reply.json(), depart


def test_edit_updates_search_and_notifies_new_watch_once(client, user_factory, editable, monkeypatch):
    from app import services

    driver, ride, depart = editable
    rider = user_factory()
    subscribe(client, rider, "Бурибай", "Акъяр")
    monkeypatch.setattr(services, "_push_async", lambda _: None)
    path = f"/rides/{ride['id']}"
    intent = {"waypoints": "Бурибай", "expected_terms_version": ride["terms_version"]}
    missing_prices = client.patch(path, headers=driver["auth"], json=intent)
    assert missing_prices.status_code == 400, missing_prices.text
    assert missing_prices.json()["detail"]["code"] == "stop_prices_count"

    intent |= {"stop_prices": [240], "stop_boarding_minutes": [27]}
    changed = client.patch(path, headers=driver["auth"], json=intent)
    assert changed.status_code == 200, changed.text
    result = changed.json()
    assert result["waypoints"] == "Бурибай"
    assert result["terms_version"] == ride["terms_version"] + 1
    assert result["stop_prices"] == [{"stop": "Бурибай", "price": 240}]
    assert result["stop_boarding_minutes"] == [27]

    for stop, expected in (("Ургаза", False), ("Бурибай", True)):
        feed = client.get("/rides", params={
            "from_city": stop, "to_city": "Акъяр", "date": local_date(depart).isoformat(),
        })
        assert feed.status_code == 200, feed.text
        assert any(item["id"] == ride["id"] for item in feed.json()) == expected

    retry = client.post(path + "/edit", headers=driver["auth"], json={
        **intent, "waypoints": "  Бурибай ", "expected_terms_version": result["terms_version"],
    })
    assert retry.status_code == 200, retry.text
    assert retry.json()["terms_version"] == result["terms_version"]
    assert [note.user_id for note in published_notices(ride["id"])] == [rider["id"]]
    with Session(engine) as session:
        versions = session.exec(select(RouteWatchEvent.terms_version).where(
            RouteWatchEvent.ride_id == ride["id"],
        ).order_by(RouteWatchEvent.terms_version)).all()
    assert versions == [ride["terms_version"], result["terms_version"]]


def test_live_booking_refuses_route_edit_and_price_as_one_operation(client, user_factory, editable):
    driver, ride, _ = editable
    passenger = user_factory()
    booked = client.post("/bookings", headers=passenger["auth"], json={
        "ride_id": ride["id"], "seats": 1, "pickup_stop": "Ургаза",
    })
    assert booked.status_code == 200, booked.text
    result = client.patch(f"/rides/{ride['id']}", headers=driver["auth"], json={
        "waypoints": "Бурибай", "price": 450, "stop_prices": [230], "stop_boarding_minutes": [30],
    })
    assert result.status_code == 409, result.text
    assert result.json()["detail"]["code"] == "ride_stops_booked"
    with Session(engine) as session:
        stored = session.get(Ride, ride["id"])
        assert (stored.waypoints, stored.price, stored.stop_boarding_minutes_json) == ("Ургаза", 500, "[20]")


@pytest.fixture
def bound_offers(client, user_factory, stops_enabled):
    driver = user_factory(role=UserRole.driver)
    passenger = user_factory()
    ride_id, request_id = seed_route(driver, passenger)
    response_id = offer(client, driver, request_id, ride_id)
    return driver, passenger, ride_id, request_id, response_id


def test_stop_edit_requires_offer_consent_and_closes_only_this_ride(client, user_factory, bound_offers):
    driver, passenger, ride_id, request_id, response_id = bound_offers
    other_driver = user_factory(role=UserRole.driver)
    other = client.post(f"/requests/{request_id}/respond", headers=other_driver["auth"], json={"price": 420})
    assert other.status_code == 200, other.text
    other_id = other.json()["id"]
    intent = {"waypoints": "Бурибай", "expected_terms_version": 0}
    denied = edit(client, driver, ride_id, **intent)
    assert denied.status_code == 409, denied.text
    detail = denied.json()["detail"]
    assert (detail["code"], detail["offers_count"]) == ("ride_stops_offers_open", 1)

    with Session(engine) as session:
        original = session.get(Ride, ride_id)
        assert (original.waypoints, original.terms_version) == ("Ургаза | Бурибай", 0)
        assert session.get(RequestResponse, response_id).status == "offered"
        assert changed_offer_notices(session, passenger, request_id) == []

    assert edit(client, driver, ride_id, **intent, drop_offers=True).json()["detail"]["code"] == "ride_stops_offers_changed"
    consent = {"drop_offers": True, "open_offers_version": detail["open_offers_version"]}
    other_route = edit(client, driver, ride_id, waypoints="", expected_terms_version=0, **consent)
    assert other_route.status_code == 409 and other_route.json()["detail"]["code"] == "ride_stops_offers_changed"
    accepted = edit(client, driver, ride_id, **intent, **consent)
    assert accepted.status_code == 200, accepted.text
    assert accept(client, passenger, response_id).status_code == 409
    repeated = edit(client, driver, ride_id, waypoints="Бурибай", expected_terms_version=1, drop_offers=True)
    assert repeated.status_code == 200 and repeated.json()["terms_version"] == 1, repeated.text
    with Session(engine) as session:
        assert session.get(RequestResponse, response_id).status == "closed"
        assert session.get(RequestResponse, other_id).status == "offered"
        assert session.get(RideRequest, request_id).status == "active"
        assert len(changed_offer_notices(session, passenger, request_id)) == 1


@pytest.mark.parametrize("update", ["new_offer", "counter"])
def test_offer_changes_after_preview_require_fresh_consent(client, user_factory, bound_offers, update):
    driver, passenger, ride_id, request_id, response_id = bound_offers
    intent = {"waypoints": "Бурибай", "expected_terms_version": 0}
    previous = offer_consent(client, driver, ride_id, **intent)
    pending = [response_id]
    if update == "new_offer":
        another = user_factory()
        with Session(engine) as session:
            original = session.get(RideRequest, request_id)
            request = RideRequest(passenger_id=another["id"], from_city=original.from_city,
                                  to_city=original.to_city, seats=original.seats, desired_at=original.desired_at)
            session.add(request)
            session.commit()
            another_id = request.id
        pending.append(offer(client, driver, another_id, ride_id))
    else:
        reply = client.post(f"/responses/{response_id}/counter", headers=passenger["auth"], json={"price": 430})
        assert reply.status_code == 200, reply.text

    refused = edit(client, driver, ride_id, **intent, **previous)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "ride_stops_offers_changed"
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        assert (ride.waypoints, ride.terms_version) == ("Ургаза | Бурибай", 0)
        assert all(session.get(RequestResponse, response).status == "offered" for response in pending)
        assert changed_offer_notices(session, passenger, request_id) == []

    current = offer_consent(client, driver, ride_id, **intent)
    assert current["open_offers_version"] != previous["open_offers_version"]
    applied = edit(client, driver, ride_id, **intent, **current)
    assert applied.status_code == 200 and applied.json()["terms_version"] == 1, applied.text
    with Session(engine) as session:
        assert all(session.get(RequestResponse, response).status == "closed" for response in pending)
        assert len(changed_offer_notices(session, passenger, request_id)) == 1


def changed_offer_notices(session, passenger, request_id):
    return session.exec(select(Notification).where(
        Notification.user_id == passenger["id"], Notification.ref_kind == "request",
        Notification.ref_id == request_id, Notification.title_ru == "Водитель изменил остановки",
    )).all()


def edit(client, driver, ride_id, **body):
    return client.patch(f"/rides/{ride_id}", headers=driver["auth"], json=body)


def offer_consent(client, driver, ride_id, **intent):
    denied = edit(client, driver, ride_id, **intent)
    assert denied.status_code == 409, denied.text
    detail = denied.json()["detail"]
    assert detail["code"] == "ride_stops_offers_open"
    return {"drop_offers": True, "open_offers_version": detail["open_offers_version"]}


def test_owner_capability_and_disabled_feature(client, editable, user_factory, monkeypatch):
    driver, ride, _ = editable
    ride_id = ride["id"]
    owner_records = client.get("/driver/rides", headers=driver["auth"])
    assert owner_records.status_code == 200, owner_records.text
    assert next(row for row in owner_records.json() if row["id"] == ride_id)["can_edit_stops"] is True
    assert client.get(f"/rides/{ride_id}").json().get("can_edit_stops") is None
    spectator = user_factory()
    unsigned = edit(client, spectator, ride_id, waypoints="")
    assert unsigned.status_code == 403, unsigned.text

    monkeypatch.setattr(settings, "rideshare_edit_stops_enabled", False)
    disabled = edit(client, driver, ride_id, waypoints="")
    assert disabled.status_code == 404 and disabled.json()["detail"]["code"] == "ride_stops_unavailable", disabled.text
    ordinary = edit(client, driver, ride_id, comment="Обновил комментарий")
    assert ordinary.status_code == 200 and ordinary.json()["comment"] == "Обновил комментарий", ordinary.text


def overlap(monkeypatch, winner, loser, holding, entering):
    held = Event()
    waiting = Event()
    release = Event()
    holding_module, holding_name = holding
    entering_module, entering_name = entering
    hold = getattr(holding_module, holding_name)
    enter = getattr(entering_module, entering_name)

    def hold_transaction(*args, **kwargs):
        held.set()
        assert release.wait(10), "The concurrent request did not reach its lock"
        return hold(*args, **kwargs)

    def enter_transaction(*args, **kwargs):
        waiting.set()
        return enter(*args, **kwargs)

    monkeypatch.setattr(holding_module, holding_name, hold_transaction)
    monkeypatch.setattr(entering_module, entering_name, enter_transaction)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(winner)
        try:
            assert held.wait(10), "The first request never acquired its lock"
            second = pool.submit(loser)
            assert waiting.wait(10), "The second request never reached the transaction"
        finally:
            release.set()
        return first.result(timeout=20), second.result(timeout=20)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
@pytest.mark.parametrize("edit_wins", [False, True])
def test_edit_and_direct_booking_serialize_on_postgres(client, user_factory, editable, monkeypatch, edit_wins):
    driver, ride, _ = editable
    ride_id = ride["id"]
    passenger = user_factory()

    def change_route():
        return edit(client, driver, ride_id, waypoints="Бурибай", stop_prices=[210],
                    stop_boarding_minutes=[25], expected_terms_version=ride["terms_version"])

    def book():
        return client.post("/bookings", headers=passenger["auth"], json={
            "ride_id": ride_id, "seats": 1, "pickup_stop": "Ургаза",
            "expected_terms_version": ride["terms_version"],
        })

    if edit_wins:
        winner, loser = overlap(monkeypatch, change_route, book,
                                (ride_stop_edit, "close_offers"), (bookings_api, "_book"))
    else:
        winner, loser = overlap(monkeypatch, book, change_route,
                                (ride_seats, "take"), (ride_stop_edit, "lock_offer_requests"))
    assert winner.status_code == 200, winner.text
    assert loser.status_code == 409, loser.text
    with Session(engine) as session:
        stored_ride = session.get(Ride, ride_id)
        bookings = session.exec(select(Booking).where(Booking.ride_id == ride_id)).all()
        if edit_wins:
            assert loser.json()["detail"]["code"] == "ride_terms_changed"
            assert stored_ride.waypoints == "Бурибай" and bookings == []
        else:
            assert loser.json()["detail"]["code"] in {"ride_stops_booked", "ride_terms_changed"}
            assert stored_ride.waypoints == "Ургаза"
            assert [booking.pickup_stop for booking in bookings] == ["Ургаза"]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
@pytest.mark.parametrize("edit_wins", [False, True])
def test_edit_and_offer_acceptance_serialize_on_postgres(client, bound_offers, monkeypatch, edit_wins):
    driver, passenger, ride_id, request_id, response_id = bound_offers
    consent = displayed_offer_body(response_id)
    edit_consent = offer_consent(client, driver, ride_id, waypoints="Бурибай")

    def change_route():
        return edit(client, driver, ride_id, waypoints="Бурибай", **edit_consent)

    def accept_route():
        return client.post(f"/responses/{response_id}/accept", headers=passenger["auth"], json=consent)

    if edit_wins:
        winner, loser = overlap(monkeypatch, change_route, accept_route,
                                (ride_stop_edit, "close_offers"), (requests_api, "_locked_response"))
    else:
        winner, loser = overlap(monkeypatch, accept_route, change_route,
                                (requests_api, "may_ride_together"), (ride_stop_edit, "lock_offer_requests"))
    assert winner.status_code == 200, winner.text
    assert loser.status_code == 409, loser.text
    with Session(engine) as session:
        stored_ride = session.get(Ride, ride_id)
        request = session.get(RideRequest, request_id)
        response = session.get(RequestResponse, response_id)
        bookings = session.exec(select(Booking).where(Booking.ride_id == ride_id)).all()
        if edit_wins:
            assert (stored_ride.waypoints, request.status, response.status) == ("Бурибай", "active", "closed")
            assert bookings == [] and len(changed_offer_notices(session, passenger, request_id)) == 1
        else:
            assert loser.json()["detail"]["code"] == "ride_stops_booked"
            assert (stored_ride.waypoints, request.status, response.status) == ("Ургаза | Бурибай", "matched", "accepted")
            assert [booking.pickup_stop for booking in bookings] == ["Ургаза"]
            assert changed_offer_notices(session, passenger, request_id) == []


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_edit_retries_when_an_offer_for_another_request_appears(client, user_factory, bound_offers, monkeypatch):
    driver, passenger, ride_id, request_id, response_id = bound_offers
    another = user_factory()
    with Session(engine) as session:
        original = session.get(RideRequest, request_id)
        request = RideRequest(passenger_id=another["id"], from_city=original.from_city,
                              to_city=original.to_city, seats=original.seats, desired_at=original.desired_at)
        session.add(request)
        session.commit()
        another_id = request.id

    consent = offer_consent(client, driver, ride_id, waypoints="Бурибай")
    scanned = Event()
    new_offer = Event()
    lock = ride_stop_edit.lock_offer_requests

    def wait_for_new_offer(*args, **kwargs):
        locked = lock(*args, **kwargs)
        assert locked == {request_id}
        scanned.set()
        assert new_offer.wait(10), "The independent offer did not arrive"
        return locked

    monkeypatch.setattr(ride_stop_edit, "lock_offer_requests", wait_for_new_offer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        updating = pool.submit(edit, client, driver, ride_id, waypoints="Бурибай", **consent)
        try:
            assert scanned.wait(10), "The editor did not capture its request locks"
            another_offer = offer(client, driver, another_id, ride_id)
        finally:
            new_offer.set()
        denied = updating.result(timeout=20)
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "ride_stops_offers_changed", denied.text
    with Session(engine) as session:
        assert session.get(Ride, ride_id).waypoints == "Ургаза | Бурибай"
        assert session.get(RequestResponse, response_id).status == "offered"
        assert session.get(RequestResponse, another_offer).status == "offered"
        assert changed_offer_notices(session, passenger, request_id) == []


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_two_editors_can_close_offers_for_the_same_request(client, user_factory, bound_offers, monkeypatch):
    driver, passenger, ride_id, request_id, response_id = bound_offers
    other_driver = user_factory(role=UserRole.driver)
    target_ride, _ = seed_route(other_driver, user_factory())
    other_response = offer(client, other_driver, request_id, target_ride)
    first_consent = offer_consent(client, driver, ride_id, waypoints="Бурибай")
    second_consent = offer_consent(client, other_driver, target_ride, waypoints="Бурибай")
    gate = Barrier(2)
    lock = ride_stop_edit.lock_offer_requests

    def start_both(*args, **kwargs):
        gate.wait(timeout=10)
        return lock(*args, **kwargs)

    monkeypatch.setattr(ride_stop_edit, "lock_offer_requests", start_both)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(edit, client, driver, ride_id, waypoints="Бурибай", **first_consent)
        second = pool.submit(edit, client, other_driver, target_ride, waypoints="Бурибай", **second_consent)
        responses = [first.result(timeout=20), second.result(timeout=20)]
    assert all(reply.status_code == 200 for reply in responses), [reply.text for reply in responses]
    with Session(engine) as session:
        assert session.get(RequestResponse, response_id).status == "closed"
        assert session.get(RequestResponse, other_response).status == "closed"
        assert session.get(RideRequest, request_id).status == "active"
        assert len(changed_offer_notices(session, passenger, request_id)) == 2


def test_closing_offers_rolls_back_if_the_watch_event_cannot_be_written(client, bound_offers, monkeypatch):
    driver, passenger, ride_id, request_id, response_id = bound_offers

    consent = offer_consent(client, driver, ride_id, waypoints="Бурибай")

    def failed_enqueue(*args, **kwargs):
        raise RuntimeError("synthetic event failure")

    monkeypatch.setattr(rides_api, "enqueue_route_watch", failed_enqueue)
    with pytest.raises(RuntimeError, match="synthetic event failure"):
        edit(client, driver, ride_id, waypoints="Бурибай", **consent)
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        assert (ride.waypoints, ride.terms_version) == ("Ургаза | Бурибай", 0)
        assert session.get(RequestResponse, response_id).status == "offered"
        assert changed_offer_notices(session, passenger, request_id) == []


def edit_between_reservation_attempts(monkeypatch, client, driver, ride_id, **intent):
    attempts = []

    def lose_reservation(session, ride, *args, **kwargs):
        attempts.append(ride.id)
        assert attempts == [ride_id], "The booking retried with the former terms"
        session.rollback()
        changed = edit(client, driver, ride_id, **intent)
        assert changed.status_code == 200, changed.text
        return False

    monkeypatch.setattr(ride_seats, "take", lose_reservation)


def test_legacy_booking_not_retried_after_its_stops_change(client, user_factory, stops_enabled, monkeypatch):
    driver = user_factory(role=UserRole.driver)
    passenger = user_factory()
    ride_id, _ = seed_route(driver, passenger)
    edit_between_reservation_attempts(monkeypatch, client, driver, ride_id, waypoints="Бурибай | Ургаза")
    response = client.post("/bookings", headers=passenger["auth"], json={
        "ride_id": ride_id, "seats": 1, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай",
    })
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "ride_terms_changed"
    with Session(engine) as session:
        assert session.get(Ride, ride_id).waypoints == "Бурибай | Ургаза"
        assert session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all() == []


@pytest.mark.parametrize(("contract", "code"), [({}, "price_changed"), ({"expected_terms_version": 0}, "ride_terms_changed")])
def test_booking_not_retried_after_its_price_changes(client, user_factory, editable, monkeypatch, contract, code):
    driver, ride, _ = editable
    passenger = user_factory()
    ride_id = ride["id"]
    edit_between_reservation_attempts(monkeypatch, client, driver, ride_id, price=450)
    response = client.post("/bookings", headers=passenger["auth"], json={
        "ride_id": ride_id, "seats": 1, "pickup_stop": "Ургаза", **contract,
    })
    assert response.status_code == 409 and response.json()["detail"]["code"] == code, response.text
    with Session(engine) as session:
        assert session.get(Ride, ride_id).price == 450
        assert session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all() == []


def test_final_write_checks_for_live_bookings_again(client, editable, user_factory, monkeypatch):
    driver, ride, _ = editable
    ride_id = ride["id"]
    passenger = user_factory()
    write_terms = ride_seats.write_terms

    def insert_before_write(session, current, legs, **kwargs):
        session.add(Booking(ride_id=current.id, passenger_id=passenger["id"], status=BookingStatus.confirmed))
        session.flush()
        return write_terms(session, current, legs, **kwargs)

    monkeypatch.setattr(ride_seats, "write_terms", insert_before_write)
    refused = edit(client, driver, ride_id, waypoints="Бурибай", stop_prices=[214], stop_boarding_minutes=[15])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "ride_terms_changed", refused.text
    with Session(engine) as session:
        assert session.get(Ride, ride_id).waypoints == "Ургаза"
        assert session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all() == []
        assert len(session.exec(select(RouteWatchEvent.id).where(RouteWatchEvent.ride_id == ride_id)).all()) == 1


@pytest.mark.parametrize("status", [
    BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard,
    BookingStatus.cancelled, BookingStatus.done,
])
def test_stop_edit_uses_live_booking_status_and_allows_an_exact_repeat(client, editable, user_factory, status):
    driver, ride, _ = editable
    ride_id = ride["id"]
    passenger = user_factory()
    with Session(engine) as session:
        booking = Booking(ride_id=ride_id, passenger_id=passenger["id"], status=status,
                          pickup_stop="Ургаза", dropoff_stop="")
        session.add(booking)
        session.commit()
        booking_id = booking.id
    unchanged = edit(client, driver, ride_id, waypoints=" Ургаза  ", stop_prices=[200], stop_boarding_minutes=[20])
    assert unchanged.status_code == 200 and unchanged.json()["terms_version"] == ride["terms_version"], unchanged.text
    changed = edit(client, driver, ride_id, waypoints="", stop_prices=[], stop_boarding_minutes=[])
    if status in (BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard):
        assert changed.status_code == 409 and changed.json()["detail"]["code"] == "ride_stops_booked", changed.text
    else:
        assert changed.status_code == 200, changed.text
        result = changed.json()
        assert (result["waypoints"], result["stop_prices"], result["stop_boarding_minutes"]) == ("", [], [])
        with Session(engine) as session:
            booking = session.get(Booking, booking_id)
            assert (booking.status, booking.pickup_stop) == (status, "Ургаза")


def test_stop_edit_requires_explicit_time_update_and_logs_the_successful_text(client, editable, monkeypatch):
    driver, ride, _ = editable
    ride_id = ride["id"]
    marked = []
    flag_calls = []

    def moderate(text, *, check_contact):
        marked.append((text, check_contact))
        return "profanity"

    monkeypatch.setattr(rides_api, "moderate_text", moderate)
    monkeypatch.setattr(rides_api, "record_open_text_flag", lambda *args, **kwargs: flag_calls.append((args, kwargs)))
    refused = edit(client, driver, ride_id, waypoints="Бурибай", stop_prices=[])
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "stop_boarding_times_required", refused.text
    assert marked == flag_calls == []
    accepted = edit(client, driver, ride_id, waypoints="Бурибай", stop_prices=[], stop_boarding_minutes=[25])
    assert accepted.status_code == 200, accepted.text
    assert marked == [("Бурибай", False)]
    (args, fields), = flag_calls
    assert args == ("profanity", driver["id"])
    assert (fields["place"], fields["ref_id"]) == ("waypoints", ride_id)
