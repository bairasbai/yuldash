"""Inspect the known return rides for a passenger's local time window."""

from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import or_
from sqlmodel import Session, select

from .. import ride_booking_policy, ride_reschedule, ride_seats, ride_timetable, stop_search
from ..db import get_session
from ..errors import herr
from ..features import guard_rideshare
from ..geo import settlements_snapshot
from ..models import Booking, BookingStatus, Ride, RideCategory, RideStatus, User
from ..ride_stops import parse_stops
from ..rideshare_pilot_route import active_policy
from ..safety_logic import is_female
from ..security import current_user_optional
from ..timeutil import RIDE_PAST_GRACE_HOURS, client_dt_to_utc, local_date, utcnow
from ..visibility import visible_rides
from .rides import _with_passenger_conditions


router = APIRouter(tags=["rides"])
SCAN_LIMIT = 240
Place = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=stop_search.NAME_MAX)]
Clock = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]
Condition = Literal["child", "pets", "baggage", "ac", "nosmoke", "quiet", "women"]
Timing = Literal["fits", "late", "outside_window", "unknown"]
Status = Literal["confirmed", "pending", "available", "no_offer", "incomplete"]


class ReturnPlanIn(BaseModel):
    from_city: Place
    to_city: Place
    date: date
    earliest_time: Clock
    deadline: Clock
    pickup_stops: list[Place] = Field(default_factory=list, max_length=3)
    dropoff_stops: list[Place] = Field(default_factory=list, max_length=3)
    seats: int = Field(1, ge=1, le=8)
    verified_only: bool = False
    conditions: list[Condition] = Field(default_factory=list, max_length=7)


class ReturnTrip(BaseModel):
    ride_id: int
    booking_id: int | None = None
    pickup_stop: str
    dropoff_stop: str
    pickup_from_start: bool
    dropoff_at_end: bool
    pickup_at: datetime | None
    scheduled_dropoff_at: datetime | None
    timing: Timing


class ReturnPlanOut(BaseModel):
    status: Status
    partial: bool = False
    trip: ReturnTrip | None = None


def _utc_at(day: date, clock: str) -> datetime:
    return client_dt_to_utc(datetime.combine(day, time.fromisoformat(clock)))


def _window(body: ReturnPlanIn, now: datetime) -> tuple[datetime, datetime]:
    if body.date < local_date(now) or body.earliest_time >= body.deadline:
        raise herr(400, "Проверь дату и время возвращения.", "Ҡайтыу көнөн һәм ваҡытын тикшер.", code="return_window")
    start = max(_utc_at(body.date, body.earliest_time), now)
    end = _utc_at(body.date, body.deadline)
    if end <= start:
        raise herr(400, "Время возвращения уже прошло.", "Ҡайтыу ваҡыты үтеп китте.", code="return_window")
    return start, end


def _places(body: ReturnPlanIn, entry: dict) -> tuple[list[str], list[str]]:
    pickups = [body.from_city, *body.pickup_stops]
    drops = [body.to_city, *body.dropoff_stops]
    if (
        stop_search.exact_place(body.from_city, [body.to_city], entry)
        or not all(stop_search.stop_searchable(p, entry) and stop_search.exact_place(p, [p], entry)
                   for p in (*pickups, *drops))
    ):
        raise herr(400, "Уточни названия остановок и район, если есть тёзки.",
                   "Туҡталыштарҙың исемен һәм бер исемле булһа, районын аныҡла.", code="return_stops")
    return pickups, drops


def _clock_at(position: int, stops: tuple, offsets: list[int], departure: datetime) -> datetime | None:
    if position < 0:
        return departure
    if position == len(stops) or not offsets:
        # The published timetable covers boarding stops. The final stop has no published arrival time.
        return None
    return departure + timedelta(minutes=offsets[position])


def _trip(ride_id: int, points: tuple, pickup: int, drop: int, boarding: datetime | None,
          arrival: datetime | None, start: datetime, end: datetime, booking_id: int | None = None) -> ReturnTrip:
    if boarding is not None and not start <= boarding < end:
        timing = "outside_window"
    elif arrival is not None and arrival > end:
        timing = "late"
    elif boarding is None or arrival is None:
        timing = "unknown"
    else:
        timing = "fits"
    return ReturnTrip(
        ride_id=ride_id, booking_id=booking_id, pickup_stop=points[pickup + 1], dropoff_stop=points[drop + 1],
        pickup_from_start=pickup == -1, dropoff_at_end=drop == len(points) - 2,
        pickup_at=boarding.replace(tzinfo=timezone.utc) if boarding is not None else None,
        scheduled_dropoff_at=arrival.replace(tzinfo=timezone.utc) if arrival is not None else None,
        timing=timing,
    )


def _booking_position(stop: str | None, stops: tuple, endpoint: int) -> int | None:
    if stop == "" or (stop is None and not stops):
        return endpoint
    return stops.index(stop) if stop in stops else None


def _owned_plan(session: Session, user: User, body: ReturnPlanIn, pickup_names: list[str], drop_names: list[str],
                entry: dict, start: datetime, end: datetime, now: datetime) -> ReturnPlanOut | None:
    day_start = _utc_at(body.date, "00:00")
    grace = timedelta(hours=RIDE_PAST_GRACE_HOURS)
    query = select(Booking, Ride).join(Ride, Ride.id == Booking.ride_id).where(
        Booking.passenger_id == user.id, Booking.seats >= body.seats,
        Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed)),
        Ride.status == RideStatus.active, Ride.category.not_in((RideCategory.parcel, RideCategory.cargo)),
        or_(Ride.depart_at.between(day_start - grace, day_start + timedelta(days=1)),
            Booking.schedule_agreed_depart_at.between(day_start - grace, day_start + timedelta(days=1))),
    )
    results = []
    for booking, ride in session.exec(query):
        if booking.status == BookingStatus.pending and booking.manual_request_expires_at is not None and booking.manual_request_expires_at <= now:
            continue
        stops = tuple(parse_stops(ride, entry))
        pickup = _booking_position(booking.pickup_stop, stops, -1)
        drop = _booking_position(booking.dropoff_stop, stops, len(stops))
        if pickup is None or drop is None or pickup >= drop:
            continue
        points = (ride.from_city, *stops, ride.to_city)
        if not (stop_search.exact_place(points[pickup + 1], pickup_names, entry)
                and stop_search.exact_place(points[drop + 1], drop_names, entry)):
            continue
        changing = ride_reschedule.pending(booking)
        departure = booking.schedule_agreed_depart_at if changing else ride.depart_at
        offsets = ride_timetable.boarding_minutes(ride, entry)
        if changing:
            boarding = booking.schedule_agreed_pickup_at or (departure if pickup == -1 else None)
            arrival = None
        else:
            boarding = _clock_at(pickup, stops, offsets, departure)
            arrival = _clock_at(drop, stops, offsets, departure)
        if local_date(boarding or arrival or departure) != body.date:
            continue
        trip = _trip(ride.id, points, pickup, drop, boarding, arrival, start, end, booking.id)
        status = "pending" if changing or booking.status == BookingStatus.pending else "confirmed"
        results.append(ReturnPlanOut(status=status, partial=trip.timing == "unknown", trip=trip))
    return max(results, key=lambda row: (
        row.trip.timing == "fits", row.status == "confirmed",
        row.trip.pickup_at or datetime.min.replace(tzinfo=timezone.utc), row.trip.ride_id,
    ), default=None)


def _public_candidates(session: Session, user: User | None, body: ReturnPlanIn, end: datetime, now: datetime):
    day_start = _utc_at(body.date, "00:00")
    query = select(Ride).where(
        Ride.status == RideStatus.active, Ride.boarding_closed.is_(False), Ride.actual_departed_at.is_(None),
        Ride.category.not_in((RideCategory.parcel, RideCategory.cargo)),
        Ride.depart_at >= max(now, day_start) - timedelta(hours=RIDE_PAST_GRACE_HOURS), Ride.depart_at < end,
        ride_seats.any_free_sql(body.seats),
    )
    if user is not None:
        own = select(Booking.ride_id).where(
            Booking.passenger_id == user.id,
            Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard)),
        )
        query = query.where(Ride.driver_id != user.id, Ride.id.not_in(own))
    if user is None or not is_female(user):
        query = query.where(Ride.women_only.is_(False))
    if body.verified_only:
        query = query.where(Ride.driver_id.in_(select(User.id).where(User.verified.is_(True))))
    query = _with_passenger_conditions(query, session, ",".join(body.conditions))
    return session.exec(query.order_by(Ride.depart_at.desc(), Ride.id.desc()).limit(SCAN_LIMIT + 1)).all()


def _segments(ride: Ride, fit: stop_search.Fit, seats: int, start: datetime, end: datetime, now: datetime, entry: dict):
    points = (ride.from_city, *fit.stops, ride.to_city)
    offsets = ride_timetable.boarding_minutes(ride, entry)
    for pickup in fit.exact_pickups:
        boarding = _clock_at(pickup, fit.stops, offsets, ride.depart_at)
        if boarding is not None and not start <= boarding < end:
            continue
        if boarding is not None and ride_booking_policy.uses_v52_policy(ride) and ride_booking_policy.needs_manual_confirmation(
            ride, now, passenger_needs_review=False,
        ):
            try:
                ride_booking_policy.manual_request_deadline(ride, "" if pickup == -1 else fit.stops[pickup], now, entry)
            except HTTPException:
                continue
        for drop in fit.exact_drops:
            if drop <= pickup or ride_seats.free_on(ride, (pickup + 1, drop + 1), len(points) - 1) < seats:
                continue
            arrival = _clock_at(drop, fit.stops, offsets, ride.depart_at)
            candidate = _trip(ride.id, points, pickup, drop, boarding, arrival, start, end)
            if candidate.timing in ("fits", "unknown"):
                yield candidate


@router.post("/rides/return-plan", response_model=ReturnPlanOut)
def return_plan(
    body: ReturnPlanIn,
    response: Response,
    user: User | None = Depends(current_user_optional),
    session: Session = Depends(get_session),
) -> ReturnPlanOut:
    response.headers["Cache-Control"] = "no-store"
    guard_rideshare()
    now = utcnow()
    start, end = _window(body, now)
    entry = stop_search.request_snapshot(settlements_snapshot(session))
    pickups, drops = _places(body, entry)
    if user is not None:
        existing = _owned_plan(session, user, body, pickups, drops, entry, start, end, now)
        if existing is not None:
            return existing
    rows = _public_candidates(session, user, body, end, now)
    pilot = active_policy(entry)
    options = [
        trip for ride in visible_rides(rows[:SCAN_LIMIT], user, session, women_only="women" in body.conditions)
        if pilot is None or pilot.allows_route(ride)
        if (fit := stop_search.route_fit(ride, pickups, drops, entry, strict=True)).ok
        for trip in _segments(ride, fit, body.seats, start, end, now, entry)
    ]
    found = max(options, key=lambda trip: (
        trip.timing == "fits", trip.pickup_at or datetime.min.replace(tzinfo=timezone.utc), trip.ride_id,
    ), default=None)
    partial = len(rows) > SCAN_LIMIT or any(trip.timing == "unknown" for trip in options)
    if found is not None and found.timing == "fits":
        return ReturnPlanOut(status="available", partial=partial, trip=found)
    return ReturnPlanOut(status="incomplete" if partial else "no_offer", partial=partial, trip=found)
