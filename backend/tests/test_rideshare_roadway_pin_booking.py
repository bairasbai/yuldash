import json
from datetime import timedelta, timezone

import pytest
from sqlmodel import Session, select

from app import meeting_points, ride_control_call, ride_seats
from app.config import settings
from app.db import engine
from app.models import Booking, Ride
from app.routers import bookings
from app.timeutil import utcnow
from test_rideshare_roadway_pin_api import MIDDLE, _error, _lookup, _quote
from test_rideshare_roadway_pin_api import catalog as catalog
from test_rideshare_roadway_pin_api import ride_scene as ride_scene


COMMAND = "/api/v1/bookings/with-roadway-pin/commands/v1"


@pytest.fixture
def notices(monkeypatch):
    calls = []
    monkeypatch.setattr(bookings, "_notify_new_booking", lambda session, booking, *_: calls.append(booking.id))
    return calls


def _body(client, scene, *, pickup_id="west", dropoff_id="east", **options):
    lookup = _lookup(client, scene)
    assert lookup.status_code == 200, lookup.text
    version = lookup.json()["catalog_version"]
    preview = _quote(client, scene, version, pickup_id=pickup_id, dropoff_id=dropoff_id)
    assert preview.status_code == 200, preview.text
    return {"ride_id": scene[0], "catalog_version": version, "ride_terms_version": lookup.json()["ride_terms_version"],
            "pickup_id": pickup_id, "dropoff_id": dropoff_id, "expected_price_rub": preview.json()["price_rub"], **options}


def _post(client, passenger, body, key="cmd1_roadway_booking_create"):
    return client.post(COMMAND, headers={**passenger["auth"], "Idempotency-Key": key}, json=body)


def _legs(ride_id):
    with Session(engine) as session:
        return ride_seats.legs_free(session.get(Ride, ride_id))


def _bookings(ride_id):
    with Session(engine) as session:
        return session.exec(select(Booking).where(Booking.ride_id == ride_id)).all()


@pytest.mark.parametrize(("pickup_id", "dropoff_id", "price", "capacity", "before_cancel", "points"), [
    ("west", "middle", 70, ("", MIDDLE), [2, 4], (54.1, None)),
    ("origin", "east", 340, ("", ""), [2, 2], (None, 54.2)),
])
def test_keyed_roadway_booking_reserves_the_named_span_once_and_releases_it(
    client, ride_scene, catalog, notices, monkeypatch, pickup_id, dropoff_id, price, capacity, before_cancel, points,
):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    catalog["directions"][0]["measurements"].append({"pickup_id": "west", "dropoff_id": "middle", "extra_m": "0"})
    monkeypatch.setattr(settings, "rideshare_roadway_pin_catalog", json.dumps(catalog))
    ride_id, passenger, _, _ = ride_scene
    body = _body(client, ride_scene, pickup_id=pickup_id, dropoff_id=dropoff_id, seats=2)
    assert body["expected_price_rub"] == price
    response = _post(client, passenger, body)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["price"] == saved["pay_amount"] == price * 2
    assert (saved["pickup_stop"], saved["dropoff_stop"]) == capacity
    assert (saved["pickup_lat"], saved["dropoff_lat"]) == points
    assert saved["roadway_pin"]["surcharge_rub"] == 0
    assert saved["roadway_pin"]["ride_terms_version"] == body["ride_terms_version"]
    assert [saved["roadway_pin"][side]["time_source"] for side in ("pickup", "dropoff")] == [
        "roadway_catalog" if point is not None else "driver_schedule" for point in points
    ]
    assert _legs(ride_id) == before_cancel
    assert [row.id for row in _bookings(ride_id)] == [saved["id"]]

    # A cold replay uses its receipt and the saved terms even after the catalog is withdrawn.
    monkeypatch.setattr(settings, "rideshare_roadway_pin_preview_enabled", False)
    replay = _post(client, passenger, body)
    assert replay.status_code == 200, replay.text
    assert replay.json() == saved
    receipt = client.get("/api/v1/command-intents/cmd1_roadway_booking_create", headers=passenger["auth"]).json()
    assert receipt["state"] == "applied" and receipt["scope"] == "booking.create"
    assert receipt["current"]["roadway_pin"] == saved["roadway_pin"]
    _error(_post(client, passenger, {**body, "expected_price_rub": price + 1}), 409, "idempotency_key_reused")
    _error(client.post("/api/v1/bookings", headers=passenger["auth"], json={"ride_id": ride_id}),
           409, "roadway_pin_booking_conflict")
    assert _legs(ride_id) == before_cancel and notices == [saved["id"]]

    cancel_path = f"/api/v1/bookings/{saved['id']}/commands/v1/cancel"
    headers = {**passenger["auth"], "Idempotency-Key": "cmd1_roadway_booking_cancel"}
    for _ in range(2):
        cancelled = client.post(cancel_path, headers=headers, json={"reason": "plans_changed"})
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"
        assert _legs(ride_id) == [4, 4]
    replay = _post(client, passenger, body)
    assert replay.status_code == 200 and replay.json()["status"] == "cancelled"
    assert replay.json()["roadway_pin"] is None and replay.json()["pickup_lat"] is None


def test_roadway_cancellation_opens_one_linked_support_thread(client, ride_scene, catalog, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "rideshare_child_restraint_booking_enabled", True)
    monkeypatch.setattr(settings, "rideshare_replacement_enabled", True)
    monkeypatch.setattr(settings, "rideshare_replacement_support_enabled", True)
    ride_id, passenger, driver, _ = ride_scene
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        ride.depart_at = utcnow().replace(second=0, microsecond=0) + timedelta(minutes=70)
        session.commit()

    body = _body(client, ride_scene, large_baggage=True, expected_booking_mode="manual")
    mixed = _post(client, passenger, {**body, "child_restraint_mode": "driver"})
    assert mixed.status_code == 422 and not _bookings(ride_id)
    received = _post(client, passenger, body)
    assert received.status_code == 200, received.text
    saved = received.json()
    path = f"/api/v1/bookings/{saved['id']}"
    confirmed = client.post(path + "/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "confirmed"
    cancelled = client.post(f"/api/v1/rides/{ride_id}/cancel", headers=driver["auth"])
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled", cancelled.text
    cancelled_legs = _legs(ride_id)

    original = client.get(path + "/replacement-rides", headers=passenger["auth"])
    assert original.status_code == 200
    assert original.json() == {"state": "unknown_pickup", "seats": 1, "items": [], "can_create_support_ticket": True}
    assert client.post(path + "/replacement-support", headers=driver["auth"]).status_code == 404
    ticket = client.post(path + "/replacement-support", headers=passenger["auth"])
    assert ticket.status_code == 200
    assert client.post(path + "/replacement-support", headers=passenger["auth"]).json() == ticket.json()
    thread = client.get(f"/api/v1/support/tickets/{ticket.json()['ticket_id']}", headers=passenger["auth"])
    assert thread.status_code == 200 and len(thread.json()["messages"]) == 1
    [final] = _bookings(ride_id)
    assert final.id == saved["id"] and final.price == saved["price"] and final.cancelled_by == driver["id"]
    assert _legs(ride_id) == cancelled_legs


def test_stale_inputs_and_catalog_change_after_cas_leave_no_booking_or_reserve(
    client, ride_scene, catalog, notices, monkeypatch,
):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    ride_id, passenger, _, _ = ride_scene
    body = _body(client, ride_scene)
    assert body["expected_price_rub"] == 310
    _error(client.post("/api/v1/bookings", headers=passenger["auth"], json=body), 422, "roadway_pin_command_required")
    _error(_post(client, passenger, {**body, "ride_terms_version": body["ride_terms_version"] - 1}),
           409, "roadway_pin_terms_changed")
    _error(_post(client, passenger, {**body, "catalog_version": "stale"}), 409, "roadway_pin_catalog_changed")
    _error(_post(client, passenger, {**body, "expected_price_rub": 311}), 409, "roadway_pin_price_changed")
    rejected_draft = _post(client, passenger, {**body, "meeting": {"lat": 54.123456, "lng": 55.654321}})
    assert rejected_draft.status_code == 422 and "54.123456" not in rejected_draft.text
    assert _legs(ride_id) == [4, 4] and not _bookings(ride_id)

    take = ride_seats.take
    attempted = []

    def withdraw_catalog_after_reserve(*args, **kwargs):
        result = take(*args, **kwargs)
        attempted.append(result)
        catalog["directions"][0]["stops"][0]["name_ru"] = "Изменённое название"
        monkeypatch.setattr(settings, "rideshare_roadway_pin_catalog", json.dumps(catalog))
        return result

    monkeypatch.setattr(ride_seats, "take", withdraw_catalog_after_reserve)
    _error(_post(client, passenger, body), 409, "roadway_pin_catalog_changed")
    assert attempted == [True]
    assert _legs(ride_id) == [4, 4] and not _bookings(ride_id) and notices == []
    with Session(engine) as session:
        assert session.get(Ride, ride_id).terms_version == body["ride_terms_version"]


def test_manual_roadway_booking_reveals_the_saved_point_and_time_only_after_confirmation(
    client, ride_scene, catalog, notices, user_factory, monkeypatch,
):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", True)
    monkeypatch.setattr(settings, "arrival_verify_meeting_enabled", False)
    ride_id, passenger, driver, _ = ride_scene
    stranger = user_factory("Synthetic outsider")
    departure = utcnow().replace(second=0, microsecond=0) + timedelta(minutes=70)
    pickup_at = departure + timedelta(minutes=5)
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        ride.depart_at = departure
        ride.from_lat, ride.from_lng, ride.to_lat, ride.to_lng = 53.8, 55.8, 54.7, 55.8
        session.add(ride)
        session.commit()

    body = _body(client, ride_scene, large_baggage=True, expected_booking_mode="manual")
    response = _post(client, passenger, body)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["status"] == "pending" and _legs(ride_id) == [4, 4]
    assert saved["manual_request_expires_at"] == (pickup_at - timedelta(minutes=10)).isoformat()
    assert saved["pickup_lat"] == 54.1
    assert saved["roadway_pin"]["pickup"]["scheduled_at"] == pickup_at.isoformat() + "Z"
    with Session(engine) as session:
        row = session.get(Booking, saved["id"])
        ride = session.get(Ride, ride_id)
        assert row.roadway_pin == saved["roadway_pin"] and "latitude" not in json.dumps(row.roadway_pin)
        assert meeting_points.gps_target(ride, row) == (54.1, 55.9)
        assert ride_control_call.planned_pickup(ride, row) == pickup_at

    path = f"/api/v1/bookings/{saved['id']}"
    pending_details = client.get(path + "/details", headers=driver["auth"])
    assert pending_details.status_code == 200, pending_details.text
    assert pending_details.json()["roadway_pin"] is None and pending_details.json()["meet_lat"] is None
    pending_list = client.get("/api/v1/driver/bookings", headers=driver["auth"]).json()
    pending_row = next(item for item in pending_list if item["booking_id"] == saved["id"])
    assert "roadway_pin" not in pending_row and pending_row["arriving_opens_at"] is None
    assert client.get(path + "/details", headers=stranger["auth"]).status_code in (403, 404)

    change = client.patch(f"/api/v1/rides/{ride_id}", headers=driver["auth"], json={"price": 450})
    _error(change, 409, "roadway_pin_booking_fixed")
    reschedule = client.post(f"/api/v1/rides/{ride_id}/reschedule", headers=driver["auth"], json={
        "depart_at": (departure + timedelta(minutes=30)).replace(tzinfo=timezone.utc).isoformat(),
        "expected_terms_version": body["ride_terms_version"],
    })
    _error(reschedule, 409, "roadway_pin_booking_fixed")
    proposal = client.post(path + "/meeting-point", headers=passenger["auth"],
                           json={"kind": "pickup", "base_version": saved["meeting_version"]})
    _error(proposal, 409, "roadway_pin_booking_fixed")

    confirmed = client.post(path + "/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["roadway_pin"] == saved["roadway_pin"] and _legs(ride_id) == [3, 3]
    details = client.get(path + "/details", headers=driver["auth"]).json()
    assert details["meet_lat"] == 54.1 and details["alight_lat"] == 54.2
    assert details["pickup_lat"] is None and details["pickup_lng"] is None and details["pickup"] == ""
    driver_rows = client.get("/api/v1/driver/bookings", headers=driver["auth"]).json()
    row = next(item for item in driver_rows if item["booking_id"] == saved["id"])
    assert row["control_call_opens_at"] == pickup_at.isoformat()
    assert row["arriving_opens_at"] == (pickup_at - bookings.DONE_EARLY_GRACE).isoformat()
