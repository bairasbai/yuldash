"""V52-05: an explicit driver promise consumes only the equipment and seats it covers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from queue import Queue
from threading import Barrier, Event
from time import monotonic
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app import rideshare_child_restraint_stock
from app.cancel_reason_text import CHILD_RESTRAINT_CANCEL_REASON
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Incident, Payment, Ride, UserRole
from app.routers import drivers
from test_flows import _publish
from test_manual_ride_booking import _noon_tomorrow


COMMAND = "/bookings/with-child-restraint/commands/v1"
BOOKING_POLICY = "rideshare_booking_policy_v52"
CHOICE_FLAG = "rideshare_child_restraint_booking_enabled"
DRIVER_FLAG = "rideshare_child_restraint_driver_enabled"
PRICE = 500
CAPACITY = 4
CAR = {
    "car_make": "Lada",
    "car_model": "Granta",
    "car_color": "белая",
    "car_plate": "А123БВ102",
    "seats": CAPACITY,
}
SEAT = {"seats": 1, "boosters": 0}
BOOSTER = {"seats": 0, "boosters": 1}
MIXED = {"seats": 1, "boosters": 1}
EMPTY = {"seats": 0, "boosters": 0}


@pytest.fixture
def scene(client, user_factory, monkeypatch):
    for flag in (
        BOOKING_POLICY, CHOICE_FLAG, DRIVER_FLAG, "rideshare_booking_traveler_count_enabled",
        "rideshare_boarding_assistance_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    driver = user_factory("Синтетический водитель с креслом", role=UserRole.driver)
    passenger = user_factory("Синтетический пассажир с креслом")
    _ok(_car(client, driver))
    ride = _publish(
        client, driver, frm="Сибай", to="Акъяр", seats=CAPACITY, price=PRICE,
        depart_at=_noon_tomorrow(), waypoints="Ургаза | Бурибай", child_seat=True,
        stop_boarding_minutes=[20, 40],
    )
    return driver, passenger, ride["id"]


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def _conflict(response, code=None):
    assert response.status_code == 409, response.text
    if code:
        assert response.json()["detail"]["code"] == code


def _ride(rid):
    with Session(engine) as session:
        return session.get(Ride, rid)


def _bookings(rid):
    with Session(engine) as session:
        return session.exec(select(Booking).where(Booking.ride_id == rid)).all()


def _car(client, driver, **changes):
    return client.post("/driver/profile", headers=driver["auth"], json={**CAR, **changes})


def _key():
    return "cmd1_" + uuid4().hex


def _wire_post(client, actor, path, body=None, *, key=None):
    return client.post(path, headers={**actor["auth"], "Idempotency-Key": key or _key()}, json=body)


def _stock(client, driver, rid, stock, *, version=None):
    return client.post(f"/rides/{rid}/child-restraint-stock", headers=driver["auth"], json={
        "expected_terms_version": _ride(rid).terms_version if version is None else version,
        "stock": stock,
    })


def _request(client, passenger, rid, equipment=SEAT, *, key=None, **fields):
    return _wire_post(client, passenger, COMMAND, {
        "ride_id": rid,
        "child_restraint_mode": "driver",
        "child_restraint_request": equipment,
        "pickup_stop": "Сибай",
        "expected_terms_version": _ride(rid).terms_version,
        **fields,
    }, key=key)


def _ack(client, driver, rid, bid, *, key=None, version=None, **fields):
    return _wire_post(client, driver, f"/bookings/{bid}/commands/v1/confirm-child-restraint", {
        "child_restraint_confirmed": True,
        "expected_terms_version": _ride(rid).terms_version if version is None else version,
        **fields,
    }, key=key)


def _views(client, driver, passenger, bid):
    for actor in (driver, passenger):
        yield _ok(client.get(f"/bookings/{bid}/details", headers=actor["auth"]))
    driver_rows = _ok(client.get("/driver/bookings", headers=driver["auth"]))
    yield next(row for row in driver_rows if row["booking_id"] == bid)
    passenger_rows = _ok(client.get("/bookings/mine", headers=passenger["auth"]))
    yield next(row for row in passenger_rows if row["id"] == bid)


def _assert_promise(payload, request, *, confirmed):
    assert payload["child_restraint_request"] == request
    assert payload["child_restraint_confirmed"] is confirmed


def _assert_private_fields_hidden(payload):
    assert payload.get("child_restraint_request") is None
    assert payload.get("child_restraint_confirmed") in (None, False)


@pytest.mark.parametrize("flag", [BOOKING_POLICY, CHOICE_FLAG, DRIVER_FLAG])
def test_capability_stock_and_request_require_all_three_switches(client, scene, monkeypatch, flag):
    driver, passenger, rid = scene
    assert _ok(client.get("/bookings/capabilities"))["driver_child_restraint"] is True
    _ok(_stock(client, driver, rid, SEAT))
    monkeypatch.setattr(settings, flag, False)
    response = client.get("/bookings/capabilities")
    assert response.headers["Cache-Control"] == "no-store"
    assert "driver_child_restraint" not in _ok(response)
    assert _ok(client.get(f"/rides/{rid}")).get("child_restraint_stock") is None
    original_version = _ride(rid).terms_version
    _conflict(_stock(client, driver, rid, MIXED))
    _conflict(_request(client, passenger, rid))
    assert _bookings(rid) == []
    assert _ride(rid).terms_version == original_version


def test_stock_requires_owner_fresh_terms_and_an_active_ride(client, scene, user_factory):
    driver, passenger, rid = scene
    other_driver = user_factory("Другой синтетический водитель", role=UserRole.driver)
    original = _ride(rid).terms_version
    public = _ok(client.get(f"/rides/{rid}"))
    assert public["child_seat"] is True
    assert public.get("child_restraint_stock") is None
    _conflict(_request(client, passenger, rid))
    assert _bookings(rid) == []
    assert _stock(client, other_driver, rid, MIXED).status_code == 404
    configured = _ok(_stock(client, driver, rid, MIXED))
    assert configured == {"stock": MIXED, "terms_version": original + 1}
    assert _ride(rid).terms_version == configured["terms_version"]
    assert _ok(_stock(client, driver, rid, MIXED, version=original)) == configured
    _conflict(_stock(client, driver, rid, SEAT, version=original), "ride_terms_changed")
    _conflict(_request(client, passenger, rid, expected_terms_version=original), "ride_terms_changed")
    assert _ok(client.get(f"/rides/{rid}"))["child_restraint_stock"] == MIXED
    _ok(client.post(f"/rides/{rid}/depart", headers=driver["auth"]))
    _conflict(_stock(client, driver, rid, SEAT))


def test_request_ack_replay_visibility_and_no_payment(client, scene, user_factory, monkeypatch):
    driver, passenger, rid = scene
    stranger = user_factory("Посторонний синтетический водитель", role=UserRole.driver)
    version = _ok(_stock(client, driver, rid, MIXED))["terms_version"]
    request_key, ack_key = _key(), _key()
    pending = _ok(_request(client, passenger, rid, key=request_key))
    bid = pending["id"]
    _assert_promise(pending, SEAT, confirmed=False)
    assert pending["status"] == "pending"
    assert _ride(rid).seats_left == CAPACITY
    assert _ok(_request(client, passenger, rid, key=request_key))["id"] == bid
    _conflict(_request(client, passenger, rid, BOOSTER, key=request_key), "idempotency_key_reused")
    _conflict(_request(client, passenger, rid, BOOSTER))
    assert _ride(rid).seats_left == CAPACITY
    for view in _views(client, driver, passenger, bid):
        _assert_promise(view, SEAT, confirmed=False)
    for actor in (stranger, passenger):
        assert _ack(client, actor, rid, bid).status_code == 403
    denied = client.get(f"/bookings/{bid}/details", headers=stranger["auth"])
    assert denied.status_code == 403
    assert "child_restraint_request" not in denied.text
    assert _ok(client.get("/driver/bookings", headers=stranger["auth"])) == []
    assert _ack(client, driver, rid, bid, child_restraint_confirmed=False).status_code == 422
    missing_key = client.post(
        f"/bookings/{bid}/commands/v1/confirm-child-restraint", headers=driver["auth"],
        json={"child_restraint_confirmed": True, "expected_terms_version": version},
    )
    assert missing_key.status_code == 422
    _conflict(_ack(client, driver, rid, bid, version=version + 1), "ride_terms_changed")
    assert _ride(rid).seats_left == CAPACITY
    confirmed = _ok(_ack(client, driver, rid, bid, key=ack_key, version=version))
    _assert_promise(confirmed, SEAT, confirmed=True)
    assert confirmed["status"] == "confirmed"
    replayed = _ok(_ack(client, driver, rid, bid, key=ack_key, version=version))
    assert replayed["id"] == bid and replayed["status"] == "confirmed"
    _assert_promise(replayed, SEAT, confirmed=True)
    _conflict(_ack(client, driver, rid, bid, key=ack_key, version=version + 1), "idempotency_key_reused")
    assert _ride(rid).seats_left == CAPACITY - 1

    monkeypatch.setattr(settings, DRIVER_FLAG, False)
    for view in _views(client, driver, passenger, bid):
        _assert_promise(view, SEAT, confirmed=True)
    public = _ok(client.get(f"/rides/{rid}"))
    assert "child_restraint_request" not in public
    assert "child_restraint_confirmed" not in public
    closed = _ok(client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"]))
    _assert_private_fields_hidden(closed)
    for view in _views(client, driver, passenger, bid):
        _assert_private_fields_hidden(view)
    assert _ride(rid).seats_left == CAPACITY
    row, = _bookings(rid)
    assert (row.id, row.status, row.price, row.pay_amount, row.paid) == (
        bid, BookingStatus.cancelled, PRICE, PRICE, False,
    )
    with Session(engine) as session:
        assert not session.exec(select(Payment.id).where(Payment.booking_id == bid)).all()


def test_driver_must_ack_both_restraint_and_boarding_assistance(client, scene):
    driver, passenger, rid = scene
    _ok(_stock(client, driver, rid, SEAT))
    bid = _ok(_request(client, passenger, rid, boarding_assistance=True))["id"]
    base = f"/bookings/{bid}"
    for reply in (
        client.post(base + "/confirm", headers=driver["auth"]),
        _wire_post(client, driver, base + "/commands/v1/confirm"),
        _wire_post(client, driver, base + "/commands/v1/confirm-boarding-assistance",
                   {"boarding_assistance_seen": True}),
    ):
        _conflict(reply, "booking_child_restraint_ack_required")
    _conflict(_ack(client, driver, rid, bid), "booking_boarding_assistance_ack_required")
    assert _ride(rid).seats_left == CAPACITY
    confirmed = _ok(_ack(client, driver, rid, bid, boarding_assistance_seen=True))
    assert confirmed["status"] == "confirmed"
    _assert_promise(confirmed, SEAT, confirmed=True)
    assert _ride(rid).seats_left == CAPACITY - 1


@pytest.mark.parametrize("equipment,fields", [
    (EMPTY, {}),
    ({"seats": True, "boosters": 0}, {}),
    ({"seats": -1, "boosters": 1}, {}),
    (MIXED, {}),
    (MIXED, {"seats": 2}),
    (MIXED, {"traveler_count": 1}),
    (MIXED, {"seats": 2, "traveler_count": 1, "baggage_seats": 1, "large_baggage": True}),
    (MIXED, {"traveler_name": "Синтетический близкий"}),
])
def test_equipment_requires_valid_counts_and_explicit_travelers(client, scene, equipment, fields):
    driver, passenger, rid = scene
    _ok(_stock(client, driver, rid, MIXED))
    refused = _request(client, passenger, rid, equipment, **fields)
    assert refused.status_code == 422, refused.text
    assert _bookings(rid) == []
    assert _ride(rid).seats_left == CAPACITY


@pytest.mark.parametrize("equipment,fields,places", [
    (MIXED, {"seats": 2, "traveler_count": 2}, 2),
    (BOOSTER, {"traveler_name": "Синтетический близкий"}, 1),
])
def test_explicit_travelers_and_single_device_for_a_relative(client, scene, equipment, fields, places):
    driver, passenger, rid = scene
    _ok(_stock(client, driver, rid, MIXED))
    booked = _ok(_request(client, passenger, rid, equipment, **fields))
    assert _ride(rid).seats_left == CAPACITY
    _assert_promise(_ok(_ack(client, driver, rid, booked["id"])), equipment, confirmed=True)
    assert _ride(rid).seats_left == CAPACITY - places


def test_full_trip_capacity_is_rechecked_after_pending_request(client, scene, user_factory):
    driver, passenger, rid = scene
    _ok(_stock(client, driver, rid, SEAT))
    bid = _ok(_request(client, passenger, rid))["id"]
    other = user_factory("Синтетическая группа")
    filled = _ok(client.post("/bookings", headers=other["auth"], json={
        "ride_id": rid, "seats": CAPACITY, "pickup_stop": "Сибай",
    }))
    assert filled["id"] != bid
    assert _ride(rid).seats_left == 0
    _conflict(_ack(client, driver, rid, bid), "manual_booking_seats_taken")
    assert _ride(rid).seats_left == 0
    waiting = next(row for row in _bookings(rid) if row.id == bid)
    assert waiting.status == BookingStatus.pending


def test_stock_is_independent_by_device_and_reusable_on_the_next_segment(client, scene, user_factory):
    driver, passenger, rid = scene
    others = [user_factory(f"Синтетический пассажир участка {i}") for i in range(3)]
    _ok(_stock(client, driver, rid, MIXED))
    first = _ok(_request(client, passenger, rid, dropoff_stop="Ургаза"))
    booster = _ok(_request(client, others[0], rid, BOOSTER))
    adjoining = _ok(_request(client, others[1], rid, pickup_stop="Ургаза"))
    overlapping = _ok(_request(client, others[2], rid, dropoff_stop="Бурибай"))
    assert _ride(rid).leg_free == "4,4,4"
    for booking in (first, booster, adjoining):
        assert _ok(_ack(client, driver, rid, booking["id"]))["status"] == "confirmed"
    assert _ride(rid).leg_free == "2,2,2"
    _conflict(_ack(client, driver, rid, overlapping["id"]))
    _conflict(_stock(client, driver, rid, BOOSTER))
    assert _ok(client.get(f"/rides/{rid}"))["child_restraint_stock"] == MIXED
    for actor, booking in ((passenger, first), (others[1], adjoining)):
        _ok(client.post(f"/bookings/{booking['id']}/cancel", headers=actor["auth"]))
    assert _ok(_ack(client, driver, rid, overlapping["id"]))["status"] == "confirmed"
    assert _ride(rid).leg_free == "2,2,3"


def test_onboard_promise_still_holds_equipment(client, scene, user_factory):
    driver, passenger, rid = scene
    other = user_factory("Пассажир после посадки другого")
    _ok(_stock(client, driver, rid, SEAT))
    first = _ok(_request(client, passenger, rid))
    second = _ok(_request(client, other, rid))
    _ok(_ack(client, driver, rid, first["id"]))
    with Session(engine) as session:
        boarded = session.get(Booking, first["id"])
        boarded.status = BookingStatus.onboard
        session.add(boarded)
        session.commit()
    _conflict(_stock(client, driver, rid, EMPTY), "child_restraint_stock_committed")
    _conflict(_ack(client, driver, rid, second["id"]), "child_restraint_capacity_taken")
    _assert_promise(_ok(client.get(f"/bookings/{first['id']}/details", headers=passenger["auth"])),
                    SEAT, confirmed=True)
    assert _ride(rid).seats_left == CAPACITY - 1


def test_stock_can_decrease_until_the_driver_makes_a_promise(client, scene):
    driver, passenger, rid = scene
    original = _ok(_stock(client, driver, rid, MIXED))["terms_version"]
    bid = _ok(_request(client, passenger, rid))["id"]
    reduced = _ok(_stock(client, driver, rid, BOOSTER))["terms_version"]
    assert reduced == original + 1
    _conflict(_ack(client, driver, rid, bid, version=original), "ride_terms_changed")
    _conflict(_ack(client, driver, rid, bid, version=reduced))
    assert _ride(rid).seats_left == CAPACITY
    _ok(_stock(client, driver, rid, SEAT))
    _ok(_ack(client, driver, rid, bid))
    _conflict(_stock(client, driver, rid, EMPTY))
    assert _ride(rid).seats_left == CAPACITY - 1


def test_switching_car_invalidates_stock_and_cannot_break_a_live_promise(client, scene, user_factory):
    driver, passenger, rid = scene
    other = user_factory("Синтетический пассажир после смены машины")
    _ok(_stock(client, driver, rid, SEAT))
    bid = _ok(_request(client, passenger, rid))["id"]
    _ok(_car(client, driver, car_model="Vesta"))
    assert _ok(client.get(f"/rides/{rid}")).get("child_restraint_stock") is None
    _conflict(_request(client, other, rid))
    _conflict(_ack(client, driver, rid, bid))
    assert _ride(rid).seats_left == CAPACITY
    _ok(_stock(client, driver, rid, SEAT))
    _ok(_ack(client, driver, rid, bid))
    _conflict(_car(client, driver, car_model="Vesta", car_plate="В234АА102"))
    assert _ok(client.get(f"/rides/{rid}"))["child_restraint_stock"] == SEAT
    _assert_promise(_ok(client.get(f"/bookings/{bid}/details", headers=passenger["auth"])),
                    SEAT, confirmed=True)
    _ok(client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"]))
    _ok(_car(client, driver, car_model="Vesta", car_plate="В234АА102"))
    assert _ok(client.get(f"/rides/{rid}")).get("child_restraint_stock") is None


def test_driver_cannot_use_passenger_child_restraint_refusal_for_a_driver_promise(client, scene, monkeypatch):
    driver, passenger, rid = scene
    monkeypatch.setattr(settings, "rideshare_child_restraint_refusal_enabled", True)
    _ok(_stock(client, driver, rid, SEAT))
    bid = _ok(_request(client, passenger, rid))["id"]
    _ok(_ack(client, driver, rid, bid))
    row, = _bookings(rid)
    denied = _wire_post(client, driver, f"/bookings/{bid}/commands/v1/cancel", {
        "reason": CHILD_RESTRAINT_CANCEL_REASON,
        "expected_meet_version": row.meet_version,
    })
    _conflict(denied, "child_restraint_refusal_unavailable")
    row, = _bookings(rid)
    assert row.status == BookingStatus.confirmed
    assert _ride(rid).seats_left == CAPACITY - 1
    with Session(engine) as session:
        assert not session.exec(select(Incident.id).where(Incident.booking_id == bid)).all()


@pytest.mark.parametrize("confirmed", [False, True])
def test_reschedule_cannot_silently_grant_or_discard_a_promise(client, scene, monkeypatch, confirmed):
    driver, passenger, rid = scene
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    _ok(_stock(client, driver, rid, SEAT))
    bid = _ok(_request(client, passenger, rid))["id"]
    if confirmed:
        _ok(_ack(client, driver, rid, bid))
    original = _ride(rid).terms_version
    departure = (_ride(rid).depart_at + timedelta(minutes=45)).replace(tzinfo=timezone.utc)
    _ok(client.post(f"/rides/{rid}/reschedule", headers=driver["auth"], json={
        "depart_at": departure.isoformat(),
        "expected_terms_version": original,
    }))
    details_url = f"/bookings/{bid}/details"
    moved = _ok(client.get(details_url, headers=passenger["auth"]))
    _assert_promise(moved, SEAT, confirmed=confirmed)
    offer = moved["schedule_offer"]
    assert offer is not None
    _ok(client.post(f"/bookings/{bid}/reschedule-answer", headers=passenger["auth"],
                    json={"version": offer["version"], "accept": True}))
    changed = _ok(client.get(details_url, headers=passenger["auth"]))
    _assert_promise(changed, SEAT, confirmed=confirmed)
    if not confirmed:
        _conflict(_ack(client, driver, rid, bid, version=original), "ride_terms_changed")
        _assert_promise(_ok(_ack(client, driver, rid, bid)), SEAT, confirmed=True)
    assert _ride(rid).seats_left == CAPACITY - 1


def _race(first, second):
    barrier = Barrier(2, timeout=10)

    def start(operation):
        barrier.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(start, operation) for operation in (first, second)]
        replies = [future.result(timeout=20) for future in futures]
    assert sorted(reply.status_code for reply in replies) == [200, 409], [reply.text for reply in replies]
    return replies


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_two_acknowledgements_cannot_claim_the_last_device(client, scene, user_factory):
    driver, passenger, rid = scene
    other = user_factory("Второй пассажир на последнее кресло")
    version = _ok(_stock(client, driver, rid, SEAT))["terms_version"]
    first = _ok(_request(client, passenger, rid))["id"]
    second = _ok(_request(client, other, rid))["id"]
    replies = _race(
        lambda: _ack(client, driver, rid, first, version=version),
        lambda: _ack(client, driver, rid, second, version=version),
    )
    winner = next(reply.json()["id"] for reply in replies if reply.status_code == 200)
    confirmed = [row.id for row in _bookings(rid) if row.status == BookingStatus.confirmed]
    assert confirmed == [winner]
    assert _ride(rid).seats_left == CAPACITY - 1


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_last_device_acknowledgement_and_stock_reduction_cannot_both_win(client, scene):
    driver, passenger, rid = scene
    version = _ok(_stock(client, driver, rid, SEAT))["terms_version"]
    bid = _ok(_request(client, passenger, rid))["id"]
    acknowledgement, _ = _race(
        lambda: _ack(client, driver, rid, bid, version=version),
        lambda: _stock(client, driver, rid, EMPTY, version=version),
    )
    winner_is_ack = acknowledgement.status_code == 200
    booking, = _bookings(rid)
    assert booking.status == (BookingStatus.confirmed if winner_is_ack else BookingStatus.pending)
    assert _ride(rid).seats_left == CAPACITY - int(winner_is_ack)
    assert _ok(client.get(f"/rides/{rid}"))["child_restraint_stock"] == (SEAT if winner_is_ack else EMPTY)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
@pytest.mark.parametrize("first_action", ["car", "confirm"])
def test_car_change_and_last_ack_wait_for_the_same_vehicle_lock(client, scene, monkeypatch, first_action):
    driver, passenger, rid = scene
    version = _ok(_stock(client, driver, rid, SEAT))["terms_version"]
    bid = _ok(_request(client, passenger, rid, expected_booking_mode="manual"))["id"]
    assert _ride(rid).seats_left == CAPACITY
    operations = {
        "car": lambda: _car(client, driver, car_model="Vesta"),
        "confirm": lambda: _ack(client, driver, rid, bid, version=version),
    }
    second_action = "confirm" if first_action == "car" else "car"
    lock_vehicle_profile = rideshare_child_restraint_stock.lock_vehicle_profile
    pids = Queue()
    first_locked, release = Event(), Event()

    def probe(action, session, driver_id):
        session.execute(text("SET LOCAL statement_timeout = '15s'"))
        pids.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
        profile = lock_vehicle_profile(session, driver_id)
        if action == first_action:
            first_locked.set()
            assert release.wait(12), "The test did not release the vehicle lock"
        return profile

    monkeypatch.setattr(drivers, "lock_vehicle_profile", lambda session, uid: probe("car", session, uid))
    monkeypatch.setattr(rideshare_child_restraint_stock, "lock_vehicle_profile",
                        lambda session, uid: probe("confirm", session, uid))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(operations[first_action])
        try:
            assert first_locked.wait(5), "The first request did not acquire the vehicle lock"
            owner_pid = pids.get(timeout=5)
            second = pool.submit(operations[second_action])
            waiting_pid = pids.get(timeout=5)
            assert owner_pid != waiting_pid
            deadline = monotonic() + 5
            with Session(engine) as observer:
                while monotonic() < deadline and not second.done():
                    blockers = observer.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": waiting_pid},
                    ).scalar_one()
                    if owner_pid in blockers:
                        break
                    release.wait(0.02)
                else:
                    pytest.fail("The second request did not wait on the first vehicle transaction")
        finally:
            release.set()
        _ok(first.result(timeout=15))
        _conflict(second.result(timeout=15), "child_restraint_stock_unavailable"
                  if first_action == "car" else "child_restraint_vehicle_committed")

    confirmed = first_action == "confirm"
    booking, = _bookings(rid)
    assert booking.status == (BookingStatus.confirmed if confirmed else BookingStatus.pending)
    assert _ride(rid).seats_left == CAPACITY - int(confirmed)
    assert _ok(client.get(f"/rides/{rid}")).get("child_restraint_stock") == (SEAT if confirmed else None)
