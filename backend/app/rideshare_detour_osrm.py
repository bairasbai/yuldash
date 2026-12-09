"""Road measurements for Poputka detours. The adapter never calculates a fare."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, DecimalException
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
class _Route:
    meters: Decimal
    seconds: Decimal
    snapped: tuple[tuple[Decimal, Decimal], ...]
    data_version: str | None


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


def _lon_lat(location: Sequence[object]) -> tuple[Decimal, Decimal]:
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


def _parse_route(payload: dict, point_count: int, max_snap_meters: int) -> _Route:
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
    return _Route(_route_total(route, legs, "distance"), _route_total(route, legs, "duration"),
                  tuple(snapped), version if version and version.strip() else None)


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
            response = client.get(f"{self._origin}/route/v1/driving/{';'.join(points)}", params={
                "alternatives": "false",
                "overview": "false",
                "steps": "false",
                "continue_straight": "true" if through else "false",
                "radiuses": ";".join([str(self._max_snap_meters)] * len(points)),
            })
            if response.status_code not in (200, 400):
                raise DetourMeasurementUnavailable("osrm_http_unavailable")
            payload = response.json(parse_float=Decimal)
            if response.status_code != 200 and payload.get("code") not in ("NoRoute", "NoSegment"):
                raise DetourMeasurementUnavailable("osrm_http_unavailable")
            return _parse_route(payload, len(points), self._max_snap_meters)
        except httpx.HTTPError:
            raise DetourMeasurementUnavailable("osrm_http_unavailable") from None
        except (ValueError, TypeError, KeyError, AttributeError, DecimalException):
            raise DetourMeasurementUnavailable("osrm_invalid_response") from None

    def measure_address(self, before: Sequence[Point], pin: Point, after: Sequence[Point]) -> DetourMeasurement:
        """Compare one ordered route with the same route through a new address."""
        if not before or not after:
            raise DetourMeasurementUnavailable("osrm_missing_anchors")
        pin_index = len(before)
        with_pin = _wire_points((*before, pin, *after))
        without_pin = with_pin[:pin_index] + with_pin[pin_index + 1:]
        with self._client() as client:
            baseline = self._route(client, without_pin, through=True)
            via = self._route(client, with_pin, through=True)
        if (not baseline.data_version or baseline.data_version != via.data_version
                or baseline.snapped != via.snapped[:pin_index] + via.snapped[pin_index + 1:]):
            raise DetourMeasurementUnavailable("osrm_anchors_changed")
        extra_meters = via.meters - baseline.meters
        extra_seconds = via.seconds - baseline.seconds
        if extra_meters < 0 or extra_seconds < 0:
            raise DetourMeasurementUnavailable("osrm_routes_not_comparable")
        return DetourMeasurement(extra_meters, extra_seconds)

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
