"""Close overdue rides only after rechecking their bookings under consistent locks."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, and_, func, or_, select, update

from .models import Booking, BookingStatus, Ride, RideStatus


_BATCH_SIZE = 256
_COMPLETABLE_BOOKINGS = (BookingStatus.confirmed, BookingStatus.onboard)
_CANCELLABLE_BOOKINGS = (BookingStatus.pending, BookingStatus.confirmed)
_LIVE = (BookingStatus.pending, *_COMPLETABLE_BOOKINGS)


@dataclass(frozen=True)
class RideCloseoutBatch:
    last_ride_id: int
    done: int
    expired: list[tuple[int, int]]
    cancelled_bookings: list[tuple[int, int]]


def close_overdue_batch(
    connection: Connection, *, cutoff: datetime, now: datetime, after_id: int,
) -> RideCloseoutBatch | None:
    # SQLite ignores FOR UPDATE. Take the writer lock before reading candidates.
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    # A dispute can outlive the ride. Recheck it in both writes after acquiring the locks.
    outside_review = Booking.control_call_review_pending.is_(False)
    unclosed = select(Booking.id).where(
        Booking.ride_id == Ride.id, outside_review,
        or_(Booking.status.in_(_CANCELLABLE_BOOKINGS), and_(Ride.status == RideStatus.done, Booking.status == BookingStatus.onboard)),
    ).exists()
    ride_ids = connection.execute(select(Ride.id).where(
        Ride.id > after_id, Ride.depart_at < cutoff,
        or_(Ride.status == RideStatus.active, and_(Ride.status.in_((RideStatus.done, RideStatus.expired)), unclosed)),
    ).order_by(Ride.id).limit(_BATCH_SIZE).with_for_update()).scalars().all()
    if not ride_ids:
        return None

    # These are separate statements: PostgreSQL must see changes committed while the ride locks were held elsewhere.
    connection.execute(select(Booking.id).where(
        Booking.ride_id.in_(ride_ids), Booking.status.in_(_LIVE),
    ).order_by(Booking.id).with_for_update()).all()
    overdue = (Ride.id.in_(ride_ids), Ride.depart_at < cutoff)
    travelled = select(Booking.id).where(
        Booking.ride_id == Ride.id, Booking.status.in_(_COMPLETABLE_BOOKINGS),
    ).exists()
    done = connection.execute(update(Ride).where(
        *overdue, Ride.status == RideStatus.active, travelled,
    ).values(status=RideStatus.done)).rowcount
    expired = connection.execute(update(Ride).where(
        *overdue, Ride.status == RideStatus.active,
    ).values(status=RideStatus.expired).returning(Ride.id, Ride.driver_id)).all()

    closed_rides = select(Ride.id).where(*overdue, Ride.status.in_((RideStatus.done, RideStatus.expired)))
    completed_rides = select(Ride.id).where(*overdue, Ride.status == RideStatus.done)
    connection.execute(update(Booking).where(
        Booking.ride_id.in_(completed_rides), Booking.status.in_(_COMPLETABLE_BOOKINGS), outside_review,
    ).values(status=BookingStatus.done, boarding_vehicle=None))
    cancelled = connection.execute(update(Booking).where(
        Booking.ride_id.in_(closed_rides), Booking.status.in_(_CANCELLABLE_BOOKINGS), outside_review,
    ).values(
        status=BookingStatus.cancelled,
        cancelled_at=func.coalesce(Booking.cancelled_at, now),
        cancel_reason=func.coalesce(Booking.cancel_reason, "ride_closed"),
    ).returning(Booking.id, Booking.passenger_id)).all()
    return RideCloseoutBatch(
        last_ride_id=ride_ids[-1], done=done,
        expired=[(ride_id, driver_id) for ride_id, driver_id in expired],
        cancelled_bookings=[(booking_id, passenger_id) for booking_id, passenger_id in cancelled],
    )
