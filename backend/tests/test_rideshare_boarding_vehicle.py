from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app import boarding_vehicle, timeutil
from app.config import settings
from app.db import engine
from app.models import Booking, Incident, UserRole
from app.routers import safety
from test_cancel_in_transit_honest import PLATE, _board, _trip
import test_rideshare_control_call as control_call_tests


NEW_PLATE = "А123АА102"
control_clock = control_call_tests.clock


def _change_vehicle(client, driver):
    change = client.post("/driver/profile", headers=driver["auth"], json={
        "car_make": "Лада", "car_model": "Гранта", "car_color": "белая",
        "car_plate": NEW_PLATE, "seats": 3,
    })
    assert change.status_code == 200


@pytest.mark.parametrize("legacy", [False, True])
def test_cancelled_booking_and_sos_use_only_the_car_recorded_at_boarding(client, user_factory, monkeypatch, legacy):
    driver, passenger, _, booking_id, *_ = _trip(client, user_factory, "машина SOS", monkeypatch)
    _board(client, driver, booking_id)
    _change_vehicle(client, driver)
    _board(client, driver, booking_id)

    with Session(engine) as session:
        row = session.get(Booking, booking_id)
        assert row.boarding_vehicle["plate"] == PLATE
        assert "boarding_vehicle" not in row.model_dump()
        if legacy:
            row.boarding_vehicle = None
            session.commit()

    cancel = client.post(f"/bookings/{booking_id}/cancel", headers=driver["auth"], json={"reason": "other"})
    assert cancel.status_code == 200

    response = client.get(f"/bookings/{booking_id}/details", headers=passenger["auth"])
    assert response.status_code == 200
    assert response.json()["driver_plate"] == ("" if legacy else PLATE)
    assert response.json()["driver_car"] == ("" if legacy else "Лада Веста")
    assert response.json()["driver_car_color"] == ("" if legacy else "серая")

    sms, telegram = [], []
    monkeypatch.setattr(safety, "_send_sos_sms", lambda phones, text: sms.append(text))
    monkeypatch.setattr(safety, "notify_admin_telegram", telegram.append)
    response = client.post("/sos", headers=passenger["auth"], json={"category": "other", "booking_id": booking_id})
    assert response.status_code == 200
    assert len(sms) == len(telegram) == 1
    for message in sms + telegram:
        assert NEW_PLATE not in message
        assert (PLATE in message) is not legacy


def test_vehicle_is_purged_after_boundary_without_purging_live_boarding(client, user_factory, monkeypatch):
    driver, passenger, _, cancelled_id, *_ = _trip(client, user_factory, "срок машины", monkeypatch, contacts=())
    _board(client, driver, cancelled_id)
    assert client.post(
        f"/bookings/{cancelled_id}/cancel", headers=driver["auth"], json={"reason": "other"},
    ).status_code == 200
    live_driver, _, _, live_id, *_ = _trip(client, user_factory, "живая посадка", monkeypatch, contacts=())
    _board(client, live_driver, live_id)

    with Session(engine) as session:
        boundary = session.get(Booking, cancelled_id).cancelled_at + timedelta(hours=settings.chat_after_trip_hours)
    boarding_vehicle.purge_expired(boundary)
    with Session(engine) as session:
        assert session.get(Booking, cancelled_id).boarding_vehicle["plate"] == PLATE

    after = boundary + timedelta(milliseconds=1)
    monkeypatch.setattr(timeutil, "utcnow", lambda: after)
    response = client.get(f"/bookings/{cancelled_id}/details", headers=passenger["auth"])
    assert response.status_code == 200 and response.json()["driver_plate"] == ""
    assert boarding_vehicle.purge_expired(after) >= 1
    with Session(engine) as session:
        assert session.get(Booking, cancelled_id).boarding_vehicle is None
        assert session.get(Booking, live_id).boarding_vehicle["plate"] == PLATE


def test_confirmed_undo_removes_record_and_a_new_boarding_records_the_new_car(client, user_factory, monkeypatch):
    driver, passenger, _, booking_id, *_ = _trip(client, user_factory, "исправление посадки", monkeypatch, contacts=())
    _board(client, driver, booking_id)
    undo = client.post(f"/bookings/{booking_id}/boarded/undo", headers=driver["auth"])
    assert undo.status_code == 200
    answer = client.post(
        f"/bookings/{booking_id}/boarded/undo/respond", headers=passenger["auth"],
        json={"request_id": undo.json()["boarding_undo_request_id"], "confirm": True},
    )
    assert answer.status_code == 200
    with Session(engine) as session:
        assert session.get(Booking, booking_id).boarding_vehicle is None

    _change_vehicle(client, driver)
    _board(client, driver, booking_id)
    with Session(engine) as session:
        assert session.get(Booking, booking_id).boarding_vehicle["plate"] == NEW_PLATE


def test_review_does_not_attach_the_current_vehicle_to_a_historical_boarding(client, user_factory, control_clock, monkeypatch):
    driver, passenger, _, booking_id = control_call_tests.fixture(user_factory, control_clock)
    admin = user_factory("Модератор проверки машины", role=UserRole.admin)
    monkeypatch.setattr(timeutil, "utcnow", lambda: control_clock[0])

    assert client.post("/driver/profile", headers=driver["auth"], json={
        "car_make": "Лада", "car_model": "Гранта", "car_color": "белая",
        "car_plate": "А123АА102", "seats": 3,
    }).status_code == 200
    assert control_call_tests.confirm(client, driver, booking_id).status_code == 200
    assert control_call_tests.reconcile(client, driver, booking_id, True).status_code == 200
    with Session(engine) as session:
        incident_id = session.exec(select(Incident.id).where(Incident.booking_id == booking_id)).one()
    resolution = client.post(f"/admin/incidents/{incident_id}/resolve", headers=admin["auth"], json={
        "resolution": "boarded", "note": "Обе стороны подтвердили посадку.",
        "expected_control_call_review_revision": control_call_tests.review_revision(client, admin, incident_id),
    })
    assert resolution.status_code == 200
    _board(client, driver, booking_id)
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert booking.onboard_at is not None and booking.boarding_vehicle is None

    assert client.post(
        f"/bookings/{booking_id}/cancel", headers=driver["auth"], json={"reason": "other"},
    ).status_code == 200
    response = client.get(f"/bookings/{booking_id}/details", headers=passenger["auth"])
    assert response.status_code == 200
    details = response.json()
    assert details["cancelled_in_transit"] and details["cancelled_car_remaining_ms"] > 0
    assert details["driver_car"] == details["driver_plate"] == details["driver_car_color"] == ""
