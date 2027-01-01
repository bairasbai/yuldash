"""Eligibility and existing commitments used when asking another driver to join a ride."""

from datetime import datetime

from sqlalchemy import or_
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from . import ride_seats, workday
from .errors import herr
from .models import Booking, DriverProfile, InstantOrder, InstantOrderStatus, ParcelDelivery, Ride, RideStatus, SafetyProfile, User
from .rideshare_codriver_models import RideCodriverInvitation
from .rideshare_participation import active_codriver_commitments, lock_personal_commitments
from .safety_logic import is_suspended, is_verified_female_driver
from .services import is_blocked
from .taxi_guest import guest_order_condition


def has_driver_clearance(user, profile, safety, women_only, now):
    return (user is not None and user.verified and bool(user.name.strip())
            and profile is not None and profile.docs_status == "verified"
            and (safety is None or not is_suspended(safety, now))
            and (not women_only or is_verified_female_driver(user, profile)))


def driver_can_invite(session: Session, ride: Ride, now: datetime) -> bool:
    owner = session.get(User, ride.driver_id)
    profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == ride.driver_id)).first()
    safety = session.exec(select(SafetyProfile).where(SafetyProfile.user_id == ride.driver_id)).first()
    return has_driver_clearance(owner, profile, safety, ride.women_only, now)


def crew_members_allowed(
    session: Session, ride: Ride, codriver_id: int, now: datetime, *,
    lock: bool = False, passenger_id: int | None = None,
) -> bool:
    drivers = {ride.driver_id, codriver_id}
    if len(drivers) != 2 or passenger_id in drivers:
        return False
    members = drivers if passenger_id is None else drivers | {passenger_id}
    if lock:
        for member in sorted(members):
            lock_personal_commitments(session, member)

    users_query = select(User).where(User.id.in_(members))
    profiles_query = select(DriverProfile).where(DriverProfile.user_id.in_(drivers)).order_by(DriverProfile.user_id)
    safety_query = select(SafetyProfile).where(SafetyProfile.user_id.in_(drivers)).order_by(SafetyProfile.user_id)
    try:
        if lock and session.get_bind().dialect.name == "postgresql":
            profiles_query = profiles_query.with_for_update(read=True, nowait=True)
            safety_query = safety_query.with_for_update(read=True, nowait=True)
        users = {row.id: row for row in session.exec(users_query.execution_options(populate_existing=True))}
        profiles = {row.user_id: row for row in session.exec(profiles_query.execution_options(populate_existing=True))}
        safety = {row.user_id: row for row in session.exec(safety_query.execution_options(populate_existing=True))}
    except OperationalError as error:
        sqlstate = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
        if sqlstate != "55P03":
            raise
        raise herr(503, "Не получилось проверить водителей. Попробуй ещё раз.",
                   "Йөрөтөүселәрҙе тикшереп булманы. Тағы бер тапҡыр һынап ҡара.",
                   code="codriver_schedule_retry") from None

    return (
        all(has_driver_clearance(users.get(uid), profiles.get(uid), safety.get(uid), ride.women_only, now)
            for uid in drivers)
        and not is_blocked(session, ride.driver_id, codriver_id)
        and (passenger_id is None or (passenger_id in users and not is_blocked(session, passenger_id, codriver_id)))
    )


def crew_has_unresolved_schedule(session: Session, ride: Ride, codriver_id: int, now: datetime) -> bool:
    """Live commitments without reliable handover or travel bounds cannot be combined."""
    users = (ride.driver_id, codriver_id)
    if any(workday.blocking_workday(session, user_id, now) is not None for user_id in users):
        return True
    queries = (
        select(Ride.id).where(Ride.id != ride.id, Ride.driver_id.in_(users), Ride.status == RideStatus.active),
        active_codriver_commitments().where(RideCodriverInvitation.ride_id != ride.id,
                                           RideCodriverInvitation.invitee_id.in_(users)),
        select(Booking.id).join(Ride, Ride.id == Booking.ride_id).where(
            Ride.status == RideStatus.active, Booking.passenger_id.in_(users), ride_seats.held_seat_condition(),
            or_(Booking.traveler_name.is_(None), Booking.traveler_name == ""),
        ),
        select(InstantOrder.id).where(or_(
            (InstantOrder.driver_id.in_(users) | (InstantOrder.passenger_id.in_(users) & ~guest_order_condition()))
            & InstantOrder.status.in_((InstantOrderStatus.accepted, InstantOrderStatus.arriving, InstantOrderStatus.onboard)),
            InstantOrder.current_offer_driver_id.in_(users) & (InstantOrder.status == InstantOrderStatus.offered)
            & or_(InstantOrder.offer_expires_at.is_(None), InstantOrder.offer_expires_at > now),
        )),
        select(ParcelDelivery.id).where(
            ParcelDelivery.courier_id.in_(users), ParcelDelivery.status.in_(("accepted", "in_transit", "returning")),
        ),
    )
    return any(session.exec(query.limit(1)).first() is not None for query in queries)
