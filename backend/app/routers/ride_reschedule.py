"""Owner proposes a departure; each passenger answers for their own booking."""

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StrictBool, StrictInt
from sqlmodel import Session, select

from .. import ride_reschedule
from ..db import get_session
from ..errors import herr
from ..models import Ride, User
from ..security import current_user
from ..services import booking_and_ride_for_user, lock_booking_and_ride_for_user, public_ride_payload, ride_out
from ..timeutil import client_dt_to_utc, utcnow


router = APIRouter(tags=["rideshare schedule"])


class NewSchedule(BaseModel):
    depart_at: datetime
    stop_boarding_minutes: list[StrictInt] | None = None
    expected_terms_version: int = Field(ge=0)


class ScheduleAnswer(BaseModel):
    version: int = Field(ge=1)
    accept: StrictBool


@router.post("/rides/{ride_id}/reschedule")
def reschedule_ride(ride_id: int, body: NewSchedule, user: User = Depends(current_user),
                    session: Session = Depends(get_session)):
    ride_reschedule.lock_sqlite_ride(session, ride_id)
    ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update()).first()
    if ride is None:
        raise herr(404, "Рейс не найден.", "Рейс табылманы.")
    if ride.driver_id != user.id:
        raise herr(403, "Только водитель рейса может перенести выезд.", "Сығыу ваҡытын тик рейс йөрөтөүсеһе үҙгәртә ала.")
    notices = ride_reschedule.propose(session, ride, client_dt_to_utc(body.depart_at),
                                     body.stop_boarding_minutes, body.expected_terms_version, utcnow())
    session.commit()
    session.refresh(ride)
    ride_reschedule.deliver(session, notices)
    summary = ride_out(ride, session).model_copy(update={"can_reschedule": ride_reschedule.can_propose(ride)})
    return public_ride_payload(summary, full=True)


@router.post("/bookings/{booking_id}/reschedule-answer")
def answer_reschedule(booking_id: int, body: ScheduleAnswer, user: User = Depends(current_user),
                      session: Session = Depends(get_session)):
    original, ride = booking_and_ride_for_user(session, booking_id, user)
    if original.passenger_id != user.id:
        raise herr(403, "Только пассажир может ответить.", "Тик юлсы яуап бирә ала.")
    ride_reschedule.lock_sqlite_ride(session, ride.id)
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise herr(403, "Только пассажир может ответить.", "Тик юлсы яуап бирә ала.")
    notices = ride_reschedule.answer(session, booking, ride, body.version, body.accept, utcnow())
    session.commit()
    session.refresh(booking)
    ride_reschedule.deliver(session, notices)
    return {"state": booking.schedule_offer_state, "booking_status": booking.status,
            "depart_at": ride.depart_at, "offer": ride_reschedule.offer_payload(booking)}
