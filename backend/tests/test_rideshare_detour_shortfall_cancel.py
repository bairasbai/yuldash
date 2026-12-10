"""Prove the detour shortfall command on a freshly migrated PostgreSQL database."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException, Response
from sqlalchemy import text
from sqlmodel import Session, select

from app import idempotency, ride_seats
from app.cancel_reason_text import DETOUR_SHORTFALL_CANCEL_REASON
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, CommandReceipt, Incident, Notification, Payment, Ride, User
from app.routers import bookings
from app.rideshare_bank_models import RideshareBankCheckout, RideshareBankOperation
from app.safety_logic import is_late_cancel, reliability_for
from test_rideshare_detour_contribution_measurement import _sealed_for_reader, contribution_case  # noqa: F401
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_passenger import _contend, _wait_on_holder, joint_offer  # noqa: F401
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401


def _prepare(case, monkeypatch, minimum=3):
    monkeypatch.setattr(settings, "rideshare_enabled", True)
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", True)
    with Session(engine) as session, session.begin():
        ride_seats.recompute(session, session.get(Ride, case.ride_id))
    identifier = _sealed_for_reader(case, monkeypatch, minimum)
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_cancel_enabled", True)
    monkeypatch.setattr(bookings, "utcnow", lambda: case.clock[0])
    # The proof has frozen but the ordinary cancellation window is already late.
    monkeypatch.setattr(settings, "safety_late_cancel_before_depart_min", 180)
    return identifier


def _preview(client, case, role="passenger"):
    auth = case.actors[role]["auth"] if role is not None else {}
    return client.get(f"/bookings/{case.booking_id}/detour/shortfall/cancel-preview", headers=auth)


def _post(client, case, terms_key, key, role="passenger"):
    headers = {**case.actors[role]["auth"], "Idempotency-Key": key}
    return client.post(
        f"/bookings/{case.booking_id}/commands/v1/cancel-detour-shortfall",
        headers=headers, json={"terms_key": terms_key},
    )


def _key():
    return f"cmd1_{uuid4()}"


def _state(case):
    with Session(engine) as session:
        booking = session.get(Booking, case.booking_id)
        ride = session.get(Ride, case.ride_id)
        legs = ride_seats.legs_free(ride)
        return booking.status, booking.price, booking.pay_amount, booking.paid, legs


@postgres
def test_shortfall_cancellation_releases_only_its_seats_and_replays_after_off(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    _prepare(case, monkeypatch)
    preview = _preview(client, case)
    assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
    terms_key = preview.json()["terms_key"]
    assert preview.json()["consequence"] == "no_penalty"
    before = _state(case)
    detour = f"/bookings/{case.booking_id}/detour"
    assert client.get(detour, headers=case.actors["passenger"]["auth"]).json()["shortfall_cancel_available"] is True
    assert "shortfall_cancel_available" not in client.get(detour, headers=case.actors["driver"]["auth"]).json()
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_cancel_enabled", False)
    assert "shortfall_cancel_available" not in client.get(detour, headers=case.actors["passenger"]["auth"]).json()
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_cancel_enabled", True)

    with Session(engine) as session:
        booking = session.get(Booking, case.booking_id)
        ride = session.get(Ride, case.ride_id)
        assert is_late_cancel(booking, ride, case.clock[0])
        left, right = ride_seats.span(ride, booking.pickup_stop, booking.dropoff_stop)
        seats = booking.seats
        assert left < right and all(before[-1][index] + seats <= ride.seats_total for index in range(left, right))

    key = _key()
    first = _post(client, case, terms_key, key)
    assert first.status_code == 200 and first.json()["status"] == "cancelled"
    assert first.json()["cancel_reason"] == DETOUR_SHORTFALL_CANCEL_REASON
    assert first.json()["boarding_code"] == "" and first.json()["pickup_lat"] is None

    monkeypatch.setattr(settings, "rideshare_detour_shortfall_cancel_enabled", False)
    assert _preview(client, case).status_code == 404
    assert _post(client, case, terms_key, key).json() == first.json()
    assert _post(client, case, terms_key, _key()).status_code == 404
    with Session(engine) as session:
        passenger = case.actors["passenger"]["id"]
        intent = idempotency.read_intent(session, passenger, key)
        assert intent["state"] == "applied" and intent["ref_id"] == case.booking_id
        assert intent["current"]["cancel_reason"] == DETOUR_SHORTFALL_CANCEL_REASON
        booking = session.get(Booking, case.booking_id)
        assert not booking.no_show and not is_late_cancel(booking, session.get(Ride, case.ride_id))
        assert reliability_for(session, passenger) == 100
        assert len(session.exec(select(CommandReceipt).where(CommandReceipt.request_key == key)).all()) == 1
        assert len(session.exec(select(Notification).where(
            Notification.ref_kind == "booking", Notification.ref_id == booking.id,
            Notification.user_id == case.actors["driver"]["id"],
        )).all()) == 1
        assert session.exec(select(Incident).where(Incident.booking_id == booking.id)).first() is None
        assert session.get(Booking, case.neighbor_id).status == BookingStatus.confirmed
    assert _state(case) == (BookingStatus.cancelled, *before[1:4], [
        room + seats if left <= index < right else room for index, room in enumerate(before[-1])
    ])


@postgres
def test_only_an_explicit_passenger_command_can_claim_the_exemption(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    _prepare(case, monkeypatch)
    terms_key = _preview(client, case).json()["terms_key"]
    before = _state(case)
    assert _preview(client, case, None).status_code == 401
    for role in ("driver", "other"):
        assert _preview(client, case, role).status_code == 403
        assert _post(client, case, terms_key, _key(), role).status_code == 403
    assert _post(client, case, terms_key, "old_unversioned_key").status_code == 422
    assert _post(client, case, "1" * 64, _key()).json()["detail"]["code"] == "detour_shortfall_cancel_changed"
    assert _state(case) == before

    forged = client.post(f"/bookings/{case.booking_id}/cancel", headers=case.actors["passenger"]["auth"],
                         json={"reason": DETOUR_SHORTFALL_CANCEL_REASON})
    assert forged.status_code == 200 and forged.json()["cancel_reason"] == "other"
    with Session(engine) as session:
        assert is_late_cancel(session.get(Booking, case.booking_id), session.get(Ride, case.ride_id))


@postgres
@pytest.mark.parametrize("minimum", [None, 2])
def test_incomplete_evidence_or_a_met_minimum_cannot_grant_free_cancel(client, contribution_case, monkeypatch, minimum):  # noqa: F811
    case = contribution_case
    _prepare(case, monkeypatch, minimum)
    assert _preview(client, case).status_code == 409
    assert _post(client, case, "1" * 64, _key()).status_code == 409
    assert _state(case)[0] == BookingStatus.confirmed


@postgres
@pytest.mark.parametrize("reason", ["departure", "legacy_departed", "legacy_arriving", "boarded", "no_show", "paid", "legacy_payment", "bank_dispatch"])
def test_cancel_waits_for_the_fresh_ride_and_booking_state(client, contribution_case, monkeypatch, reason, request):  # noqa: F811
    case = contribution_case
    _prepare(case, monkeypatch)
    terms_key = _preview(client, case).json()["terms_key"]
    waiting = Queue()
    command = idempotency.CommandInput(_key(), {"terms_key": terms_key})
    body = bookings.DetourShortfallCancelIn(terms_key=terms_key)

    def cancel(session):
        user = session.get(User, case.actors["passenger"]["id"])
        try:
            return bookings.cancel_detour_shortfall(case.booking_id, body, BackgroundTasks(), Response(), user,
                                                     session, command)
        except HTTPException as error:
            return error.status_code, error.detail["code"]

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        # The bank sender locks the booking independently; trip commands use Ride then Booking.
        ride = holder.get(Ride, case.ride_id, with_for_update=True) if reason in {"departure", "boarded", "no_show"} else None
        booking = holder.get(Booking, case.booking_id, with_for_update=True)
        pending_cancel = pool.submit(_contend, waiting, cancel)
        try:
            _wait_on_holder(holder, pid, waiting, pending_cancel)
            if reason == "departure":
                ride.actual_departed_at = case.clock[0]
            elif reason in {"legacy_departed", "legacy_arriving"}:
                booking.driver_phase = reason.removeprefix("legacy_")
            elif reason == "boarded":
                booking.status = BookingStatus.onboard
                booking.onboard_at = case.clock[0]
            elif reason == "no_show":
                booking.status = BookingStatus.cancelled
                booking.no_show = True
            elif reason == "paid":
                booking.paid = True
            elif reason == "legacy_payment":
                legacy = Payment(user_id=booking.passenger_id, booking_id=booking.id,
                                 purpose="booking", status="pending", amount_kop=22000)
                holder.add(legacy)
                holder.flush()
                payment_id = legacy.id

                def remove_payment_fixture():
                    with Session(engine) as session, session.begin():
                        item = session.get(Payment, payment_id)
                        if item is not None:
                            session.delete(item)

                request.addfinalizer(remove_payment_fixture)
            else:
                checkout = RideshareBankCheckout(booking_id=booking.id, amount_kop=22000, payout_kop=22000, test_mode=True)
                holder.add(checkout)
                holder.flush()
                holder.add(RideshareBankOperation(checkout_id=checkout.id, resource="payments", state="dispatched",
                                                  amount_kop=22000, settlement_kop=22000, dispatched_at=case.clock[0]))
            holder.commit()
        finally:
            holder.rollback()
        assert pending_cancel.result(timeout=5) == (409, "detour_shortfall_cancel_unavailable")

    with Session(engine) as session:
        assert session.get(Booking, case.booking_id).cancel_reason != DETOUR_SHORTFALL_CANCEL_REASON
        intent = idempotency.read_intent(session, case.actors["passenger"]["id"], command.key)
        assert intent["state"] == "rejected" and intent["result_code"] == "detour_shortfall_cancel_unavailable"


@postgres
def test_shortfall_cancel_rejects_a_preview_bound_to_the_old_meeting(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    _prepare(case, monkeypatch)
    preview = _preview(client, case)
    assert preview.status_code == 200
    terms_key = preview.json()["terms_key"]

    with Session(engine) as session, session.begin():
        session.get(Booking, case.booking_id, with_for_update=True).meet_version += 1

    assert _post(client, case, terms_key, _key()).status_code == 409
    assert _state(case)[0] == BookingStatus.confirmed


@postgres
def test_two_explicit_cancellations_apply_once_and_wallet_cannot_charge_later(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    _prepare(case, monkeypatch)
    preview = _preview(client, case)
    assert preview.status_code == 200
    terms_key = preview.json()["terms_key"]
    keys = [_key(), _key()]
    simultaneous = Barrier(2)

    def cancel(key):
        simultaneous.wait(timeout=5)
        return _post(client, case, terms_key, key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(reply.status_code for reply in pool.map(cancel, keys)) == [200, 409]

    wallet = client.post(f"/bookings/{case.booking_id}/pay", headers=case.actors["passenger"]["auth"],
                         json={"method": "cash"})
    assert wallet.status_code == 409
    with Session(engine) as session:
        applied = session.exec(select(CommandReceipt).where(
            CommandReceipt.request_key.in_(keys), CommandReceipt.state == "applied",
        )).all()
        assert len(applied) == 1
        assert len(session.exec(select(Notification).where(
            Notification.ref_kind == "booking", Notification.ref_id == case.booking_id,
            Notification.user_id == case.actors["driver"]["id"],
        )).all()) == 1
        assert session.exec(select(Payment).where(Payment.booking_id == case.booking_id)).first() is None
    assert _state(case)[0] == BookingStatus.cancelled and not _state(case)[3]
