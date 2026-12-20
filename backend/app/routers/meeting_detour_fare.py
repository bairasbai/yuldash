"""Private exact-version fare agreement for the two booking participants."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from ..config import settings
from ..db import get_session
from ..errors import herr
from ..models import BookingStatus, RideStatus, User
from ..rideshare_detour_fare import (
    FareState, current_breakdown_under_locks, exact_agreement, fare_quote_enabled, fare_state, saved_receipt,
)
from ..rideshare_detour_fare_models import DetourFareAgreement
from ..security import current_user
from ..services import is_blocked, lock_booking_and_ride_for_user
from ..timeutil import utcnow
from .private_booking import PrivateBookingRoute

router = APIRouter(tags=["meeting"], route_class=PrivateBookingRoute)
_PATH = "/bookings/{booking_id}/detour-fare"


class FareAcceptance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: str = Field(min_length=1, max_length=64)


@router.get(_PATH, response_model=FareState)
def get_detour_fare(
    booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    config = settings.model_copy()
    breakdown = None
    if fare_quote_enabled(session, config) and not is_blocked(session, booking.passenger_id, ride.driver_id):
        breakdown = current_breakdown_under_locks(session, booking, ride, config)
    if not fare_quote_enabled(session, settings):
        breakdown = None
    return fare_state(session, booking, ride, user.id, breakdown)


@router.post(_PATH, response_model=FareState)
def accept_detour_fare(
    booking_id: int, body: FareAcceptance, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    config = settings.model_copy()
    breakdown = None
    if fare_quote_enabled(session, config) and not is_blocked(session, booking.passenger_id, ride.driver_id):
        breakdown = current_breakdown_under_locks(session, booking, ride, config)
    if not fare_quote_enabled(session, settings):
        breakdown = None
    closed_booking = (booking.status != BookingStatus.confirmed or booking.onboard_at is not None
                      or ride.status != RideStatus.active)
    if breakdown is None and closed_booking:
        prior = saved_receipt(session, booking, ride)
        if prior is not None and prior.version == body.version:
            return FareState(quote=None, receipt=prior)
    if breakdown is None or breakdown.version != body.version:
        raise herr(409, "Условия оплаты изменились. Обнови бронь.",
                   "Түләү шарттары үҙгәрҙе. Бронде яңырт.", code="detour_fare_changed")

    agreement = exact_agreement(session, booking, body.version)
    if agreement is None:
        agreement = DetourFareAgreement(
            booking_id=booking.id, version=body.version, passenger_id=booking.passenger_id, driver_id=ride.driver_id,
            breakdown=breakdown.model_dump(mode="json"),
        )
    stamp = utcnow()
    if user.id == booking.passenger_id:
        agreement.passenger_accepted_at = agreement.passenger_accepted_at or stamp
    else:
        agreement.driver_accepted_at = agreement.driver_accepted_at or stamp
    if agreement.passenger_accepted_at is not None and agreement.driver_accepted_at is not None:
        agreement.agreed_at = agreement.agreed_at or stamp
    session.add(agreement)
    session.flush()
    state = fare_state(session, booking, ride, user.id, breakdown)
    session.commit()
    return state
