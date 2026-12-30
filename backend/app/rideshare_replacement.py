"""Alternatives based on the booking before cancellation and its linked support ticket."""

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from . import ride_booking_policy, ride_reschedule, ride_seats, ride_timetable, stop_search
from .config import settings
from .driver_pay_settings import passenger_ride
from .errors import herr
from .geo import settlements_snapshot, snapshot_cached
from .models import Booking, BookingStatus, Ride, RideCategory, RideStatus, SupportMessage, SupportTicket, User
from .ride_stops import parse_stops
from .safety_logic import is_female
from .timeutil import RIDE_PAST_GRACE_HOURS, local_date, local_day_bounds_utc
from .visibility import visible_rides
from .rideshare_pilot_route import active_policy


LATE_WINDOW = timedelta(hours=3)
MAX_RESULTS = 5


class OriginalSegment(BaseModel):
    from_city: str | None
    to_city: str | None
    pickup_at: datetime | None
    seats: int
    category: RideCategory
    women_only: bool
    front_seat: bool
    large_baggage: bool
    for_other: bool
    minor: bool
    same_day_as: date | None = None


class Candidate(BaseModel):
    ride_id: int
    from_city: str
    to_city: str
    pickup_at: datetime
    pickup_stop: str
    dropoff_stop: str


class ReplacementOut(BaseModel):
    state: Literal["unavailable", "unknown_pickup", "ready"]
    seats: int
    items: list[Candidate]
    support_ticket_id: int | None = None
    can_create_support_ticket: bool = False


class ReplacementSupportOut(BaseModel):
    ticket_id: int


def agreed_pickup(ride: Ride, booking: Booking, entry: dict) -> datetime | None:
    roadway_pickup_at = ride_timetable.roadway_pickup_at(booking)
    if roadway_pickup_at is not None:
        return roadway_pickup_at
    if ride_reschedule.pending(booking):
        # Старые предложения могли сохранить только согласованный выезд. Не переносим на него
        # новые промежуточные времена, которых пассажир ещё не видел.
        if booking.schedule_agreed_pickup_at is not None:
            return booking.schedule_agreed_pickup_at
        return ride_timetable.confirmed_pickup_time(ride, booking.schedule_agreed_depart_at, booking.pickup_stop, [], entry)
    return ride_timetable.confirmed_pickup_time(
        ride, ride.depart_at, booking.pickup_stop, ride_timetable.boarding_minutes(ride, entry), entry,
    )


def _original_point(endpoint: str, stop: str | None, stops: list[str], entry: dict) -> str | None:
    if stop == "" or (stop is None and not stops):
        stop = endpoint
    elif stop not in stops:
        return None
    return stop if stop and stop_search.exact_place(stop, [stop], entry) else None


def capture(booking: Booking, ride: Ride, now: datetime, *, same_day_only: bool = False) -> str | None:
    """Call under Ride → Booking locks, before writing the cancellation."""
    if not settings.rideshare_replacement_enabled or booking.status != BookingStatus.confirmed or not passenger_ride(ride):
        return None
    entry = snapshot_cached()
    pickup_at = agreed_pickup(ride, booking, entry)
    if same_day_only and pickup_at is not None:
        if pickup_at < now:
            return None
    else:
        if pickup_at is not None and not timedelta() <= pickup_at - now <= LATE_WINDOW:
            return None
        if pickup_at is None and ride.depart_at is not None and ride.depart_at > now + LATE_WINDOW and not ride_reschedule.pending(booking):
            return None
    stops = parse_stops(ride, entry)
    return OriginalSegment(
        from_city=(None if booking.route_detour or ride_timetable.roadway_has_pin(booking, "pickup") else
                   _original_point(ride.from_city, booking.pickup_stop, stops, entry)),
        to_city=(None if ride_timetable.roadway_has_pin(booking, "dropoff") else
                 _original_point(ride.to_city, booking.dropoff_stop, stops, entry)),
        pickup_at=pickup_at, seats=booking.seats, category=ride.category, women_only=ride.women_only,
        front_seat=booking.front_seat, large_baggage=booking.large_baggage,
        for_other=bool(booking.traveler_name), minor=booking.minor_passenger,
        same_day_as=local_date(pickup_at) if same_day_only else None,
    ).model_dump_json()


def _candidate(ride: Ride, segment: OriginalSegment, start: list[str], end: list[str], entry: dict,
               now: datetime, *, needs_review: bool) -> Candidate | None:
    fit = stop_search.route_fit(ride, start, end, entry, strict=True)
    span = stop_search.matched_span(fit)
    if span is None:
        return None
    left, right, count = span
    if ride_seats.free_on(ride, (left, right), count) < segment.seats:
        return None
    pickup_stop = fit.matched_stop or ""
    pickup_at = ride_timetable.confirmed_pickup_time(
        ride, ride.depart_at, pickup_stop, ride_timetable.boarding_minutes(ride, entry), entry,
    )
    if pickup_at is None or pickup_at <= now:
        return None
    if segment.same_day_as is not None and local_date(pickup_at) != segment.same_day_as:
        return None
    if ride_booking_policy.uses_v52_policy(ride) and ride_booking_policy.needs_manual_confirmation(
        ride, now, passenger_needs_review=needs_review,
    ):
        # Срок подтверждения наступает за 10 минут до посадки. Для поиска используем тот же расчёт.
        try:
            ride_booking_policy.manual_request_deadline(ride, pickup_stop, now, entry)
        except HTTPException:
            return None
    return Candidate(
        ride_id=ride.id, from_city=fit.matched_stop or ride.from_city,
        to_city=fit.matched_dropoff_stop or ride.to_city, pickup_at=pickup_at.replace(tzinfo=timezone.utc),
        pickup_stop=pickup_stop, dropoff_stop=fit.matched_dropoff_stop or "",
    )


def _alternatives(session: Session, booking: Booking, segment: OriginalSegment, user: User,
                  now: datetime) -> list[Candidate]:
    if booking.boarding_assistance and not ride_booking_policy.boarding_assistance_enabled():
        return []
    needs_review = booking.boarding_assistance or segment.large_baggage or segment.minor or segment.for_other
    entry = stop_search.request_snapshot(settlements_snapshot(session))
    start = stop_search.variants(session, segment.from_city, entry)
    end = stop_search.variants(session, segment.to_city, entry)
    already_booked = select(Booking.ride_id).where(
        Booking.passenger_id == user.id, Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard)),
    )
    # SQL narrows availability. The route matcher normalizes Cyrillic and aliases in Python;
    # a text comparison in the database could discard a matching route before that step.
    query = select(Ride).options(load_only(
        Ride.id, Ride.driver_id, Ride.from_city, Ride.to_city, Ride.waypoints, Ride.depart_at,
        Ride.actual_departed_at, Ride.stop_boarding_minutes_json, Ride.category, Ride.women_only,
        Ride.only_trusted, Ride.leg_free, Ride.seats_left, raiseload=True,
    )).where(
        Ride.status == RideStatus.active, Ride.boarding_closed.is_(False),
        Ride.depart_at >= now - timedelta(hours=RIDE_PAST_GRACE_HOURS),
        Ride.id != booking.ride_id, Ride.driver_id != user.id, Ride.id.not_in(already_booked),
        Ride.category.not_in((RideCategory.parcel, RideCategory.cargo)), ride_seats.any_free_sql(segment.seats),
    )
    if segment.same_day_as is not None:
        first, last = local_day_bounds_utc(segment.same_day_as)
        if now >= last:
            return []
        query = query.where(Ride.depart_at >= first - timedelta(hours=RIDE_PAST_GRACE_HOURS), Ride.depart_at < last)
    if segment.category == RideCategory.hospital:
        query = query.where(Ride.category == RideCategory.hospital)
    if segment.women_only:
        query = query.where(Ride.women_only.is_(True))
    if segment.for_other or not is_female(user):
        query = query.where(Ride.women_only.is_(False))
    if segment.minor:
        query = query.where(Ride.no_minors.is_(False))
    if segment.large_baggage:
        query = query.where(Ride.baggage.is_(True))
    if segment.front_seat:
        occupied = select(Booking.ride_id).where(Booking.front_seat.is_(True), ride_seats.held_seat_condition())
        query = query.where(Ride.front_seat_available.is_(True), Ride.id.not_in(occupied))
    pilot = active_policy(entry)
    choices = [
        candidate for ride in visible_rides(session.exec(query).all(), user, session)
        if (pilot is None or pilot.allows_route(ride))
        and (candidate := _candidate(ride, segment, start, end, entry, now, needs_review=needs_review)) is not None
    ]
    return sorted(choices, key=lambda row: (row.pickup_at, row.ride_id))[:MAX_RESULTS]


def _owned_booking(session: Session, booking_id: int, user_id: int, *, lock: bool = False) -> Booking:
    query = select(Booking).where(Booking.id == booking_id, Booking.passenger_id == user_id)
    if lock:
        query = query.with_for_update()
    booking = session.exec(query).one_or_none()
    if booking is None:
        raise herr(404, "Бронь не найдена.", "Бронь табылманы.")
    return booking


def _search_for_booking(session: Session, booking: Booking, user: User, now: datetime) -> ReplacementOut:
    if (not settings.rideshare_enabled or not settings.rideshare_replacement_enabled
            or booking.status != BookingStatus.cancelled or not booking.replacement_snapshot_json):
        return ReplacementOut(state="unavailable", seats=0, items=[])
    try:
        segment = OriginalSegment.model_validate_json(booking.replacement_snapshot_json)
    except ValidationError:
        return ReplacementOut(state="unknown_pickup", seats=booking.seats, items=[])
    if segment.pickup_at is None or segment.from_city is None or segment.to_city is None:
        return ReplacementOut(state="unknown_pickup", seats=segment.seats, items=[])
    return ReplacementOut(state="ready", seats=segment.seats, items=_alternatives(session, booking, segment, user, now))


def _support_enabled() -> bool:
    return (settings.rideshare_enabled and settings.rideshare_replacement_enabled
            and settings.rideshare_replacement_support_enabled)


def _support_ticket_id(session: Session, booking_id: int, user_id: int) -> int | None:
    return session.exec(select(SupportTicket.id).where(
        SupportTicket.replacement_booking_id == booking_id, SupportTicket.user_id == user_id,
    )).one_or_none()


def _can_create_support(result: ReplacementOut) -> bool:
    return result.state == "unknown_pickup" or (result.state == "ready" and not result.items)


def search(session: Session, booking_id: int, user: User, now: datetime) -> ReplacementOut:
    booking = _owned_booking(session, booking_id, user.id)
    result = _search_for_booking(session, booking, user, now)
    if _support_enabled():
        ticket_id = _support_ticket_id(session, booking_id, user.id) if booking.status == BookingStatus.cancelled else None
        if ticket_id is not None:
            result.support_ticket_id = ticket_id
        result.can_create_support_ticket = ticket_id is None and _can_create_support(result)
    return result


def _support_unavailable() -> HTTPException:
    return herr(409, "Обращение по замене сейчас недоступно. Обнови список поездок.",
                "Алмаш буйынса мөрәжәғәт әлегә мөмкин түгел. Сәфәрҙәр исемлеген яңырт.",
                code="replacement_support_unavailable")


def _is_duplicate_ticket(error: IntegrityError) -> bool:
    original = error.orig
    sqlstate = getattr(original, "pgcode", None) or getattr(original, "sqlstate", None)
    if sqlstate == "23505":
        return getattr(getattr(original, "diag", None), "constraint_name", None) == "uq_supportticket_replacement_booking_id"
    return (getattr(original, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"
            and str(original) == "UNIQUE constraint failed: supportticket.replacement_booking_id")


def create_support_ticket(session: Session, booking_id: int, user: User, now: datetime) -> int:
    # Authentication holds the user lock (SQLite writer lock), including against account deletion.
    user_id = user.id
    booking = _owned_booking(session, booking_id, user_id, lock=True)
    if not _support_enabled() or booking.status != BookingStatus.cancelled:
        raise _support_unavailable()
    ticket_id = _support_ticket_id(session, booking_id, user_id)
    if ticket_id is not None:
        return ticket_id
    if not _can_create_support(_search_for_booking(session, booking, user, now)):
        raise _support_unavailable()

    if user.language == "ba":
        subject = "Сәфәргә алмаш табыу"
        body = "Бронымды ғәмәлдән сығарҙылар, ә ҡушымта алмаш рейс тәҡдим итмәне. Рейс эҙләүҙә ярҙам кәрәк."
    else:
        subject = "Помощь с заменой поездки"
        body = "Мою бронь отменили, а приложение не предложило замену. Нужна помощь с поиском рейса."
    ticket = SupportTicket(user_id=user_id, replacement_booking_id=booking_id, subject=subject)
    session.add(ticket)
    try:
        session.flush()
    except IntegrityError as error:
        if not _is_duplicate_ticket(error):
            raise
        session.rollback()
        _owned_booking(session, booking_id, user_id)
        ticket_id = _support_ticket_id(session, booking_id, user_id)
        if ticket_id is None:
            raise
        return ticket_id

    ticket_id = ticket.id
    session.add(SupportMessage(ticket_id=ticket_id, body=body))
    session.commit()
    return ticket_id
