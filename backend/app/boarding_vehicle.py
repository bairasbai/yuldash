"""Vehicle recorded at rideshare boarding for in-transit cancellation support."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, update
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from .config import settings
from .db import engine
from .logs import log
from .models import Booking, BookingStatus, DriverProfile
from .timeutil import utcnow
from .visibility import transit_cancel_car_open


def capture(session: Session, driver_id: int) -> dict[str, str] | None:
    profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).first()
    if profile is None:
        return None
    vehicle = {
        "make": profile.car_make or "",
        "model": profile.car_model or "",
        "color": profile.car_color or "",
        "plate": profile.car_plate or "",
    }
    return vehicle if any(vehicle.values()) else None


def after_cancellation(booking: Booking, now: datetime) -> dict[str, str]:
    if transit_cancel_car_open(booking, now):
        return booking.boarding_vehicle or {}
    return {}


def purge_expired(now: datetime | None = None) -> int:
    """Clear the recorded vehicle after the existing cancellation window."""
    since = (now or utcnow()) - timedelta(hours=settings.chat_after_trip_hours)
    onboard = and_(Booking.status == BookingStatus.onboard, Booking.onboard_at.is_not(None))
    cancellation_window = and_(
        Booking.status == BookingStatus.cancelled,
        Booking.onboard_at.is_not(None),
        Booking.cancelled_by.is_distinct_from(Booking.passenger_id),
        Booking.cancelled_at.is_not(None),
        Booking.cancelled_at >= since,
    )
    expired = (
        Booking.boarding_vehicle.is_not(None),
        ~or_(onboard, cancellation_window),
    )
    batch = select(Booking.id).where(*expired).order_by(Booking.id).limit(2000)
    with engine.begin() as connection:
        return connection.execute(
            update(Booking).where(Booking.id.in_(batch), *expired).values(boarding_vehicle=None)
        ).rowcount


async def _retention_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except TimeoutError:
            try:
                await asyncio.to_thread(purge_expired)
            except SQLAlchemyError as error:
                log.warning("Rideshare boarding vehicle cleanup failed (%s)", type(error).__name__)


@asynccontextmanager
async def retention():
    stop = asyncio.Event()
    worker = asyncio.create_task(_retention_loop(stop))
    try:
        yield
    finally:
        stop.set()
        await worker
