from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import rideshare_codrivers as crew
from app.config import settings
from app.db import engine
from app.models import (
    Block, Booking, BookingStatus, DriverProfile, InstantOrder, InstantOrderStatus, ParcelDelivery, Ride,
    TaxiWorkDay, User, UserRole,
)
from app.rideshare_codriver_models import RideCodriverInvitation
from app.routers import bookings
from app.timeutil import local_date, utcnow
from test_rideshare_pilot_corridors import FIRST, KUSEEVO, SIBAY


INBOX = "/rideshare/codriver/invitations"


@pytest.fixture
def members(user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_pilot_only", True)
    monkeypatch.setattr(settings, "rideshare_pilot_stop_order", FIRST)
    monkeypatch.setattr(settings, "rideshare_codriver_enabled", True)
    monkeypatch.setattr(settings, "rideshare_codriver_allowed_routes", {(SIBAY, KUSEEVO)})
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)

    def make(name, *, role=UserRole.driver, verified=True, legacy=False):
        member = user_factory(name, role=role, gender="female", taxi_approved=False)
        member["phone"] = f"+7998{member['id']:07d}"
        with Session(engine) as session:
            profile = session.get(User, member["id"])
            profile.phone = ("8" + member["phone"][2:]) if legacy else member["phone"]
            if role == UserRole.driver:
                session.add(DriverProfile(user_id=member["id"], docs_status="verified" if verified else "pending",
                                          gender_verified=verified))
            session.commit()
        return member

    return make


def _ride(owner, *, women_only=False):
    with Session(engine) as session:
        ride = Ride(driver_id=owner["id"], from_city=SIBAY, to_city=KUSEEVO, women_only=women_only,
                    depart_at=utcnow() + timedelta(hours=8), seats_total=3, seats_left=3, price=500)
        session.add(ride)
        session.flush()
        ride_id = ride.id
        session.commit()
    return ride_id


def _invite(client, owner, ride_id, phone, invitation_id=None):
    invitation_id = invitation_id or uuid4().hex
    response = client.post(f"/rides/{ride_id}/codriver/invitations", headers=owner["auth"],
                           json={"invitation_id": invitation_id, "phone": phone})
    return invitation_id, response


def _answer(client, recipient, invitation_id, version=None, accept=True):
    return client.post(f"{INBOX}/{invitation_id}/answer", headers=recipient["auth"],
                       json={"accept": accept, "expected_terms_version": version})


def _inbox(client, member):
    response = client.get(INBOX, headers=member["auth"])
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store", response.text
    assert "phone" not in response.text
    return response.json()


def test_private_consent_current_terms_and_exact_replays(client, members, monkeypatch):
    owner = members("Основной водитель")
    recipient = members("Второй водитель", legacy=True)
    outsider = members("Пассажир", role=UserRole.passenger)
    ride_id = _ride(owner, women_only=True)
    state = f"/rides/{ride_id}/codriver"

    assert client.get(state, headers=owner["auth"]).json()["can_invite"]
    invitation_id, invited = _invite(client, owner, ride_id, recipient["phone"])
    assert invited.status_code == 202 and invited.json() == {"invitation_id": invitation_id}, invited.text
    assert _invite(client, owner, ride_id, recipient["phone"], invitation_id)[1].json() == invited.json()
    assert client.get(state, headers=outsider["auth"]).status_code == 404
    assert _inbox(client, outsider) == []
    assert _answer(client, outsider, invitation_id).status_code == 404
    assert _inbox(client, owner) == []
    with Session(engine) as session:
        assert session.get(User, recipient["id"]).phone == "8" + recipient["phone"][2:]
        assert session.get(RideCodriverInvitation, invitation_id).invitee_id == recipient["id"]
    [offer] = _inbox(client, recipient)
    assert offer["ride_id"] == ride_id and offer["status"] == "pending" and offer["driver_name"] == "Основной водитель"
    assert _answer(client, recipient, invitation_id).json()["detail"]["code"] == "ride_terms_changed"

    accepted = _answer(client, recipient, invitation_id, offer["terms_version"])
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted", accepted.text
    [assigned] = _inbox(client, recipient)
    assert assigned["terms_version"] == offer["terms_version"] + 1
    assert client.get(state, headers=owner["auth"]).json()["status"] == "accepted"
    assert _answer(client, recipient, invitation_id, offer["terms_version"], accept=False).status_code == 404

    monkeypatch.setattr(settings, "rideshare_codriver_enabled", False)
    assert _answer(client, recipient, invitation_id, offer["terms_version"]).json() == accepted.json()
    assert _invite(client, owner, ride_id, recipient["phone"], invitation_id)[1].json() == invited.json()
    assert _inbox(client, recipient) == [assigned]
    assert _invite(client, owner, _ride(owner), recipient["phone"])[1].status_code == 404


@pytest.mark.parametrize("unavailable", ["unknown", "unverified", "blocked", "own_ride", "missing_name"])
def test_unavailable_invitation_has_same_opaque_receipt(client, members, unavailable):
    owner = members("Основной")
    invitee = members("" if unavailable == "missing_name" else "Приглашаемый", verified=unavailable != "unverified")
    ride_id = _ride(owner)
    phone = "+79970000012" if unavailable == "unknown" else invitee["phone"]
    if unavailable == "blocked":
        with Session(engine) as session:
            session.add(Block(user_id=invitee["id"], blocked_user_id=owner["id"]))
            session.commit()
    if unavailable == "own_ride":
        _ride(invitee)

    key, response = _invite(client, owner, ride_id, phone)
    assert response.status_code == 202 and response.json() == {"invitation_id": key}, response.text
    status = client.get(f"/rides/{ride_id}/codriver", headers=owner["auth"]).json()
    assert status["status"] == "requested"
    assert _inbox(client, invitee) == []
    with Session(engine) as session:
        assert session.get(RideCodriverInvitation, key).invitee_id is None


@pytest.mark.parametrize("unavailable", ["now_busy", "documents", "expired", "stale", "closed_direction"])
def test_consent_rechecks_real_conditions(client, members, monkeypatch, unavailable):
    owner = members("Основной")
    invitee = members("Приглашённый")
    ride_id = _ride(owner)
    key, created = _invite(client, owner, ride_id, invitee["phone"])
    assert created.status_code == 202 and _inbox(client, invitee)[0]["invitation_id"] == key
    [offer] = _inbox(client, invitee)
    if unavailable == "now_busy":
        _ride(invitee)
    elif unavailable == "documents":
        with Session(engine) as session:
            profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == invitee["id"])).one()
            profile.docs_status = "pending"
            session.commit()
    elif unavailable == "expired":
        after = utcnow() + timedelta(hours=9)
        monkeypatch.setattr(crew, "utcnow", lambda: after)
    elif unavailable == "stale":
        with Session(engine) as session:
            session.get(Ride, ride_id).terms_version += 1
            session.commit()
    else:
        monkeypatch.setattr(settings, "rideshare_codriver_allowed_routes", {(KUSEEVO, SIBAY)})

    refused = _answer(client, invitee, key, offer["terms_version"])
    expected = 409 if unavailable in ("now_busy", "stale") else 404
    assert refused.status_code == expected, refused.text
    with Session(engine) as session:
        assert session.get(RideCodriverInvitation, key).status == "pending"
        assert session.get(Ride, ride_id).seats_left == 3


@pytest.mark.parametrize("commitment", ("taxi", "parcel", "rest", "held_seat", "booked_for_other", "unheld_request"))
def test_existing_duty_is_kept_when_handover_cannot_be_proven(client, members, commitment):
    owner = members("Основной")
    invitee = members("Приглашённый")
    other = members("Участник прежней поездки")
    ride_id = _ride(owner)
    key, response = _invite(client, owner, ride_id, invitee["phone"])
    assert response.status_code == 202
    [offer] = _inbox(client, invitee)
    other_ride = _ride(other)
    now = utcnow()
    if commitment == "taxi":
        existing = InstantOrder(driver_id=invitee["id"], passenger_id=other["id"], status=InstantOrderStatus.onboard)
    elif commitment == "parcel":
        existing = ParcelDelivery(sender_id=other["id"], courier_id=invitee["id"], status="returning")
    elif commitment == "rest":
        existing = TaxiWorkDay(driver_id=invitee["id"], day=local_date(now), limit_reached_at=now)
    else:
        existing = Booking(
            ride_id=other_ride, passenger_id=invitee["id"],
            status=BookingStatus.pending if commitment == "unheld_request" else BookingStatus.confirmed,
            traveler_name="Другой взрослый" if commitment == "booked_for_other" else None,
            manual_request_expires_at=now + timedelta(hours=1) if commitment == "unheld_request" else None,
        )
    with Session(engine) as session:
        session.add(existing)
        session.flush()
        existing_id = existing.id
        session.commit()

    answer = _answer(client, invitee, key, offer["terms_version"])
    if commitment in ("booked_for_other", "unheld_request"):
        assert answer.status_code == 200 and answer.json()["status"] == "accepted", answer.text
    else:
        assert answer.status_code == 409 and answer.json()["detail"]["code"] == "codriver_schedule_unconfirmed", answer.text
    with Session(engine) as session:
        assert session.get(type(existing), existing_id) is not None
        assert session.get(Ride, ride_id).seats_left == 3


def test_decline_and_revoke_do_not_affect_seats_or_reveal_recipient(client, members):
    owner = members("Основной")
    invitee = members("Приглашённый")
    ride_id = _ride(owner)
    first, created = _invite(client, owner, ride_id, invitee["phone"])
    assert created.status_code == 202
    declined = _answer(client, invitee, first, accept=False)
    assert declined.status_code == 200 and declined.json()["status"] == "declined"
    assert _answer(client, invitee, first, accept=False).json() == declined.json()
    state = f"/rides/{ride_id}/codriver"
    assert client.get(state, headers=owner["auth"]).json()["status"] == "requested"
    assert _inbox(client, invitee) == []
    assert client.delete(f"{state}/invitations/{first}", headers=owner["auth"]).status_code == 204
    resent, created = _invite(client, owner, ride_id, invitee["phone"])
    assert created.status_code == 202
    [offer] = _inbox(client, invitee)
    assert _answer(client, invitee, resent, offer["terms_version"]).status_code == 200
    assert client.delete(f"{state}/invitations/{resent}", headers=owner["auth"]).status_code == 204
    assert client.delete(f"{state}/invitations/{resent}", headers=owner["auth"]).status_code == 204
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        assert ride.terms_version == offer["terms_version"] + 2
        assert ride.seats_left == 3


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
def test_postgresql_cannot_assign_two_active_rides_to_one_recipient(client, members, monkeypatch):
    recipient = members("Второй водитель")
    owners = [members("Основной"), members("Другой основной")]
    ride_ids = [_ride(owner) for owner in owners]
    for owner, ride_id in zip(owners, ride_ids, strict=True):
        assert _invite(client, owner, ride_id, recipient["phone"])[1].status_code == 202
    offers = _inbox(client, recipient)
    assert len(offers) == 2
    ready = Barrier(2)
    original = crew.crew_members_allowed

    def race(*args, **kwargs):
        ready.wait(timeout=8)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(crew, "crew_members_allowed", race)
        calls = [pool.submit(_answer, client, recipient, item["invitation_id"], item["terms_version"]) for item in offers]
        responses = [call.result(timeout=15) for call in calls]
    assert sum(response.status_code == 200 for response in responses) == 1
    loser = next(item for item, response in zip(offers, responses, strict=True) if response.status_code != 200)
    retry = _answer(client, recipient, loser["invitation_id"], loser["terms_version"])
    assert retry.status_code == 409 and retry.json()["detail"]["code"] == "codriver_schedule_unconfirmed"
    with Session(engine) as session:
        assert len(session.exec(select(RideCodriverInvitation.id).where(
            RideCodriverInvitation.invitee_id == recipient["id"], RideCodriverInvitation.status == "accepted",
        )).all()) == 1


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
@pytest.mark.parametrize("operation", ("accept", "revoke"))
def test_postgresql_booking_and_roster_change_cannot_both_succeed(client, members, operation):
    owner = members("Основной водитель")
    recipient = members("Второй водитель")
    passenger = members("Пассажир", role=UserRole.passenger)
    ride_id = _ride(owner)
    key, response = _invite(client, owner, ride_id, recipient["phone"])
    assert response.status_code == 202
    [offer] = _inbox(client, recipient)
    book_body = {"ride_id": ride_id}
    if operation == "revoke":
        assert _answer(client, recipient, key, offer["terms_version"]).status_code == 200
        book_body["expected_codriver_version"] = offer["terms_version"] + 1
    ready = Barrier(2)

    def change_roster():
        ready.wait(timeout=8)
        if operation == "accept":
            return _answer(client, recipient, key, offer["terms_version"])
        return client.delete(f"/rides/{ride_id}/codriver/invitations/{key}", headers=owner["auth"])

    def take_seat():
        ready.wait(timeout=8)
        return client.post("/bookings", headers=passenger["auth"], json=book_body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        roster_call, booking_call = pool.submit(change_roster), pool.submit(take_seat)
        roster, booking = roster_call.result(timeout=15), booking_call.result(timeout=15)
    assert (roster.status_code, booking.status_code) in (
        (409, 200), (200 if operation == "accept" else 204, 409),
    ), (roster.text, booking.text)
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        bookings = session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all()
        assert (ride.seats_left, len(bookings)) == ((2, 1) if booking.status_code == 200 else (3, 0))


@pytest.mark.skipif(engine.dialect.name != "sqlite" or engine.url.database in (None, ":memory:"),
                    reason="separate connections to a file-backed SQLite database")
@pytest.mark.parametrize("same_ride", (True, False))
@pytest.mark.parametrize("first", ("accept", "book"))
def test_sqlite_codriver_acceptance_and_booking_race(client, members, monkeypatch, same_ride, first):
    owner = members("Основной водитель")
    recipient = members("Второй водитель")
    passenger = members("Пассажир", role=UserRole.passenger) if same_ride else recipient
    invited_ride = _ride(owner)
    booked_ride = invited_ride if same_ride else _ride(members("Водитель другого рейса"))
    key, response = _invite(client, owner, invited_ride, recipient["phone"])
    assert response.status_code == 202
    [offer] = _inbox(client, recipient)
    first_locked, second_started = Event(), Event()
    connections = {}
    lock = bookings.ride_reschedule.lock_sqlite_ride

    def ordered_lock(operation):
        def acquire(session, ride_id):
            connections[operation] = session.connection().connection.dbapi_connection
            if operation == first:
                lock(session, ride_id)
                first_locked.set()
                assert second_started.wait(timeout=5)
            else:
                assert first_locked.wait(timeout=5)
                second_started.set()
                lock(session, ride_id)
        return acquire

    monkeypatch.setattr(crew, "lock_sqlite_ride", ordered_lock("accept"))
    monkeypatch.setattr(bookings.ride_reschedule, "lock_sqlite_ride", ordered_lock("book"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        answer = pool.submit(_answer, client, recipient, key, offer["terms_version"])
        book = pool.submit(client.post, "/bookings", headers=passenger["auth"], json={"ride_id": booked_ride})
        accepted, booked = answer.result(timeout=15), book.result(timeout=15)

    assert connections["accept"] is not connections["book"]
    expected = (200, 409) if first == "accept" else (409, 200)
    assert (accepted.status_code, booked.status_code) == expected, (accepted.text, booked.text)
    conflict = booked if first == "accept" else accepted
    if not same_ride:
        assert conflict.json()["detail"]["code"] == "codriver_schedule_unconfirmed"
    elif first == "accept":
        assert conflict.json()["detail"]["code"] == "codriver_confirmation_required"
    else:
        assert conflict.json()["detail"]["code"] == "codriver_roster_locked"
    with Session(engine) as session:
        stored = session.exec(select(Booking).where(Booking.ride_id == booked_ride)).all()
        assert len(stored) == (first == "book")
        assert session.get(Ride, booked_ride).seats_left == (2 if first == "book" else 3)
        assert session.get(RideCodriverInvitation, key).status == ("accepted" if first == "accept" else "pending")


@pytest.mark.skipif(engine.dialect.name != "sqlite" or engine.url.database in (None, ":memory:"),
                    reason="separate connections to a file-backed SQLite database")
def test_sqlite_booking_rechecks_new_codriver_after_failed_seat_update(client, members, monkeypatch):
    owner = members("Основной водитель")
    recipient = members("Второй водитель")
    passenger = members("Пассажир", role=UserRole.passenger)
    ride_id = _ride(owner)
    key, response = _invite(client, owner, ride_id, recipient["phone"])
    assert response.status_code == 202
    [offer] = _inbox(client, recipient)
    lock = bookings.ride_reschedule.lock_sqlite_ride
    first_update_failed = False

    def lose_first_update(*args, **kwargs):
        nonlocal first_update_failed
        assert not first_update_failed
        first_update_failed = True
        return False

    def accept_after_rollback(session, target):
        if first_update_failed:
            accepted = _answer(client, recipient, key, offer["terms_version"])
            assert accepted.status_code == 200, accepted.text
        lock(session, target)

    with monkeypatch.context() as patch:
        patch.setattr(bookings.ride_seats, "take", lose_first_update)
        patch.setattr(bookings.ride_reschedule, "lock_sqlite_ride", accept_after_rollback)
        response = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id})
    assert first_update_failed and response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "codriver_confirmation_required", response.text
    with Session(engine) as session:
        assert session.get(RideCodriverInvitation, key).status == "accepted"
        assert session.get(Ride, ride_id).seats_left == 3
        assert not session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all()


def test_accepted_second_driver_must_stay_eligible_for_a_new_booking(client, members):
    owner = members("Основной")
    invitee = members("Второй")
    passenger = members("Пассажир", role=UserRole.passenger)
    ride_id = _ride(owner)
    key, created = _invite(client, owner, ride_id, invitee["phone"])
    assert created.status_code == 202
    [offer] = _inbox(client, invitee)
    assert _answer(client, invitee, key, offer["terms_version"]).status_code == 200
    version = offer["terms_version"] + 1
    with Session(engine) as session:
        session.add(Block(user_id=passenger["id"], blocked_user_id=invitee["id"]))
        session.commit()

    refused = client.post("/bookings", headers=passenger["auth"],
                          json={"ride_id": ride_id, "expected_codriver_version": version})
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "codriver_booking_unavailable"
    with Session(engine) as session:
        assert not session.exec(select(Booking.id).where(Booking.ride_id == ride_id)).all()
        assert session.get(RideCodriverInvitation, key).status == "accepted"


def test_accepted_crew_is_public_without_contacts_but_existing_booking_survives_closing(client, members, monkeypatch):
    owner = members("Имя основного")
    second = members("Имя второго")
    passenger = members("Пассажир", role=UserRole.passenger)
    outsider = members("Посторонний", role=UserRole.passenger)
    ride_id = _ride(owner)
    key, response = _invite(client, owner, ride_id, second["phone"])
    assert response.status_code == 202
    [offer] = _inbox(client, second)
    assert client.get(f"/rides/{ride_id}").json()["codriver"] is None
    assert _answer(client, second, key, offer["terms_version"]).status_code == 200

    route = {"from_city": SIBAY, "to_city": KUSEEVO}
    direct = client.get(f"/rides/{ride_id}")
    assert direct.status_code == 200, direct.text
    assert direct.headers["Cache-Control"] == "private, no-store"
    expected_driver = {"name": "Имя второго", "verified": True}
    assert direct.json()["codriver"] == expected_driver
    assert direct.json()["driver_name"] == "Имя основного"
    assert second["phone"] not in direct.text and key not in direct.text
    market = client.get("/rides", params=route)
    assert market.headers["Cache-Control"] == "private, no-store"
    assert next(row for row in market.json() if row["id"] == ride_id)["codriver"] == expected_driver
    results = client.get("/rides/near", params=route)
    assert results.headers["Cache-Control"] == "private, no-store"
    near = results.json()
    assert next(row for row in near["items"] if row["id"] == ride_id)["codriver"] == expected_driver

    mistyped_consent = client.post("/bookings", headers=passenger["auth"],
                                   json={"ride_id": ride_id, "expected_codriver_version": True})
    assert mistyped_consent.status_code == 422
    passenger_booking = client.post("/bookings", headers=passenger["auth"], json={
        "ride_id": ride_id, "expected_codriver_version": direct.json()["codriver_crew_version"],
    })
    assert passenger_booking.status_code == 200, passenger_booking.text
    bid = passenger_booking.json()["id"]
    monkeypatch.setattr(settings, "rideshare_codriver_enabled", False)
    assert client.get("/config/features").json()["rideshare_codriver"] is False
    assert client.get(f"/rides/{ride_id}", headers=outsider["auth"]).status_code == 404
    near = client.get("/rides/near", params=route).json()
    assert not any(row["id"] == ride_id for row in near["items"])
    mine = client.get("/driver/rides", headers=owner["auth"]).json()
    assert next(row for row in mine if row["id"] == ride_id)["codriver"] == expected_driver
    details = client.get(f"/bookings/{bid}/details", headers=passenger["auth"])
    assert details.status_code == 200 and details.json()["codriver"] == expected_driver, details.text
    assert second["phone"] not in details.text and key not in details.text


def test_women_at_wheel_filter_checks_every_driver(client, members):
    owner = members("Основная")
    second = members("Второй")
    with Session(engine) as session:
        session.get(User, second["id"]).gender = "male"
        session.commit()
    ride_id = _ride(owner)
    key, response = _invite(client, owner, ride_id, second["phone"])
    assert response.status_code == 202
    [offer] = _inbox(client, second)
    assert _answer(client, second, key, offer["terms_version"]).status_code == 200

    route = {"from_city": SIBAY, "to_city": KUSEEVO}
    direct = client.get(f"/rides/{ride_id}").json()
    assert direct["codriver"] == {"name": "Второй", "verified": True}
    assert not direct["driver_is_woman"]
    assert not any(row["id"] == ride_id for row in client.get("/rides", params={**route, "women_only": True}).json())
    near = client.get("/rides/near", params={**route, "conditions": "women"}).json()
    assert not any(row["id"] == ride_id for row in near["items"])


@pytest.mark.parametrize("lost_access", ("documents", "blocked"))
def test_market_excludes_ineligible_crew_from_count_and_direct_access(client, members, lost_access):
    owner = members("Основной")
    second = members("Второй")
    passenger = members("Пассажир", role=UserRole.passenger)
    ride_id = _ride(owner)
    key, response = _invite(client, owner, ride_id, second["phone"])
    assert response.status_code == 202
    [offer] = _inbox(client, second)
    assert _answer(client, second, key, offer["terms_version"]).status_code == 200

    path = f"/rides/{ride_id}"
    route = {"from_city": SIBAY, "to_city": KUSEEVO}
    headers = passenger["auth"]
    assert client.get(path, headers=headers).status_code == 200
    before = client.get("/rides/near", params=route, headers=headers).json()
    assert any(row["id"] == ride_id for row in before["items"])
    with Session(engine) as session:
        if lost_access == "documents":
            profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == second["id"])).one()
            profile.docs_status = "pending"
        else:
            session.add(Block(user_id=second["id"], blocked_user_id=passenger["id"]))
        session.commit()

    assert client.get(path, headers=headers).status_code == 404
    assert not any(row["id"] == ride_id for row in client.get("/rides", params=route, headers=headers).json())
    after = client.get("/rides/near", params=route, headers=headers).json()
    assert not any(row["id"] == ride_id for row in after["items"])
    assert after["count"] == before["count"] - 1
