"""Verify the read-only full contribution option against PostgreSQL proofs."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from queue import Queue

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session, select

from app import rideshare_detour
from app.config import settings
from app.db import engine
from app.models import Booking, CommandReceipt, Notification, PickupPoint, Ride, User
from app.rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from app.routers.meeting_shortfall_cover import preview_shortfall_cover
from test_rideshare_detour_contribution_measurement import _sealed_for_reader, contribution_case  # noqa: F401
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import joint_offer  # noqa: F401
from test_rideshare_detour_joint_passenger import _contend, _wait_on_holder
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401
from test_rideshare_detour_shortfall_junction import _prepare as prepare_one_side


def _enable(monkeypatch):
    monkeypatch.setattr(settings, "rideshare_detour_shortfall_cover_preview_enabled", True)


def _preview(client, case, role="passenger"):
    headers = case.actors[role]["auth"] if role else {}
    return client.get(f"/bookings/{case.booking_id}/detour/shortfall/cover-preview", headers=headers)


def _saved_state(case, identifier):
    with Session(engine) as session:
        return (
            session.get(Booking, case.booking_id).model_dump(), session.get(Ride, case.ride_id).model_dump(),
            session.get(DetourContributionObservation, identifier).model_dump(),
            session.get(DetourContributionObservationMember, (identifier, case.booking_id)).model_dump(),
            session.exec(select(CommandReceipt)).all(), session.exec(select(Notification)).all(),
        )


@postgres
@pytest.mark.parametrize("split_available", [True, False])
def test_full_preview_uses_one_confirmed_joint_maximum(client, contribution_case, monkeypatch, split_available):  # noqa: F811
    case = contribution_case
    identifier = _sealed_for_reader(case, monkeypatch, 3)
    if not split_available:
        with Session(engine) as session, session.begin():
            session.get(DetourContributionObservation, identifier).split_available = False
            session.get(DetourContributionObservationMember, (identifier, case.booking_id)).amount_rubles = None
    before = _saved_state(case, identifier)
    assert _preview(client, case).status_code == 404
    _enable(monkeypatch)
    preview = _preview(client, case)
    assert preview.status_code == 200, preview.text
    assert preview.headers["cache-control"] == "no-store"
    assert preview.json() == {"sides": ["pickup", "dropoff"], "total_rubles": 10, "maximum_rubles": 10}
    for role, status in (("driver", 403), ("other", 403), (None, 401)):
        refused = _preview(client, case, role)
        assert refused.status_code == status
        assert refused.headers["cache-control"] == "no-store"
        assert "total_rubles" not in refused.json()
    assert _saved_state(case, identifier) == before


@postgres
@pytest.mark.parametrize("side", ["pickup", "dropoff"])
def test_full_preview_works_for_either_agreed_side(client, request, joint_case, monkeypatch, side):  # noqa: F811
    receipt_name = f"{side}_receipt"
    joint_case[receipt_name] = replace(joint_case[receipt_name], maximum_rubles=20)
    case = request.getfixturevalue("contribution_case")
    identifier = prepare_one_side(case, monkeypatch, side)
    _enable(monkeypatch)
    before = _saved_state(case, identifier)
    assert 0 < before[2]["total_rubles"] <= before[3]["maximum_rubles"] == 20
    response = _preview(client, case)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "sides": [side], "total_rubles": before[2]["total_rubles"], "maximum_rubles": before[3]["maximum_rubles"],
    }
    assert _saved_state(case, identifier) == before


@postgres
@pytest.mark.parametrize(("minimum", "change"), [
    (None, None), (2, None), (3, "cap"), (3, "stage"), (3, "no_show"), (3, "departed"), (3, "paid"),
    (3, "reference"), (3, "policy"), (3, "unmatched_side"), (3, "meeting"), (3, "fallback"), (3, "reschedule"),
])
def test_full_preview_refuses_unproved_or_changed_terms(client, contribution_case, monkeypatch, minimum, change):  # noqa: F811
    case = contribution_case
    identifier = _sealed_for_reader(case, monkeypatch, minimum)
    _enable(monkeypatch)
    with Session(engine) as session, session.begin():
        ride, booking = session.get(Ride, case.ride_id), session.get(Booking, case.booking_id)
        proof = session.get(DetourContributionObservation, identifier)
        if change == "cap":
            entry = session.get(DetourContributionObservationMember, (identifier, case.booking_id))
            entry.maximum_rubles = 9
            entry.amount_rubles = None
            proof.split_available = False
        elif change == "stage":
            booking.onboard_at = case.clock[0]
        elif change == "no_show":
            booking.no_show = True
        elif change == "departed":
            ride.actual_departed_at = case.clock[0]
        elif change == "paid":
            booking.paid = True
        elif change == "reference":
            proof.reference_revision += 1
        elif change == "policy":
            proof.policy_generation += 1
        elif change == "unmatched_side":
            agreements = rideshare_detour.agreements(booking)
            agreements["dropoff"]["proposal_version"] += 1
            booking.detour_agreements_json = json.dumps(agreements)
        elif change == "meeting":
            booking.meet_proposal = '{"proposal_id":"different-meeting"}'
        elif change == "fallback":
            term = rideshare_detour.agreements(booking)["pickup"]
            booking.detour_fallback_offers_json = json.dumps([{
                "offer_id": "pending-cover", "kind": "pickup", "agreement_id": term["proposal_id"],
                "agreement_version": term["proposal_version"], "fallback": term["fallback"],
                "revision": 1, "offered_at": case.clock[0].isoformat(),
            }])
        elif change == "reschedule":
            booking.schedule_offer_state = "pending"

    before = _saved_state(case, identifier)
    refused = _preview(client, case)
    assert refused.status_code == 409, refused.text
    assert refused.headers["cache-control"] == "no-store"
    assert "total_rubles" not in refused.json()
    assert _saved_state(case, identifier) == before


@postgres
@pytest.mark.parametrize(("change", "expected"), [("off_at_ride", 404), ("off_at_landmark", 404), ("departure", 409)])
def test_cover_preview_rechecks_state_after_waiting_for_a_lock(contribution_case, monkeypatch, change, expected):  # noqa: F811
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 3)
    _enable(monkeypatch)
    waiting = Queue()

    def preview(session):
        user = session.get(User, case.actors["passenger"]["id"])
        with pytest.raises(HTTPException) as refused:
            preview_shortfall_cover(case.booking_id, user, session)
        return refused.value.status_code

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if change == "off_at_landmark":
            holder.get(PickupPoint, case.pickup_id, with_for_update=True)
        else:
            ride = holder.get(Ride, case.ride_id, with_for_update=True)
        pending = pool.submit(_contend, waiting, preview)
        try:
            _wait_on_holder(holder, pid, waiting, pending)
            if change == "departure":
                ride.actual_departed_at = case.clock[0]
            else:
                monkeypatch.setattr(settings, "rideshare_detour_shortfall_cover_preview_enabled", False)
            holder.commit()
        finally:
            holder.rollback()
        assert pending.result(timeout=5) == expected
