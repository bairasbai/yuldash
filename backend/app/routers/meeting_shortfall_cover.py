"""Private read of the full fixed detour contribution after a proven shortfall."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlmodel import Session

from .. import ride_reschedule, rideshare_detour, rideshare_detour_fallback
from ..booking_payment import booking_has_payment_obligation
from ..config import Settings, settings
from ..db import get_session
from ..errors import herr
from ..models import Booking, BookingStatus, Ride, User
from ..rideshare_detour_contribution_models import DetourContributionObservation
from ..rideshare_detour_contribution_read import (
    lock_current_contribution_geometry, read_fixed_detour_contributions_under_locks,
)
from ..rideshare_detour_group import _passage_key
from ..security import current_user
from ..services import lock_booking_and_ride_for_user
from .private_booking import PrivateBookingRoute

router = APIRouter(tags=["meeting"], route_class=PrivateBookingRoute)


class ShortfallCoverPreview(BaseModel):
    sides: tuple[rideshare_detour.DetourKind, ...]
    total_rubles: int
    maximum_rubles: int


def _enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled and config.rideshare_detour_shortfall_cover_preview_enabled
            and session.get_bind().dialect.name == "postgresql")


def _read_locked(session: Session, ride: Ride, booking: Booking, config: Settings) -> ShortfallCoverPreview | None:
    if (not _enabled(session, config) or not rideshare_detour.enabled(booking, ride)
            or not rideshare_detour.before_departure(ride) or booking.status != BookingStatus.confirmed
            or booking.onboard_at is not None or booking.no_show or booking.driver_phase in ("departed", "arriving")
            or booking.meet_proposal or ride_reschedule.pending(booking)
            or booking_has_payment_obligation(session, booking)):
        return None
    try:
        agreements = rideshare_detour.agreements(booking)
    except (TypeError, ValueError):
        return None
    if (not isinstance(agreements, dict) or not agreements
            or any(side not in ("pickup", "dropoff") or not isinstance(term, dict) or term.get("fulfilled_at")
                   for side, term in agreements.items())):
        return None

    geometry = lock_current_contribution_geometry(session, ride, booking, config)
    if geometry is None:
        return None
    try:
        if rideshare_detour_fallback.has_pending_offer(booking, ride, catalog=geometry.catalog):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    results = read_fixed_detour_contributions_under_locks(session, ride, booking, config=config, geometry=geometry)
    if len(results) != 1:
        return None
    result = results[0]
    if (result.minimum_status != "shortfall" or set(result.sides) != agreements.keys()
            or result.total_rubles > result.maximum_rubles):
        return None

    evidence = session.get(DetourContributionObservation, result.observation_id, populate_existing=True)
    if (evidence is None or evidence.reference_revision != geometry.reference_revision
            or evidence.policy_generation != geometry.policy_generation):
        return None
    passage = (evidence.branch_id, evidence.route_fingerprint, evidence.passage)
    if any(_passage_key(geometry.inputs.verify(booking, side, agreements[side])) != passage for side in result.sides):
        return None
    return ShortfallCoverPreview(sides=result.sides, total_rubles=result.total_rubles, maximum_rubles=result.maximum_rubles)


def _unavailable(status: int, code: str):
    return herr(status, "Действие больше недоступно.", "Ғәмәл хәҙер мөмкин түгел.", code=code)


@router.get("/bookings/{booking_id}/detour/shortfall/cover-preview")
def preview_shortfall_cover(
    booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
) -> ShortfallCoverPreview:
    if not _enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_cover_preview_off")
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise _unavailable(403, "detour_shortfall_cover_passenger")
    preview = _read_locked(session, ride, booking, settings.model_copy())
    if not _enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_cover_preview_off")
    if preview is None:
        raise _unavailable(409, "detour_shortfall_cover_unavailable")
    return preview
