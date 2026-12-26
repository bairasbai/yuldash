"""V52-05: a passenger can refuse a verified pickup without the promised restraint."""

from datetime import timedelta, timezone

import pytest
from sqlmodel import Session, select

from app import ride_seats, rideshare_child_restraint, safety_logic
from app.cancel_reason_text import CHILD_RESTRAINT_CANCEL_REASON
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, UserRole
from app.rideshare_bank_models import RideshareBankCheckout, RideshareBankOperation
from app.timeutil import utcnow
from test_arrival_honesty import BAYMAK, FAR, _publish, at as gps_fixture
from test_rideshare_child_restraint_driver import (
    CAPACITY, SEAT, _ack, _car, _conflict, _key, _ok, _race, _request, _stock, _wire_post,
)
from test_rideshare_child_restraint_refusal import _arrive, _refuse, _state


at = gps_fixture
PROMISED = "promised_child_restraint_refusal_available"
DRIVER_REFUSAL = "child_restraint_refusal_available"
FLAG = "rideshare_child_restraint_refusal_enabled"


@pytest.fixture
def requested_pickup(client, user_factory, monkeypatch):
    for flag in (
        "rideshare_booking_policy_v52", "rideshare_child_restraint_booking_enabled",
        "rideshare_child_restraint_driver_enabled", "rideshare_disruption_enabled", FLAG,
    ):
        monkeypatch.setattr(settings, flag, True)
    driver = user_factory("Водитель с обещанным креслом", role=UserRole.driver)
    passenger = user_factory("Пассажир с обещанным креслом")
    _ok(_car(client, driver))
    # After arrival opens (30 min before departure), while manual confirmation is still open (10 min).
    departure = (utcnow() + timedelta(minutes=20)).replace(tzinfo=timezone.utc)
    rid = _publish(client, driver, child_seat=True, seats_total=CAPACITY, depart_at=departure.isoformat())["id"]
    _ok(_stock(client, driver, rid, SEAT))
    bid = _ok(_request(client, passenger, rid, pickup_stop="Баймак"))["id"]
    return driver, passenger, rid, bid


@pytest.fixture
def promised_pickup(client, requested_pickup, at):
    driver, passenger, rid, bid = requested_pickup
    assert _ok(_ack(client, driver, rid, bid))["status"] == "confirmed"
    at(BAYMAK, bid)
    _arrive(client, driver, bid)
    booking, _, _, _, _ = _state(bid)
    assert booking.arrival_verified
    return driver, passenger, rid, bid, booking.meet_version


def _read(client, actor, bid, action):
    return client.get(f"/bookings/{bid}/{action}", headers=actor["auth"])


def _board(client, driver, bid):
    return _wire_post(client, driver, f"/bookings/{bid}/commands/v1/driver-status", {"status": "boarded"})


def test_promise_refusal_capability_is_passenger_only_and_preview_rechecks_gps(
    client, promised_pickup, user_factory, at,
):
    driver, passenger, _, bid, version = promised_pickup
    outsider = user_factory("Посторонний для брони с креслом")
    for action in ("role", "cancel-preview"):
        view = _read(client, passenger, bid, action)
        payload = _ok(view)
        assert payload[PROMISED] is True and payload["meeting_version"] == version
        assert view.headers["Cache-Control"] == "no-store"
        driver_payload = _ok(_read(client, driver, bid, action))
        assert not driver_payload.get(PROMISED) and not driver_payload.get(DRIVER_REFUSAL)
        assert _read(client, outsider, bid, action).status_code == 403
    assert _refuse(client, outsider, bid, version).status_code == 403
    _conflict(_refuse(client, driver, bid, version), "child_restraint_refusal_unavailable")
    at(FAR, bid)
    assert not _ok(_read(client, passenger, bid, "cancel-preview")).get(PROMISED)
    _conflict(_refuse(client, passenger, bid, version), "child_restraint_arrival_required")
    booking, _, cases, notices, payments = _state(bid)
    assert booking.status == BookingStatus.confirmed and cases == notices == payments == []


@pytest.mark.parametrize("confirmed", [False, True])
def test_promise_refusal_requires_confirmation_and_verified_arrival(client, requested_pickup, at, confirmed):
    driver, passenger, rid, bid = requested_pickup
    if confirmed:
        _ok(_ack(client, driver, rid, bid))
        at(None, bid)
        _arrive(client, driver, bid)
    before, before_ride, _, _, _ = _state(bid)
    assert not before.arrival_verified
    for action in ("role", "cancel-preview"):
        assert not _ok(_read(client, passenger, bid, action)).get(PROMISED)
    denied = _refuse(client, passenger, bid, before.meet_version)
    _conflict(denied, "child_restraint_arrival_required")
    after, ride, cases, notices, payments = _state(bid)
    assert after.status == before.status and ride.leg_free == before_ride.leg_free
    assert cases == notices == payments == []


def test_promise_refusal_cannot_bypass_control_call_review(client, promised_pickup):
    _, passenger, _, bid, version = promised_pickup
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.control_call_review_pending = True
        session.add(booking)
        session.commit()
    for action in ("role", "cancel-preview"):
        assert PROMISED not in _ok(_read(client, passenger, bid, action))
    _conflict(_refuse(client, passenger, bid, version), "control_call_review_pending")
    after, _, cases, _, payments = _state(bid)
    assert after.status == BookingStatus.confirmed and not cases and not payments


@pytest.mark.parametrize("condition,code", [
    ("off", "child_restraint_refusal_unavailable"),
    ("legacy", "child_restraint_wire_required"),
    ("version", "child_restraint_meeting_changed"),
    ("gps_missing", "child_restraint_arrival_required"),
    ("boarded", "child_restraint_arrival_required"),
])
def test_promise_refusal_rejections_preserve_booking(
    client, promised_pickup, monkeypatch, at, condition, code,
):
    driver, passenger, _, bid, version = promised_pickup
    if condition == "off":
        monkeypatch.setattr(settings, FLAG, False)
    elif condition == "gps_missing":
        at(None, bid)
    elif condition == "boarded":
        _ok(_board(client, driver, bid))
    if condition in ("off", "gps_missing", "boarded"):
        assert not _ok(_read(client, passenger, bid, "cancel-preview")).get(PROMISED)
    if condition in ("off", "boarded"):
        assert not _ok(_read(client, passenger, bid, "role")).get(PROMISED)
    before, before_ride, _, _, _ = _state(bid)
    _conflict(_refuse(client, passenger, bid, version + int(condition == "version"),
                      legacy=condition == "legacy"), code)
    after, ride, cases, notices, payments = _state(bid)
    assert after.status == before.status and ride.leg_free == before_ride.leg_free
    assert cases == notices == payments == []


def test_promise_refusal_replays_once_and_releases_promised_equipment(
    client, promised_pickup, user_factory,
):
    driver, passenger, rid, bid, version = promised_pickup
    other = user_factory("Пассажир на освободившееся кресло")
    _conflict(_request(client, other, rid, pickup_stop="Баймак"), "child_restraint_capacity_taken")
    before, before_ride, _, _, _ = _state(bid)

    key = _key()
    first = _ok(_refuse(client, passenger, bid, version, key=key))
    assert _ok(_refuse(client, passenger, bid, version, key=key)) == first
    assert _ok(_refuse(client, passenger, bid, version))["status"] == "cancelled"

    after, ride, cases, notices, payments = _state(bid)
    assert after.status == BookingStatus.cancelled
    assert after.cancel_reason == CHILD_RESTRAINT_CANCEL_REASON
    assert after.cancelled_by == passenger["id"] and not after.no_show
    assert (after.price, after.pay_amount) == (before.price, before.pay_amount)
    assert ride.seats_left == before_ride.seats_left + 1
    assert not safety_logic.is_late_cancel(after, ride) and not payments
    report, = cases
    assert report.type == rideshare_child_restraint.INCIDENT_TYPE
    assert report.reporter_id == passenger["id"] and report.respondent_id == driver["id"]
    assert report.status == "awaiting_response" and report.fault == ""
    assert not report.applied_warning and not report.applied_strike
    assert [notice.user_id for notice in notices] == [driver["id"]]
    other_bid = _ok(_request(client, other, rid, pickup_stop="Баймак"))["id"]
    assert _ok(_ack(client, driver, rid, other_bid))["status"] == "confirmed"
    assert _state(bid)[1].seats_left == before_ride.seats_left


def test_promise_refusal_preserves_existing_bank_obligation(client, promised_pickup):
    _, passenger, _, bid, version = promised_pickup
    before, before_ride, _, _, _ = _state(bid)
    amount_kop = before.price * 100
    with Session(engine) as session:
        checkout = RideshareBankCheckout(
            booking_id=bid, amount_kop=amount_kop, payout_kop=amount_kop, test_mode=True,
        )
        session.add(checkout)
        session.flush()
        operation = RideshareBankOperation(
            checkout_id=checkout.id, resource="payments", state="dispatched",
            amount_kop=amount_kop, settlement_kop=amount_kop, dispatched_at=utcnow(),
        )
        session.add(operation)
        session.flush()
        checkout_id, operation_id = checkout.id, operation.id
        session.commit()

    for action in ("role", "cancel-preview"):
        assert not _ok(_read(client, passenger, bid, action)).get(PROMISED)
    _conflict(_refuse(client, passenger, bid, version), "booking_bank_in_progress")
    after, ride, cases, notices, payments = _state(bid)
    assert after.status == before.status and ride.leg_free == before_ride.leg_free
    assert ride.seats_left == before_ride.seats_left
    assert (after.price, after.pay_amount, after.paid) == (before.price, before.pay_amount, before.paid)
    assert cases == notices == payments == []
    with Session(engine) as session:
        operation, = session.exec(select(RideshareBankOperation).where(
            RideshareBankOperation.checkout_id == checkout_id,
        )).all()
        assert (operation.id, operation.state, operation.amount_kop) == (operation_id, "dispatched", amount_kop)


def test_promise_refusal_moderation_preserves_passenger_and_driver_roles(client, promised_pickup, user_factory):
    driver, passenger, _, bid, version = promised_pickup
    outsider = user_factory("Посторонний для разбора о кресле")
    moderator = user_factory("Модератор разбора о кресле", role=UserRole.admin)
    _ok(_refuse(client, passenger, bid, version))
    report, = _state(bid)[2]
    assert report.reporter_role == "passenger"
    assert "подтвердил кресла (1) и бустеры (0)" in report.description

    respond = f"/incidents/{report.id}/respond"
    resolve = f"/admin/incidents/{report.id}/resolve"
    appeal = f"/incidents/{report.id}/appeal"
    explanation = {"statement": "Прошу проверить обстоятельства встречи."}
    ruling = {"resolution": "dismissed", "fault": "none", "note": "Обстоятельства уточнены."}
    for actor in (outsider, passenger):
        assert client.post(respond, headers=actor["auth"], json=explanation).status_code == 403
        assert client.post(resolve, headers=actor["auth"], json=ruling).status_code == 403

    replied = _ok(client.post(respond, headers=driver["auth"], json=explanation))
    assert replied["my_role"] == "respondent" and replied["status"] == "under_review"
    assert replied["respondent_statement"] == explanation["statement"]
    assert replied["child_restraint_revision"] == 1
    ruling["expected_child_restraint_revision"] = replied["child_restraint_revision"]
    resolved = _ok(client.post(resolve, headers=moderator["auth"], json=ruling))
    assert resolved["status"] == "resolved" and resolved["resolution"] == "dismissed"
    challenge = {"text": "Прошу проверить формулировку решения."}
    assert client.post(appeal, headers=outsider["auth"], json=challenge).status_code == 403
    appealed = _ok(client.post(appeal, headers=driver["auth"], json=challenge))
    assert appealed["my_role"] == "respondent" and appealed["appeal_status"] == "requested"
    assert appealed["child_restraint_revision"] == 3
    saved, = _state(bid)[2]
    assert saved.respondent_id == driver["id"] and saved.reporter_id == passenger["id"]
    assert not (saved.applied_warning or saved.applied_strike or saved.compensation_kop)
    assert not _state(bid)[4]


def test_manual_strike_does_not_auto_suspend_driver_or_penalize_family(client, promised_pickup, user_factory, monkeypatch):
    driver, passenger, _, bid, version = promised_pickup
    monkeypatch.setattr(settings, "safety_strikes_to_suspend", 1)
    admin = user_factory("Модератор разбора без автопаузы", role=UserRole.admin)
    _ok(_refuse(client, passenger, bid, version))
    report, = _state(bid)[2]
    ruling = _ok(client.post(f"/admin/incidents/{report.id}/resolve", headers=admin["auth"], json={
        "expected_child_restraint_revision": 0, "resolution": "strike", "fault": "respondent",
        "note": "Водитель подтвердил кресло, которого не оказалось.",
    }))
    assert ruling["resolution"] == "strike" and ruling["compensation_kop"] == 0
    driver_standing = _ok(client.get("/me/standing", headers=driver["auth"]))
    family_standing = _ok(client.get("/me/standing", headers=passenger["auth"]))
    assert driver_standing["strikes"] == 1 and driver_standing["suspended_until"] is None
    assert family_standing["strikes"] == family_standing["warnings"] == 0
    booking, _, cases, _, payments = _state(bid)
    assert not booking.no_show and len(cases) == 1 and not payments


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_promise_refusal_and_boarding_have_one_winner(client, promised_pickup):
    driver, passenger, _, bid, version = promised_pickup
    _, before_ride, _, _, _ = _state(bid)
    refusal, _ = _race(
        lambda: _refuse(client, passenger, bid, version),
        lambda: _board(client, driver, bid),
    )
    refused = refusal.status_code == 200
    booking, ride, cases, notices, payments = _state(bid)
    assert booking.status == (BookingStatus.cancelled if refused else BookingStatus.onboard)
    assert ride.seats_left == before_ride.seats_left + int(refused)
    assert len(cases) == len(notices) == int(refused)
    assert not payments

@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_promise_refusal_and_no_show_have_one_winner(client, promised_pickup, monkeypatch):
    driver, passenger, rid, bid, version = promised_pickup
    monkeypatch.setattr(settings, "rideshare_control_call_enabled", True)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        now = utcnow()
        ride.depart_at = now - timedelta(minutes=13)
        booking.arriving_at = now - timedelta(minutes=12)
        booking.control_call_at = now - timedelta(minutes=11)
        session.add_all([booking, ride])
        session.commit()
    _, before_ride, _, _, _ = _state(bid)

    refusal, no_show = _race(
        lambda: _refuse(client, passenger, bid, version),
        lambda: _wire_post(client, driver, f"/bookings/{bid}/commands/v1/no-show"),
    )

    assert sorted((refusal.status_code, no_show.status_code)) == [200, 409]
    refused = refusal.status_code == 200
    booking, ride, cases, notices, payments = _state(bid)
    assert booking.status == BookingStatus.cancelled
    assert booking.cancel_reason == (CHILD_RESTRAINT_CANCEL_REASON if refused else "no_show")
    assert booking.no_show == (not refused)
    assert booking.cancelled_by == (passenger if refused else driver)["id"]
    assert ride.seats_left == before_ride.seats_left + 1
    assert sum(ride_seats.legs_free(ride)) == sum(ride_seats.legs_free(before_ride)) + 1
    assert len(cases) == len(notices) == int(refused)
    assert not payments
