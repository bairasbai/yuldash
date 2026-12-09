"""Resolve ordered road anchors from an explicitly supplied, verified rideshare axis."""

from dataclasses import dataclass, field

from .geo import fold, normalize_place
from .models import Booking, Ride
from .ride_stops import _lookup_place, split_raw
from .rideshare_detour import DetourKind
from .rideshare_detour_osrm import DetourMeasurementUnavailable, Point


@dataclass(frozen=True)
class RoadAnchor:
    place: str
    point: Point = field(repr=False)


@dataclass(frozen=True)
class AddressSlot:
    """A verified edge incident to a mandatory stop, for one kind of detour."""

    stop: str
    kind: DetourKind
    edge: tuple[str, str]


@dataclass(frozen=True)
class AddressAxis:
    """Server-owned ordered anchors and supported insertion edges."""

    anchors: tuple[RoadAnchor, ...]
    slots: tuple[AddressSlot, ...]


@dataclass(frozen=True)
class AddressRouteContext:
    before: tuple[Point, ...] = field(repr=False)
    after: tuple[Point, ...] = field(repr=False)

_PlaceKey = tuple[str, str]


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
) -> dict[tuple[_PlaceKey, DetourKind], int]:
    positions = {place: index for index, place in enumerate(axis_places)}
    splits = {}
    for slot in slots:
        if not isinstance(slot, AddressSlot) or not isinstance(slot.edge, tuple) or len(slot.edge) != 2:
            raise _unavailable()
        place = _place_key(slot.stop, catalog)
        if place not in axis_places[1:-1] or slot.kind not in ("pickup", "dropoff"):
            raise _unavailable()
        edge = tuple(positions.get(_place_key(name, catalog), -1) for name in slot.edge)
        target = positions[place]
        key = (place, slot.kind)
        if -1 in edge or target not in edge or abs(edge[0] - edge[1]) != 1 or key in splits:
            raise _unavailable()
        splits[key] = max(edge)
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


def resolve_address_slot(
    ride: Ride, booking: Booking, kind: DetourKind, catalog: dict, axis: AddressAxis | None = None,
) -> AddressRouteContext:
    """Return route slices for one supported detour in ride order, without routing."""
    if ride.id is None or booking.ride_id != ride.id or kind not in ("pickup", "dropoff"):
        raise _unavailable()
    if not isinstance(catalog, dict) or not isinstance(ride.waypoints, str):
        raise _unavailable()
    if not isinstance(axis, AddressAxis) or not isinstance(axis.anchors, tuple) or not isinstance(axis.slots, tuple):
        raise _unavailable()
    if not all(isinstance(anchor, RoadAnchor) for anchor in axis.anchors):
        raise _unavailable()

    route = tuple(_place_key(name, catalog) for name in
                  (ride.from_city, *split_raw(ride.waypoints), ride.to_city))
    axis_places = tuple(_place_key(anchor.place, catalog) for anchor in axis.anchors)
    points = tuple(anchor.point for anchor in axis.anchors)
    if (len(axis_places) < 3 or len(set(axis_places)) != len(axis_places)
            or not all(_point_is_valid(point) for point in points) or len(set(points)) != len(points)):
        raise _unavailable()
    reverse = route == axis_places[::-1]
    if route != axis_places and not reverse:
        raise _unavailable()

    pickup = _booking_position(booking.pickup_stop, route, 0, catalog)
    dropoff = _booking_position(booking.dropoff_stop, route, len(route) - 1, catalog)
    target = pickup if kind == "pickup" else dropoff
    if pickup >= dropoff or target in (0, len(route) - 1):
        raise _unavailable()

    split = _slot_splits(axis.slots, axis_places, catalog).get((route[target], kind))
    if split is None:
        raise _unavailable()
    if reverse:
        points = points[::-1]
        split = len(points) - split
    return AddressRouteContext(points[:split], points[split:])
