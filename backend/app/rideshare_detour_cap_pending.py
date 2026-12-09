"""Keep an exact detour offer and the passenger's first consent until its expiry."""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256

from sqlmodel import Session, select

from .config import Settings
from .models import Booking, Ride
from .rideshare_detour import DetourKind, before_departure
from .rideshare_detour_cap import (
    DetourCapConfirmation, DetourCapOffer, DetourRate, _naive_utc, _proposal_kind, _travelers_for_offer,
)
from .rideshare_detour_cap_models import PendingDetourCap
from .rideshare_detour_observation import detour_observation_time
from .rideshare_detour_osrm import SharedAddressRoadMeasurement
from .rideshare_detour_route import AddressDetourSnapshot
from .rideshare_detour_snapshot import DETOUR_FREEZE_LEAD


@dataclass(frozen=True, repr=False)
class AcceptedDetourCapOffer:
    offer: DetourCapOffer
    passenger: DetourCapConfirmation


def _encode(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal) and value.is_finite():
        sign, digits, exponent = value.as_tuple()
        if not any(digits):
            return 0, (0,), 0
        end = len(digits)
        while digits[end - 1] == 0:
            end -= 1
        return sign, digits[:end], exponent + len(digits) - end
    raise TypeError("Invalid detour offer fingerprint input")


def _fingerprint(value: AddressDetourSnapshot | SharedAddressRoadMeasurement, scope: str) -> str:
    content = json.dumps((scope, asdict(value)), sort_keys=True, separators=(",", ":"), default=_encode, allow_nan=False)
    return sha256(content.encode("ascii")).hexdigest()


def _access(
    ride: Ride, booking: Booking, snapshot: AddressDetourSnapshot, config: Settings,
) -> tuple[DetourKind, int] | None:
    if (not config.rideshare_enabled or not config.rideshare_detour_cap_receipts_enabled
            or not _naive_utc(ride.depart_at) or ride.depart_at < datetime.min + DETOUR_FREEZE_LEAD
            or not before_departure(ride)
            or ride.id != snapshot.ride_id or ride.driver_id != snapshot.answer.driver_id
            or ride.terms_version != snapshot.terms_version or ride.depart_at != snapshot.depart_at):
        return None
    kind = _proposal_kind(snapshot)
    travelers = _travelers_for_offer(booking, snapshot)
    return (kind, travelers) if kind is not None and travelers is not None else None


def _current(session: Session, booking_id: int, kind: DetourKind) -> PendingDetourCap | None:
    # Caller always owns the ride and booking locks. The row may also be removed by scheduled cleanup.
    return session.exec(select(PendingDetourCap).where(
        PendingDetourCap.booking_id == booking_id, PendingDetourCap.kind == kind,
    ).with_for_update().execution_options(populate_existing=True)).one_or_none()


def _time_before_cutoff(
    session: Session, ride: Ride, config: Settings, clock: Callable[[], datetime] | None,
) -> datetime | None:
    if not config.rideshare_enabled or not config.rideshare_detour_cap_receipts_enabled:
        return None
    now = detour_observation_time(session) if clock is None else clock()
    return now if _naive_utc(now) and now < ride.depart_at - DETOUR_FREEZE_LEAD else None


def _snapshot_fingerprint(snapshot: AddressDetourSnapshot, authority: str | None) -> str:
    scope = "detour-snapshot-v1" if authority is None else f"detour-snapshot-authority-v1:{authority}"
    return _fingerprint(snapshot, scope)


def _matches(
    row: PendingDetourCap, snapshot: AddressDetourSnapshot, booking: Booking, travelers: int, now: datetime,
    authority: str | None,
) -> bool:
    return (row.shown_at <= now < row.expires_at and row.proposal_version == booking.meet_version
            and row.ride_terms_version == snapshot.terms_version and row.seats == booking.seats
            and row.travelers == travelers and row.snapshot_fingerprint == _snapshot_fingerprint(snapshot, authority))


def offer_detour_cap_under_locks(
    session: Session, ride: Ride, booking: Booking, offer: DetourCapOffer, *,
    user_id: int, config: Settings, clock: Callable[[], datetime] | None = None, authority: str | None = None,
) -> PendingDetourCap | None:
    """Store or replay a trusted preview for its passenger while holding Ride then Booking."""
    inputs = _access(ride, booking, offer.snapshot, config)
    if (type(user_id) is not int or user_id != booking.passenger_id or inputs != (offer.kind, offer.travelers)
            or offer.seats != booking.seats):
        return None
    road_digest = _fingerprint(offer.road, "detour-measurement-v1")
    existing = _current(session, booking.id, offer.kind)
    now = _time_before_cutoff(session, ride, config, clock)
    if now is None or not offer.shown_at <= now < offer.expires_at <= ride.depart_at - DETOUR_FREEZE_LEAD:
        return None
    if existing is not None:
        if (_matches(existing, offer.snapshot, booking, offer.travelers, now, authority)
                and existing.road_fingerprint == road_digest and existing.maximum_rubles == offer.maximum_rubles
                and (existing.rate_generation, existing.rubles_per_km) == (offer.rate.generation, offer.rate.rubles_per_km)):
            return existing
        if existing.id == offer.offer_id:
            return None
        session.delete(existing)
        session.flush()
    row = PendingDetourCap(
        id=offer.offer_id, booking_id=booking.id, kind=offer.kind, proposal_version=booking.meet_version,
        ride_terms_version=ride.terms_version, seats=offer.seats, travelers=offer.travelers,
        rate_generation=offer.rate.generation, rubles_per_km=offer.rate.rubles_per_km, maximum_rubles=offer.maximum_rubles,
        snapshot_fingerprint=_snapshot_fingerprint(offer.snapshot, authority), road_fingerprint=road_digest,
        shown_at=offer.shown_at, expires_at=offer.expires_at,
    )
    session.add(row)
    session.flush()
    return row


def accept_detour_cap_under_locks(
    session: Session, ride: Ride, booking: Booking, snapshot: AddressDetourSnapshot, *,
    offer_id: str, maximum_rubles: int, user_id: int, config: Settings, clock: Callable[[], datetime] | None = None, authority: str | None = None,
) -> DetourCapConfirmation | None:
    """The current passenger accepts the stored amount once. Run the cutoff check after all row locks."""
    scope = _access(ride, booking, snapshot, config)
    if scope is None or type(user_id) is not int or user_id != booking.passenger_id or type(maximum_rubles) is not int:
        return None
    kind, travelers = scope
    row = _current(session, booking.id, kind)
    now = _time_before_cutoff(session, ride, config, clock)
    if (now is None or row is None or row.id != offer_id or row.maximum_rubles != maximum_rubles
            or not _matches(row, snapshot, booking, travelers, now, authority)):
        return None
    if row.passenger_confirmed_at is None:
        row.passenger_confirmed_at = now
        session.flush()
    if row.passenger_confirmed_at > now:
        return None
    return DetourCapConfirmation(row.id, user_id, row.maximum_rubles, row.passenger_confirmed_at)


def load_accepted_detour_cap_under_locks(
    session: Session, ride: Ride, booking: Booking, snapshot: AddressDetourSnapshot, road: SharedAddressRoadMeasurement, *,
    rate: DetourRate, offer_id: str, user_id: int, config: Settings, clock: Callable[[], datetime] | None = None, authority: str | None = None,
) -> AcceptedDetourCapOffer | None:
    """Rehydrate a still-current offer for its driver from fresh server-verified inputs."""
    scope = _access(ride, booking, snapshot, config)
    if scope is None or type(user_id) is not int or user_id != ride.driver_id:
        return None
    kind, travelers = scope
    row = _current(session, booking.id, kind)
    now = _time_before_cutoff(session, ride, config, clock)
    if (now is None or row is None or row.id != offer_id or row.passenger_confirmed_at is None or row.passenger_confirmed_at > now
            or not _matches(row, snapshot, booking, travelers, now, authority)
            or row.road_fingerprint != _fingerprint(road, "detour-measurement-v1")
            or type(rate.generation) is not int or type(rate.rubles_per_km) is not int
            or (row.rate_generation, row.rubles_per_km) != (rate.generation, rate.rubles_per_km)):
        return None
    return AcceptedDetourCapOffer(
        DetourCapOffer(row.id, snapshot, road, kind, row.seats, row.travelers, rate, row.maximum_rubles,
                       row.shown_at, row.expires_at),
        DetourCapConfirmation(row.id, booking.passenger_id, row.maximum_rubles, row.passenger_confirmed_at),
    )


def read_detour_cap_under_locks(
    session: Session, ride: Ride, booking: Booking, snapshot: AddressDetourSnapshot, *,
    rate: DetourRate, user_id: int, config: Settings, clock: Callable[[], datetime] | None = None, authority: str | None = None,
) -> PendingDetourCap | None:
    """Read the current offer. The driver sees it only after passenger consent."""
    scope = _access(ride, booking, snapshot, config)
    if scope is None or type(user_id) is not int or user_id not in (booking.passenger_id, ride.driver_id):
        return None
    kind, travelers = scope
    row = _current(session, booking.id, kind)
    now = _time_before_cutoff(session, ride, config, clock)
    if (now is None or row is None or not _matches(row, snapshot, booking, travelers, now, authority)
            or (row.rate_generation, row.rubles_per_km) != (rate.generation, rate.rubles_per_km)
            or (user_id == ride.driver_id and (row.passenger_confirmed_at is None or row.passenger_confirmed_at > now))):
        return None
    return row
