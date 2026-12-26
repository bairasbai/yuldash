"""Read-only alternatives based on the booking as it was before the cancellation."""

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from . import ride_booking_policy, ride_reschedule, ride_seats, ride_timetable, stop_search
from .config import settings
from .driver_pay_settings import passenger_ride
from .errors import herr
from .geo import settlements_snapshot, snapshot_cached
from .models import Booking, BookingStatus, Ride, RideCategory, RideStatus, User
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
               now: datetime) -> Candidate | None:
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
    needs_review = segment.large_baggage or segment.minor or segment.for_other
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
        and (candidate := _candidate(ride, segment, start, end, entry, now)) is not None
    ]
    return sorted(choices, key=lambda row: (row.pickup_at, row.ride_id))[:MAX_RESULTS]


def search(session: Session, booking_id: int, user: User, now: datetime) -> ReplacementOut:
    booking = session.exec(select(Booking).where(Booking.id == booking_id, Booking.passenger_id == user.id)).first()
    if booking is None:
        raise herr(404, "Бронь не найдена.", "Бронь табылманы.")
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
