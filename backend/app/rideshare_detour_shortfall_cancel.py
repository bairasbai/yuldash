"""Authorize a passenger's penalty-free cancellation after a proven detour shortfall."""

from sqlmodel import Session, select

from . import idempotency, ride_reschedule, rideshare_detour
from .booking_payment import booking_has_bank_obligation
from .config import Settings, settings
from .errors import herr
from .models import Booking, Payment, Ride
from .rideshare_detour_contribution_read import FixedDetourContribution, read_fixed_detour_contributions_under_locks

UNAVAILABLE_RU = "Действие больше недоступно."
UNAVAILABLE_BA = "Ғәмәл хәҙер мөмкин түгел."
SHORTFALL_FINAL_REFUSALS = {
    "detour_shortfall_cancel_changed": (409, UNAVAILABLE_RU, UNAVAILABLE_BA),
    "detour_shortfall_cancel_unavailable": (409, UNAVAILABLE_RU, UNAVAILABLE_BA),
}


def shortfall_cancel_refusal(status: int, code: str):
    refusal = herr(status, UNAVAILABLE_RU, UNAVAILABLE_BA, code=code)
    refusal.headers = {"Cache-Control": "no-store"}
    return refusal


def replay_shortfall_refusal(code: str):
    if code in SHORTFALL_FINAL_REFUSALS:
        return shortfall_cancel_refusal(SHORTFALL_FINAL_REFUSALS[code][0], code)
    return None


def _payment_pending_or_recorded(session: Session, booking: Booking) -> bool:
    # Payment creation and dispatch read the same locked booking before accepting a new charge.
    if booking.paid or booking_has_bank_obligation(session, booking.id):
        return True
    return session.exec(select(Payment.id).where(
        Payment.booking_id == booking.id, Payment.purpose == "booking",
        Payment.status.in_(("pending", "succeeded", "refund_due")),
    ).limit(1)).first() is not None


def _enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled and config.rideshare_detour_shortfall_cancel_enabled
            and session.get_bind().dialect.name == "postgresql")


def _booking_eligible(ride: Ride, booking: Booking) -> bool:
    return (rideshare_detour.enabled(booking, ride) and not ride_reschedule.pending(booking) and not booking.no_show
            and booking.driver_phase not in ("departed", "arriving"))


def _can_use_proofs(session: Session, booking: Booking, results: list[FixedDetourContribution]) -> bool:
    return any(result.minimum_status == "shortfall" for result in results) and not _payment_pending_or_recorded(session, booking)


def is_available_under_locks(
    session: Session, ride: Ride, booking: Booking, actor_id: int, *,
    config: Settings, results: list[FixedDetourContribution],
) -> bool:
    return (_enabled(session, config) and actor_id == booking.passenger_id and _booking_eligible(ride, booking)
            and _can_use_proofs(session, booking, results))


def read_terms_under_locks(session: Session, ride: Ride, booking: Booking, actor_id: int) -> str:
    """Always call with Ride and Booking locked and freshly loaded in that order."""
    config = settings.model_copy()
    if not _enabled(session, config):
        raise shortfall_cancel_refusal(404, "detour_shortfall_cancel_off")
    if actor_id != booking.passenger_id:
        raise shortfall_cancel_refusal(403, "detour_shortfall_cancel_passenger")
    if not _booking_eligible(ride, booking):
        raise shortfall_cancel_refusal(409, "detour_shortfall_cancel_unavailable")

    results = read_fixed_detour_contributions_under_locks(session, ride, booking, config=config)
    if not _can_use_proofs(session, booking, results):
        raise shortfall_cancel_refusal(409, "detour_shortfall_cancel_unavailable")

    terms = {
        "booking_created_at": booking.created_at,
        "meeting_version": booking.meet_version,
        "departure": ride.depart_at,
        "shortfalls": [
            (result.observation_id, result.sides, result.minimum_travelers, result.confirmed_travelers)
            for result in results if result.minimum_status == "shortfall"
        ],
    }
    return idempotency.fingerprint(idempotency.Scope.BOOKING_DETOUR_SHORTFALL_CANCEL, booking.id, terms)
