from datetime import timedelta
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app.automatch import automatch_once
from app.config import settings
from app.db import engine
from app.models import Booking, RequestResponse, Ride, RideRequest, RideStatus, User, UserRole
from app.rideshare_codriver_models import RideCodriverInvitation
from app.timeutil import utcnow
from offer_consent_support import accept_displayed_offer
from test_booking_segments import seed_route
from test_rideshare_codriver_commitments import accepted_ride
from test_segment_seats import _pax


@pytest.mark.parametrize("bound", [False, True])
def test_committed_driver_cannot_send_a_new_offer(client, user_factory, bound):
    driver = _pax(user_factory, "Водитель отклика", role=UserRole.driver)
    passenger = _pax(user_factory, "Владелец заявки")
    owner = _pax(user_factory, "Владелец другого рейса", role=UserRole.driver)
    ride_id, request_id = seed_route(driver, passenger)
    accepted_ride(owner, driver, utcnow() + timedelta(hours=6))

    body = {"price": 450}
    if bound:
        body["ride_id"] = ride_id
    refused = client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json=body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "codriver_schedule_unconfirmed"
    with Session(engine) as session:
        assert not session.exec(select(RequestResponse.id).where(RequestResponse.request_id == request_id)).all()


@pytest.mark.parametrize("committed_role", ["driver", "passenger", "bound_ride"])
def test_new_offer_acceptance_leaves_request_and_seats_unchanged(client, user_factory, committed_role):
    driver = _pax(user_factory, "Водитель отклика", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир заявки")
    owner = _pax(user_factory, "Другой водитель", role=UserRole.driver)
    ride_id, request_id = seed_route(driver, passenger)
    body = {"price": 450}
    if committed_role == "bound_ride":
        body["ride_id"] = ride_id
    offer = client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json=body)
    assert offer.status_code == 200, offer.text
    response_id = offer.json()["id"]

    if committed_role == "bound_ride":
        with Session(engine) as session:
            departure = session.get(Ride, ride_id).depart_at
            session.add(RideCodriverInvitation(
                id=uuid4().hex, ride_id=ride_id, invitee_id=owner["id"],
                status="accepted", expires_at=departure,
            ))
            session.commit()
    else:
        accepted_ride(owner, driver if committed_role == "driver" else passenger, utcnow() + timedelta(hours=6))

    replay = client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json=body)
    assert replay.status_code == 200 and replay.json() == offer.json(), replay.text
    answer = accept_displayed_offer(client, response_id, passenger["auth"])
    assert answer.status_code == (403 if committed_role == "bound_ride" else 409), answer.text
    assert answer.json()["detail"]["code"] == (
        "codriver_booking_unavailable" if committed_role == "bound_ride" else "codriver_schedule_unconfirmed"
    )
    with Session(engine) as session:
        assert session.get(Ride, ride_id).seats_left == 3
        assert session.get(RideRequest, request_id).status == "active"
        assert session.get(RequestResponse, response_id).status == "offered"
        assert not session.exec(select(Booking.id).where(Booking.passenger_id == passenger["id"])).all()


def test_schedule_edit_and_reschedule_cannot_change_accepted_departure(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    owner = _pax(user_factory, "Владелец рейса", role=UserRole.driver)
    codriver = _pax(user_factory, "Второй водитель", role=UserRole.driver)
    departure = utcnow().replace(microsecond=0) + timedelta(hours=4)
    ride_id = accepted_ride(owner, codriver, departure)
    with Session(engine) as session:
        version = session.get(Ride, ride_id).terms_version
    for operation in ("edit", "reschedule"):
        refused = client.post(f"/rides/{ride_id}/{operation}", headers=owner["auth"], json={
            "depart_at": (departure + timedelta(hours=1)).isoformat() + "Z",
            "expected_terms_version": version,
        })
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "codriver_schedule_locked"

    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        assert ride.depart_at == departure
        assert ride.terms_version == version


def test_automatch_skips_a_driver_with_an_accepted_commitment(client, user_factory, monkeypatch):
    driver = _pax(user_factory, "Водитель первого отклика", role=UserRole.driver)
    replacement = _pax(user_factory, "Водитель второго отклика", role=UserRole.driver)
    owner = _pax(user_factory, "Водитель другого рейса", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир без приложения")
    _, request_id = seed_route(driver, passenger)
    path = f"/requests/{request_id}/respond"
    for candidate, price in ((driver, 350), (replacement, 450)):
        offer = client.post(path, headers=candidate["auth"], json={"price": price})
        assert offer.status_code == 200, offer.text
    accepted_ride(owner, driver, utcnow() + timedelta(hours=6))
    monkeypatch.setattr(settings, "automatch_enabled", True)
    monkeypatch.setattr(settings, "automatch_grace_sec", 0)

    with Session(engine) as session:
        assert (request_id, offer.json()["id"]) in automatch_once(session)
    with Session(engine) as session:
        booking = session.exec(select(Booking).where(Booking.passenger_id == passenger["id"])).one()
        assert session.get(Ride, booking.ride_id).driver_id == replacement["id"]


def test_second_driver_cannot_remove_account_during_an_accepted_ride(client, user_factory):
    owner = _pax(user_factory, "Владелец рейса", role=UserRole.driver)
    codriver = _pax(user_factory, "Второй водитель", role=UserRole.driver)
    ride_id = accepted_ride(owner, codriver, utcnow() + timedelta(hours=4))

    refused = client.post("/me/delete", headers=codriver["auth"])
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "codriver_account_active"

    with Session(engine) as session:
        assert session.get(User, codriver["id"]) is not None
        invitation = session.exec(select(RideCodriverInvitation).where(RideCodriverInvitation.ride_id == ride_id)).one()
        assert invitation.invitee_id == codriver["id"]
        session.get(Ride, ride_id).status = RideStatus.done
        session.commit()

    deleted = client.post("/me/delete", headers=codriver["auth"])
    assert deleted.status_code == 200, deleted.text
    with Session(engine) as session:
        assert session.get(User, codriver["id"]) is None
        assert session.get(Ride, ride_id).driver_id == owner["id"]
