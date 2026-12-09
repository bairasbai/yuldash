"""Store an explicit detour price promise with its agreement in the caller's transaction."""

from dataclasses import asdict
from datetime import datetime

from sqlmodel import Session, select

from . import rideshare_detour
from .config import Settings
from .models import Booking, BookingStatus, Ride
from .rideshare_detour_cap import ConfirmedDetourCap, DetourRate
from .rideshare_detour_cap_models import DetourCapReceipt
from .rideshare_detour_osrm import SharedAddressRoadMeasurement
from .rideshare_detour_snapshot import DETOUR_FREEZE_LEAD


def read_detour_cap_receipt(
    session: Session, booking_id: int, kind: rideshare_detour.DetourKind, proposal_version: int,
) -> ConfirmedDetourCap | None:
    """Read a specific stored proof. Legacy agreement JSON never creates one."""
    row = session.get(DetourCapReceipt, (booking_id, kind, proposal_version), populate_existing=True)
    return _proof(row)


def read_detour_cap_receipt_for_offer(session: Session, booking_id: int, offer_id: str) -> ConfirmedDetourCap | None:
    row = session.exec(select(DetourCapReceipt).where(
        DetourCapReceipt.booking_id == booking_id, DetourCapReceipt.offer_id == offer_id,
    )).one_or_none()
    return _proof(row)


def _proof(row: DetourCapReceipt | None) -> ConfirmedDetourCap | None:
    if row is None:
        return None
    rate = DetourRate(row.rate_generation, row.rubles_per_km)
    return ConfirmedDetourCap(**row.model_dump(exclude={"rate_generation", "rubles_per_km"}), rate=rate)


def _fresh_agreement(
    ride: Ride, booking: Booking, cap: ConfirmedDetourCap, road: SharedAddressRoadMeasurement | None, now: datetime,
) -> bool:
    if (road is None or cap.road_fingerprint != road.route_fingerprint
            or not rideshare_detour.before_departure(ride) or ride.terms_version != cap.ride_terms_version
            or booking.status != BookingStatus.confirmed or booking.onboard_at is not None
            or booking.route_detour is not True or booking.meet_proposal != ""
            or booking.meet_version != cap.proposal_version + 1
            or not isinstance(ride.depart_at, datetime) or ride.depart_at.tzinfo is not None
            or ride.depart_at < datetime.min + DETOUR_FREEZE_LEAD
            or not cap.driver_confirmed_at <= now < cap.expires_at <= ride.depart_at - DETOUR_FREEZE_LEAD):
        return False
    travelers = 1 if booking.traveler_count is None else booking.traveler_count
    if type(travelers) is not int or type(booking.seats) is not int or not 1 <= travelers <= booking.seats:
        return False
    if travelers != cap.travelers:
        return False
    try:
        terms = rideshare_detour.agreements(booking)
    except (ValueError, TypeError, RecursionError):
        return False
    term = terms.get(cap.kind) if isinstance(terms, dict) else None
    if not isinstance(term, dict):
        return False
    approved_at = rideshare_detour._proof_time(term.get("confirmed_at"))
    expected_road = rideshare_detour.road_measurement_proof(road.measurement)
    return (
        term.get("proposal_id") == cap.proposal_id and type(term.get("proposal_version")) is int
        and term["proposal_version"] == cap.proposal_version
        and approved_at is not None and cap.driver_confirmed_at <= approved_at <= now
        and expected_road is not None and term.get("road_measurement") == expected_road
    )


def store_detour_cap_after_agreement_under_locks(
    session: Session, ride: Ride, booking: Booking, cap: ConfirmedDetourCap, *,
    road: SharedAddressRoadMeasurement | None, now: datetime, config: Settings,
) -> ConfirmedDetourCap | None:
    """Call after the agreement CAS while holding Ride then Booking, without committing in between."""
    if (not config.rideshare_enabled or not config.rideshare_detour_cap_receipts_enabled
            or not isinstance(now, datetime) or now.tzinfo is not None
            or cap.booking_id != booking.id or cap.ride_id != ride.id or booking.ride_id != ride.id
            or cap.passenger_id != booking.passenger_id or cap.driver_id != ride.driver_id):
        return None
    previous = read_detour_cap_receipt(session, cap.booking_id, cap.kind, cap.proposal_version)
    if previous is not None:
        return previous if previous == cap else None
    if not _fresh_agreement(ride, booking, cap, road, now):
        return None
    used = session.exec(select(DetourCapReceipt.offer_id).where(DetourCapReceipt.offer_id == cap.offer_id)).first()
    if used is not None:
        return None
    values = asdict(cap)
    values.pop("rate")
    session.add(DetourCapReceipt(
        **values, rate_generation=cap.rate.generation, rubles_per_km=cap.rate.rubles_per_km,
    ))
    session.flush()
    return cap
