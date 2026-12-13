"""Private driver and passenger views of the early detour choice."""

from fastapi import APIRouter, Depends
from sqlmodel import Session

from .. import rideshare_detour
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..models import BookingStatus, User
from ..rideshare_detour_departure_preparation import (
    UNAVAILABLE, departure_preparation_enabled, read_departure_preparation_under_ride_lock,
)
from ..rideshare_detour_snapshot import lock_detour_snapshot_ride
from ..safety_logic import ensure_active
from ..security import current_user
from ..services import lock_booking_and_ride_for_user
from .private_booking import PrivateBookingRoute


router = APIRouter(tags=["meeting"], route_class=PrivateBookingRoute)


def _driver_preparation(session: Session, user: User, ride_id: int, *, acknowledge: bool) -> dict:
    config = settings.model_copy()
    if not departure_preparation_enabled(session, config):
        raise herr(404, *UNAVAILABLE, code="detour_departure_preparation_off")
    ensure_active(session, user.id)
    ride = lock_detour_snapshot_ride(session, ride_id)
    if ride is None:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if ride.driver_id != user.id:
        raise herr(403, "Подготовить выезд может только водитель рейса.",
                   "Юлға сығырға рейстың йөрөтөүсеһе генә әҙерләнә ала.")
    result = read_departure_preparation_under_ride_lock(session, ride, config=config, acknowledge=acknowledge)
    if acknowledge:
        session.commit()
    return result.driver_state()


@router.get("/rides/{ride_id}/detour/departure-preparation")
def get_driver_preparation(ride_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    return _driver_preparation(session, user, ride_id, acknowledge=False)


@router.post("/rides/{ride_id}/detour/departure-preparation")
def prepare_driver_departure(ride_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    return _driver_preparation(session, user, ride_id, acknowledge=True)


@router.get("/bookings/{booking_id}/detour/departure-preparation")
def get_passenger_preparation(
    booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    config = settings.model_copy()
    if not departure_preparation_enabled(session, config):
        raise herr(404, *UNAVAILABLE, code="detour_departure_preparation_off")
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise herr(403, *UNAVAILABLE, code="detour_departure_preparation_passenger")
    if (booking.status != BookingStatus.confirmed or booking.onboard_at is not None
            or not rideshare_detour.before_departure(ride)):
        raise herr(409, *UNAVAILABLE, code="detour_departure_preparation_unavailable")
    return read_departure_preparation_under_ride_lock(session, ride, config=config).passenger_state(booking_id)
