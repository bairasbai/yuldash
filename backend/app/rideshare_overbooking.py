"""Rideshare overbooking reports and the seven-day passenger feed rule."""

from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import and_, case, func
from sqlmodel import Session, select

from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Incident, Ride, RideCategory


INCIDENT_TYPE = "rideshare_overbooking"
RANK_PERIOD = timedelta(days=7)


def reportable_booking(booking: Booking, ride: Ride) -> bool:
    confirmed = booking.status in (BookingStatus.confirmed, BookingStatus.onboard, BookingStatus.done) or (
        booking.status == BookingStatus.cancelled and booking.confirmed_at is not None
    )
    return ride.category != RideCategory.parcel and confirmed


def require_booked_passenger(booking: Booking, ride: Ride, passenger_id: int, driver_id: int) -> None:
    if booking.passenger_id != passenger_id or ride.driver_id != driver_id or not reportable_booking(booking, ride):
        raise herr(403, "О месте может сообщить пассажир подтверждённой брони Попутки.",
                   "Урын тураһында Попуткала раҫланған броны булған юлсы хәбәр итә ала.")


RESPONSIBLE = ("respondent", "both")
DISMISSED = ("dismissed", "mutual_resolved")


def confirmed_fault(incident: Incident) -> bool:
    recorded = incident.overbooking_rank_at is not None and incident.overbooking_rank_ride_id is not None
    moderated = incident.resolved_by is not None and incident.reporter_role == "passenger"
    return (incident.type == INCIDENT_TYPE and incident.respondent_id is not None
            and (recorded or moderated)
            and incident.fault in RESPONSIBLE and incident.resolution not in DISMISSED)


def record_verdict(session: Session, incident: Incident, now: datetime) -> None:
    # Keep the original start and grouping after appeals, including overturned decisions.
    # An upheld duplicate for the same ride cannot restart the window.
    if (not settings.rideshare_overbooking_rank_enabled or incident.overbooking_rank_at is not None
        or incident.booking_id is None or not confirmed_fault(incident)):
        return
    ride_id = session.exec(
        select(Booking.ride_id).join(Ride, Ride.id == Booking.ride_id)
        .where(Booking.id == incident.booking_id, Ride.driver_id == incident.respondent_id,
               Ride.category != RideCategory.parcel)
    ).first()
    if ride_id is not None:
        incident.overbooking_rank_at = now
        incident.overbooking_rank_ride_id = ride_id


def active_penalties(session: Session, now: datetime, *, driver_id: int | None = None) -> dict[int, datetime]:
    if not settings.rideshare_overbooking_rank_enabled:
        return {}
    first = func.min(Incident.overbooking_rank_at).label("rank_start")
    upheld = and_(Incident.fault.in_(RESPONSIBLE), Incident.resolution.notin_(DISMISSED))
    rides = select(Incident.respondent_id.label("driver"), first).where(
        Incident.type == INCIDENT_TYPE, Incident.overbooking_rank_at.is_not(None),
        Incident.overbooking_rank_ride_id.is_not(None), Incident.respondent_id.is_not(None),
    )
    if driver_id is not None:
        rides = rides.where(Incident.respondent_id == driver_id)
    active = rides.group_by(Incident.respondent_id, Incident.overbooking_rank_ride_id).having(
        first > now - RANK_PERIOD,
        func.sum(case((upheld, 1), else_=0)) > 0,
    ).subquery()
    rows = session.exec(select(active.c.driver, func.max(active.c.rank_start)).group_by(active.c.driver)).all()
    return {driver: started + RANK_PERIOD for driver, started in rows}


def passenger_order(base: tuple, penalized: dict[int, datetime]) -> tuple:
    if not penalized:
        return (*base, Ride.id) if settings.rideshare_overbooking_rank_enabled else base
    boost, departure = base
    penalty = case((and_(Ride.category != RideCategory.parcel, Ride.driver_id.in_(tuple(penalized))), 1), else_=0)
    return boost, penalty, departure, Ride.id


def feed_cache_key(base: str, penalized: dict[int, datetime]) -> str:
    if not settings.rideshare_overbooking_rank_enabled:
        return base
    snapshot = ",".join(str(driver) for driver in sorted(penalized))
    return f"{base}:overbooking:{sha256(snapshot.encode()).hexdigest()}"
