"""Resolve ordered road anchors from an explicitly supplied, verified rideshare axis."""

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime

from .geo import fold, normalize_place
from .models import Booking, BookingStatus, PickupPoint, Ride, RideCategory, RideStatus
from .ride_stops import _lookup_place, split_raw, stop_point
from .rideshare_detour import DetourKind
from .rideshare_detour_osrm import DetourMeasurementUnavailable, Point


@dataclass(frozen=True)
class RoadAnchor:
    place: str
    point: Point = field(repr=False)


@dataclass(frozen=True, repr=False)
class AddressArea:
    latitude: tuple[float, float]
    longitude: tuple[float, float]

    def is_valid(self) -> bool:
        for bounds, limit in ((self.latitude, 90), (self.longitude, 180)):
            if (not isinstance(bounds, tuple) or len(bounds) != 2
                    or not all(type(value) in (int, float) for value in bounds)
                    or not -limit <= bounds[0] < bounds[1] <= limit):
                return False
        return True

    def contains(self, pin: Point) -> bool:
        lat, lng = pin
        return self.latitude[0] <= lat <= self.latitude[1] and self.longitude[0] <= lng <= self.longitude[1]


@dataclass(frozen=True)
class SharedAddressBranch:
    branch_id: str
    landmark_ids: tuple[int, ...]


@dataclass(frozen=True)
class AddressSlot:
    """A verified edge incident to a mandatory stop, for one kind of detour."""

    stop: str
    kind: DetourKind
    edge: tuple[str, str]
    area: AddressArea | None = field(default=None, repr=False)
    shared_branches: tuple[SharedAddressBranch, ...] = ()


@dataclass(frozen=True)
class SharedAddressVisitOrder:
    edge: tuple[str, str]
    branch_id: str
    forward: tuple[int, ...]
    reverse: tuple[int, ...]
    minimum_travelers: int | None = None
    junction_stop: str | None = None


@dataclass(frozen=True)
class SharedAddressJunctionCandidate:
    place: str
    district: str
    point: Point = field(repr=False)

    def proof_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"), allow_nan=False)

    def matches_fallback(self, ride: Ride, fallback: str, catalog: dict) -> bool:
        if _place_key(fallback, catalog) != (self.place, self.district):
            return False
        point = stop_point(ride, fallback, entry=catalog)
        return point is not None and (point.lat, point.lng) == self.point


@dataclass(frozen=True)
class SharedAddressVisitPlan:
    landmark_ids: tuple[int, ...]
    minimum_travelers: int | None
    junction_candidate: SharedAddressJunctionCandidate | None = None


@dataclass(frozen=True)
class AddressAxis:
    """Server-owned ordered anchors and supported insertion edges."""

    anchors: tuple[RoadAnchor, ...]
    slots: tuple[AddressSlot, ...]
    shared_visit_orders: tuple[SharedAddressVisitOrder, ...] = ()


_PlaceKey = tuple[str, str]


@dataclass(frozen=True)
class AddressRouteContext:
    before: tuple[Point, ...] = field(repr=False)
    after: tuple[Point, ...] = field(repr=False)
    area: AddressArea | None = field(default=None, repr=False)
    shared_branch: SharedAddressBranch | None = field(default=None, repr=False)

    def shared_branch_passage(self, route: tuple[_PlaceKey, ...]) -> dict[str, int | str] | None:
        branch = self.shared_branch
        if branch is None:
            return None
        # Keep proofs from different verified geometry or membership revisions separate.
        encoded = json.dumps(
            (route, self.before + self.after, branch.landmark_ids),
            separators=(",", ":"),
        ).encode("ascii")
        return {
            "branch_id": branch.branch_id,
            "route_fingerprint": hashlib.sha256(encoded).hexdigest(),
            "passage": len(self.before),
        }


def _unavailable() -> DetourMeasurementUnavailable:
    return DetourMeasurementUnavailable("detour_route_unavailable")


def _place_key(name: str, catalog: dict) -> _PlaceKey:
    if not isinstance(name, str):
        raise _unavailable()
    rows = _lookup_place(catalog, name)
    if len(rows) != 1:
        raise _unavailable()
    row = rows[0]
    return fold(normalize_place(row.name_ru)), fold(row.district or "")


def _point_is_valid(point: Point) -> bool:
    if not isinstance(point, tuple) or len(point) != 2:
        return False
    lat, lng = point
    return type(lat) in (float, int) and type(lng) in (float, int) and -90 <= lat <= 90 and -180 <= lng <= 180


def _slot_splits(
    slots: tuple[AddressSlot, ...], axis_places: tuple[_PlaceKey, ...], catalog: dict,
) -> dict[tuple[_PlaceKey, DetourKind], tuple[int, AddressSlot]]:
    positions = {place: index for index, place in enumerate(axis_places)}
    splits = {}
    for slot in slots:
        if not isinstance(slot, AddressSlot) or not isinstance(slot.edge, tuple) or len(slot.edge) != 2:
            raise _unavailable()
        area = slot.area
        if area is not None and (not isinstance(area, AddressArea) or not area.is_valid()):
            raise _unavailable()
        place = _place_key(slot.stop, catalog)
        if place not in axis_places[1:-1] or slot.kind not in ("pickup", "dropoff"):
            raise _unavailable()
        edge = tuple(positions.get(_place_key(name, catalog), -1) for name in slot.edge)
        target = positions[place]
        key = (place, slot.kind)
        if -1 in edge or target not in edge or abs(edge[0] - edge[1]) != 1 or key in splits:
            raise _unavailable()
        splits[key] = max(edge), slot
    return splits


def _booking_position(
    name: str | None, route: tuple[_PlaceKey, ...], endpoint: int, catalog: dict,
) -> int:
    if name == "" or (name is None and len(route) == 2):
        return endpoint
    if name is None:
        raise _unavailable()
    place = _place_key(name, catalog)
    if place not in route[1:-1]:
        raise _unavailable()
    return route.index(place)


def _route_keys(ride: Ride, catalog: dict) -> tuple[_PlaceKey, ...]:
    if not isinstance(catalog, dict) or not isinstance(ride.waypoints, str):
        raise _unavailable()
    return tuple(_place_key(name, catalog) for name in (ride.from_city, *split_raw(ride.waypoints), ride.to_city))


def select_address_axis(ride: Ride, catalog: dict, axes: tuple[AddressAxis, ...]) -> AddressAxis:
    route = _route_keys(ride, catalog)
    matches = []
    for axis in axes:
        axis_places = tuple(_place_key(anchor.place, catalog) for anchor in axis.anchors)
        if route == axis_places or route == axis_places[::-1]:
            matches.append(axis)
    if len(matches) != 1:
        raise _unavailable()
    return matches[0]


def _shared_branch(
    slot: AddressSlot, edge_slots: tuple[AddressSlot, ...], landmark_id: int | None,
) -> SharedAddressBranch | None:
    if type(landmark_id) is not int or landmark_id <= 0:
        return None
    if not any(landmark_id in branch.landmark_ids for branch in slot.shared_branches):
        return None
    configured = [branch for edge_slot in edge_slots for branch in edge_slot.shared_branches]
    branch_ids = {branch.branch_id for branch in configured if landmark_id in branch.landmark_ids}
    if len(branch_ids) != 1:
        return None
    branch_id = branch_ids.pop()
    members = {member for branch in configured if branch.branch_id == branch_id for member in branch.landmark_ids}
    return SharedAddressBranch(branch_id, tuple(sorted(members)))


def _validated_axis(
    ride: Ride, catalog: dict, axis: AddressAxis | None,
) -> tuple[tuple[_PlaceKey, ...], tuple[Point, ...], bool, dict[tuple[_PlaceKey, DetourKind], tuple[int, AddressSlot]]]:
    if not isinstance(axis, AddressAxis) or not isinstance(axis.anchors, tuple) or not isinstance(axis.slots, tuple):
        raise _unavailable()
    if not all(isinstance(anchor, RoadAnchor) for anchor in axis.anchors):
        raise _unavailable()

    route = _route_keys(ride, catalog)
    axis_places = tuple(_place_key(anchor.place, catalog) for anchor in axis.anchors)
    points = tuple(anchor.point for anchor in axis.anchors)
    if (len(axis_places) < 3 or len(set(axis_places)) != len(axis_places)
            or not all(_point_is_valid(point) for point in points) or len(set(points)) != len(points)):
        raise _unavailable()
    reverse = route == axis_places[::-1]
    if route != axis_places and not reverse:
        raise _unavailable()
    return route, points, reverse, _slot_splits(axis.slots, axis_places, catalog)


def _shared_members_by_edge(
    slots: dict[tuple[_PlaceKey, DetourKind], tuple[int, AddressSlot]],
) -> dict[tuple[int, str], set[int]]:
    owners: dict[tuple[int, int], str] = {}
    members: dict[tuple[int, str], set[int]] = {}
    for split, slot in slots.values():
        for branch in slot.shared_branches:
            members.setdefault((split, branch.branch_id), set()).update(branch.landmark_ids)
            for landmark_id in branch.landmark_ids:
                if owners.setdefault((split, landmark_id), branch.branch_id) != branch.branch_id:
                    raise _unavailable()
    return members


def select_shared_address_axis(ride: Ride, catalog: dict, axes: tuple[AddressAxis, ...]) -> AddressAxis:
    """Require a valid route and shared slots even for a snapshot with no members."""
    axis = select_address_axis(ride, catalog, axes)
    _, _, _, slots = _validated_axis(ride, catalog, axis)
    if not _shared_members_by_edge(slots):
        raise _unavailable()
    return axis


def resolve_shared_visit_order(
    ride: Ride, catalog: dict, axis: AddressAxis, passage: tuple[str, str, int],
) -> tuple[int, ...]:
    return resolve_shared_visit_plan(ride, catalog, axis, passage).landmark_ids


def resolve_shared_visit_plan(
    ride: Ride, catalog: dict, axis: AddressAxis, passage: tuple[str, str, int],
) -> SharedAddressVisitPlan:
    """Read the order, minimum and optional junction candidate for a verified passage."""
    route, points, reverse, slots = _validated_axis(ride, catalog, axis)
    branch_id, fingerprint, directed_split = passage
    if type(directed_split) is not int or not 0 < directed_split < len(points):
        raise _unavailable()
    forward_route = route[::-1] if reverse else route
    edge_splits = {edge: split for split, edge in enumerate(zip(forward_route[:-1], forward_route[1:], strict=True), 1)}
    members_by_edge = _shared_members_by_edge(slots)
    orders: dict[tuple[int, str], tuple[SharedAddressVisitOrder, _PlaceKey | None]] = {}
    for order in axis.shared_visit_orders:
        edge = tuple(_place_key(place, catalog) for place in order.edge)
        split = edge_splits.get(edge)
        if split is None:
            raise _unavailable()
        key = (split, order.branch_id)
        expected = members_by_edge.get(key)
        if (not expected or key in orders or any(
            len(ids) != len(expected) or any(type(landmark_id) is not int for landmark_id in ids) or set(ids) != expected
            for ids in (order.forward, order.reverse)
        )):
            raise _unavailable()
        junction = _place_key(order.junction_stop, catalog) if order.junction_stop is not None else None
        if junction is not None and junction not in edge:
            raise _unavailable()
        orders[key] = order, junction

    forward_split = len(points) - directed_split if reverse else directed_split
    key = (forward_split, branch_id)
    configured = orders.get(key)
    if configured is None:
        raise _unavailable()
    order, junction = configured
    directed_points = points[::-1] if reverse else points
    context = AddressRouteContext(
        directed_points[:directed_split], directed_points[directed_split:],
        shared_branch=SharedAddressBranch(branch_id, tuple(sorted(members_by_edge[key]))),
    )
    expected_passage = context.shared_branch_passage(route)
    if expected_passage is None or expected_passage["route_fingerprint"] != fingerprint:
        raise _unavailable()
    candidate = None
    if junction is not None:
        anchor_index = forward_split - 1 if junction == forward_route[forward_split - 1] else forward_split
        candidate = SharedAddressJunctionCandidate(*junction, point=points[anchor_index])
    return SharedAddressVisitPlan(order.reverse if reverse else order.forward, order.minimum_travelers, candidate)


def _slot_and_edge(
    slots: dict[tuple[_PlaceKey, DetourKind], tuple[int, AddressSlot]], place: _PlaceKey, kind: DetourKind,
) -> tuple[int, AddressSlot, tuple[AddressSlot, ...]]:
    selection = slots.get((place, kind))
    if selection is None:
        raise _unavailable()
    split, slot = selection
    return split, slot, tuple(other for edge, other in slots.values() if edge == split)


def address_slots_at_stop(
    ride: Ride, catalog: dict, axes: tuple[AddressAxis, ...], stop: str, kind: DetourKind,
) -> tuple[AddressSlot, tuple[AddressSlot, ...]]:
    """The selected stop/side and the other curated slots on that same physical edge."""
    axis = select_address_axis(ride, catalog, axes)
    _, _, _, slots = _validated_axis(ride, catalog, axis)
    _, slot, edge_slots = _slot_and_edge(slots, _place_key(stop, catalog), kind)
    return slot, edge_slots


def resolve_address_slot(
    ride: Ride, booking: Booking, kind: DetourKind, catalog: dict, axis: AddressAxis | None = None,
    *, landmark_id: int | None = None,
) -> AddressRouteContext:
    """Return route slices for one supported detour in ride order, without routing."""
    if ride.id is None or booking.ride_id != ride.id or kind not in ("pickup", "dropoff"):
        raise _unavailable()
    route, points, reverse, slots = _validated_axis(ride, catalog, axis)

    pickup = _booking_position(booking.pickup_stop, route, 0, catalog)
    dropoff = _booking_position(booking.dropoff_stop, route, len(route) - 1, catalog)
    target = pickup if kind == "pickup" else dropoff
    if pickup >= dropoff or target in (0, len(route) - 1):
        raise _unavailable()

    split, slot, edge_slots = _slot_and_edge(slots, route[target], kind)
    shared_branch = _shared_branch(slot, edge_slots, landmark_id)
    if reverse:
        points = points[::-1]
        split = len(points) - split
    return AddressRouteContext(points[:split], points[split:], slot.area, shared_branch)


def current_shared_branch_passage(
    ride: Ride, booking: Booking, kind: DetourKind, *,
    catalog: dict, axis: AddressAxis, landmark: PickupPoint | None,
) -> dict[str, int | str] | None:
    """Recheck an accepted point using the current curated landmark and configured route."""
    if kind == "pickup":
        landmark_id, point = booking.meet_landmark_id, (booking.meet_lat, booking.meet_lng)
    else:
        landmark_id, point = booking.alight_landmark_id, (booking.alight_lat, booking.alight_lng)
    if (type(landmark_id) is not int or landmark_id <= 0 or landmark is None
            or landmark.id != landmark_id or landmark.is_seed is not True
            or not _point_is_valid(point) or point != (landmark.lat, landmark.lng)):
        return None
    try:
        context = resolve_address_slot(ride, booking, kind, catalog, axis, landmark_id=landmark_id)
        if context.area is not None and context.area.contains(point):
            return context.shared_branch_passage(_route_keys(ride, catalog))
    except DetourMeasurementUnavailable:
        return None
    return None


@dataclass(frozen=True)
class AddressDetourAnswer:
    driver_id: int
    proposal_id: str
    base_version: int
    accept: bool
    confirm_detour: bool


@dataclass(frozen=True, repr=False)
class AddressDetourSnapshot:
    """Private values for measuring and then rechecking one driver answer."""

    answer: AddressDetourAnswer
    booking_id: int
    ride_id: int
    passenger_id: int
    terms_version: int
    booking_status: BookingStatus
    ride_status: RideStatus
    ride_category: RideCategory
    route_detour: bool
    driver_phase: str
    confirmed_at: datetime | None
    onboard_at: datetime | None
    depart_at: datetime
    actual_departed_at: datetime | None
    route: tuple[_PlaceKey, ...]
    pickup_stop: str | None
    dropoff_stop: str | None
    booked_span: tuple[int, int]
    axis: AddressAxis
    raw_proposal: str
    pin: Point
    context: AddressRouteContext
    landmark_id: int | None = None

    def shared_branch_passage(self) -> dict[str, int | str] | None:
        return self.context.shared_branch_passage(self.route)


def _saved_proposal(raw: str, passenger_id: int, proposal_id: str) -> dict:
    if not isinstance(raw, str) or not raw:
        raise _unavailable()
    try:
        proposal = json.loads(raw)
    except (ValueError, RecursionError):
        raise _unavailable() from None
    if (not isinstance(proposal, dict) or proposal.get("proposal_id") != proposal_id
            or type(proposal.get("author_id")) is not int or proposal["author_id"] != passenger_id):
        raise _unavailable()
    return proposal


def prepare_address_detour_snapshot(
    ride: Ride, booking: Booking, answer: AddressDetourAnswer, *, catalog: dict,
    axis: AddressAxis | None, agreement_enabled: bool, v52_policy_enabled: bool,
) -> AddressDetourSnapshot:
    """Resolve only a confirmed passenger's stored proposal before boarding or departure."""
    if (agreement_enabled is not True or v52_policy_enabled is not True or booking.route_detour is not True
            or ride.category in (RideCategory.parcel, RideCategory.cargo) or axis is None
            or booking.id is None or ride.id is None or booking.ride_id != ride.id
            or booking.status != BookingStatus.confirmed or booking.onboard_at is not None
            or ride.status != RideStatus.active or ride.actual_departed_at is not None):
        raise _unavailable()
    if (type(answer.driver_id) is not int or answer.driver_id != ride.driver_id
            or not isinstance(answer.proposal_id, str) or not answer.proposal_id
            or type(answer.base_version) is not int or answer.base_version != booking.meet_version
            or answer.accept is not True or answer.confirm_detour is not True):
        raise _unavailable()

    raw_proposal = booking.meet_proposal
    proposal = _saved_proposal(raw_proposal, booking.passenger_id, answer.proposal_id)
    kind = proposal.get("kind")
    if kind not in ("pickup", "dropoff"):
        raise _unavailable()
    booked_stop = booking.pickup_stop if kind == "pickup" else booking.dropoff_stop
    if not booked_stop or proposal.get("detour_fallback") != booked_stop:
        raise _unavailable()
    point = proposal.get("point")
    if not isinstance(point, dict) or point.get("clear") is not False:
        raise _unavailable()
    pin = (point.get("lat"), point.get("lng"))
    if not _point_is_valid(pin) or pin == (0, 0):
        raise _unavailable()

    landmark_id = point.get("landmark_id")
    context = resolve_address_slot(ride, booking, kind, catalog, axis, landmark_id=landmark_id)
    if context.area is None or not context.area.contains(pin):
        raise _unavailable()
    route = _route_keys(ride, catalog)
    return AddressDetourSnapshot(
        answer=answer,
        booking_id=booking.id,
        ride_id=ride.id,
        passenger_id=booking.passenger_id,
        terms_version=ride.terms_version,
        booking_status=booking.status,
        ride_status=ride.status,
        ride_category=ride.category,
        route_detour=booking.route_detour,
        driver_phase=booking.driver_phase,
        confirmed_at=booking.confirmed_at,
        onboard_at=booking.onboard_at,
        depart_at=ride.depart_at,
        actual_departed_at=ride.actual_departed_at,
        route=route,
        pickup_stop=booking.pickup_stop,
        dropoff_stop=booking.dropoff_stop,
        booked_span=(
            _booking_position(booking.pickup_stop, route, 0, catalog),
            _booking_position(booking.dropoff_stop, route, len(route) - 1, catalog),
        ),
        axis=AddressAxis(
            tuple(RoadAnchor(anchor.place, anchor.point) for anchor in axis.anchors),
            tuple(AddressSlot(slot.stop, slot.kind, slot.edge, slot.area, slot.shared_branches) for slot in axis.slots),
            axis.shared_visit_orders,
        ),
        raw_proposal=raw_proposal,
        pin=pin,
        context=context,
        landmark_id=landmark_id if context.shared_branch is not None else None,
    )


def recheck_address_detour_snapshot(
    previous: AddressDetourSnapshot, ride: Ride, booking: Booking, *, catalog: dict,
    axis: AddressAxis | None, agreement_enabled: bool, v52_policy_enabled: bool,
) -> None:
    """Use fresh models after waiting for the router; reject any changed snapshot."""
    current = prepare_address_detour_snapshot(
        ride, booking, previous.answer, catalog=catalog, axis=axis,
        agreement_enabled=agreement_enabled, v52_policy_enabled=v52_policy_enabled,
    )
    if current != previous:
        raise _unavailable()
