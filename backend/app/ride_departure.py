"""Lock the booking rows needed to record a rideshare departure."""

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import and_, or_
from sqlmodel import Session, select

from . import ride_control_call, ride_timetable, rideshare_detour_snapshot
from .rideshare_detour_contribution_freeze import freeze_group_contribution_under_ride_lock
from .rideshare_detour_departure_preparation import (
    departure_preparation_enabled, require_early_departure_choice_under_ride_lock,
)
from .config import Settings
from .models import Booking, BookingStatus, Ride
from .ride_stops import pickup_of


def prepare_departure_under_ride_lock(
    session: Session, ride: Ride, *, clock: Callable[[], datetime], config: Settings,
) -> tuple[datetime, list[Booking]]:
    capture = config.rideshare_enabled and config.rideshare_detour_early_departure_snapshot_enabled
    control_call = or_(Booking.control_call_at.is_not(None), Booking.control_call_review_pending.is_(True))
    needs_detours = capture or departure_preparation_enabled(session, config)
    confirmed = or_(control_call, Booking.route_detour.is_(True)) if needs_detours else control_call
    bookings = session.exec(select(Booking).where(
        Booking.ride_id == ride.id,
        or_(Booking.status == BookingStatus.pending, and_(Booking.status == BookingStatus.confirmed, confirmed)),
    ).order_by(Booking.id).with_for_update().execution_options(populate_existing=True)).all()

    pending = []
    detours = []
    for booking in bookings:
        if booking.status == BookingStatus.pending:
            pending.append(booking)
            continue
        if (not booking.control_call_review_continued and not ride_timetable.roadway_has_pin(booking, "pickup")
                and pickup_of(ride, booking).kind == "start"):
            ride_control_call.require_resolved(booking)
        if needs_detours and booking.route_detour:
            detours.append(booking)

    if detours:
        require_early_departure_choice_under_ride_lock(session, ride, config=config, locked_detours=detours)
    if not capture:
        return clock(), pending

    observed_at = None

    def observe_departure() -> datetime:
        nonlocal observed_at
        observed_at = clock()
        return observed_at

    snapshot = rideshare_detour_snapshot.seal_detour_snapshot_under_ride_lock(
        session, ride, clock=observe_departure, reason="early_departure", config=config, locked_detours=detours,
    )
    if snapshot is not None:
        freeze_group_contribution_under_ride_lock(session, snapshot, config=config)
    return observed_at if observed_at is not None else clock(), pending
