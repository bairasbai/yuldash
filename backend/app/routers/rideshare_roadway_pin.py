"""Resolve a draft rideshare pin and preview a passenger's explicit choice."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from ..db import get_session
from ..errors import herr
from ..models import Ride, User
from .. import ride_seats
from ..rideshare_roadway_catalog import (
    Latitude,
    Longitude,
    NamedAnchor,
    NonnegativeInt,
    RoadwayKey,
    RoadwayRole,
    active_catalog,
)
from ..rideshare_roadway_pin import RoadwayAnchor, RoadwayStop
from ..rideshare_roadway_preview import read_roadway_preview, verify_roadway_quote
from ..security import current_user


router = APIRouter(prefix="/rides", tags=["rides"])
_PIN_PATH = "/{ride_id}/roadway-pin"


class RoadwayPinLookupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: RoadwayRole
    latitude: Latitude = Field(strict=True, repr=False)
    longitude: Longitude = Field(strict=True, repr=False)


class RoadwayPinQuoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    catalog_version: RoadwayKey
    ride_terms_version: NonnegativeInt
    pickup_id: RoadwayKey
    dropoff_id: RoadwayKey


class NamedAnchorOut(BaseModel):
    id: str
    kind: Literal["anchor"] = "anchor"
    name_ru: str
    name_ba: str
    scheduled_at: datetime | None


class RoadwayStopOut(BaseModel):
    id: str
    kind: Literal["roadway_stop"] = "roadway_stop"
    name_ru: str
    name_ba: str
    latitude: float
    longitude: float
    scheduled_at: datetime


class RoadwayPinLookupOut(BaseModel):
    catalog_version: str
    ride_terms_version: int
    anchors: list[NamedAnchorOut]
    stops: list[RoadwayStopOut]


class RoadwayPinQuoteOut(BaseModel):
    catalog_version: str
    ride_terms_version: int
    pickup: NamedAnchorOut | RoadwayStopOut
    dropoff: NamedAnchorOut | RoadwayStopOut
    capacity_from: NamedAnchorOut
    capacity_to: NamedAnchorOut
    available_seats: int
    price_rub: int
    surcharge_rub: Literal[0]
    extra_m: Decimal


def _anchor_out(anchor: NamedAnchor, when: datetime | None) -> NamedAnchorOut:
    return NamedAnchorOut(
        id=anchor.id, name_ru=anchor.name_ru, name_ba=anchor.name_ba,
        scheduled_at=when.replace(tzinfo=timezone.utc) if when is not None else None,
    )


def _stop_out(stop: RoadwayStop, when: datetime | None) -> RoadwayStopOut:
    assert when is not None  # Every roadway stop has a verified synthetic timetable entry.
    return RoadwayStopOut(
        id=stop.id, name_ru=stop.name_ru, name_ba=stop.name_ba,
        latitude=stop.latitude, longitude=stop.longitude, scheduled_at=when.replace(tzinfo=timezone.utc),
    )


@router.get("/roadway-pin/capabilities")
def roadway_pin_capabilities(response: Response) -> dict[str, bool]:
    response.headers["Cache-Control"] = "no-store"
    return {"preview": active_catalog() is not None}


@router.post(_PIN_PATH + "/lookup")
def lookup_roadway_pin(
    ride_id: int, body: RoadwayPinLookupInput, response: Response,
    user: User = Depends(current_user), session: Session = Depends(get_session),
) -> RoadwayPinLookupOut:
    response.headers["Cache-Control"] = "private, no-store"
    preview = read_roadway_preview(session, user, session.get(Ride, ride_id))
    stops = preview.nearby(body.latitude, body.longitude, body.role)
    if not stops:
        raise herr(409, "Проверенных точек для этого маршрута пока нет.",
                   "Был маршрут өсөн тикшерелгән нөктәләр әлегә юҡ.", code="roadway_pin_no_stops")
    return RoadwayPinLookupOut(
        catalog_version=preview.axis.version,
        ride_terms_version=preview.ride.terms_version,
        anchors=[_anchor_out(point, preview.anchor_time(point)) for point in preview.anchors],
        stops=[_stop_out(point, preview.stop_time(point)) for point in stops],
    )


@router.post(_PIN_PATH + "/quote")
def quote_roadway_pin(
    ride_id: int, body: RoadwayPinQuoteInput, response: Response,
    user: User = Depends(current_user), session: Session = Depends(get_session),
) -> RoadwayPinQuoteOut:
    response.headers["Cache-Control"] = "private, no-store"
    ride = session.get(Ride, ride_id)
    result = verify_roadway_quote(
        session, user, ride,
        catalog_version=body.catalog_version, ride_terms_version=body.ride_terms_version,
        pickup_id=body.pickup_id, dropoff_id=body.dropoff_id,
    )
    quote = result.quote
    capacity_from = _anchor_out(result.capacity_from, result.capacity_from_at)
    capacity_to = _anchor_out(result.capacity_to, result.capacity_to_at)
    assert ride is not None  # An absent or inaccessible ride has already been rejected.
    span = ride_seats.span(ride, result.capacity_from.ride_name, result.capacity_to.ride_name)
    return RoadwayPinQuoteOut(
        catalog_version=quote.axis_version, ride_terms_version=result.ride_terms_version,
        pickup=capacity_from if isinstance(quote.pickup, RoadwayAnchor) else _stop_out(quote.pickup, result.pickup_at),
        dropoff=capacity_to if isinstance(quote.dropoff, RoadwayAnchor) else _stop_out(quote.dropoff, result.dropoff_at),
        capacity_from=capacity_from, capacity_to=capacity_to, price_rub=quote.price_rub,
        available_seats=ride_seats.free_on(ride, span),
        surcharge_rub=quote.surcharge_rub, extra_m=quote.extra_m,
    )
