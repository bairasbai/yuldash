"""Bind a whole-request detour maximum to an exact offer and both explicit confirmations."""

import json
from dataclasses import dataclass
from datetime import datetime
from secrets import token_urlsafe

from .models import Booking, BookingStatus, RideStatus
from .rideshare_detour import DetourKind
from .rideshare_detour_osrm import (
    DetourMeasurementUnavailable, SharedAddressRoadMeasurement, address_waypoints_fingerprint,
)
from .rideshare_detour_quote import detour_contribution_rubles
from .rideshare_detour_route import AddressDetourSnapshot
from .rideshare_detour_snapshot import DETOUR_FREEZE_LEAD


# The same whole-ruble range is exact in Android and PWA.
_MAX_CAP_RUBLES = 2_147_483_647


@dataclass(frozen=True)
class DetourRate:
    generation: int
    rubles_per_km: int


@dataclass(frozen=True, repr=False)
class DetourCapOffer:
    offer_id: str
    snapshot: AddressDetourSnapshot
    road: SharedAddressRoadMeasurement
    kind: DetourKind
    seats: int
    travelers: int
    rate: DetourRate
    maximum_rubles: int
    shown_at: datetime
    expires_at: datetime


@dataclass(frozen=True, repr=False)
class DetourCapConfirmation:
    offer_id: str
    user_id: int
    maximum_rubles: int
    confirmed_at: datetime


@dataclass(frozen=True, repr=False)
class ConfirmedDetourCap:
    offer_id: str
    ride_id: int
    ride_terms_version: int
    booking_id: int
    passenger_id: int
    driver_id: int
    kind: DetourKind
    proposal_id: str
    proposal_version: int
    travelers: int
    rate: DetourRate
    maximum_rubles: int
    road_fingerprint: str
    shown_at: datetime
    expires_at: datetime
    passenger_confirmed_at: datetime
    driver_confirmed_at: datetime


def _naive_utc(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is None


def _travelers_for_offer(booking: Booking, snapshot: AddressDetourSnapshot) -> int | None:
    if (booking.id != snapshot.booking_id or booking.ride_id != snapshot.ride_id
            or booking.passenger_id != snapshot.passenger_id or booking.status != BookingStatus.confirmed
            or booking.onboard_at is not None or booking.route_detour is not True
            or booking.meet_proposal != snapshot.raw_proposal or booking.meet_version != snapshot.answer.base_version
            or snapshot.ride_status != RideStatus.active or snapshot.actual_departed_at is not None
            or type(booking.seats) is not int or booking.seats < 1):
        return None
    travelers = 1 if booking.traveler_count is None else booking.traveler_count
    return travelers if type(travelers) is int and 1 <= travelers <= booking.seats else None


def _proposal_kind(snapshot: AddressDetourSnapshot) -> DetourKind | None:
    try:
        proposal = json.loads(snapshot.raw_proposal)
    except (TypeError, ValueError, RecursionError):
        return None
    if (not isinstance(proposal, dict) or proposal.get("proposal_id") != snapshot.answer.proposal_id
            or type(proposal.get("author_id")) is not int or proposal["author_id"] != snapshot.passenger_id):
        return None
    kind = proposal.get("kind")
    return kind if kind in ("pickup", "dropoff") else None


def make_detour_cap_offer(
    snapshot: AddressDetourSnapshot, booking: Booking, road: SharedAddressRoadMeasurement, *,
    rate: DetourRate, shown_at: datetime, expires_at: datetime,
) -> DetourCapOffer | None:
    """Create a server-side offer from current verified road evidence, before the cutoff."""
    travelers = _travelers_for_offer(booking, snapshot)
    kind = _proposal_kind(snapshot)
    if (travelers is None or kind is None or snapshot.passenger_id == snapshot.answer.driver_id
            or type(rate.generation) is not int or rate.generation < 1
            or not all(_naive_utc(value) for value in (shown_at, expires_at, snapshot.depart_at))
            or snapshot.depart_at < datetime.min + DETOUR_FREEZE_LEAD
            or not shown_at < expires_at <= snapshot.depart_at - DETOUR_FREEZE_LEAD):
        return None
    try:
        expected = address_waypoints_fingerprint(snapshot.context.before, (snapshot.pin,), snapshot.context.after)
        if road.waypoints_fingerprint != expected:
            return None
        maximum = detour_contribution_rubles(road.measurement, rubles_per_km=rate.rubles_per_km)
    except (ValueError, DetourMeasurementUnavailable):
        return None
    if maximum > _MAX_CAP_RUBLES:
        return None
    return DetourCapOffer(token_urlsafe(18), snapshot, road, kind, booking.seats, travelers, rate, maximum, shown_at, expires_at)


def confirm_detour_cap(
    offer: DetourCapOffer | None, snapshot: AddressDetourSnapshot, booking: Booking, road: SharedAddressRoadMeasurement, *,
    rate: DetourRate, passenger: DetourCapConfirmation | None, driver: DetourCapConfirmation | None, now: datetime,
) -> ConfirmedDetourCap | None:
    """Require explicit agreement to the same whole-request maximum and fresh inputs."""
    if (offer is None or passenger is None or driver is None or offer.snapshot != snapshot or offer.road != road
            or offer.rate != rate or type(rate.generation) is not int or type(rate.rubles_per_km) is not int
            or type(offer.maximum_rubles) is not int or not 0 <= offer.maximum_rubles <= _MAX_CAP_RUBLES
            or snapshot.answer.accept is not True or snapshot.answer.confirm_detour is not True
            or booking.seats != offer.seats or _travelers_for_offer(booking, snapshot) != offer.travelers):
        return None
    for confirmation, user_id in ((passenger, snapshot.passenger_id), (driver, snapshot.answer.driver_id)):
        if (confirmation.offer_id != offer.offer_id or type(confirmation.user_id) is not int
                or confirmation.user_id != user_id or type(confirmation.maximum_rubles) is not int
                or confirmation.maximum_rubles != offer.maximum_rubles or not _naive_utc(confirmation.confirmed_at)):
            return None
    if not _naive_utc(now) or not offer.shown_at <= passenger.confirmed_at <= driver.confirmed_at <= now < offer.expires_at:
        return None
    return ConfirmedDetourCap(
        offer.offer_id, snapshot.ride_id, snapshot.terms_version, snapshot.booking_id, snapshot.passenger_id,
        snapshot.answer.driver_id, offer.kind, snapshot.answer.proposal_id, snapshot.answer.base_version,
        offer.travelers, offer.rate, offer.maximum_rubles, road.route_fingerprint, offer.shown_at, offer.expires_at,
        passenger.confirmed_at, driver.confirmed_at,
    )
