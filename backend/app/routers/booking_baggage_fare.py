"""Synthetic baggage surcharge commands and the private consent state."""

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlmodel import Session

from .. import baggage_fare, idempotency, meeting_points
from ..db import get_session
from ..errors import herr
from ..models import BookingStatus, RideStatus, User
from ..security import current_user
from ..services import is_blocked, lock_booking_and_ride_for_user
from .bookings import MAX_PAY_AMOUNT, BookIn, _book, _confirm_booking
from .private_booking import PrivateBookingRoute


router = APIRouter(tags=["booking-baggage"], route_class=PrivateBookingRoute)
_STATE = "/bookings/{booking_id}/baggage-fare"


class BaggageBookIn(BookIn):
    model_config = ConfigDict(extra="forbid")
    seats: StrictInt = Field(ge=1)
    traveler_count: StrictInt = Field(ge=1)
    baggage_seats: StrictInt = Field(ge=0, le=0)
    large_baggage: Literal[True]
    traveler_name: None = None
    pay_amount: None = None
    expected_price: StrictInt = Field(gt=0)
    expected_terms_version: StrictInt = Field(ge=0)
    expected_booking_mode: Literal["manual"]
    baggage_surcharge_rubles: StrictInt = Field(gt=0, le=MAX_PAY_AMOUNT)
    baggage_fare_accepted: Literal[True]


class BaggageFareAcceptance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(pattern=r"^[0-9a-f]{64}$")


class BaggageConfirmIn(BaggageFareAcceptance):
    capacity_confirmed: Literal[True]


@router.post(
    "/bookings/with-baggage-surcharge/commands/v1",
    response_model=meeting_points.BookingPublicOut,
    dependencies=[Depends(idempotency.require_wire_command)],
)
def book_with_baggage_surcharge(
    body: BaggageBookIn, user: User = Depends(current_user), session: Session = Depends(get_session),
    keyed_body: idempotency.KeyedBody = None,
):
    baggage_fare.require_enabled()
    command = keyed_body.command(idempotency.Scope.BOOKING_CREATE, body.ride_id, body)
    return idempotency.execute(session, user.id, command, lambda: _book(
        body, user, session, keyed=True, surcharge_rubles=body.baggage_surcharge_rubles,
    ))


@router.post(
    "/bookings/{booking_id}/commands/v1/confirm-baggage-surcharge",
    response_model=meeting_points.BookingPublicOut,
    dependencies=[Depends(idempotency.require_wire_command)],
)
def confirm_with_baggage_surcharge(
    booking_id: int, body: BaggageConfirmIn, user: User = Depends(current_user),
    session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None,
):
    baggage_fare.require_enabled()
    command = keyed_body.command(idempotency.Scope.BOOKING_CONFIRM, booking_id, body)
    return idempotency.execute(session, user.id, command, lambda: _confirm_booking(
        booking_id, user, session, keyed=True, baggage_version=body.version,
    ))


def _participant_booking(session: Session, booking_id: int, user: User):
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if is_blocked(session, booking.passenger_id, ride.driver_id):
        raise herr(403, "Недоступно", "Мөмкин түгел")
    return booking, ride


@router.get(_STATE, response_model=baggage_fare.BaggageFareState)
def get_baggage_fare(
    booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    booking, ride = _participant_booking(session, booking_id, user)
    breakdown = baggage_fare.current_breakdown(session, booking, ride)
    return baggage_fare.state(session, booking, ride, user.id, breakdown)


@router.post(_STATE, response_model=baggage_fare.BaggageFareState)
def accept_baggage_fare(
    booking_id: int, body: BaggageFareAcceptance, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    baggage_fare.require_enabled()
    if session.get_bind().dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    booking, ride = _participant_booking(session, booking_id, user)
    if booking.status == BookingStatus.pending and user.id == ride.driver_id:
        raise herr(409, "Подтверди вместимость вместе с заявкой.",
                   "Багаждың һыйыуын заявка менән бергә раҫла.", code="booking_baggage_surcharge_ack_required")
    breakdown = baggage_fare.current_breakdown(session, booking, ride)
    if breakdown is None or breakdown.version != body.version:
        if booking.status not in (BookingStatus.pending, BookingStatus.confirmed) or ride.status != RideStatus.active:
            previous = baggage_fare.saved_receipt(session, booking, ride)
            if previous is not None and previous.version == body.version:
                return baggage_fare.BaggageFareState(receipt=previous)
        raise baggage_fare.changed()
    baggage_fare.record_acceptance(session, booking, ride, user.id, breakdown)
    result = baggage_fare.state(session, booking, ride, user.id, breakdown)
    session.commit()
    return result
