"""One moderated report for an unsafe boarding refused by a trip participant."""

from datetime import datetime

from sqlmodel import Session, select

from .booking_payment import check_direct_payment_allowed
from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Incident, Notification, Ride, RideStatus
from .ride_booking_policy import uses_v52_policy
from .ride_reschedule import pending
from .services import stage_notification


INCIDENT_TYPE = "rideshare_child_restraint_missing"


def choice_enabled() -> bool:
    return (settings.rideshare_enabled and settings.rideshare_booking_policy_v52
            and settings.rideshare_child_restraint_booking_enabled)


def require_booking_choice(ride: Ride) -> None:
    if not (choice_enabled() and uses_v52_policy(ride)):
        raise herr(409, "Выбор детского кресла пока недоступен.",
                   "Балалар ултырғысын һайлау әлегә мөмкин түгел.", code="child_restraint_booking_unavailable")


def can_report(booking: Booking, *, is_driver: bool) -> bool:
    if is_driver:
        return not booking.minor_passenger and booking.child_restraint_mode in (None, "not_needed")
    return (booking.child_restraint_mode == "driver"
            and booking.child_restraint_request_seats + booking.child_restraint_request_boosters > 0)


def enabled_for(booking: Booking, ride: Ride, *, is_driver: bool) -> bool:
    return (settings.rideshare_enabled and settings.rideshare_child_restraint_refusal_enabled
            and uses_v52_policy(ride) and can_report(booking, is_driver=is_driver))


def at_boarding(booking: Booking, ride: Ride) -> bool:
    return (ride.status == RideStatus.active and booking.status == BookingStatus.confirmed
            and booking.driver_phase == "arriving" and booking.arriving_at is not None
            and booking.arrival_verified and not pending(booking))


def require_refusal(
    session: Session,
    booking: Booking,
    ride: Ride,
    expected_meet_version: int | None,
    *,
    is_driver: bool,
) -> None:
    if not enabled_for(booking, ride, is_driver=is_driver):
        raise refusal_unavailable()
    if not at_boarding(booking, ride):
        raise arrival_required()
    if expected_meet_version != booking.meet_version:
        raise herr(409, "Условия отмены изменились.", "Кире алыу шарттары үҙгәрҙе.",
                   code="child_restraint_meeting_changed")
    check_direct_payment_allowed(session, booking.id)


def refusal_unavailable(status: int = 409):
    return herr(status, "Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел",
                code="child_restraint_refusal_unavailable")


def arrival_required():
    return herr(409, "Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел",
                code="child_restraint_arrival_required")


def stage_refusal(
    session: Session, booking: Booking, ride: Ride, now: datetime, *, is_driver: bool,
) -> Notification | None:
    """The caller owns the ride and booking locks for the cancellation."""
    existing = session.exec(select(Incident.id).where(
        Incident.booking_id == booking.id, Incident.type == INCIDENT_TYPE,
    )).first()
    if existing is not None:
        return None
    reporter_id, respondent_id = (ride.driver_id, booking.passenger_id) if is_driver else (booking.passenger_id, ride.driver_id)
    if is_driver:
        description = ("В условиях брони не указано детское устройство.\n"
                       "Бронь шарттарында балалар ултырғысы күрһәтелмәгән.")
    else:
        seats = booking.child_restraint_request_seats
        boosters = booking.child_restraint_request_boosters
        description = (f"По условиям брони водитель подтвердил кресла ({seats}) и бустеры ({boosters}).\n"
                       f"Бронь шарттары буйынса йөрөтөүсе ултырғыстарҙы ({seats}) һәм бустерҙарҙы ({boosters}) раҫлаған.")
    incident = Incident(
        booking_id=booking.id,
        reporter_id=reporter_id,
        respondent_id=respondent_id,
        type=INCIDENT_TYPE,
        reporter_role="driver" if is_driver else "passenger",
        status="awaiting_response",
        description=description,
        created_at=now,
        updated_at=now,
    )
    session.add(incident)
    session.flush()
    return stage_notification(
        session, respondent_id, "safety", "Открыт разбор", "Тикшереү асылды",
        "По одной из поездок или доставок открыт спор. Опиши свою версию — это важно.",
        "Сәфәрҙәрҙең йәки ебәреүҙәрҙең береһе буйынса бәхәс асылды. Үҙ версияңды яҙ — был мөһим.",
        ref_kind="incident", ref_id=incident.id,
    )
