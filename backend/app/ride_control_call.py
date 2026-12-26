"""V5.2 lateness window after the driver's confirmed attempt to call."""

from datetime import datetime, timedelta

from sqlmodel import Session, select

from . import trip_wake
from .config import settings
from .driver_pay_settings import passenger_ride
from .errors import herr
from .models import Booking, BookingStatus, Incident, Ride
from .ride_stops import parse_stops, pickup_of
from .ride_timetable import boarding_minutes, roadway_pickup_at
from .services import send_recorded_notification, stage_notification


REVIEW = "control_call_review"
WAIT = timedelta(minutes=10)


def applies(ride: Ride, booking: Booking | None) -> bool:
    return (booking is not None and passenger_ride(ride)
            and (settings.rideshare_control_call_enabled or booking.control_call_at is not None
                 or booking.control_call_review_pending))


def unresolved(booking: Booking) -> bool:
    return booking.status == BookingStatus.confirmed and booking.control_call_at is not None


def review_hides_trip(booking, ride) -> bool:
    """A retained seat alone does not justify sharing contacts or live location."""
    return bool(getattr(booking, "control_call_review_pending", False) and (
        getattr(ride, "status", None) != "active"
        or (booking.control_call_review_continued and booking.status != "onboard")
    ))


def require_no_review(booking: Booking) -> None:
    if booking.control_call_review_pending:
        raise herr(409, "Поддержка проверяет посадку. Место пока сохранено.",
                   "Ярҙам хеҙмәте ултырыуҙы тикшерә. Урын әлегә һаҡлана.",
                   code="control_call_review_pending")


def require_resolved(booking: Booking) -> None:
    require_no_review(booking)
    if unresolved(booking):
        raise herr(409, "Сначала отметь посадку или неявку пассажира после окончания ожидания.",
                   "Тәүҙә ултырыуҙы йәки көтөү ваҡыты үткәс килмәүҙе билдәлә.",
                   code="control_call_unresolved")


def deadline(booking: Booking) -> datetime | None:
    return booking.control_call_at + WAIT if booking.control_call_at is not None else None


def planned_pickup(ride: Ride, booking: Booking, entry=None) -> datetime | None:
    agreed_pickup_at = roadway_pickup_at(booking)
    if agreed_pickup_at is not None:
        return agreed_pickup_at
    if ride.depart_at is None:
        return None
    place = pickup_of(ride, booking, entry)
    if place.kind != "stop":
        return ride.depart_at
    stops = parse_stops(ride, entry)
    offsets = boarding_minutes(ride, entry)
    if offsets and booking.pickup_stop in stops:
        return ride.depart_at + timedelta(minutes=offsets[stops.index(booking.pickup_stop)])
    return ride.depart_at + timedelta(hours=(place.travel_km or 0) / settings.stop_expected_kmh)


def find_case(session: Session, booking: Booking, epoch: int) -> Incident | None:
    return session.exec(select(Incident).where(
        Incident.control_call_key == f"{booking.id}:{epoch}",
    ).with_for_update().execution_options(populate_existing=True)).first()


def reconcile(session: Session, booking: Booking, ride: Ride, case: Incident | None,
              continued: bool, now: datetime) -> dict:
    """Ride and Booking are already locked. Later retries cannot undo a recorded departure."""
    if case and case.status in ("resolved", "closed"):
        return {"state": "resolved", "continued": booking.control_call_review_continued}
    notice = None
    if case is None:
        case = Incident(
            booking_id=booking.id, reporter_id=ride.driver_id, respondent_id=booking.passenger_id,
            type=REVIEW, reporter_role="driver", status="under_review",
            control_call_key=f"{booking.id}:{booking.control_call_epoch}",
            description="Нужна сверка звонка и посадки. / Шылтыратыуҙы һәм ултырыуҙы тикшерергә кәрәк.",
        )
        if booking.control_call_at is not None:
            case.description += f" UTC {booking.control_call_at.isoformat()}"
        booking.control_call_review_pending = True
        session.add(case)
        notice = stage_notification(
            session, booking.passenger_id, "booking",
            "Нужно уточнить посадку", "Ултырыуҙы аныҡларға кәрәк",
            "Место сохранено. Поддержка уточнит, состоялась ли посадка.",
            "Урын һаҡланған. Ярҙам хеҙмәте машинаға ултырҙыңмы икәнен асыҡлар.",
            ref_kind="booking", ref_id=booking.id,
        )
    if continued and not booking.control_call_review_continued:
        booking.control_call_review_continued = True
        case.control_call_review_revision += 1
        case.description += " Водитель продолжил путь. / Йөрөтөүсе юлын дауам итте."
        case.updated_at = now
    result = {"state": "pending", "continued": booking.control_call_review_continued}
    bid = booking.id
    session.commit()
    trip_wake.poke(bid)
    if notice is not None:
        send_recorded_notification(session, notice)
    return result


def record_boarding(session: Session, booking: Booking, now: datetime, *, corrected: bool = False) -> None:
    case = find_case(session, booking, booking.control_call_epoch)
    if case is None or case.status != "under_review":
        require_no_review(booking)
    case.control_call_review_revision += 1
    case.updated_at = now
    seated = " Водитель отметил посадку. / Йөрөтөүсе ултырыуҙы билдәләне."
    undone = " Пассажир подтвердил исправление посадки. / Пассажир ултырыуҙы төҙәтеүҙе раҫланы."
    # Ограниченный объём карточки. Сохраняем только последнее состояние отметки.
    case.description = case.description.replace(seated, "").replace(undone, "") + (undone if corrected else seated)
