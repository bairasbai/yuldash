"""Exercise the private driver-refusal workflow on synthetic PostgreSQL bookings."""

import json
from uuid import uuid4

import pytest
from sqlmodel import Session

from app import ride_seats, rideshare_detour
from app.cancel_reason_text import DETOUR_DRIVER_REFUSAL_CANCEL_REASON
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, User
from app.rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from app.rideshare_detour_snapshot_models import DetourGroupSnapshotMember
from app.routers import meeting_driver_refusal, rides
from app.safety_logic import is_late_cancel
from app.timeutil import utcnow
from test_rideshare_detour_contribution_measurement import contribution_case  # noqa: F401
from test_rideshare_detour_fallback import _competing_calls
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import joint_offer  # noqa: F401
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401
from test_rideshare_independent_detour_shortfall import (
    SIDES, _prepare_shortfall, _state, migrated_contribution_case,  # noqa: F401
)


def _auth(case, role):
    return case.actors[role]["auth"] if role else {}


def _call(client, case, method, role, suffix="", **kwargs):
    response = client.request(
        method, f"/bookings/{case.booking_id}/detour/driver-refusal{suffix}", headers=_auth(case, role), **kwargs,
    )
    assert response.headers["cache-control"] == "no-store"
    return response


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def _detour(client, case, role="passenger", booking_id=None):
    return _ok(client.get(f"/bookings/{booking_id or case.booking_id}/detour", headers=_auth(case, role)))


def _target(client, case, side="pickup", refusal_id=None):
    state = _ok(_call(client, case, "GET", "driver"))
    target = next(item for item in state["targets"] if item["kind"] == side)
    return {
        "refusal_id": refusal_id or uuid4().hex, "kind": target["kind"], "agreement_id": target["agreement_id"],
        "agreement_version": target["agreement_version"], "expected_revision": state["revision"],
        "terms_key": target["terms_key"],
    }


def _answer_body(client, case, decision):
    state = _ok(_call(client, case, "GET", "passenger"))
    assert state["can_choose"]
    pending = state["pending"]
    body = {name: pending[name] for name in ("refusal_id", "revision", "terms_key")}
    body["decision"] = decision
    if decision == "junction":
        body["junction_terms_key"] = pending["junction_terms_key"]
    return body


def _prepare(case, monkeypatch):
    identifiers = _prepare_shortfall(case, monkeypatch, set())
    monkeypatch.setattr(settings, "rideshare_detour_driver_refusal_enabled", True)
    with Session(engine) as session, session.begin():
        booking = session.get(Booking, case.booking_id)
        # The shared fixture starts with a separately negotiated amount.
        booking.pay_amount = booking.price
        ride_seats.recompute(session, session.get(Ride, case.ride_id))
    return identifiers


def _add_frozen_neighbour(case, proof_id):
    """Seed one synthetic companion share in the already measured pickup group."""
    with Session(engine) as session, session.begin():
        booking = session.get(Booking, case.booking_id)
        neighbour = session.get(Booking, case.neighbor_id)
        neighbour.pickup_stop, neighbour.dropoff_stop = booking.pickup_stop, booking.dropoff_stop
        neighbour.meet_lat, neighbour.meet_lng = booking.meet_lat, booking.meet_lng
        neighbour.meet_landmark_id, neighbour.meet_version = booking.meet_landmark_id, booking.meet_version
        pickup = {**rideshare_detour.agreements(booking)["pickup"], "proposal_id": uuid4().hex}
        neighbour.detour_agreements_json = json.dumps({"pickup": pickup})

        proof = session.get(DetourContributionObservation, proof_id)
        assert proof.confirmed_travelers == booking.seats and proof.total_rubles > 1
        proof.confirmed_travelers += neighbour.seats
        proof.member_count += 1
        proof.split_available = True
        pledge = session.get(DetourContributionObservationMember, (proof_id, booking.id))
        pledge.amount_rubles = min(pledge.maximum_rubles, proof.total_rubles - 1)
        neighbour_amount = proof.total_rubles - pledge.amount_rubles
        neighbour_offer = uuid4().hex[:24]
        session.add(DetourContributionObservationMember(**{
            **pledge.model_dump(), "booking_id": neighbour.id, "traveler_count": neighbour.seats,
            "maximum_rubles": neighbour_amount, "amount_rubles": neighbour_amount,
            "pickup_proposal_id": pickup["proposal_id"], "cap_offer_id": neighbour_offer,
            "pickup_receipt_offer_id": neighbour_offer,
        }))
        member = session.get(DetourGroupSnapshotMember, (
            case.ride_id, proof.branch_id, proof.route_fingerprint, proof.passage, booking.id,
        ))
        session.add(DetourGroupSnapshotMember(**{
            **member.model_dump(), "booking_id": neighbour.id, "traveler_count": neighbour.seats,
        }))
        session.flush()
        ride_seats.recompute(session, session.get(Ride, case.ride_id))


@postgres
@pytest.mark.parametrize(("side", "decision"), [
    ("pickup", "junction"), ("dropoff", "junction"), ("pickup", "cancel_without_penalty"),
])
def test_refusal_after_a_met_minimum_changes_only_its_booking(
    client, migrated_contribution_case, monkeypatch, side, decision,  # noqa: F811
):
    case = migrated_contribution_case
    proof_ids = _prepare(case, monkeypatch)
    _add_frozen_neighbour(case, proof_ids["pickup"])
    before, ride_before, evidence, members, caps = _state(case, proof_ids)
    initial = _detour(client, case)
    neighbor = _detour(client, case, "other", case.neighbor_id)
    assert initial["driver_refusal_enabled"] is True
    assert len(initial["contributions"]) == 2
    assert all(proof["minimum_status"] == "met" for proof in initial["contributions"])
    assert neighbor["contributions"][0]["share_rubles"] > 0
    assert "shortfall_cancel_available" not in initial
    shortfall = client.get(f"/bookings/{case.booking_id}/detour/shortfall/junction-preview",
                           params={"side": side}, headers=_auth(case, "passenger"))
    assert shortfall.status_code == 409

    proposed = _target(client, case, side)
    assert _call(client, case, "POST", "passenger", json=proposed).status_code == 403
    opened = _ok(_call(client, case, "POST", "driver", json=proposed))
    assert opened == {
        "refusal_id": proposed["refusal_id"], "revision": 1, "kind": side, "decision": None,
        "junction_stop": SIDES[side][1], "base_price_rubles": before["price"],
    }
    assert _state(case, proof_ids)[0]["detour_agreements_json"] == before["detour_agreements_json"]
    pending = _ok(_call(client, case, "GET", "passenger"))["pending"]
    assert set(pending["choices"]) == {"junction", "cancel_without_penalty"}
    body = _answer_body(client, case, decision)
    assert _call(client, case, "POST", "driver", "/answer", json=body).status_code == 403
    assert _call(client, case, "POST", "other", "/answer", json=body).status_code == 403
    confirmed = _ok(_call(client, case, "POST", "passenger", "/answer", json=body))
    assert confirmed == {**opened, "decision": decision}

    after, ride_after, after_evidence, after_members, after_caps = _state(case, proof_ids)
    assert (after_evidence, after_members, after_caps) == (evidence, members, caps)
    assert _detour(client, case, "other", case.neighbor_id)["contributions"] == neighbor["contributions"]
    for name in ("price", "pay_amount", "pay_method", "paid", "pickup_stop", "dropoff_stop"):
        assert before[name] == after[name]
    if decision == "junction":
        other = "dropoff" if side == "pickup" else "pickup"
        assert json.loads(after["detour_agreements_json"]) == {other: json.loads(before["detour_agreements_json"])[other]}
        assert after["meet_version"] == before["meet_version"] + 1
        assert ride_after == ride_before and after["seats"] == before["seats"]
        assert _detour(client, case)["contributions"] == [item for item in initial["contributions"] if item["sides"] == [other]]
    else:
        assert after["status"] == BookingStatus.cancelled and not after["no_show"] and not after["contact_then_cancel"]
        assert after["cancel_reason"] == DETOUR_DRIVER_REFUSAL_CANCEL_REASON
        with Session(engine) as session:
            booking = session.get(Booking, case.booking_id)
            ride = session.get(Ride, case.ride_id)
            assert not is_late_cancel(booking, ride, when=ride.depart_at)
            assert ride_seats.legs_free(ride) == ride_seats.occupancy_snapshot(session, ride)
        assert after["detour_agreements_json"] == before["detour_agreements_json"]
        assert ride_after["terms_version"] == ride_before["terms_version"] + 1

    monkeypatch.setattr(settings, "rideshare_detour_driver_refusal_enabled", False)
    assert _call(client, case, "GET", "passenger").status_code == 404
    assert _ok(_call(client, case, "POST", "driver", json=proposed)) == confirmed
    assert _ok(_call(client, case, "POST", "passenger", "/answer", json=body)) == confirmed
    for role in ("driver", "passenger"):
        assert _ok(_call(client, case, "GET", role, "/receipt", params={"refusal_id": pending["refusal_id"]})) == confirmed
    assert _call(client, case, "GET", "other", "/receipt", params={"refusal_id": pending["refusal_id"]}).status_code == 403
    assert _call(client, case, "GET", None, "/receipt", params={"refusal_id": pending["refusal_id"]}).status_code == 401
    changed = {**body, "decision": "cancel_without_penalty" if decision == "junction" else "junction"}
    assert _call(client, case, "POST", "passenger", "/answer", json=changed).status_code == 409
    assert _state(case, proof_ids) == (after, ride_after, after_evidence, after_members, after_caps)


@postgres
@pytest.mark.parametrize("lose_after_offer", [False, True])
def test_refusal_and_free_cancellation_do_not_depend_on_geometry(
    client, migrated_contribution_case, monkeypatch, lose_after_offer,  # noqa: F811
):
    case = migrated_contribution_case
    _prepare(case, monkeypatch)
    if not lose_after_offer:
        monkeypatch.setattr(settings, "rideshare_detour_address_axes", "")
    proposal = _target(client, case)
    opened = _ok(_call(client, case, "POST", "driver", json=proposal))
    assert (opened["junction_stop"] is not None) is lose_after_offer
    if lose_after_offer:
        stale_choice = _answer_body(client, case, "junction")
        monkeypatch.setattr(settings, "rideshare_detour_address_axes", "")
        stale = _call(client, case, "POST", "passenger", "/answer", json=stale_choice)
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "detour_driver_refusal_junction_changed"
    pending = _ok(_call(client, case, "GET", "passenger"))["pending"]
    assert pending["choices"] == ["cancel_without_penalty"] and pending["junction_stop"] is None
    answer = _answer_body(client, case, "cancel_without_penalty")
    assert _ok(_call(client, case, "POST", "passenger", "/answer", json=answer))["decision"] == "cancel_without_penalty"


@postgres
def test_old_commands_cannot_resolve_a_driver_refusal(client, migrated_contribution_case, monkeypatch):  # noqa: F811
    case = migrated_contribution_case
    proof_ids = _prepare(case, monkeypatch)
    monkeypatch.setattr(settings, "rideshare_detour_fallback_enabled", True)
    legacy = f"/bookings/{case.booking_id}/detour/fallback-offer"
    proposal = _target(client, case)
    fields = {field: proposal[field] for field in ("kind", "agreement_id", "agreement_version")}
    ordinary = {**fields, "offer_id": "old-voluntary-offer", "expected_revision": 0}
    assert _ok(client.post(legacy, json=ordinary, headers=_auth(case, "driver")))["revision"] == 1
    refused = _call(client, case, "POST", "driver", json={**proposal, "refusal_id": ordinary["offer_id"]})
    assert refused.status_code == 409
    withdrawal = {**fields, "offer_id": ordinary["offer_id"], "revision": 1, "decision": "withdraw"}
    assert _ok(client.post(legacy + "/answer", json=withdrawal, headers=_auth(case, "driver")))["decision"] == "withdraw"
    opened = _ok(_call(client, case, "POST", "driver", json=proposal))
    legacy_state = _ok(client.get(legacy, headers=_auth(case, "driver")))
    assert legacy_state["revision"] == 1 and legacy_state["pending"] is None and not legacy_state["can_propose"]
    params = {"offer_id": proposal["refusal_id"]}
    assert _ok(client.get(legacy, headers=_auth(case, "passenger"), params=params)) == {"receipt": None}
    for decision, role in (("accept", "passenger"), ("decline", "passenger"), ("withdraw", "driver")):
        stale = {**fields, "offer_id": proposal["refusal_id"], "revision": opened["revision"], "decision": decision}
        assert client.post(legacy + "/answer", json=stale, headers=_auth(case, role)).status_code == 409
    state = _state(case, proof_ids)
    pending = _answer_body(client, case, "cancel_without_penalty")
    with Session(engine) as session, session.begin():
        session.get(Booking, case.booking_id).price += 1
    assert _call(client, case, "POST", "passenger", "/answer", json=pending).status_code == 409
    stored = _state(case, proof_ids)[0]
    assert stored["status"] == state[0]["status"] and stored["detour_agreements_json"] == state[0]["detour_agreements_json"]
    assert _ok(_call(client, case, "GET", "passenger", "/receipt", params={"refusal_id": opened["refusal_id"]})) == opened


@postgres
@pytest.mark.parametrize("departure_first", [False, True], ids=["refusal-first", "departure-first"])
@pytest.mark.parametrize("operation", ["refusal", "junction", "cancel_without_penalty"])
def test_departure_and_driver_refusal_follow_the_ride_lock(
    client, migrated_contribution_case, monkeypatch, departure_first, operation,  # noqa: F811
):
    case = migrated_contribution_case
    _prepare(case, monkeypatch)
    proposal = _target(client, case)
    answer = None
    if operation != "refusal":
        _ok(_call(client, case, "POST", "driver", json=proposal))
        answer = _answer_body(client, case, operation)

    def depart():
        return client.post(f"/rides/{case.ride_id}/depart", headers=_auth(case, "driver"))

    def mutate():
        if operation == "refusal":
            return _call(client, case, "POST", "driver", json=proposal)
        return _call(client, case, "POST", "passenger", "/answer", json=answer)

    def install_pause(pause):
        def controlled_clock():
            pause()
            return utcnow()
        monkeypatch.setattr(rides if departure_first else meeting_driver_refusal, "utcnow", controlled_clock)

    first, second = (depart, mutate) if departure_first else (mutate, depart)
    first_result, second_result = _competing_calls(first, second, install_pause)
    if departure_first:
        _ok(first_result)
        assert second_result.status_code == 409, second_result.text
    else:
        _ok(first_result)
        _ok(second_result)
    params = {"refusal_id": proposal["refusal_id"]}
    receipt = _call(client, case, "GET", "passenger", "/receipt", params=params)
    if departure_first and operation == "refusal":
        assert receipt.status_code == 404
    else:
        outcome = None if departure_first or operation == "refusal" else operation
        assert _ok(receipt)["decision"] == outcome
        if outcome is None:
            pending = _ok(_call(client, case, "GET", "passenger"))
            assert not pending["can_choose"] and pending["pending"]["choices"] == []
    with Session(engine) as session:
        ride = session.get(Ride, case.ride_id)
        booking = session.get(Booking, case.booking_id)
        assert ride.actual_departed_at is not None and not booking.no_show
        assert (booking.status == BookingStatus.cancelled) is (not departure_first and operation == "cancel_without_penalty")


@postgres
def test_failure_between_cancel_and_receipt_rolls_back_both(client, migrated_contribution_case, monkeypatch):
    case = migrated_contribution_case
    proof_ids = _prepare(case, monkeypatch)
    proposed = _target(client, case)
    opened = _ok(_call(client, case, "POST", "driver", json=proposed))
    body = _answer_body(client, case, "cancel_without_penalty")
    before = _state(case, proof_ids)

    def fail_receipt(booking, _history):
        assert booking.status == BookingStatus.cancelled
        raise RuntimeError("synthetic receipt storage failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(meeting_driver_refusal.fallback, "save_history", fail_receipt)
        with pytest.raises(RuntimeError, match="synthetic receipt storage failure"):
            _call(client, case, "POST", "passenger", "/answer", json=body)

    assert _state(case, proof_ids) == before
    query = {"refusal_id": proposed["refusal_id"]}
    assert _ok(_call(client, case, "GET", "passenger", "/receipt", params=query)) == opened
    applied = _ok(_call(client, case, "POST", "passenger", "/answer", json=body))
    assert applied == {**opened, "decision": "cancel_without_penalty"}
    after = _state(case, proof_ids)
    assert after[0]["status"] == BookingStatus.cancelled
    assert _ok(_call(client, case, "POST", "passenger", "/answer", json=body)) == applied
    assert _state(case, proof_ids) == after


@postgres
@pytest.mark.parametrize(("change", "status"), [("off", 404), ("payment", 409), ("logout", 401)])
def test_unanswered_refusal_rechecks_permission_before_first_choice(
    client, migrated_contribution_case, monkeypatch, change, status,
):
    case = migrated_contribution_case
    proof_ids = _prepare(case, monkeypatch)
    proposed = _target(client, case)
    opened = _ok(_call(client, case, "POST", "driver", json=proposed))
    body = _answer_body(client, case, "cancel_without_penalty")
    if change == "off":
        monkeypatch.setattr(settings, "rideshare_detour_driver_refusal_enabled", False)
    else:
        with Session(engine) as session, session.begin():
            booking = session.get(Booking, case.booking_id)
            if change == "payment":
                booking.paid = True
            else:
                session.get(User, booking.passenger_id).auth_epoch += 1
    before = _state(case, proof_ids)
    assert _call(client, case, "POST", "passenger", "/answer", json=body).status_code == status
    role = "driver" if change == "logout" else "passenger"
    assert _ok(_call(client, case, "GET", role, "/receipt", params={"refusal_id": proposed["refusal_id"]})) == opened
    assert _state(case, proof_ids) == before
