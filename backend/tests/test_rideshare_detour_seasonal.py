"""Seasonal admission is decided by the server for the selected address branch."""

import json
from datetime import timedelta, timezone

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, DriverProfile, Ride, RideStatus
from app.routers import meeting
from app.timeutil import utcnow
from test_rideshare_detour_agreement import _agree, _confirm, _propose, _submission_cutoff, trip as booking_trip
from test_rideshare_detour_emergency import _depart, _keyed
from test_rideshare_detour_measurement_answer import _axis_for, _booking_state, _seed_landmark


trip = booking_trip


@pytest.fixture
def seasonal_trip(client, trip, monkeypatch):
    driver, passenger, ride_id, booking_id, point = trip
    _confirm(client, driver, booking_id)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 120)
    monkeypatch.setattr(meeting, "utcnow", lambda: _submission_cutoff(ride_id, 120))
    point = {**point, "lat": point["lat"] + 0.004}
    other_point = {**point, "lat": point["lat"] + 0.001}
    points = [{**pin, "landmark_id": _seed_landmark(pin)} for pin in (point, other_point)]
    axis = _axis_for(point)
    axis["slots"][0]["shared_branches"] = [
        {"id": name, "landmark_ids": [pin["landmark_id"]]}
        for name, pin in zip(("winter", "open"), points, strict=True)
    ]
    monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps([axis]))
    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')
    return driver, passenger, ride_id, booking_id, points


def test_passenger_cannot_propose_a_paused_branch_but_can_choose_the_open_branch(client, seasonal_trip):
    _, passenger, _, booking_id, (winter, open_point) = seasonal_trip
    previous = _booking_state(booking_id)

    blocked = _propose(client, passenger, booking_id, winter)

    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "detour_branch_paused"
    assert _booking_state(booking_id) == previous
    allowed = _propose(client, passenger, booking_id, open_point)
    assert allowed.status_code == 200
    assert allowed.json()["meeting_proposal"]["point"]["landmark_id"] == open_point["landmark_id"]


def test_open_landmark_id_does_not_authorize_a_different_pin(client, seasonal_trip):
    _, passenger, _, booking_id, (winter, open_point) = seasonal_trip
    for point in (
        {key: value for key, value in winter.items() if key != "landmark_id"},
        {**winter, "landmark_id": open_point["landmark_id"]},
    ):
        blocked = _propose(client, passenger, booking_id, point)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "detour_branch_paused"
    assert not _booking_state(booking_id)[1]


def test_normal_meeting_point_cannot_agree_to_the_same_paused_branch(client, seasonal_trip):
    _, passenger, _, booking_id, (winter, _) = seasonal_trip
    before = _booking_state(booking_id)
    blocked = _propose(client, passenger, booking_id, winter, fallback=None)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "detour_branch_paused"
    assert _booking_state(booking_id) == before


def _configure_confirmed_car(monkeypatch, driver_id, ride_id):
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).one_or_none()
        if profile is None:
            profile = DriverProfile(user_id=driver_id)
        profile.car_plate = "QA-010"
        profile.car_make = "QA"
        profile.car_model = "Winter"
        session.add(profile)
        session.commit()
    departure = _submission_cutoff(ride_id, 0).replace(tzinfo=timezone.utc)
    proof = {
        "driver_id": driver_id, "car_plate": "QA-010", "car_make": "QA", "car_model": "Winter",
        "confirmed_at": min(departure - timedelta(hours=4), utcnow().replace(tzinfo=timezone.utc)).isoformat(),
        "valid_until": (departure + timedelta(hours=2)).isoformat(),
    }
    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", json.dumps({"winter": [proof]}))


def test_driver_cannot_accept_after_the_confirmed_car_changes(client, seasonal_trip, monkeypatch):
    driver, passenger, ride_id, booking_id, (winter, _) = seasonal_trip
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    assert _propose(client, passenger, booking_id, winter).status_code == 200
    before = _booking_state(booking_id)
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        profile.car_plate = "QA-011"
        session.add(profile)
        session.commit()

    blocked = _agree(client, driver, booking_id)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "detour_branch_paused"
    assert _booking_state(booking_id) == before
    for actor in (driver, passenger):
        state = client.get(f"/bookings/{booking_id}/detour", headers=actor["auth"])
        assert state.status_code == 200
        assert state.json()["paused_proposal"] == {"proposal_id": "detour-1", "proposal_version": 1}
        assert "QA-01" not in state.text
        details = client.get(f"/bookings/{booking_id}/details", headers=actor["auth"]).json()
        assert details["meeting_version"] == 1
        assert details["meeting_proposal"]["branch_paused"] is True
        assert details["meeting_proposal"]["point"]["lat"] is None
    rejected = client.post(f"/bookings/{booking_id}/meeting-point/answer", headers=driver["auth"], json={
        "accept": False, "base_version": 1, "proposal_id": "detour-1",
    })
    assert rejected.status_code == 200 and rejected.json()["meeting_proposal"] is None


def test_pausing_an_agreed_branch_preserves_the_terms_and_exact_replay(client, seasonal_trip, monkeypatch):
    driver, passenger, ride_id, booking_id, (winter, _) = seasonal_trip
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    assert _propose(client, passenger, booking_id, winter).status_code == 200
    assert _agree(client, driver, booking_id).status_code == 200
    saved = _booking_state(booking_id)

    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')
    replay = _agree(client, driver, booking_id)
    assert replay.status_code == 200 and replay.json()["already"] is True
    assert _booking_state(booking_id) == saved
    for actor in (driver, passenger):
        state = client.get(f"/bookings/{booking_id}/detour", headers=actor["auth"])
        assert state.status_code == 200
        assert state.json()["paused_agreements"] == ["pickup"]
        assert state.json()["agreements"]["pickup"]["proposal_id"] == "detour-1"


def test_booking_confirmation_and_ordinary_pickup_follow_the_branch(client, seasonal_trip, monkeypatch, user_factory):
    driver, _, ride_id, _, (winter, open_point) = seasonal_trip
    passenger = user_factory("Синтетический пассажир ветви")
    booking_body = {"ride_id": ride_id, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай", "large_baggage": True}
    blocked = client.post("/bookings", headers=passenger["auth"], json={**booking_body, "meeting": winter})
    assert (blocked.status_code, blocked.json()["detail"]["code"]) == (409, "detour_branch_paused")

    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    created = client.post("/bookings", headers=passenger["auth"], json={**booking_body, "meeting": winter})
    assert created.status_code == 200 and created.json()["status"] == "pending", created.text
    bid = created.json()["id"]
    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')
    denied = client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    assert (denied.status_code, denied.json()["detail"]["code"]) == (409, "detour_branch_paused")
    state = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"]).json()
    assert state["paused_points"] == ["pickup"] and state["agreements"] == {}

    repaired = _propose(client, passenger, bid, open_point, fallback=None, version=created.json()["meeting_version"])
    assert repaired.status_code == 200, repaired.text
    details = client.get(f"/bookings/{bid}/details", headers=passenger["auth"]).json()
    assert not details.get("paused_points") and details["meet_landmark_id"] == open_point["landmark_id"]


def test_closure_does_not_send_the_passenger_to_a_closed_pickup_or_mark_no_show(client, seasonal_trip, monkeypatch, user_factory):
    driver, passenger, ride_id, bid, (winter, _) = seasonal_trip
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    assert _propose(client, passenger, bid, winter, fallback=None).status_code == 200
    assert _agree(client, driver, bid, explicit=False).status_code == 200
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.driver_phase = "arriving"
        booking.arriving_at = _submission_cutoff(ride_id, 180)
        booking.arrival_verified = True
        session.add(booking)
        session.commit()
    before = _booking_state(bid)

    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')
    role = client.get(f"/bookings/{bid}/role", headers=passenger["auth"]).json()
    assert role["driver_phase"] != "arriving" and role["arrival_verified"] is False
    for actor in (passenger, driver):
        response = client.get(f"/bookings/{bid}/details", headers=actor["auth"])
        assert response.status_code == 200
        assert response.json()["paused_points"] == ["pickup"]
        assert response.json()["meet_lat"] is None
    outsider = user_factory("Не участник")
    assert client.get(f"/bookings/{bid}/detour", headers=outsider["auth"]).status_code in (403, 404)
    for path, payload in (
        ("driver-status", {"status": "arriving"}),
        ("driver-status", {"status": "boarded"}),
        ("no-show", None),
        ("cancel", {"reason": "no_show"}),
    ):
        denied = client.post(f"/bookings/{bid}/{path}", headers=driver["auth"], json=payload)
        assert (denied.status_code, denied.json()["detail"]["code"]) == (409, "detour_branch_paused")
    assert _booking_state(bid) == before

    clear = _propose(client, passenger, bid, {"clear": True}, fallback=None, version=2, proposal_id="clear-winter")
    assert clear.status_code == 200, clear.text
    accepted = _agree(client, driver, bid, explicit=False, version=3, proposal_id="clear-winter")
    assert accepted.status_code == 200 and not accepted.json().get("paused_points")


def test_main_road_departure_and_per_booking_emergency_remain_available(client, seasonal_trip, monkeypatch):
    driver, passenger, ride_id, bid, (winter, _) = seasonal_trip
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    assert _propose(client, passenger, bid, winter).status_code == 200
    assert _agree(client, driver, bid).status_code == 200
    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')

    _depart(client, driver, ride_id)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        saved = booking.detour_agreements_json, booking.price, booking.pay_amount
    response = client.post(f"/bookings/{bid}/commands/v1/cancel", headers=_keyed(driver),
                           json={"detour_emergency": "impassable_road"})
    assert response.status_code == 200, response.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.status == BookingStatus.cancelled
        assert booking.cancel_reason == "detour_emergency_impassable_road"
        assert (booking.detour_agreements_json, booking.price, booking.pay_amount) == saved
        assert session.get(Ride, ride_id).status == RideStatus.active
