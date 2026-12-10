"""Private preview of the agreed junction, before a passenger chooses an action."""

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..config import settings
from ..db import get_session
from ..errors import herr
from ..models import User
from ..rideshare_detour_shortfall_junction import read_shortfall_junction_under_locks, shortfall_junction_enabled
from ..security import current_user
from ..services import lock_booking_and_ride_for_user
from .private_booking import PrivateBookingRoute

router = APIRouter(tags=["meeting"], route_class=PrivateBookingRoute)


def _unavailable(status: int, code: str):
    return herr(status, "Действие больше недоступно.", "Ғәмәл хәҙер мөмкин түгел.", code=code)


@router.get("/bookings/{booking_id}/detour/shortfall/junction-preview")
def preview_shortfall_junction(
    booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    if not shortfall_junction_enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_junction_off")
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise _unavailable(403, "detour_shortfall_junction_passenger")
    config = settings.model_copy()
    preview = read_shortfall_junction_under_locks(session, ride, booking, config=config)
    if not shortfall_junction_enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_junction_off")
    if preview is None:
        raise _unavailable(409, "detour_shortfall_junction_unavailable")
    return preview
