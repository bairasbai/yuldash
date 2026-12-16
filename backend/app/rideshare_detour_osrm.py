"""Road measurements for Poputka detours. The adapter never calculates a fare."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from hashlib import sha256
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

import httpx

from . import logs  # noqa: F401 — install redaction for HTTPX route URLs
from .config import Settings, settings


Point = tuple[float, float]  # latitude, longitude, as in the rideshare API
_PRIVATE_NETWORKS = tuple(ip_network(block) for block in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7",
))
_ON_ROUTE_METERS = Decimal(1000)
_ROUTING_PROFILE = "driving"
_LEG_SUM_RELATIVE_TOLERANCE = Decimal("1e-9")


class DetourMeasurementUnavailable(Exception):
    """A safe reason for withholding a road measurement."""


@dataclass(frozen=True)
class DetourMeasurement:
    extra_meters: Decimal
    extra_seconds: Decimal

    @property
    def on_route(self) -> bool:
        return self.extra_meters <= _ON_ROUTE_METERS


@dataclass(frozen=True, repr=False)
class SharedAddressRoadMeasurement:
    """Private evidence for one measured route through the supplied ordered pins."""

    measurement: DetourMeasurement
    baseline_meters: Decimal
    baseline_seconds: Decimal
    shared_meters: Decimal
    shared_seconds: Decimal
    data_version: str
    routing_profile: str
    route_fingerprint: str
    waypoints_fingerprint: str


_LonLat = tuple[Decimal, Decimal]


@dataclass(frozen=True, repr=False)
class _Leg:
    meters: Decimal
    seconds: Decimal
    shape: tuple[_LonLat, ...]


@dataclass(frozen=True, repr=False)
class _Route:
    meters: Decimal
    seconds: Decimal
    snapped: tuple[_LonLat, ...]
    data_version: str | None
    legs: tuple[_Leg, ...]


@dataclass(frozen=True, repr=False)
class _AddressRouteComparison:
    requested_baseline: tuple[str, ...]
    requested_route: tuple[str, ...]
    baseline: _Route
    via: _Route
    data_version: str
    measurement: DetourMeasurement

    def fingerprint(self) -> str:
        def route_parts(route: _Route) -> tuple:
            return (
                str(route.meters), str(route.seconds),
                tuple((str(lon), str(lat)) for lon, lat in route.snapped),
                tuple((str(leg.meters), str(leg.seconds),
                       tuple((str(lon), str(lat)) for lon, lat in leg.shape)) for leg in route.legs),
            )

        parts = (
            "yuldash-shared-address-v1", _ROUTING_PROFILE, self.data_version, self.requested_baseline, self.requested_route,
            route_parts(self.baseline), route_parts(self.via),
        )
        return sha256(json.dumps(parts, separators=(",", ":")).encode("utf-8")).hexdigest()


def _private_origin(value: str) -> str | None:
    try:
        origin = httpx.URL(value)
        host = ip_address(origin.host)
        # Validate port explicitly: malformed trusted configuration closes the adapter.
        port = urlsplit(value).port
    except (ValueError, httpx.InvalidURL):
        return None
    if (origin.scheme not in ("http", "https") or origin.userinfo or origin.raw_path != b"/"
            or origin.fragment or port == 0 or getattr(host, "scope_id", None)
            or not any(host in network for network in _PRIVATE_NETWORKS)):
        return None
    return str(origin).rstrip("/")


def _number(value: object) -> Decimal:
    if type(value) not in (int, float, Decimal):
        raise ValueError
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError
    return number


def _lon_lat(location: Sequence[object]) -> _LonLat:
    lon, lat = map(_number, location)
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError
    return lon, lat


def _wire_points(points: Sequence[Point]) -> tuple[str, ...]:
    try:
        coordinates = (_lon_lat((lon, lat)) for lat, lon in points)
        return tuple(f"{lon:f},{lat:f}" for lon, lat in coordinates)
    except (ValueError, TypeError, DecimalException):
        raise DetourMeasurementUnavailable("osrm_invalid_points") from None


def _waypoints_fingerprint(baseline: tuple[str, ...], via: tuple[str, ...]) -> str:
    requested = ("yuldash-detour-waypoints-v1", baseline, via)
    return sha256(json.dumps(requested, separators=(",", ":")).encode("ascii")).hexdigest()


def address_waypoints_fingerprint(
    before: Sequence[Point], pins: Sequence[Point], after: Sequence[Point],
) -> str:
    """Match a private road measurement to the exact supplied waypoints."""
    return _waypoints_fingerprint(_wire_points((*before, *after)), _wire_points((*before, *pins, *after)))


def _metric(item: dict, key: str) -> Decimal:
    value = _number(item[key])
    if value <= 0:
        raise ValueError
    return value


def _route_total(route: dict, legs: list, key: str) -> Decimal:
    total = _metric(route, key)
    computed = sum(_metric(leg, key) for leg in legs)
    # Route OSRM sums its floating-point legs. Permit the representation error
    # only on this consistency check, never on the 1 km classification.
    if abs(total - computed) > computed * _LEG_SUM_RELATIVE_TOLERANCE:
        raise ValueError
    return total


def _leg_shape(
    steps: object, start: _LonLat, end: _LonLat,
) -> tuple[_LonLat, ...]:
    if not isinstance(steps, list) or not steps:
        raise ValueError
    joined: list[_LonLat] = []
    for index, step in enumerate(steps):
        geometry = step["geometry"]
        coordinates = geometry["coordinates"]
        if (geometry["type"] != "LineString" or not isinstance(coordinates, list) or not coordinates
                or any(not isinstance(pair, list) for pair in coordinates)):
            raise ValueError
        points = tuple(_lon_lat(pair) for pair in coordinates)
        zero_arrival = (index == len(steps) - 1
                        and _number(step["distance"]) == _number(step["duration"]) == 0)
        if zero_arrival:
            if any(point != end for point in points):
                raise ValueError
            continue
        if (len(points) < 2 or all(point == points[0] for point in points)
                or (joined and joined[-1] != points[0])):
            raise ValueError
        joined.extend(points[1:] if joined else points)
    if not joined or joined[0] != start or joined[-1] != end:
        raise ValueError
    return tuple(joined)


def _parse_route(payload: dict, point_count: int, max_snap_meters: int, *, with_geometry: bool) -> _Route:
    if payload["code"] != "Ok":
        raise DetourMeasurementUnavailable("osrm_no_route")
    [route] = payload["routes"]
    legs, waypoints = route["legs"], payload["waypoints"]
    if len(legs) != point_count - 1 or len(waypoints) != point_count:
        raise ValueError

    snapped = []
    for waypoint in waypoints:
        if not 0 <= _number(waypoint["distance"]) <= max_snap_meters:
            raise DetourMeasurementUnavailable("osrm_snap_out_of_range")
        snapped.append(_lon_lat(waypoint["location"]))
    version = payload.get("data_version")
    if version is not None and not isinstance(version, str):
        raise ValueError
    meters = _route_total(route, legs, "distance")
    seconds = _route_total(route, legs, "duration")
    detailed_legs = ()
    if with_geometry:
        detailed_legs = tuple(
            _Leg(_metric(leg, "distance"), _metric(leg, "duration"), _leg_shape(leg["steps"], start, end))
            for leg, start, end in zip(legs, snapped[:-1], snapped[1:], strict=True)
        )
    return _Route(meters, seconds, tuple(snapped), version if version and version.strip() else None, detailed_legs)


class _OsrmDetourRouter:
    def __init__(self, origin: str, max_snap_meters: int, transport: httpx.BaseTransport | None):
        self._origin = origin
        self._max_snap_meters = max_snap_meters
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self._transport, timeout=2.0,
                            follow_redirects=False, trust_env=False)

    def _route(self, client: httpx.Client, points: tuple[str, ...], *, through: bool) -> _Route:
        try:
            params = {
                "alternatives": "false",
                "overview": "false",
                "steps": "true" if through else "false",
                "continue_straight": "true" if through else "false",
                "radiuses": ";".join([str(self._max_snap_meters)] * len(points)),
            }
            if through:
                params["geometries"] = "geojson"
            response = client.get(f"{self._origin}/route/v1/{_ROUTING_PROFILE}/{';'.join(points)}", params=params)
            if response.status_code not in (200, 400):
                raise DetourMeasurementUnavailable("osrm_http_unavailable")
            payload = response.json(parse_float=Decimal)
            if response.status_code != 200 and payload.get("code") not in ("NoRoute", "NoSegment"):
                raise DetourMeasurementUnavailable("osrm_http_unavailable")
            return _parse_route(payload, len(points), self._max_snap_meters, with_geometry=through)
        except httpx.HTTPError:
            raise DetourMeasurementUnavailable("osrm_http_unavailable") from None
        except (ValueError, TypeError, KeyError, AttributeError, DecimalException):
            raise DetourMeasurementUnavailable("osrm_invalid_response") from None

    def _compare_address_routes(
        self, before: Sequence[Point], pins: Sequence[Point], after: Sequence[Point],
    ) -> _AddressRouteComparison:
        if not before or not after:
            raise DetourMeasurementUnavailable("osrm_missing_anchors")
        if not pins:
            raise DetourMeasurementUnavailable("osrm_invalid_points")
        begin, end = len(before), len(before) + len(pins)
        with_pins = _wire_points((*before, *pins, *after))
        without_pins = with_pins[:begin] + with_pins[end:]
        with self._client() as client:
            baseline = self._route(client, without_pins, through=True)
            via = self._route(client, with_pins, through=True)
        if (not baseline.data_version or baseline.data_version != via.data_version
                or baseline.snapped != via.snapped[:begin] + via.snapped[end:]):
            raise DetourMeasurementUnavailable("osrm_anchors_changed")
        # Only the replaced baseline leg may change shape, distance, or duration.
        if baseline.legs[:begin - 1] != via.legs[:begin - 1] or baseline.legs[begin:] != via.legs[end:]:
            raise DetourMeasurementUnavailable("osrm_common_legs_changed")
        extra_meters = via.meters - baseline.meters
        extra_seconds = via.seconds - baseline.seconds
        if extra_meters < 0 or extra_seconds < 0:
            raise DetourMeasurementUnavailable("osrm_routes_not_comparable")
        return _AddressRouteComparison(
            without_pins, with_pins, baseline, via, baseline.data_version,
            DetourMeasurement(extra_meters, extra_seconds),
        )

    def measure_address(self, before: Sequence[Point], pin: Point, after: Sequence[Point]) -> DetourMeasurement:
        """Compare one ordered route with the same route through a new address."""
        return self._compare_address_routes(before, (pin,), after).measurement

    def measure_shared_address(
        self, before: Sequence[Point], pins: Sequence[Point], after: Sequence[Point], *, max_extra_seconds: int,
    ) -> SharedAddressRoadMeasurement:
        """Measure a single shared path through distinct pins in the caller's verified visit order."""
        if type(max_extra_seconds) is not int or max_extra_seconds <= 0:
            raise DetourMeasurementUnavailable("osrm_invalid_detour_limit")
        # Normalize numerical coordinates before testing that the new stops are distinct.
        try:
            unique_pins = {_lon_lat((lon, lat)) for lat, lon in pins}
            anchors = {_lon_lat((lon, lat)) for lat, lon in (*before, *after)}
        except (ValueError, TypeError, DecimalException):
            raise DetourMeasurementUnavailable("osrm_invalid_points") from None
        if len(unique_pins) != len(pins) or unique_pins.intersection(anchors):
            raise DetourMeasurementUnavailable("osrm_invalid_points")

        comparison = self._compare_address_routes(before, pins, after)
        start, end = len(before), len(before) + len(pins)
        snapped_pins = set(comparison.via.snapped[start:end])
        if len(snapped_pins) != len(pins) or snapped_pins.intersection(comparison.baseline.snapped):
            raise DetourMeasurementUnavailable("osrm_anchors_changed")
        if comparison.measurement.extra_seconds > max_extra_seconds:
            raise DetourMeasurementUnavailable("osrm_detour_limit")
        return SharedAddressRoadMeasurement(
            comparison.measurement, comparison.baseline.meters, comparison.baseline.seconds,
            comparison.via.meters, comparison.via.seconds, comparison.data_version,
            _ROUTING_PROFILE, comparison.fingerprint(),
            _waypoints_fingerprint(comparison.requested_baseline, comparison.requested_route),
        )

    def measure_branch(self, junction: Point, pin: Point) -> DetourMeasurement:
        """Measure both road legs from the junction to the pin and back."""
        if junction == pin:
            raise DetourMeasurementUnavailable("osrm_invalid_points")
        with self._client() as client:
            loop = self._route(client, _wire_points((junction, pin, junction)), through=False)
        if loop.snapped[0] != loop.snapped[-1] or loop.snapped[0] == loop.snapped[1]:
            raise DetourMeasurementUnavailable("osrm_anchors_changed")
        return DetourMeasurement(loop.meters, loop.seconds)


def configured_osrm_router(config: Settings = settings, *,
                           transport: httpx.BaseTransport | None = None) -> _OsrmDetourRouter | None:
    """Create an internal adapter only after explicit private-host configuration."""
    if not config.rideshare_detour_osrm_enabled or not config.rideshare_detour_osrm_max_snap_meters:
        return None
    origin = _private_origin(config.rideshare_detour_osrm_url)
    return _OsrmDetourRouter(origin, config.rideshare_detour_osrm_max_snap_meters, transport) if origin else None
