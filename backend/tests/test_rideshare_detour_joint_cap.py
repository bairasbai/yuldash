"""Check one whole-ruble promise for the two points of a single booking."""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app import rideshare_detour
from app.models import BookingStatus, RideStatus
from app.rideshare_detour_cap import ConfirmedDetourCap, DetourRate
from app.rideshare_detour_joint_cap import prepare_joint_detour_cap_evidence, quote_joint_detour_cap
from app.rideshare_detour_snapshot_models import DetourGroupObservation
from test_rideshare_detour_osrm import _reply, _router
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import CUTOFF, OBSERVED, approved_request  # noqa: F401


RATE = DetourRate(4, 10)


@pytest.fixture
def joint_case(approved_request):
    ride = approved_request["ride"]
    ride.driver_id = 501
    booking = approved_request["bookings"][-1]
    booking.price, booking.pay_amount = 700, 650
    terms = rideshare_detour.agreements(booking)
    terms["dropoff"]["proposal_version"] = 2
    booking.detour_agreements_json = json.dumps(terms)

    def receipt(kind, old_amount):
        term = terms[kind]
        confirmed = datetime.fromisoformat(term["confirmed_at"])
        return ConfirmedDetourCap(
            offer_id=kind[0] * 24,
            ride_id=ride.id,
            ride_terms_version=ride.terms_version - 2,
            booking_id=booking.id,
            passenger_id=booking.passenger_id,
            driver_id=ride.driver_id,
            kind=kind,
            proposal_id=term["proposal_id"],
            proposal_version=term["proposal_version"],
            travelers=2,
            rate=RATE,
            maximum_rubles=old_amount,
            road_fingerprint="a" * 64,
            shown_at=confirmed - timedelta(seconds=2),
            expires_at=confirmed + timedelta(seconds=30),
            passenger_confirmed_at=confirmed - timedelta(seconds=1),
            driver_confirmed_at=confirmed,
        )

    return {
        "ride": ride,
        "booking": booking,
        "pickup_receipt": receipt("pickup", 2),
        "dropoff_receipt": receipt("dropoff", 3),
        "catalog": approved_request["catalog"],
        "axis": approved_request["axis"],
        "landmarks": approved_request["landmarks"],
        "policy_generation": 4,
        "reference_revision": 8,
        "observed_at": OBSERVED,
    }


def _road(evidence, *, extra_meters=1099, pins=None):
    request = evidence.request
    selected = request.pins if pins is None else pins
    router, requests = _router(
        _reply((*request.before, *request.after), (400, 900, 400), (40, 90, 30)),
        _reply((*request.before, *selected, *request.after), (400, 300, 350, 250 + extra_meters, 400),
               (40, 30, 35, 55, 30)),
    )
    measured = router.measure_shared_address(request.before, selected, request.after, max_extra_seconds=1800)
    return measured, requests


@pytest.mark.parametrize("approved_request,order", [(False, (11, 13)), (True, (13, 11))], indirect=["approved_request"])
def test_one_ordered_path_and_one_booking_in_both_directions(joint_case, order):
    evidence = prepare_joint_detour_cap_evidence(**joint_case)
    assert evidence.request.landmark_ids == order
    assert [(member.booking_id, member.traveler_count) for member in evidence.request.members] == [(1, 2)]
    assert [member.kind for member, _ in evidence.request.agreements] == ["pickup", "dropoff"]
    assert evidence.seats == 3 and evidence.request.ride_terms_version == 7
    assert evidence.pickup.proposal_version == 1 and evidence.dropoff.proposal_version == 2
    road, requests = _road(evidence)
    refreshed = prepare_joint_detour_cap_evidence(**{
        **joint_case, "observed_at": OBSERVED + timedelta(seconds=1),
    })
    quote = quote_joint_detour_cap(evidence, refreshed, road, rate=RATE)
    assert quote.maximum_rubles == 10 and quote.evidence.request.landmark_ids == order
    assert len(requests) == 2  # Baseline and one route through both points.
    assert [request.url.path.count(";") for request in requests] == [3, 5]
    assert (joint_case["booking"].price, joint_case["booking"].pay_amount) == (700, 650)


def test_historical_single_caps_and_lowered_base_price_are_never_used_as_a_quote(joint_case):
    joint_case["ride"].terms_version += 1
    joint_case["booking"].price = 600
    joint_case["pickup_receipt"] = replace(joint_case["pickup_receipt"], maximum_rubles=900)
    joint_case["dropoff_receipt"] = replace(joint_case["dropoff_receipt"], maximum_rubles=700)
    evidence = prepare_joint_detour_cap_evidence(**joint_case)
    road, _ = _road(evidence)
    quote = quote_joint_detour_cap(evidence, evidence, road, rate=RATE)
    assert quote.maximum_rubles == 10
    assert evidence.request.ride_terms_version == 8
    assert joint_case["booking"].price == 600


@pytest.mark.parametrize("extra_meters,rate,maximum", [
    (1000, RATE, 0),
    (1001, RATE, 10),
    (1500, DetourRate(4, 1_431_655_765), 2_147_483_647),
    (1500, DetourRate(4, 1_431_655_766), None),
])
def test_once_rounded_zero_and_exact_client_money_boundary(joint_case, extra_meters, rate, maximum):
    evidence = prepare_joint_detour_cap_evidence(**joint_case)
    road, _ = _road(evidence, extra_meters=extra_meters)
    result = quote_joint_detour_cap(evidence, evidence, road, rate=rate)
    assert (None if result is None else result.maximum_rubles) == maximum


@pytest.mark.parametrize("kind,field,value", [
    ("pickup", "booking_id", 2),
    ("pickup", "passenger_id", 999),
    ("pickup", "proposal_id", "other pickup"),
    ("pickup", "proposal_version", True),
    ("pickup", "offer_id", "invalid"),
    ("dropoff", "kind", "pickup"),
    ("dropoff", "ride_id", 99),
    ("dropoff", "ride_terms_version", 9),
    ("dropoff", "driver_id", 999),
    ("dropoff", "proposal_version", 1),
    ("dropoff", "offer_id", "p" * 24),
])
def test_wrong_historical_proof_never_substitutes_for_the_agreed_point(joint_case, kind, field, value):
    key = f"{kind}_receipt"
    joint_case[key] = replace(joint_case[key], **{field: value})
    assert prepare_joint_detour_cap_evidence(**joint_case) is None


@pytest.mark.parametrize("change", [
    "missing_receipt", "missing_term", "other_passage", "same_landmark", "moved_landmark",
    "cancelled_booking", "cancelled_ride", "traveler_count", "actual_departure", "no_policy", "bad_revision",
])
def test_missing_or_stale_side_and_closed_status_are_ineligible(joint_case, change):
    booking = joint_case["booking"]
    ride = joint_case["ride"]
    if change == "missing_receipt":
        joint_case["pickup_receipt"] = None
    elif change in ("missing_term", "other_passage"):
        terms = rideshare_detour.agreements(booking)
        if change == "missing_term":
            del terms["dropoff"]
        else:
            terms["dropoff"]["shared_branch"]["passage"] += 1
        booking.detour_agreements_json = json.dumps(terms)
    elif change == "same_landmark":
        booking.alight_landmark_id = booking.meet_landmark_id
        booking.alight_lat, booking.alight_lng = booking.meet_lat, booking.meet_lng
    elif change == "moved_landmark":
        joint_case["landmarks"][booking.alight_landmark_id].lat += 0.001
    elif change == "cancelled_booking":
        booking.status = BookingStatus.cancelled
    elif change == "cancelled_ride":
        ride.status = RideStatus.cancelled
    elif change == "traveler_count":
        booking.traveler_count = 4
    elif change == "actual_departure":
        ride.actual_departed_at = OBSERVED
    elif change == "no_policy":
        joint_case["policy_generation"] = 0
    elif change == "bad_revision":
        joint_case["reference_revision"] = -1
    assert prepare_joint_detour_cap_evidence(**joint_case) is None


def test_original_observation_cutoff_survives_postponement(joint_case):
    joint_case["prior_observation"] = DetourGroupObservation(
        ride_id=joint_case["ride"].id, ride_terms_version=6, planned_depart_at=CUTOFF + timedelta(hours=2),
        cutoff_at=CUTOFF, observed_at=OBSERVED - timedelta(minutes=1), axes_fingerprint="a" * 64, member_count=1,
    )
    joint_case["ride"].depart_at += timedelta(hours=1)
    evidence = prepare_joint_detour_cap_evidence(**joint_case)
    assert evidence.cutoff_at == CUTOFF and evidence.request.cutoff_at == CUTOFF + timedelta(hours=1)
    assert prepare_joint_detour_cap_evidence(**{**joint_case, "observed_at": CUTOFF}) is None
    assert prepare_joint_detour_cap_evidence(**{**joint_case, "observed_at": OBSERVED - timedelta(minutes=2)}) is None


@pytest.mark.parametrize("change", ["reference_revision", "policy_generation", "offer_id", "travelers", "terms", "clock"])
def test_recheck_must_match_the_first_capture_after_routing(joint_case, change):
    initial = prepare_joint_detour_cap_evidence(**joint_case)
    road, _ = _road(initial)
    if change in ("reference_revision", "policy_generation"):
        joint_case[change] += 1
    elif change == "offer_id":
        joint_case["dropoff_receipt"] = replace(joint_case["dropoff_receipt"], offer_id="e" * 24)
    elif change == "travelers":
        joint_case["booking"].traveler_count = 1
    elif change == "terms":
        joint_case["ride"].terms_version += 1
    elif change == "clock":
        joint_case["observed_at"] -= timedelta(seconds=1)
    current = prepare_joint_detour_cap_evidence(**joint_case)
    assert current is not None
    assert quote_joint_detour_cap(initial, current, road, rate=RATE) is None


@pytest.mark.parametrize("change", ["pins", "graph", "fingerprint", "distance", "profile", "rate"])
def test_wrong_route_authority_or_rate_cannot_create_a_quote(joint_case, change):
    evidence = prepare_joint_detour_cap_evidence(**joint_case)
    road, _ = _road(evidence, pins=evidence.request.pins[::-1] if change == "pins" else None)
    rate = RATE
    if change == "graph":
        road = replace(road, data_version="")
    elif change == "fingerprint":
        road = replace(road, route_fingerprint="invalid")
    elif change == "distance":
        road = replace(road, shared_meters=Decimal(42))
    elif change == "profile":
        road = replace(road, routing_profile="wrong profile")
    elif change == "rate":
        rate = DetourRate(4, True)
    assert quote_joint_detour_cap(evidence, evidence, road, rate=rate) is None
