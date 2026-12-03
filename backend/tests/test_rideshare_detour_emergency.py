"""Safety regression for cancelling an agreed detour after the ride has left."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import rideshare_disruption, services
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Incident, Ride, RideStatus, UserRole
from app.ride_stops import stop_point
from app.routers import bookings, rides, safety
from app.safety_logic import is_late_cancel
from app.timeutil import utcnow
from test_cancel_in_transit_honest import _board
from test_rideshare_detour_agreement import _agree, _confirm, _propose, trip as agreement_trip


trip = agreement_trip


@pytest.fixture
def agreed_trip(client, trip):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    offered = _propose(client, passenger, bid, point)
    assert offered.status_code == 200, offered.text
    agreement = _agree(client, driver, bid)
    assert agreement.status_code == 200, agreement.text
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        ride.depart_at = utcnow() + timedelta(minutes=2)
        session.add(ride)
        session.commit()
    return driver, passenger, rid, bid


def _depart(client, driver, rid):
    response = client.post(f"/rides/{rid}/depart", headers=driver["auth"])
    assert response.status_code == 200 and response.json()["actual_departed_at"], response.text


def _keyed(actor):
    return {**actor["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex}


@pytest.mark.parametrize("whole_ride", [False, True], ids=["booking", "ride"])
@pytest.mark.parametrize("versioned", [False, True], ids=["legacy", "v1"])
@pytest.mark.parametrize("boarded", [False, True], ids=["confirmed", "onboard"])
def test_driver_cannot_cancel_agreed_detour_after_departure(client, agreed_trip, monkeypatch,
                                                            whole_ride, versioned, boarded):
    driver, _, rid, bid = agreed_trip
    _depart(client, driver, rid)
    if boarded:
        _board(client, driver, bid)
    # A rollback of feature rollout still preserves agreements already made.
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    with Session(engine) as session:
        before = session.get(Ride, rid).leg_free
    base = f"/rides/{rid}" if whole_ride else f"/bookings/{bid}"
    prefix = base + ("/commands/v1" if versioned else "")
    headers = _keyed(driver) if versioned else driver["auth"]
    args = {} if whole_ride else {"json": {"reason": "safety"}}
    result = client.post(prefix + "/cancel", headers=headers, **args)
    assert result.status_code == 409 and result.json()["detail"]["code"] == "detour_emergency_required"
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        booking = session.get(Booking, bid)
        assert ride.status == RideStatus.active and ride.leg_free == before
        assert booking.status == (BookingStatus.onboard if boarded else BookingStatus.confirmed)
        assert booking.cancelled_at is None


@pytest.mark.parametrize("whole_ride", [False, True], ids=["booking", "ride"])
@pytest.mark.parametrize("boarded", [False, True], ids=["confirmed", "onboard"])
def test_emergency_cancellation_records_once_and_keeps_help(client, agreed_trip, monkeypatch, whole_ride, boarded):
    driver, passenger, rid, bid = agreed_trip
    _depart(client, driver, rid)
    if boarded:
        _board(client, driver, bid)
    monkeypatch.setattr(settings, "rideshare_disruption_enabled", True)
    monkeypatch.setattr(services, "notify_admin_telegram", lambda *args, **kwargs: True)
    monkeypatch.setattr(safety, "notify_admin_telegram", lambda *args, **kwargs: True)
    monkeypatch.setattr(safety, "_send_sos_sms", lambda *args, **kwargs: None)
    alerts = []

    def note(_session, user_id, kind, title_ru, title_ba, body_ru, body_ba, **kwargs):
        alerts.append((user_id, kind, kwargs.get("urgent", False), body_ru))

    monkeypatch.setattr(bookings, "push_notification", note)
    monkeypatch.setattr(rides, "push_notification", note)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        price_before = booking.price, booking.pay_amount, booking.paid
        terms_before = booking.detour_agreements_json
    if whole_ride:
        path = f"/rides/{rid}/commands/v1/emergency-cancel"
        payload, changed_payload = {"cause": "impassable_road"}, {"cause": "accident"}
        expected = "detour_emergency_impassable_road"
    else:
        path = f"/bookings/{bid}/commands/v1/cancel"
        payload, changed_payload = {"detour_emergency": "breakdown"}, {"detour_emergency": "accident"}
        expected = "detour_emergency_breakdown"
    headers = _keyed(driver)
    cancelled = client.post(path, headers=headers, json=payload)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled", cancelled.text
    with Session(engine) as session:
        old_stamp = session.get(Booking, bid).cancelled_at
        old_free = session.get(Ride, rid).leg_free
    assert client.post(path, headers=headers, json=payload).status_code == 200
    assert client.post(path, headers=_keyed(driver), json=changed_payload).status_code == 200
    reused = client.post(path, headers=headers, json=changed_payload)
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "idempotency_key_reused"
    if whole_ride:
        ordinary = client.post(f"/rides/{rid}/commands/v1/cancel", headers=headers)
        assert ordinary.status_code == 409 and ordinary.json()["detail"]["code"] == "idempotency_key_reused"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        assert booking.cancel_reason == expected and booking.cancelled_at == old_stamp
        assert booking.cancelled_by == driver["id"] and ride.leg_free == old_free
        assert booking.detour_agreements_json == terms_before
        assert (booking.price, booking.pay_amount, booking.paid) == price_before
        assert not is_late_cancel(booking, ride)
        assert session.exec(select(Incident).where(
            Incident.booking_id == bid, Incident.type == rideshare_disruption.INCIDENT_TYPE,
        )).first() is None
    to_passenger = [entry for entry in alerts if entry[0] == passenger["id"]]
    assert len(to_passenger) == 1 and to_passenger[0][2] is boarded
    if not boarded:
        assert "помощь" in to_passenger[0][3]
    state = client.get(f"/bookings/{bid}/role", headers=passenger["auth"]).json()
    assert state["cancelled_in_transit"] is boarded and state["problem_report_sec"] > 0
    if boarded:
        sos = client.post("/sos", headers=passenger["auth"], json={"category": "other", "booking_id": bid})
        assert sos.status_code == 200, sos.text


def test_no_show_cannot_bypass_agreed_pickup_after_departure(client, agreed_trip):
    driver, _, rid, bid = agreed_trip
    _depart(client, driver, rid)
    for prefix, headers in ((f"/bookings/{bid}", driver["auth"]),
                            (f"/bookings/{bid}/commands/v1", _keyed(driver))):
        response = client.post(prefix + "/no-show", headers=headers)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "detour_pickup_review_required"
    response = client.post(f"/bookings/{bid}/cancel", headers=driver["auth"], json={"reason": "no_show"})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "detour_pickup_review_required"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.confirmed and not booking.no_show


def test_mixed_ride_keeps_both_bookings_on_refusal_and_records_one_emergency(client, agreed_trip, user_factory):
    driver, _, rid, bid = agreed_trip
    second = user_factory("Пассажир без заезда")
    created = client.post("/bookings", headers=second["auth"], json={
        "ride_id": rid, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай",
    })
    assert created.status_code == 200, created.text
    other_bid = created.json()["id"]
    _confirm(client, driver, other_bid)
    _depart(client, driver, rid)
    refused = client.post(f"/rides/{rid}/cancel", headers=driver["auth"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "detour_emergency_required"
    with Session(engine) as session:
        assert all(session.get(Booking, item).status == BookingStatus.confirmed for item in (bid, other_bid))
    cancelled = client.post(f"/rides/{rid}/commands/v1/emergency-cancel",
                            headers=_keyed(driver), json={"cause": "accident"})
    assert cancelled.status_code == 200, cancelled.text
    with Session(engine) as session:
        affected = [session.get(Booking, item) for item in (bid, other_bid)]
        assert {booking.cancel_reason for booking in affected} == {"detour_emergency_accident"}
        assert len({booking.cancelled_at for booking in affected}) == 1
        assert {booking.cancelled_by for booking in affected} == {driver["id"]}


def test_departure_changes_driver_preview_for_agreed_dropoff(client, trip):
    driver, passenger, rid, bid, _ = trip
    _confirm(client, driver, bid)
    with Session(engine) as session:
        stop = stop_point(session.get(Ride, rid), "Бурибай")
        assert stop is not None
        point = {"lat": stop.lat, "lng": stop.lng}
    offered = _propose(client, passenger, bid, point, kind="dropoff", fallback="Бурибай")
    assert offered.status_code == 200, offered.text
    assert _agree(client, driver, bid).status_code == 200
    preview = f"/bookings/{bid}/cancel-preview"
    before = client.get(preview, headers=driver["auth"]).json()
    assert "detour_emergency_required" not in before
    _depart(client, driver, rid)
    after = client.get(preview, headers=driver["auth"]).json()
    assert after["detour_emergency_required"] is True and after["terms_key"] != before["terms_key"]
    assert "detour_emergency_required" not in client.get(preview, headers=passenger["auth"]).json()
    changed = client.post(f"/bookings/{bid}/commands/v1/cancel", headers=_keyed(driver),
                          json={"expected_terms_key": before["terms_key"]})
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "cancel_terms_changed"


def test_emergency_requires_driver_and_allowed_cause(client, agreed_trip, user_factory, monkeypatch):
    driver, passenger, rid, bid = agreed_trip
    _depart(client, driver, rid)
    route = f"/rides/{rid}/commands/v1/emergency-cancel"
    booking = f"/bookings/{bid}/cancel"
    staff = user_factory("Сотрудник поддержки", role=UserRole.admin)
    denied = client.post(route, headers=_keyed(staff), json={"cause": "accident"})
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "detour_emergency_driver_required"
    denied = client.post(booking, headers=passenger["auth"], json={"detour_emergency": "accident"})
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "detour_emergency_driver_required"
    assert client.post(route, headers=_keyed(driver), json={"cause": "other"}).status_code == 422
    assert client.post(booking, headers=driver["auth"], json={"detour_emergency": "other"}).status_code == 422
    conflict = client.post(booking, headers=driver["auth"], json={"detour_emergency": "accident", "reason": "no_show"})
    assert conflict.status_code == 422 and conflict.json()["detail"]["code"] == "detour_emergency_reason_conflict"
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        ride.boosted_until = utcnow() + timedelta(hours=1)
        session.add(ride)
        session.commit()
    restored_to = []
    disruptions = []

    def stash_credit(ride_driver, _ride, _now):
        restored_to.append(ride_driver.id)
        return False

    def record(*args):
        disruptions.append(args)

    monkeypatch.setattr(rides, "stash_boost_credit", stash_credit)
    monkeypatch.setattr(rideshare_disruption, "record", record)
    allowed = client.post(f"/rides/{rid}/cancel", headers=staff["auth"])
    assert allowed.status_code == 200, allowed.text
    assert restored_to == [driver["id"]]
    assert disruptions == []


@pytest.mark.parametrize("legacy_request", [False, True], ids=["before-departure", "legacy-request"])
def test_regular_cancellation_keeps_existing_entry_point(client, trip, legacy_request):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    if legacy_request:
        _depart(client, driver, rid)
    else:
        assert _propose(client, passenger, bid, point).status_code == 200
        assert _agree(client, driver, bid).status_code == 200
    result = client.post(f"/rides/{rid}/commands/v1/emergency-cancel", headers=_keyed(driver),
                         json={"cause": "breakdown"})
    assert result.status_code == 409 and result.json()["detail"]["code"] == "detour_emergency_unavailable"
    assert client.post(f"/rides/{rid}/cancel", headers=driver["auth"]).status_code == 200
    with Session(engine) as session:
        assert session.get(Booking, bid).cancel_reason == "not_going"


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("attempt", range(4))
def test_departure_and_ordinary_cancel_serialize(client, agreed_trip, attempt):
    driver, _, rid, bid = agreed_trip
    barrier = Barrier(2)

    def depart():
        barrier.wait(timeout=10)
        return client.post(f"/rides/{rid}/depart", headers=driver["auth"])

    def cancel():
        barrier.wait(timeout=10)
        return client.post(f"/rides/{rid}/commands/v1/cancel", headers=_keyed(driver))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(depart)
        second = pool.submit(cancel)
        recorded = first.result(timeout=20)
        cancelled = second.result(timeout=20)
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        booking = session.get(Booking, bid)
        if recorded.status_code == 200:
            assert cancelled.status_code == 409 and cancelled.json()["detail"]["code"] == "detour_emergency_required"
            assert ride.actual_departed_at is not None and booking.status == BookingStatus.confirmed
        else:
            assert recorded.status_code == 409 and recorded.json()["detail"]["code"] == "ride_departure_closed"
            assert cancelled.status_code == 200 and ride.actual_departed_at is None
            assert booking.status == BookingStatus.cancelled
