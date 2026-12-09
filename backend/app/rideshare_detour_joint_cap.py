"""Verify and quote one shared detour covering both agreed points of a booking."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from . import rideshare_detour
from .models import Booking, PickupPoint, Ride
from .rideshare_detour_cap import _MAX_CAP_RUBLES, ConfirmedDetourCap, DetourRate
from .rideshare_detour_group import OpenDetourMember, _passage_key
from .rideshare_detour_osrm import (
    _ROUTING_PROFILE,
    DetourMeasurementUnavailable,
    SharedAddressRoadMeasurement,
    address_waypoints_fingerprint,
)
from .rideshare_detour_quote import detour_contribution_rubles
from .rideshare_detour_route import AddressAxis
from .rideshare_detour_shared_request import SharedDetourRouteRequest, prepare_shared_detour_request
from .rideshare_detour_snapshot_models import DetourGroupObservation


@dataclass(frozen=True, repr=False)
class JointDetourSide:
    proposal_id: str
    proposal_version: int
    offer_id: str


@dataclass(frozen=True, repr=False)
class JointDetourCapEvidence:
    request: SharedDetourRouteRequest
    passenger_id: int
    driver_id: int
    seats: int
    pickup: JointDetourSide
    dropoff: JointDetourSide
    policy_generation: int
    reference_revision: int
    cutoff_at: datetime
    observed_at: datetime = field(compare=False)


@dataclass(frozen=True, repr=False)
class JointDetourCapQuote:
    evidence: JointDetourCapEvidence
    road: SharedAddressRoadMeasurement
    rate: DetourRate
    maximum_rubles: int


def _accepted_side(
    receipt: ConfirmedDetourCap | None,
    member: OpenDetourMember,
    term: dict,
    booking: Booking,
    ride: Ride,
) -> JointDetourSide | None:
    if receipt is None or not isinstance(receipt.offer_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{24}", receipt.offer_id) is None:
        return None
    if (
        receipt.kind != member.kind
        or receipt.proposal_id != term["proposal_id"]
        or type(receipt.proposal_version) is not int
        or any(type(value) is not int for value in
               (receipt.ride_id, receipt.booking_id, receipt.passenger_id, receipt.driver_id))
        or receipt.proposal_version != member.proposal_version
        or (receipt.ride_id, receipt.booking_id, receipt.passenger_id, receipt.driver_id)
        != (ride.id, booking.id, booking.passenger_id, ride.driver_id)
        or type(receipt.ride_terms_version) is not int
        or not 0 <= receipt.ride_terms_version <= ride.terms_version
    ):
        return None
    return JointDetourSide(receipt.proposal_id, receipt.proposal_version, receipt.offer_id)


def prepare_joint_detour_cap_evidence(
    ride: Ride,
    booking: Booking,
    *,
    pickup_receipt: ConfirmedDetourCap | None,
    dropoff_receipt: ConfirmedDetourCap | None,
    catalog: dict,
    axis: AddressAxis,
    landmarks: Mapping[int, PickupPoint],
    policy_generation: int,
    reference_revision: int,
    observed_at: datetime,
    prior_observation: DetourGroupObservation | None = None,
) -> JointDetourCapEvidence | None:
    """Capture current evidence from locked inputs supplied by the caller."""
    if (
        type(policy_generation) is not int or policy_generation < 1
        or type(reference_revision) is not int or reference_revision < 0
        or type(ride.driver_id) is not int or ride.driver_id < 1
        or type(booking.passenger_id) is not int or booking.passenger_id < 1
        or booking.passenger_id == ride.driver_id
    ):
        return None

    try:
        terms = rideshare_detour.agreements(booking)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(terms, dict):
        return None
    pickup_term, dropoff_term = terms.get("pickup"), terms.get("dropoff")
    if not (isinstance(pickup_term, dict) and isinstance(dropoff_term, dict)):
        return None
    passage = _passage_key(pickup_term.get("shared_branch"))
    if passage is None or _passage_key(dropoff_term.get("shared_branch")) != passage:
        return None

    request = prepare_shared_detour_request(
        ride, (booking,), passage=passage, catalog=catalog, axis=axis, landmarks=landmarks, observed_at=observed_at,
    )
    if request is None or len(request.members) != 1 or len(request.agreements) != 2 or len(request.pins) != 2:
        return None
    (pickup_member, pickup_landmark), (dropoff_member, dropoff_landmark) = request.agreements
    if (
        (pickup_member.kind, dropoff_member.kind) != ("pickup", "dropoff")
        or request.landmark_ids != (pickup_landmark, dropoff_landmark)
        or pickup_member.proposal_version == dropoff_member.proposal_version
    ):
        return None
    pickup = _accepted_side(pickup_receipt, pickup_member, pickup_term, booking, ride)
    dropoff = _accepted_side(dropoff_receipt, dropoff_member, dropoff_term, booking, ride)
    if pickup is None or dropoff is None or pickup.offer_id == dropoff.offer_id:
        return None

    cutoff_at = request.cutoff_at
    if prior_observation is not None:
        if (
            prior_observation.ride_id != ride.id
            or not isinstance(prior_observation.observed_at, datetime)
            or prior_observation.observed_at.tzinfo is not None
            or not isinstance(prior_observation.cutoff_at, datetime)
            or prior_observation.cutoff_at.tzinfo is not None
            or not prior_observation.observed_at <= observed_at < prior_observation.cutoff_at
        ):
            return None
        cutoff_at = min(cutoff_at, prior_observation.cutoff_at)
    return JointDetourCapEvidence(
        request, booking.passenger_id, ride.driver_id, booking.seats, pickup, dropoff, policy_generation,
        reference_revision, cutoff_at, observed_at,
    )


def quote_joint_detour_cap(
    initial: JointDetourCapEvidence,
    current: JointDetourCapEvidence,
    road: SharedAddressRoadMeasurement,
    *,
    rate: DetourRate,
) -> JointDetourCapQuote | None:
    """Check the same evidence after OSRM, then floor the whole route contribution once."""
    if (
        initial != current
        or not initial.observed_at <= current.observed_at < current.cutoff_at
        or any(type(value) is not int or not 1 <= value <= _MAX_CAP_RUBLES
               for value in (rate.generation, rate.rubles_per_km))
        or road.routing_profile != _ROUTING_PROFILE
        or not isinstance(road.data_version, str) or not road.data_version.strip()
        or not isinstance(road.route_fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", road.route_fingerprint) is None
    ):
        return None
    request = current.request
    try:
        if road.waypoints_fingerprint != address_waypoints_fingerprint(request.before, request.pins, request.after):
            return None
        for baseline, via, extra in (
            (road.baseline_meters, road.shared_meters, road.measurement.extra_meters),
            (road.baseline_seconds, road.shared_seconds, road.measurement.extra_seconds),
        ):
            if (any(type(value) is not Decimal or not value.is_finite() for value in (baseline, via, extra))
                    or not 0 <= baseline <= via or via - baseline != extra):
                return None
        maximum = detour_contribution_rubles(road.measurement, rubles_per_km=rate.rubles_per_km)
    except (ValueError, DetourMeasurementUnavailable):
        return None
    if maximum > _MAX_CAP_RUBLES:
        return None
    return JointDetourCapQuote(current, road, rate, maximum)
