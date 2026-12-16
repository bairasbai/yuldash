"""Bind the current verified agreements on one passage to an ordered private road request."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from . import rideshare_detour
from .models import Booking, BookingStatus, PickupPoint, Ride
from .rideshare_detour_group import OpenDetourMember, PassageKey, iter_verified_detour_agreements
from .rideshare_detour_osrm import (
    _ROUTING_PROFILE, DetourMeasurementUnavailable, Point, SharedAddressRoadMeasurement, address_waypoints_fingerprint,
)
from .rideshare_detour_route import (
    AddressAxis, SharedAddressJunctionCandidate, current_shared_branch_passage, resolve_address_slot,
    resolve_shared_visit_plan,
)
from .rideshare_detour_snapshot import DETOUR_FREEZE_LEAD, DETOUR_PASSENGER_CATEGORIES


@dataclass(frozen=True, repr=False)
class SharedDetourRouteRequest:
    ride_id: int
    ride_terms_version: int
    planned_depart_at: datetime
    cutoff_at: datetime
    passage: PassageKey
    before: tuple[Point, ...]
    pins: tuple[Point, ...]
    after: tuple[Point, ...]
    landmark_ids: tuple[int, ...]
    members: tuple[OpenDetourMember, ...]
    agreements: tuple[tuple[OpenDetourMember, int], ...]
    minimum_travelers: int | None = None
    junction_candidate: SharedAddressJunctionCandidate | None = None


def _landmark_id(booking: Booking, kind: rideshare_detour.DetourKind) -> int | None:
    return booking.meet_landmark_id if kind == "pickup" else booking.alight_landmark_id


def prepare_shared_detour_request(
    ride: Ride,
    bookings: Sequence[Booking],
    *,
    passage: PassageKey,
    catalog: dict,
    axis: AddressAxis,
    landmarks: Mapping[int, PickupPoint],
    observed_at: datetime,
) -> SharedDetourRouteRequest | None:
    """Use fresh, consistent inputs supplied by the caller before the planned cutoff."""
    if (type(ride.id) is not int or ride.id <= 0 or type(ride.terms_version) is not int or ride.terms_version < 0
            or ride.category not in DETOUR_PASSENGER_CATEGORIES or not rideshare_detour.before_departure(ride)
            or not isinstance(ride.depart_at, datetime) or ride.depart_at.tzinfo is not None
            or ride.depart_at < datetime.min + DETOUR_FREEZE_LEAD
            or not isinstance(observed_at, datetime) or observed_at.tzinfo is not None):
        return None
    cutoff_at = ride.depart_at - DETOUR_FREEZE_LEAD
    if observed_at >= cutoff_at:
        return None

    try:
        visit_plan = resolve_shared_visit_plan(ride, catalog, axis, passage)
    except DetourMeasurementUnavailable:
        return None

    visit_order = visit_plan.landmark_ids
    confirmed = [booking for booking in bookings if booking.ride_id == ride.id
                 and booking.status == BookingStatus.confirmed and booking.route_detour is True]
    by_id = {booking.id: booking for booking in confirmed}
    if len(confirmed) != len(by_id):
        return None

    # Fail closed if a claim for this passage would be omitted from the road request.
    branch_id, fingerprint, directed_split = passage
    expected = {"branch_id": branch_id, "route_fingerprint": fingerprint, "passage": directed_split}
    claims = set()
    for booking in confirmed:
        try:
            terms = rideshare_detour.agreements(booking)
        except (TypeError, ValueError):
            return None
        if not isinstance(terms, dict):
            return None
        for kind in ("pickup", "dropoff"):
            term = terms.get(kind)
            claimed_passage = term.get("shared_branch") if isinstance(term, dict) else None
            if (isinstance(claimed_passage, dict) and claimed_passage.get("branch_id") == branch_id
                    and claimed_passage.get("passage") == directed_split):
                if claimed_passage != expected:
                    return None
                claims.add((booking.id, kind))

    def verify(booking, kind, _term):
        return current_shared_branch_passage(
            ride, booking, kind, catalog=catalog, axis=axis, landmark=landmarks.get(_landmark_id(booking, kind)),
        )

    verified = sorted(
        iter_verified_detour_agreements(ride, confirmed, freeze_at=observed_at, current_passage=verify, only=passage),
        key=lambda item: (item.booking_id, item.kind != "pickup"),
    )
    if not verified or {(item.booking_id, item.kind) for item in verified} != claims:
        return None

    positions = {landmark: index for index, landmark in enumerate(visit_order)}
    visits: dict[int, dict[rideshare_detour.DetourKind, int]] = {}
    members: dict[int, OpenDetourMember] = {}
    agreements: list[tuple[OpenDetourMember, int]] = []
    for agreement in verified:
        landmark = _landmark_id(by_id[agreement.booking_id], agreement.kind)
        if type(landmark) is not int or landmark not in positions:
            return None
        visits.setdefault(agreement.booking_id, {})[agreement.kind] = positions[landmark]
        members.setdefault(agreement.booking_id, agreement)
        agreements.append((agreement, landmark))

    if any("pickup" in sides and "dropoff" in sides and sides["pickup"] >= sides["dropoff"]
           for sides in visits.values()):
        return None

    required_landmarks = {landmark for _, landmark in agreements}
    ordered_landmarks = tuple(landmark for landmark in visit_order if landmark in required_landmarks)
    pins = tuple((landmarks[landmark].lat, landmarks[landmark].lng) for landmark in ordered_landmarks)
    if len(set(pins)) != len(pins):
        return None
    first, first_landmark = agreements[0]
    try:
        context = resolve_address_slot(
            ride, by_id[first.booking_id], first.kind, catalog, axis, landmark_id=first_landmark,
        )
    except DetourMeasurementUnavailable:
        return None
    return SharedDetourRouteRequest(
        ride.id, ride.terms_version, ride.depart_at, cutoff_at, passage, context.before, pins, context.after,
        ordered_landmarks, tuple(members.values()), tuple(agreements), visit_plan.minimum_travelers,
        visit_plan.junction_candidate,
    )


def shared_road_matches_request(road: SharedAddressRoadMeasurement, request: SharedDetourRouteRequest) -> bool:
    """Check the measured route, including distances, before using it for a new commitment."""
    if (
        road.routing_profile != _ROUTING_PROFILE
        or not isinstance(road.data_version, str) or not road.data_version.strip()
        or not isinstance(road.route_fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", road.route_fingerprint) is None
    ):
        return False
    try:
        if road.waypoints_fingerprint != address_waypoints_fingerprint(request.before, request.pins, request.after):
            return False
    except DetourMeasurementUnavailable:
        return False
    for baseline, via, extra in (
        (road.baseline_meters, road.shared_meters, road.measurement.extra_meters),
        (road.baseline_seconds, road.shared_seconds, road.measurement.extra_seconds),
    ):
        if (any(type(value) is not Decimal or not value.is_finite() for value in (baseline, via, extra))
                or not 0 <= baseline <= via or via - baseline != extra):
            return False
    return True
