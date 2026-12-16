"""Read the private, value-based configuration for measuring an address detour."""

import json
import re
from dataclasses import dataclass

from .config import Settings
from .rideshare_detour_osrm import _private_origin
from .rideshare_detour_route import (
    AddressArea, AddressAxis, AddressSlot, RoadAnchor, SharedAddressBranch, SharedAddressVisitOrder,
    _point_is_valid, _unavailable,
)


@dataclass(frozen=True, repr=False)
class AddressMeasurementPolicy:
    axes: tuple[AddressAxis, ...]
    max_extra_seconds: int
    osrm_url: str
    osrm_max_snap_meters: int


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    values = {}
    for key, value in pairs:
        if key in values:
            raise _unavailable()
        values[key] = value
    return values


def _reject_constant(_: str) -> None:
    raise _unavailable()


def _object(value: object, fields: set[str]) -> dict:
    if not isinstance(value, dict) or value.keys() != fields:
        raise _unavailable()
    return value


def _pair(value: object) -> tuple:
    if not isinstance(value, list) or len(value) != 2:
        raise _unavailable()
    return tuple(value)


def _name(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _unavailable()
    return value


def _anchor(raw: object) -> RoadAnchor:
    value = _object(raw, {"place", "point"})
    point = _pair(value["point"])
    if not _point_is_valid(point):
        raise _unavailable()
    return RoadAnchor(_name(value["place"]), point)


def _landmark_ids(raw: object) -> tuple[int, ...]:
    if (not isinstance(raw, list) or not raw
            or any(type(item) is not int or not 0 < item <= 2_147_483_647 for item in raw)
            or len(set(raw)) != len(raw)):
        raise _unavailable()
    return tuple(raw)


def _shared_branch_id(raw: object) -> str:
    branch_id = _name(raw)
    if re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", branch_id) is None:
        raise _unavailable()
    return branch_id


def _shared_branches(raw: object) -> tuple[SharedAddressBranch, ...]:
    if not isinstance(raw, list):
        raise _unavailable()
    branches = []
    for item in raw:
        value = _object(item, {"id", "landmark_ids"})
        branch_id = _shared_branch_id(value["id"])
        branches.append(SharedAddressBranch(branch_id, tuple(sorted(_landmark_ids(value["landmark_ids"])))))
    if len({branch.branch_id for branch in branches}) != len(branches):
        raise _unavailable()
    return tuple(sorted(branches, key=lambda branch: branch.branch_id))


def _slot(raw: object) -> AddressSlot:
    fields = {"stop", "kind", "edge", "area"}
    if isinstance(raw, dict) and "shared_branches" in raw:
        fields.add("shared_branches")
    value = _object(raw, fields)
    kind = value["kind"]
    if kind not in ("pickup", "dropoff"):
        raise _unavailable()
    start, end = _pair(value["edge"])
    bounds = _object(value["area"], {"latitude", "longitude"})
    area = AddressArea(_pair(bounds["latitude"]), _pair(bounds["longitude"]))
    if not area.is_valid():
        raise _unavailable()
    return AddressSlot(
        _name(value["stop"]), kind, (_name(start), _name(end)), area,
        _shared_branches(value.get("shared_branches", [])),
    )


def _shared_visit_orders(raw: object) -> tuple[SharedAddressVisitOrder, ...]:
    if not isinstance(raw, list):
        raise _unavailable()
    orders = []
    for item in raw:
        fields = {"edge", "branch_id", "forward_landmark_ids", "reverse_landmark_ids"}
        if isinstance(item, dict):
            fields.update({"minimum_travelers", "junction_stop"} & item.keys())
        value = _object(item, fields)
        start, end = _pair(value["edge"])
        forward = _landmark_ids(value["forward_landmark_ids"])
        reverse = _landmark_ids(value["reverse_landmark_ids"])
        minimum = value.get("minimum_travelers")
        junction = value.get("junction_stop")
        if set(forward) != set(reverse):
            raise _unavailable()
        if minimum is not None and (type(minimum) is not int or not 0 < minimum <= 2_147_483_647):
            raise _unavailable()
        orders.append(SharedAddressVisitOrder(
            (_name(start), _name(end)), _shared_branch_id(value["branch_id"]), forward, reverse,
            minimum, _name(junction) if junction is not None else None,
        ))
    if len({(order.edge, order.branch_id) for order in orders}) != len(orders):
        raise _unavailable()
    return tuple(orders)


def _axis(raw: object) -> AddressAxis:
    fields = {"anchors", "slots"}
    if isinstance(raw, dict) and "shared_visit_orders" in raw:
        fields.add("shared_visit_orders")
    value = _object(raw, fields)
    anchors, slots = value["anchors"], value["slots"]
    if not isinstance(anchors, list) or len(anchors) < 3 or not isinstance(slots, list) or not slots:
        raise _unavailable()
    return AddressAxis(tuple(map(_anchor, anchors)), tuple(map(_slot, slots)),
                       _shared_visit_orders(value.get("shared_visit_orders", [])))


def _axes(raw: str) -> tuple[AddressAxis, ...]:
    if not isinstance(raw, str):
        raise _unavailable()
    try:
        values = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise _unavailable() from None
    if not isinstance(values, list) or not values:
        raise _unavailable()
    return tuple(map(_axis, values))


def _limit(value: int | str | None) -> int:
    if isinstance(value, str) and len(value) == 4 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 1800 <= value <= 2400:
        raise _unavailable()
    return value


def read_address_measurement_policy(config: Settings) -> AddressMeasurementPolicy:
    """Return only an enabled, structurally valid policy for a private OSRM instance."""
    if (config.rideshare_detour_address_measurement_enabled is not True
            or config.rideshare_detour_agreement_enabled is not True
            or config.rideshare_booking_policy_v52 is not True or config.rideshare_detour_osrm_enabled is not True):
        raise _unavailable()
    url = config.rideshare_detour_osrm_url
    snap_meters = config.rideshare_detour_osrm_max_snap_meters
    if not isinstance(url, str) or _private_origin(url) is None or type(snap_meters) is not int or snap_meters <= 0:
        raise _unavailable()
    return AddressMeasurementPolicy(
        axes=_axes(config.rideshare_detour_address_axes),
        max_extra_seconds=_limit(config.rideshare_detour_address_limit_seconds),
        osrm_url=url,
        osrm_max_snap_meters=snap_meters,
    )
