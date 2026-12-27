"""Verify and quote a roadway stop on a server-owned directional rideshare axis."""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from math import cos, radians, sin
from types import MappingProxyType


_ROLES = frozenset({"pickup", "dropoff"})
_MAX_EXTRA_M = Decimal("1000")


class RoadwayPinError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class RoadwayAnchor:
    id: str
    mark_m: int
    cumulative_rub: int


@dataclass(frozen=True)
class RoadwayStop:
    id: str
    name_ru: str
    name_ba: str
    latitude: float = field(repr=False)
    longitude: float = field(repr=False)
    mark_m: int
    allowed_roles: frozenset[str]
    minutes_from_departure: int


@dataclass(frozen=True)
class RoadwayMeasurement:
    pickup_id: str
    dropoff_id: str
    extra_m: Decimal


@dataclass(frozen=True)
class RoadwayPinQuote:
    axis_version: str
    pickup: RoadwayAnchor | RoadwayStop
    dropoff: RoadwayAnchor | RoadwayStop
    capacity_from_anchor_id: str
    capacity_to_anchor_id: str
    price_rub: int
    extra_m: Decimal
    surcharge_rub: int = field(default=0, init=False)


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _nonnegative_int(value: object) -> bool:
    return type(value) is int and value >= 0


def _valid_coordinate(latitude: float, longitude: float) -> bool:
    return (
        type(latitude) in (int, float)
        and type(longitude) in (int, float)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    )


@dataclass(frozen=True)
class RideRoadwayAxis:
    """One direction and revision. Measurements apply to an entire ordered pair."""

    version: str
    anchors: tuple[RoadwayAnchor, ...]
    stops: tuple[RoadwayStop, ...]
    measurements: tuple[RoadwayMeasurement, ...]
    _anchor_marks: tuple[int, ...] = field(init=False, repr=False, compare=False)
    _points: Mapping[str, RoadwayAnchor | RoadwayStop] = field(
        init=False, repr=False, compare=False,
    )
    _extra_by_pair: Mapping[tuple[str, str], Decimal] = field(
        init=False, repr=False, compare=False,
    )

    def __post_init__(self) -> None:
        if not _identifier(self.version):
            raise RoadwayPinError("invalid_axis_version")
        if not isinstance(self.anchors, tuple) or len(self.anchors) < 2:
            raise RoadwayPinError("invalid_anchors")
        if not isinstance(self.stops, tuple):
            raise RoadwayPinError("invalid_stops")
        if not isinstance(self.measurements, tuple):
            raise RoadwayPinError("invalid_measurements")

        points: dict[str, RoadwayAnchor | RoadwayStop] = {}
        marks: set[int] = set()

        for anchor in self.anchors:
            if (
                not isinstance(anchor, RoadwayAnchor)
                or not _identifier(anchor.id)
                or not _nonnegative_int(anchor.mark_m)
            ):
                raise RoadwayPinError("invalid_anchor")
            if not _nonnegative_int(anchor.cumulative_rub):
                raise RoadwayPinError("invalid_contribution")
            if anchor.id in points:
                raise RoadwayPinError("duplicate_point_id")
            points[anchor.id] = anchor

        anchor_marks = tuple(anchor.mark_m for anchor in self.anchors)
        for first, second in zip(self.anchors, self.anchors[1:]):
            if first.mark_m >= second.mark_m:
                raise RoadwayPinError("invalid_anchor_order")
            if first.cumulative_rub > second.cumulative_rub:
                raise RoadwayPinError("invalid_contribution")
        marks.update(anchor_marks)

        for stop in self.stops:
            if (
                not isinstance(stop, RoadwayStop)
                or not _identifier(stop.id)
                or not _identifier(stop.name_ru)
                or not _identifier(stop.name_ba)
                or not _valid_coordinate(stop.latitude, stop.longitude)
                or not _nonnegative_int(stop.mark_m)
                or not _nonnegative_int(stop.minutes_from_departure)
            ):
                raise RoadwayPinError("invalid_stop")
            if (
                not isinstance(stop.allowed_roles, frozenset)
                or not stop.allowed_roles
                or not stop.allowed_roles <= _ROLES
            ):
                raise RoadwayPinError("invalid_stop_role")
            if stop.id in points:
                raise RoadwayPinError("duplicate_point_id")
            if stop.mark_m in marks:
                raise RoadwayPinError("ambiguous_mark")
            if not anchor_marks[0] < stop.mark_m < anchor_marks[-1]:
                raise RoadwayPinError("stop_outside_axis")
            points[stop.id] = stop
            marks.add(stop.mark_m)

        object.__setattr__(self, "_anchor_marks", anchor_marks)
        object.__setattr__(self, "_points", MappingProxyType(points))

        extra_by_pair: dict[tuple[str, str], Decimal] = {}
        for measurement in self.measurements:
            if (
                not isinstance(measurement, RoadwayMeasurement)
                or not isinstance(measurement.extra_m, Decimal)
                or not measurement.extra_m.is_finite()
                or measurement.extra_m < 0
            ):
                raise RoadwayPinError("invalid_measurement")
            self._pair(measurement.pickup_id, measurement.dropoff_id)
            pair = (measurement.pickup_id, measurement.dropoff_id)
            if pair in extra_by_pair:
                raise RoadwayPinError("duplicate_measurement")
            extra_by_pair[pair] = measurement.extra_m
        object.__setattr__(self, "_extra_by_pair", MappingProxyType(extra_by_pair))

    def _pair(self, pickup_id: str, dropoff_id: str) -> tuple[
        RoadwayAnchor | RoadwayStop, RoadwayAnchor | RoadwayStop,
    ]:
        if not _identifier(pickup_id) or not _identifier(dropoff_id):
            raise RoadwayPinError("unknown_point")
        pickup = self._points.get(pickup_id)
        dropoff = self._points.get(dropoff_id)
        if pickup is None or dropoff is None:
            raise RoadwayPinError("unknown_point")
        if pickup.mark_m >= dropoff.mark_m:
            raise RoadwayPinError("invalid_point_order")
        if isinstance(pickup, RoadwayStop) and "pickup" not in pickup.allowed_roles:
            raise RoadwayPinError("invalid_point_role")
        if isinstance(dropoff, RoadwayStop) and "dropoff" not in dropoff.allowed_roles:
            raise RoadwayPinError("invalid_point_role")
        if isinstance(pickup, RoadwayAnchor) and isinstance(dropoff, RoadwayAnchor):
            raise RoadwayPinError("roadway_stop_required")
        return pickup, dropoff

    def quote(
        self, pickup_id: str, dropoff_id: str, *, expected_version: str,
    ) -> RoadwayPinQuote:
        if expected_version != self.version:
            raise RoadwayPinError("axis_version_mismatch")
        pickup, dropoff = self._pair(pickup_id, dropoff_id)
        extra_m = self._extra_by_pair.get((pickup_id, dropoff_id))
        if extra_m is None:
            raise RoadwayPinError("measurement_missing")
        if extra_m > _MAX_EXTRA_M:
            raise RoadwayPinError("extra_distance_limit")

        capacity_from = self.anchors[bisect_right(self._anchor_marks, pickup.mark_m) - 1]
        capacity_to = self.anchors[bisect_left(self._anchor_marks, dropoff.mark_m)]
        contribution = self._contribution(dropoff) - self._contribution(pickup)
        return RoadwayPinQuote(
            axis_version=self.version,
            pickup=pickup,
            dropoff=dropoff,
            capacity_from_anchor_id=capacity_from.id,
            capacity_to_anchor_id=capacity_to.id,
            price_rub=int(contribution + Fraction(1, 2)),
            extra_m=extra_m,
        )

    def _contribution(self, point: RoadwayAnchor | RoadwayStop) -> Fraction:
        """Exact prefix contribution so subtraction sums all traversed segment portions."""
        if isinstance(point, RoadwayAnchor):
            return Fraction(point.cumulative_rub)

        right_index = bisect_right(self._anchor_marks, point.mark_m)
        left, right = self.anchors[right_index - 1:right_index + 1]
        nearest_km_m = (point.mark_m + 500) // 1000 * 1000
        price_mark_m = min(right.mark_m, max(left.mark_m, nearest_km_m))
        segment_share = Fraction(price_mark_m - left.mark_m, right.mark_m - left.mark_m)
        return left.cumulative_rub + segment_share * (right.cumulative_rub - left.cumulative_rub)

    def nearby(
        self, latitude: float, longitude: float, *, role: str,
    ) -> tuple[RoadwayStop, ...]:
        """Rank known stops for a draft map pick. Road eligibility is checked by quote."""
        if not _valid_coordinate(latitude, longitude):
            raise RoadwayPinError("invalid_draft_point")
        if not _identifier(role) or role not in _ROLES:
            raise RoadwayPinError("invalid_draft_role")

        draft_lat = radians(latitude)

        def proximity(stop: RoadwayStop) -> tuple[float, str]:
            stop_lat = radians(stop.latitude)
            delta_lat = radians(stop.latitude - latitude)
            delta_lon = radians(stop.longitude - longitude)
            score = sin(delta_lat / 2) ** 2 + (
                cos(draft_lat) * cos(stop_lat) * sin(delta_lon / 2) ** 2
            )
            return score, stop.id

        return tuple(sorted(
            (stop for stop in self.stops if role in stop.allowed_roles), key=proximity,
        ))
