"""Bind a curated directional roadway catalog to the published terms of one ride."""

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints

from . import ride_seats, ride_timetable
from .config import settings
from .models import Ride
from .ride_stops import parse_stops, split_raw
from .rideshare_roadway_pin import (
    RideRoadwayAxis,
    RoadwayAnchor,
    RoadwayMeasurement,
    RoadwayPinError,
    RoadwayStop,
)


RoadwayKey = Annotated[str, StringConstraints(min_length=1, max_length=120, pattern=r"^\S(?:.*\S)?$")]
NonnegativeInt = Annotated[StrictInt, Field(ge=0)]
RoadwayRole = Literal["pickup", "dropoff"]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]


class _CatalogRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class NamedAnchor(_CatalogRecord):
    id: RoadwayKey
    ride_name: RoadwayKey
    name_ru: RoadwayKey
    name_ba: RoadwayKey
    mark_m: NonnegativeInt
    minutes_from_departure: NonnegativeInt


class _PublicStop(_CatalogRecord):
    id: RoadwayKey
    name_ru: RoadwayKey
    name_ba: RoadwayKey
    latitude: Latitude
    longitude: Longitude
    mark_m: NonnegativeInt
    allowed_roles: frozenset[RoadwayRole]
    minutes_from_departure: NonnegativeInt


class _PairMeasurement(_CatalogRecord):
    pickup_id: RoadwayKey
    dropoff_id: RoadwayKey
    extra_m: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class _Direction(_CatalogRecord):
    anchors: Annotated[tuple[NamedAnchor, ...], Field(min_length=2)]
    stops: Annotated[tuple[_PublicStop, ...], Field(min_length=1)]
    measurements: Annotated[tuple[_PairMeasurement, ...], Field(min_length=1)]

    def route(self) -> tuple[str, ...]:
        return tuple(point.ride_name for point in self.anchors)

    def axis(self, version: str) -> RideRoadwayAxis:
        return RideRoadwayAxis(
            version=version,
            anchors=tuple(RoadwayAnchor(point.id, point.mark_m, 0) for point in self.anchors),
            stops=tuple(RoadwayStop(**point.model_dump()) for point in self.stops),
            measurements=tuple(RoadwayMeasurement(**item.model_dump()) for item in self.measurements),
        )

    def validate_timetable(self) -> None:
        ordered = sorted((*self.anchors, *self.stops), key=lambda point: point.mark_m)
        if (self.anchors[0].minutes_from_departure != 0
                or any(left.minutes_from_departure >= right.minutes_from_departure
                       for left, right in zip(ordered, ordered[1:]))):
            raise RoadwayPinError("invalid_catalog_timetable")


class RoadwayCatalog(_CatalogRecord):
    version: RoadwayKey
    directions: Annotated[tuple[_Direction, ...], Field(min_length=1)]

    def for_ride(self, ride: Ride) -> tuple[RideRoadwayAxis, tuple[NamedAnchor, ...]]:
        waypoints = split_raw(ride.waypoints)
        route = (ride.from_city, *waypoints, ride.to_city)
        direction = next((item for item in self.directions if item.route() == route), None)
        if direction is None or waypoints != parse_stops(ride):
            raise RoadwayPinError("missing_direction")

        prices = ride_seats.decode_stop_prices(ride.stop_prices_json)
        if prices is None or len(prices) != len(waypoints) or ride.price < 0:
            raise RoadwayPinError("missing_contributions")
        try:
            ride_seats.validate_stop_prices(ride, prices)
        except HTTPException:
            raise RoadwayPinError("missing_contributions") from None

        published_minutes = (0, *ride_timetable.boarding_minutes(ride))
        expected_minutes = tuple(point.minutes_from_departure for point in direction.anchors[:-1])
        if published_minutes != expected_minutes:
            raise RoadwayPinError("missing_timetable")
        try:
            ride.depart_at + timedelta(minutes=direction.anchors[-1].minutes_from_departure)
        except OverflowError:
            raise RoadwayPinError("missing_timetable") from None

        axis = direction.axis(self.version)
        contributions = (0, *prices, ride.price)
        anchors = tuple(replace(point, cumulative_rub=price) for point, price in zip(axis.anchors, contributions))
        return replace(axis, anchors=anchors), direction.anchors


@lru_cache(maxsize=1)
def _load_catalog(raw: str) -> RoadwayCatalog | None:
    if not raw:
        return None
    try:
        catalog = RoadwayCatalog.model_validate(json.loads(raw, parse_float=Decimal))
        # Revoke old selections even when an edited catalog has retained its human-readable label.
        catalog = catalog.model_copy(update={"version": sha256(raw.encode("utf-8")).hexdigest()})
        routes = set()
        for direction in catalog.directions:
            route = direction.route()
            if len(set(route)) != len(route) or route in routes:
                return None
            routes.add(route)
            direction.axis(catalog.version)
            direction.validate_timetable()
        return catalog
    except ValueError:
        return None


def active_catalog() -> RoadwayCatalog | None:
    if settings.env != "dev" or not settings.rideshare_enabled or not settings.rideshare_roadway_pin_preview_enabled:
        return None
    return _load_catalog(settings.rideshare_roadway_pin_catalog)
