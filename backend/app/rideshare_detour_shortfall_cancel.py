"""Authorize a passenger's penalty-free cancellation after a proven detour shortfall."""

from sqlmodel import Session

from . import idempotency, ride_reschedule, rideshare_detour
from .booking_payment import booking_has_payment_obligation
from .config import settings
from .errors import herr
from .models import Booking, Ride
from .rideshare_detour_contribution_read import read_fixed_detour_contributions_under_locks


def shortfall_cancel_refusal(status: int, code: str):
    refusal = herr(status, "Действие больше недоступно.", "Ғәмәл хәҙер мөмкин түгел.", code=code)
    refusal.headers = {"Cache-Control": "no-store"}
    return refusal


def read_terms_under_locks(session: Session, ride: Ride, booking: Booking, actor_id: int) -> str:
    """Always call with Ride and Booking locked and freshly loaded in that order."""
    config = settings.model_copy()
    if not (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled and config.rideshare_detour_shortfall_cancel_enabled
            and session.get_bind().dialect.name == "postgresql"):
        raise shortfall_cancel_refusal(404, "detour_shortfall_cancel_off")
    if actor_id != booking.passenger_id:
        raise shortfall_cancel_refusal(403, "detour_shortfall_cancel_passenger")
    if (not rideshare_detour.enabled(booking, ride) or ride_reschedule.pending(booking) or booking.no_show
            or booking.driver_phase in ("departed", "arriving")):
        raise shortfall_cancel_refusal(409, "detour_shortfall_cancel_unavailable")

    shortfalls = [
        (result.observation_id, result.sides, result.minimum_travelers, result.confirmed_travelers)
        for result in read_fixed_detour_contributions_under_locks(session, ride, booking, config=config)
        if result.minimum_status == "shortfall"
    ]
    if not shortfalls or booking_has_payment_obligation(session, booking):
        raise shortfall_cancel_refusal(409, "detour_shortfall_cancel_unavailable")

    terms = {
        "booking_created_at": booking.created_at,
        "meeting_version": booking.meet_version,
        "departure": ride.depart_at,
        "shortfalls": shortfalls,
    }
    return idempotency.fingerprint(idempotency.Scope.BOOKING_DETOUR_SHORTFALL_CANCEL, booking.id, terms)
