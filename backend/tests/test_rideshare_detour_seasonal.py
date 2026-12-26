"""Seasonal admission is decided by the server for the selected address branch."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from time import monotonic, sleep

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, DriverProfile, Notification, Ride, RideStatus
from app.ride_stops import stop_point
from app.routers import bookings, meeting
from app.timeutil import utcnow
from test_rideshare_control_call import count_notices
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


def test_neighboring_curated_edge_wins_over_an_overlapping_pause_area(client, seasonal_trip, monkeypatch):
    _, passenger, ride_id, booking_id, (winter, _) = seasonal_trip
    with Session(engine) as session:
        stop = stop_point(session.get(Ride, ride_id), "Бурибай")
    neighbor = {"lat": stop.lat + 0.004, "lng": stop.lng}
    neighbor["landmark_id"] = _seed_landmark(neighbor)
    axes = json.loads(settings.rideshare_detour_address_axes)
    winter_slot = axes[0]["slots"][0]
    for coordinate, bounds in (("lat", "latitude"), ("lng", "longitude")):
        winter_slot["area"][bounds] = sorted([winter[coordinate], neighbor[coordinate]])
        winter_slot["area"][bounds][0] -= 0.01
        winter_slot["area"][bounds][1] += 0.01
    axes[0]["slots"].append({
        "stop": "Бурибай", "kind": "dropoff", "edge": ["Бурибай", "Акъяр"],
        "area": winter_slot["area"], "shared_branches": [{"id": "neighbor", "landmark_ids": [neighbor["landmark_id"]]}],
    })
    monkeypatch.setattr(settings, "rideshare_detour_address_axes", json.dumps(axes))

    allowed = _propose(client, passenger, booking_id, neighbor, fallback=None, kind="dropoff")
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["meeting_proposal"]["point"]["landmark_id"] == neighbor["landmark_id"]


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


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_approval_expires_while_the_driver_answer_waits_for_the_car(client, seasonal_trip, monkeypatch):
    driver, passenger, ride_id, bid, (winter, _) = seasonal_trip
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    assert _propose(client, passenger, bid, winter, fallback=None).status_code == 200
    previous = _booking_state(bid)
    clock = "clock_timestamp() AT TIME ZONE 'UTC'"
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        profile = select(DriverProfile).where(DriverProfile.user_id == driver["id"])
        holder.exec(profile.with_for_update()).one()
        statement = text(f"SELECT pg_backend_pid(), {clock}")
        holder_pid, start = holder.execute(statement).one()
        expires = start + timedelta(seconds=4)
        proof = json.loads(settings.rideshare_detour_seasonal_branches)
        proof["winter"][0]["confirmed_at"] = (start - timedelta(hours=1)).replace(tzinfo=timezone.utc).isoformat()
        proof["winter"][0]["valid_until"] = expires.replace(tzinfo=timezone.utc).isoformat()
        monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", json.dumps(proof))
        with Session(engine) as session:
            ride = session.get(Ride, ride_id)
            ride.depart_at = start - timedelta(minutes=1)
            session.add(ride)
            session.commit()
        monkeypatch.setattr(meeting, "utcnow", lambda: start)
        answer = pool.submit(_agree, client, driver, bid, explicit=False)
        waiting = text("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE :holder = ANY(pg_blocking_pids(pid)))")
        try:
            deadline = monotonic() + 10
            while not holder.execute(waiting, {"holder": holder_pid}).scalar_one():
                assert not answer.done(), "Answer did not wait for the car profile"
                assert monotonic() < deadline, "Answer did not reach the PostgreSQL row lock"
                sleep(0.02)
            while holder.execute(statement).one()[1] < expires:
                sleep(0.02)
        finally:
            holder.rollback()
        response = answer.result(timeout=10)
    assert (response.status_code, response.json().get("detail", {}).get("code")) == (409, "detour_branch_paused")
    assert _booking_state(bid) == previous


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
    assert denied.status_code == 409, denied.text
    assert denied.json()["detail"]["code"] == "detour_branch_paused"
    state = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"]).json()
    assert state["paused_points"] == ["pickup"] and state["agreements"] == {}

    repaired = _propose(client, passenger, bid, open_point, fallback=None, version=created.json()["meeting_version"])
    assert repaired.status_code == 200, repaired.text
    details = client.get(f"/bookings/{bid}/details", headers=passenger["auth"]).json()
    assert not details.get("paused_points") and details["meet_landmark_id"] == open_point["landmark_id"]


def test_keyed_booking_and_confirmation_leave_terminal_refusals(client, seasonal_trip, monkeypatch, user_factory):
    driver, _, ride_id, _, (winter, _) = seasonal_trip
    passenger = user_factory("Пассажир с квитанцией")
    body = {"ride_id": ride_id, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай",
            "large_baggage": True, "meeting": winter}
    create = "/bookings/commands/v1"
    create_key = _keyed(passenger)
    denied = client.post(create, headers=create_key, json=body)
    assert (denied.status_code, denied.json()["detail"]["code"]) == (409, "detour_branch_paused")
    intent = client.get(f"/command-intents/{create_key['Idempotency-Key']}", headers=passenger["auth"]).json()
    assert intent["state"] == "rejected"

    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    replay = client.post(create, headers=create_key, json=body)
    assert (replay.status_code, replay.json()["detail"]["code"]) == (409, "detour_branch_paused")
    created = client.post(create, headers=_keyed(passenger), json=body)
    assert created.status_code == 200 and created.json()["status"] == "pending", created.text
    confirm = f"/bookings/{created.json()['id']}/commands/v1/confirm"
    confirm_key = _keyed(driver)

    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')
    denied = client.post(confirm, headers=confirm_key)
    assert (denied.status_code, denied.json()["detail"]["code"]) == (409, "detour_branch_paused")
    intent = client.get(f"/command-intents/{confirm_key['Idempotency-Key']}", headers=driver["auth"]).json()
    assert intent["state"] == "rejected"
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    replay = client.post(confirm, headers=confirm_key)
    assert (replay.status_code, replay.json()["detail"]["code"]) == (409, "detour_branch_paused")
    assert client.post(confirm, headers=_keyed(driver)).json()["status"] == "confirmed"


def test_control_call_does_not_announce_arrival_on_a_paused_pickup(client, seasonal_trip, monkeypatch):
    driver, passenger, ride_id, bid, (winter, _) = seasonal_trip
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    assert _propose(client, passenger, bid, winter, fallback=None).status_code == 200
    assert _agree(client, driver, bid, explicit=False).status_code == 200
    pickup_time = _submission_cutoff(ride_id, -30)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.driver_phase = "arriving"
        booking.arriving_at = pickup_time - timedelta(minutes=1)
        epoch = booking.control_call_epoch
        session.commit()
    monkeypatch.setattr(bookings, "utcnow", lambda: pickup_time)
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", True)
    proof = settings.rideshare_detour_seasonal_branches
    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')

    path = f"/bookings/{bid}/control-call"
    refused = client.post(path, headers=driver["auth"], json={"epoch": epoch})
    assert (refused.status_code, refused.json().get("detail", {}).get("code")) == (409, "detour_branch_paused")
    assert count_notices(passenger, bid) == 0
    assert "control_call_required" not in client.get(f"/bookings/{bid}/role", headers=driver["auth"]).json()

    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", proof)
    assert client.post(path, headers=driver["auth"], json={"epoch": epoch}).status_code == 200
    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')
    assert client.post(path, headers=driver["auth"], json={"epoch": epoch}).status_code == 200
    assert count_notices(passenger, bid) == 1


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
        booking.control_call_at = booking.arriving_at
        epoch = booking.control_call_epoch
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
    replay = client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "arriving"})
    assert replay.status_code == 200 and replay.json()["already"] is True
    arriving = f"/bookings/{bid}/commands/v1/driver-status"
    attempt = _keyed(driver)
    denied = client.post(arriving, headers=attempt, json={"status": "arriving", "meeting_version": 2})
    assert (denied.status_code, denied.json()["detail"]["code"]) == (409, "detour_branch_paused")
    for path, payload in (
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
    old_pickup = {"status": "arriving", "meeting_version": 2}
    legacy = client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json=old_pickup)
    assert (legacy.status_code, legacy.json()["detail"]["code"]) == (409, "meeting_point_stale")

    stale_key = _keyed(driver)
    stale = client.post(arriving, headers=stale_key, json=old_pickup)
    assert (stale.status_code, stale.json()["detail"]["code"]) == (409, "meeting_point_stale")
    intent = client.get(f"/command-intents/{stale_key['Idempotency-Key']}", headers=driver["auth"]).json()
    assert (intent["state"], intent["result_code"]) == ("rejected", "meeting_point_stale")
    retry = client.post(arriving, headers=stale_key, json=old_pickup)
    assert (retry.status_code, retry.json()) == (409, stale.json())

    monkeypatch.setattr(bookings, "arriving_wait_left", lambda *args, **kwargs: 0)
    current_pickup = {**old_pickup, "meeting_version": accepted.json()["meeting_version"]}
    changed = client.post(arriving, headers=stale_key, json=current_pickup)
    assert (changed.status_code, changed.json()["detail"]["code"]) == (409, "idempotency_key_reused")
    replay_denial = client.post(arriving, headers=attempt, json={"status": "arriving", "meeting_version": 2})
    assert (replay_denial.status_code, replay_denial.json()["detail"]["code"]) == (409, "detour_branch_paused")
    with Session(engine) as session:
        moved = session.get(Booking, bid)
        assert moved.driver_phase == "" and moved.arriving_at is None and moved.arrival_verified is False
        assert moved.control_call_at is None and moved.control_call_epoch == epoch + 1
    new_arrival = client.post(arriving, headers=_keyed(driver), json=current_pickup)
    assert (new_arrival.status_code, new_arrival.json().get("driver_phase")) == (200, "arriving")


def test_keyed_arrival_replays_the_recorded_response_when_pickup_pauses(client, seasonal_trip, monkeypatch):
    driver, passenger, ride_id, bid, (winter, _) = seasonal_trip
    _configure_confirmed_car(monkeypatch, driver["id"], ride_id)
    assert _propose(client, passenger, bid, winter, fallback=None).status_code == 200
    assert _agree(client, driver, bid, explicit=False).status_code == 200
    monkeypatch.setattr(bookings, "arriving_wait_left", lambda *args, **kwargs: 0)
    path = f"/bookings/{bid}/commands/v1/driver-status"
    headers = _keyed(driver)
    body = {"status": "arriving", "meeting_version": 2}
    first = client.post(path, headers=headers, json=body)
    assert first.status_code == 200, first.text
    query = select(Notification.id).where(
        Notification.user_id == passenger["id"], Notification.ref_kind == "booking", Notification.ref_id == bid,
        Notification.title_ru == "Водитель подъезжает",
    )
    with Session(engine) as session:
        notice = session.exec(query).one()
        arrived_at = session.get(Booking, bid).arriving_at
        assert arrived_at is not None
    monkeypatch.setattr(settings, "rideshare_detour_seasonal_branches", '{"winter":[]}')
    replay = client.post(path, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json()["ok"] is True
    assert replay.json()["driver_phase"] == "" and replay.json()["pickup_lat"] is None
    intent = client.get(f"/command-intents/{headers['Idempotency-Key']}", headers=driver["auth"]).json()
    assert intent["state"] == "applied"
    with Session(engine) as session:
        assert session.exec(query).one() == notice
        assert session.get(Booking, bid).arriving_at == arrived_at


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
