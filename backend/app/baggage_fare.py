"""Version and record the synthetic baggage agreement without editing payment fields."""

from datetime import datetime
import hashlib
import json

from pydantic import BaseModel
from sqlmodel import Session, select

from . import rideshare_detour, rideshare_detour_fare
from .baggage_fare_models import BookingBaggageFareAgreement
from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Ride, RideStatus
from .timeutil import utcnow


class BaggageFareBreakdown(BaseModel):
    version: str
    section_rubles: int
    baggage_rubles: int
    detour_rubles: int | None
    total_rubles: int | None


class BaggageFareQuote(BaggageFareBreakdown):
    passenger_accepted: bool
    driver_accepted: bool
    can_accept: bool


class BaggageFareReceipt(BaggageFareBreakdown):
    agreed_at: datetime
    current: bool


class BaggageFareState(BaseModel):
    quote: BaggageFareQuote | None = None
    receipt: BaggageFareReceipt | None = None


def enabled() -> bool:
    return (settings.env.strip().lower() == "dev" and settings.rideshare_enabled
            and settings.rideshare_baggage_surcharge_enabled)


def require_enabled() -> None:
    if not enabled():
        raise herr(404, "Согласование доплаты недоступно.", "Өҫтәмә хаҡты килешеү мөмкин түгел.")


def require_detour_supported(session: Session) -> None:
    if not settings.rideshare_detour_agreement_enabled or not rideshare_detour_fare.fare_quote_enabled(session, settings):
        raise herr(409, "Доплата вместе с заездом здесь пока недоступна.",
                   "Өҫтәмә инеү менән бергә өҫтәмә хаҡ әлегә мөмкин түгел.", code="baggage_detour_fare_unavailable")


def changed():
    return herr(409, "Сумма или условия изменились. Открой бронь и проверь итог.",
                "Сумма йәки шарттар үҙгәрҙе. Бронде ас та йомғаҡты тикшер.",
                code="baggage_fare_changed")


def _has_detour(booking: Booking) -> bool:
    if not booking.route_detour:
        return False
    if not booking.baggage_detour_returned or rideshare_detour.agreements(booking):
        return True
    try:
        proposal = json.loads(booking.meet_proposal or "{}")
    except (TypeError, ValueError):
        return True
    return not isinstance(proposal, dict) or proposal.get("detour_fallback") is not None


def current_breakdown(session: Session, booking: Booking, ride: Ride) -> BaggageFareBreakdown | None:
    baggage_rubles = booking.baggage_surcharge_rubles
    if (not enabled() or baggage_rubles is None or baggage_rubles <= 0 or booking.price <= 0
            or booking.seats < 1 or booking.traveler_count != booking.seats or not booking.large_baggage
            or booking.pay_amount not in (None, booking.price)
            or booking.passenger_id == ride.driver_id or ride.status != RideStatus.active
            or booking.onboard_at is not None or booking.no_show
            or booking.status not in (BookingStatus.pending, BookingStatus.confirmed)):
        return None
    if booking.status == BookingStatus.pending and (
        ride.actual_departed_at is not None or booking.manual_request_expires_at is None
        or booking.manual_request_expires_at <= utcnow()
    ):
        return None

    has_detour = _has_detour(booking)
    detour = None
    if has_detour and rideshare_detour_fare.fare_quote_enabled(session, settings):
        detour = rideshare_detour_fare.current_breakdown_under_locks(session, booking, ride, settings)
    detour_rubles = detour.detour_rubles if detour is not None else (None if has_detour else 0)
    amounts = {
        "section_rubles": booking.price,
        "baggage_rubles": baggage_rubles,
        "detour_rubles": detour_rubles,
        "total_rubles": booking.price + baggage_rubles + detour_rubles if detour_rubles is not None else None,
    }
    # A seat reservation advances Ride.terms_version even when the fare stays the same.
    inputs = (
        "baggage-fare-v1", booking.id, booking.passenger_id, ride.driver_id, ride.id,
        booking.detour_fare_revision, ride.detour_fare_revision, booking.meet_version,
        booking.seats, booking.pickup_stop, booking.dropoff_stop, ride.depart_at.isoformat(),
        detour.version if detour is not None else None, amounts,
    )
    version = hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return BaggageFareBreakdown(version=version, **amounts)


def _agreements(booking: Booking, ride: Ride):
    return select(BookingBaggageFareAgreement).where(
        BookingBaggageFareAgreement.booking_id == booking.id,
        BookingBaggageFareAgreement.passenger_id == booking.passenger_id,
        BookingBaggageFareAgreement.driver_id == ride.driver_id,
    )


def exact_agreement(
    session: Session, booking: Booking, ride: Ride, version: str,
) -> BookingBaggageFareAgreement | None:
    return session.exec(_agreements(booking, ride).where(BookingBaggageFareAgreement.version == version)).one_or_none()


def _receipt(agreement: BookingBaggageFareAgreement, *, current: bool) -> BaggageFareReceipt | None:
    if agreement.agreed_at is None:
        return None
    return BaggageFareReceipt(**agreement.breakdown, agreed_at=agreement.agreed_at, current=current)


def saved_receipt(session: Session, booking: Booking, ride: Ride) -> BaggageFareReceipt | None:
    if booking.baggage_surcharge_rubles is None:
        return None
    agreement = session.exec(_agreements(booking, ride).where(
        BookingBaggageFareAgreement.agreed_at.is_not(None),
    ).order_by(BookingBaggageFareAgreement.agreed_at.desc(), BookingBaggageFareAgreement.id.desc()).limit(1)).first()
    return _receipt(agreement, current=False) if agreement is not None else None


def state(session: Session, booking: Booking, ride: Ride, actor_id: int,
          breakdown: BaggageFareBreakdown | None) -> BaggageFareState:
    if breakdown is None:
        return BaggageFareState(receipt=saved_receipt(session, booking, ride))

    agreement = exact_agreement(session, booking, ride, breakdown.version)
    current_receipt = _receipt(agreement, current=True) if agreement is not None else None
    if current_receipt is not None:
        return BaggageFareState(receipt=current_receipt)
    passenger_accepted = agreement is not None and agreement.passenger_accepted_at is not None
    driver_accepted = agreement is not None and agreement.driver_accepted_at is not None
    can_accept = (not passenger_accepted if actor_id == booking.passenger_id
                  else booking.status == BookingStatus.confirmed and not driver_accepted)
    quote = BaggageFareQuote(
        **breakdown.model_dump(), passenger_accepted=passenger_accepted, driver_accepted=driver_accepted,
        can_accept=can_accept,
    )
    return BaggageFareState(quote=quote, receipt=saved_receipt(session, booking, ride))


def record_acceptance(session: Session, booking: Booking, ride: Ride, actor_id: int,
                      breakdown: BaggageFareBreakdown) -> None:
    agreement = exact_agreement(session, booking, ride, breakdown.version)
    if agreement is None:
        agreement = BookingBaggageFareAgreement(
            booking_id=booking.id, passenger_id=booking.passenger_id, driver_id=ride.driver_id,
            version=breakdown.version, breakdown=breakdown.model_dump(),
        )
    stamp = utcnow()
    if actor_id == booking.passenger_id:
        agreement.passenger_accepted_at = agreement.passenger_accepted_at or stamp
    else:
        agreement.driver_accepted_at = agreement.driver_accepted_at or stamp
    if (breakdown.total_rubles is not None and agreement.passenger_accepted_at is not None
            and agreement.driver_accepted_at is not None):
        agreement.agreed_at = agreement.agreed_at or stamp
    session.add(agreement)
    session.flush()
