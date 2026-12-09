"""Confirmation of the agreed detour is separate from ending the ride."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Notification, Ride, RideStatus, UserRole
from app.ride_stops import stop_point
from app.rideshare_detour import agreements
from app.timeutil import utcnow
from test_cancel_in_transit_honest import _board
from test_rideshare_detour_agreement import _agree, _confirm, _propose, trip as agreement_trip
from test_rideshare_detour_emergency import _depart, _keyed


trip = agreement_trip


@pytest.fixture
def two_detours(client, trip):
    driver, passenger, rid, bid, pickup = trip
    _confirm(client, driver, bid)
    assert _propose(client, passenger, bid, pickup).status_code == 200
    assert _agree(client, driver, bid).status_code == 200
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        stop = stop_point(ride, "Бурибай")
        assert stop is not None
        dropoff = {"lat": stop.lat, "lng": stop.lng}
        ride.depart_at = utcnow() + timedelta(minutes=2)
        session.add(ride)
        session.commit()
    response = _propose(client, passenger, bid, dropoff, version=2, proposal_id="dropoff-1",
                        fallback="Бурибай", kind="dropoff")
    assert response.status_code == 200, response.text
    assert _agree(client, driver, bid, version=3, proposal_id="dropoff-1").status_code == 200
    return driver, passenger, rid, bid


def _evidence(client, passenger, bid, kind):
    state = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"]).json()
    terms = state["agreements"][kind]
    return {"kind": kind, "proposal_id": terms["proposal_id"], "proposal_version": terms["proposal_version"],
            "boarding_at": state["boarding_at"]}


def _fulfill(client, passenger, bid, evidence):
    return client.post(f"/bookings/{bid}/detour/fulfilled", headers=passenger["auth"], json=evidence)


def _finish(client, actor, rid, bid, whole_ride, versioned):
    headers = _keyed(actor) if versioned else actor["auth"]
    command = "/commands/v1" if versioned else ""
    if whole_ride:
        return client.post(f"/rides/{rid}{command}/complete", headers=headers)
    return client.post(f"/bookings/{bid}{command}/driver-status", headers=headers, json={"status": "done"})


@pytest.mark.parametrize("whole_ride", [False, True], ids=["booking", "ride"])
@pytest.mark.parametrize("versioned", [False, True], ids=["legacy", "v1"])
def test_driver_completion_requires_each_detour_confirmation(client, two_detours, monkeypatch, whole_ride, versioned):
    driver, passenger, rid, bid = two_detours
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    no_departure = _finish(client, driver, rid, bid, whole_ride, versioned)
    assert no_departure.status_code == 409 and no_departure.json()["detail"]["code"] == "detour_fulfillment_required"
    with Session(engine) as session:
        assert session.get(Ride, rid).status == RideStatus.active
        assert session.get(Booking, bid).status == BookingStatus.confirmed

    _board(client, driver, bid)
    state_path = f"/bookings/{bid}/detour"
    after_boarding = client.get(state_path, headers=passenger["auth"]).json()
    assert after_boarding["request_fallbacks"] == {} and after_boarding["fulfillable"] == ["pickup"]
    assert client.get(state_path, headers=driver["auth"]).json()["fulfillable"] == []
    pickup = _evidence(client, passenger, bid, "pickup")
    dropoff = _evidence(client, passenger, bid, "dropoff")
    first = _fulfill(client, passenger, bid, pickup)
    assert first.status_code == 200 and first.json()["fulfilled_at"], first.text
    assert first.headers["cache-control"] == "no-store"
    assert client.get(state_path, headers=passenger["auth"]).json()["fulfillable"] == []
    premature = _fulfill(client, passenger, bid, dropoff)
    assert premature.status_code == 409 and premature.json()["detail"]["code"] == "detour_fulfillment_before_departure"
    _depart(client, driver, rid)
    assert client.get(state_path, headers=passenger["auth"]).json()["fulfillable"] == ["dropoff"]
    partial = _finish(client, driver, rid, bid, whole_ride, versioned)
    assert partial.status_code == 409 and partial.json()["detail"]["code"] == "detour_fulfillment_required"
    with Session(engine) as session:
        assert session.get(Ride, rid).status == RideStatus.active
        assert session.get(Booking, bid).done_at is None

    second = _fulfill(client, passenger, bid, dropoff)
    assert second.status_code == 200 and second.json()["fulfilled_at"], second.text
    done = _finish(client, driver, rid, bid, whole_ride, versioned)
    assert done.status_code == 200 and done.json()["status"] == "done", done.text
    replay = _fulfill(client, passenger, bid, pickup)
    assert replay.status_code == 200 and replay.json() == first.json()
    assert client.get(f"/bookings/{bid}/detour", headers=driver["auth"]).status_code == 404
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.done
        assert booking.price == booking.pay_amount == 300 and not booking.paid


def test_confirming_uses_the_passenger_and_the_exact_proposal_version(client, two_detours, user_factory):
    driver, passenger, rid, bid = two_detours
    other = user_factory("Посторонний пассажир")
    premature = _fulfill(client, passenger, bid, {
        "kind": "pickup", "proposal_id": "detour-1", "proposal_version": 1,
        "boarding_at": "2030-01-01T09:00:00",
    })
    assert premature.status_code == 409 and premature.json()["detail"]["code"] == "detour_fulfillment_onboard"
    _board(client, driver, bid)
    _depart(client, driver, rid)
    pickup = _evidence(client, passenger, bid, "pickup")
    assert pickup["proposal_version"] == 1
    for actor in (driver, other):
        assert _fulfill(client, actor, bid, pickup).status_code == 403
    for bad in ({**pickup, "proposal_id": "another"}, {**pickup, "proposal_version": 3},
                {**pickup, "boarding_at": "2030-01-01T09:00:00"}):
        response = _fulfill(client, passenger, bid, bad)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "detour_fulfillment_stale"
    response = _fulfill(client, passenger, bid, pickup)
    assert response.status_code == 200 and set(response.json()) == {"kind", "fulfilled_at"}
    state = client.get(f"/bookings/{bid}/detour", headers=driver["auth"]).json()
    assert state["agreements"]["pickup"]["fulfilled_at"] == response.json()["fulfilled_at"]
    assert "fulfilled_boarding_at" not in state["agreements"]["pickup"]
    assert "fulfilled_at" not in state["agreements"]["dropoff"]


def test_whole_ride_rejection_does_not_close_other_bookings(client, two_detours, user_factory):
    driver, _, rid, bid = two_detours
    other = user_factory("Пассажир без заезда")
    created = client.post("/bookings", headers=other["auth"], json={
        "ride_id": rid, "pickup_stop": "Бурибай", "dropoff_stop": "Акъяр",
    })
    assert created.status_code == 200, created.text
    other_bid = created.json()["id"]
    _confirm(client, driver, other_bid)
    _depart(client, driver, rid)
    refused = _finish(client, driver, rid, bid, whole_ride=True, versioned=True)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "detour_fulfillment_required"
    ids = (bid, other_bid)
    with Session(engine) as session:
        assert session.get(Ride, rid).status == RideStatus.active
        assert all(session.get(Booking, item).status == BookingStatus.confirmed for item in ids)
        assert all(session.get(Booking, item).done_at is None for item in ids)
        assert session.exec(select(Notification).where(
            Notification.ref_kind == "booking_done", Notification.ref_id.in_(ids),
        )).first() is None


def test_corrected_boarding_invalidates_an_old_fulfillment(client, two_detours):
    driver, passenger, rid, bid = two_detours
    _board(client, driver, bid)
    original = _evidence(client, passenger, bid, "pickup")
    first = _fulfill(client, passenger, bid, original)
    assert first.status_code == 200, first.text
    base = f"/bookings/{bid}/boarded/undo"
    undo = client.post(base, headers=driver["auth"])
    assert undo.status_code == 200 and undo.json()["boarding_undo_request_id"], undo.text
    confirmed = client.post(base + "/respond", headers=passenger["auth"], json={
        "request_id": undo.json()["boarding_undo_request_id"], "confirm": True,
    })
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed", confirmed.text
    _board(client, driver, bid)
    state = client.get(f"/bookings/{bid}/detour", headers=driver["auth"]).json()
    assert state["boarding_at"] != original["boarding_at"]
    assert "fulfilled_at" not in state["agreements"]["pickup"]
    assert client.get(f"/bookings/{bid}/detour", headers=passenger["auth"]).json()["fulfillable"] == ["pickup"]
    old_request = _fulfill(client, passenger, bid, original)
    assert old_request.status_code == 409 and old_request.json()["detail"]["code"] == "detour_fulfillment_stale"
    current = _evidence(client, passenger, bid, "pickup")
    assert _fulfill(client, passenger, bid, current).status_code == 200


@pytest.mark.parametrize("support", [False, True], ids=["passenger", "support"])
def test_normal_completion_does_not_confirm_detours(client, two_detours, user_factory, support):
    driver, passenger, rid, bid = two_detours
    _board(client, driver, bid)
    if support:
        staff = user_factory("Служба поддержки", role=UserRole.admin)
        response = _finish(client, staff, rid, bid, whole_ride=True, versioned=True)
    else:
        with Session(engine) as session:
            booking = session.get(Booking, bid)
            booking.onboard_at = utcnow() - timedelta(minutes=6)
            session.add(booking)
            session.commit()
        response = client.post(f"/bookings/{bid}/commands/v1/trip-status", headers=_keyed(passenger),
                               json={"status": "done"})
    assert response.status_code == 200 and response.json()["status"] == "done", response.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.done
        assert all("fulfilled_at" not in agreement for agreement in agreements(booking).values())
    role = client.get(f"/bookings/{bid}/role", headers=passenger["auth"]).json()
    assert role["problem_report_sec"] > 0


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("terminal_cancellation", [False, True], ids=["completion", "emergency"])
@pytest.mark.parametrize("attempt", range(3))
def test_fulfillment_serializes_with_the_terminal_transition(client, two_detours, terminal_cancellation, attempt):
    driver, passenger, rid, bid = two_detours
    _board(client, driver, bid)
    _depart(client, driver, rid)
    assert _fulfill(client, passenger, bid, _evidence(client, passenger, bid, "pickup")).status_code == 200
    dropoff = _evidence(client, passenger, bid, "dropoff")
    barrier = Barrier(2)

    def attest():
        barrier.wait(timeout=10)
        return _fulfill(client, passenger, bid, dropoff)

    def finish():
        barrier.wait(timeout=10)
        if terminal_cancellation:
            return client.post(f"/rides/{rid}/commands/v1/emergency-cancel",
                               headers=_keyed(driver), json={"cause": "impassable_road"})
        return _finish(client, driver, rid, bid, whole_ride=True, versioned=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(attest)
        second = pool.submit(finish)
        proof = first.result(timeout=20)
        terminal = second.result(timeout=20)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        term = agreements(booking)["dropoff"]
        if terminal_cancellation:
            assert terminal.status_code == 200 and booking.status == BookingStatus.cancelled
            if proof.status_code == 409:
                assert proof.json()["detail"]["code"] == "detour_fulfillment_onboard"
                assert "fulfilled_at" not in term
            else:
                assert proof.status_code == 200 and term["fulfilled_at"] == proof.json()["fulfilled_at"]
        else:
            assert proof.status_code == 200 and term["fulfilled_at"] == proof.json()["fulfilled_at"]
            if terminal.status_code == 409:
                assert terminal.json()["detail"]["code"] == "detour_fulfillment_required"
                assert booking.status == BookingStatus.onboard
            else:
                assert terminal.status_code == 200 and booking.status == BookingStatus.done
