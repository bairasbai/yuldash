"""Project and record a bilateral agreement for the exact fixed detour share."""

import hashlib
import json
from datetime import datetime

from pydantic import BaseModel
from sqlmodel import Session, select

from . import rideshare_detour
from .config import Settings
from .meeting_points import booking_party_fields
from .models import Booking, PayMethod, Ride
from .rideshare_detour_contribution_read import FixedDetourContribution, read_fixed_detour_contributions_under_locks
from .rideshare_detour_fare_models import DetourFareAgreement


class FareBreakdown(BaseModel):
    version: str
    unit_rubles: int
    paid_seats: int
    traveler_count: int | None
    baggage_seats: int | None
    section_rubles: int
    detour_rubles: int
    total_rubles: int
    pay_method: PayMethod | None


class FareQuote(FareBreakdown):
    passenger_accepted: bool
    driver_accepted: bool
    can_accept: bool


class FareReceipt(FareBreakdown):
    agreed_at: datetime
    current: bool


class FareState(BaseModel):
    quote: FareQuote | None
    receipt: FareReceipt | None


def fare_quote_enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled and session.get_bind().dialect.name == "postgresql")


def _breakdown(
    booking: Booking, ride: Ride, terms: dict, fixed: list[FixedDetourContribution],
) -> FareBreakdown | None:
    # A zero booking price means the section price still needs to be negotiated.
    if (booking.seats < 1 or booking.price <= 0 or booking.price % booking.seats
            or booking.passenger_id == ride.driver_id or booking.pay_method not in (None, *PayMethod)
            or (booking.pay_amount is not None and booking.pay_amount != booking.price)
            or (booking.traveler_count is not None and not 1 <= booking.traveler_count <= booking.seats)):
        return None
    covered = [side for passage in fixed for side in passage.sides]
    if (not covered or set(covered) != terms.keys() or len(covered) != len(set(covered))
            or len(fixed) != len({passage.observation_id for passage in fixed})):
        return None
    shares = [passage.share_rubles for passage in fixed]
    if any(share is None or share < 0 for share in shares):
        return None
    detour_rubles = sum(share for share in shares if share is not None)
    amounts = dict(
        unit_rubles=booking.price // booking.seats, paid_seats=booking.seats, **booking_party_fields(booking),
        section_rubles=booking.price, detour_rubles=detour_rubles, total_rubles=booking.price + detour_rubles,
        pay_method=booking.pay_method,
    )
    stable_terms = {
        side: {key: value for key, value in term.items() if key not in ("fulfilled_at", "fulfilled_boarding_at")}
        for side, term in terms.items()
    }
    version_inputs = (
        "detour-fare-v1", ride.id, booking.id, booking.passenger_id, ride.driver_id,
        ride.detour_fare_revision, booking.detour_fare_revision, booking.meet_version,
        ride.from_city, ride.to_city, ride.depart_at.isoformat(), booking.pickup_stop, booking.dropoff_stop,
        booking.schedule_agreed_depart_at.isoformat() if booking.schedule_agreed_depart_at else None,
        booking.schedule_agreed_pickup_at.isoformat() if booking.schedule_agreed_pickup_at else None,
        stable_terms, sorted((passage.observation_id, passage.sides, passage.share_rubles) for passage in fixed),
        amounts,
    )
    version = hashlib.sha256(json.dumps(version_inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return FareBreakdown(version=version, **amounts)


def current_breakdown_under_locks(
    session: Session, booking: Booking, ride: Ride, config: Settings,
) -> FareBreakdown | None:
    fixed = read_fixed_detour_contributions_under_locks(
        session, ride, booking, config=config, for_fare_agreement=True,
    )
    if not fixed:
        return None
    return _breakdown(booking, ride, rideshare_detour.agreements(booking), fixed)


def exact_agreement(session: Session, booking: Booking, version: str) -> DetourFareAgreement | None:
    return session.exec(select(DetourFareAgreement).where(
        DetourFareAgreement.booking_id == booking.id, DetourFareAgreement.version == version,
    )).one_or_none()


def _receipt(agreement: DetourFareAgreement, *, current: bool) -> FareReceipt:
    return FareReceipt(**agreement.breakdown, agreed_at=agreement.agreed_at, current=current)


def saved_receipt(session: Session, booking: Booking, ride: Ride) -> FareReceipt | None:
    agreement = session.exec(select(DetourFareAgreement).where(
        DetourFareAgreement.booking_id == booking.id,
        DetourFareAgreement.passenger_id == booking.passenger_id,
        DetourFareAgreement.driver_id == ride.driver_id,
        DetourFareAgreement.agreed_at.is_not(None),
    ).order_by(DetourFareAgreement.agreed_at.desc(), DetourFareAgreement.id.desc()).limit(1)).first()
    return _receipt(agreement, current=False) if agreement is not None else None


def fare_state(
    session: Session, booking: Booking, ride: Ride, actor_id: int, breakdown: FareBreakdown | None,
) -> FareState:
    if breakdown is not None:
        agreement = exact_agreement(session, booking, breakdown.version)
        if agreement is not None and agreement.agreed_at is not None:
            return FareState(quote=None, receipt=_receipt(agreement, current=True))
        passenger_accepted = agreement is not None and agreement.passenger_accepted_at is not None
        driver_accepted = agreement is not None and agreement.driver_accepted_at is not None
        quote = FareQuote(
            **breakdown.model_dump(), passenger_accepted=passenger_accepted, driver_accepted=driver_accepted,
            can_accept=not (passenger_accepted if actor_id == booking.passenger_id else driver_accepted),
        )
        return FareState(quote=quote, receipt=saved_receipt(session, booking, ride))
    return FareState(quote=None, receipt=saved_receipt(session, booking, ride))
