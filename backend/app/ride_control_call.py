"""V5.2 lateness window after the driver's confirmed attempt to call."""

from datetime import datetime, timedelta

from .config import settings
from .driver_pay_settings import passenger_ride
from .errors import herr
from .models import Booking, BookingStatus, Ride
from .ride_stops import parse_stops, pickup_of
from .ride_timetable import boarding_minutes


WAIT = timedelta(minutes=10)


def applies(ride: Ride, booking: Booking | None) -> bool:
    return (booking is not None and passenger_ride(ride)
            and (settings.rideshare_control_call_enabled or booking.control_call_at is not None))


def unresolved(booking: Booking) -> bool:
    return booking.status == BookingStatus.confirmed and booking.control_call_at is not None


def require_resolved(booking: Booking) -> None:
    if unresolved(booking):
        raise herr(409, "Сначала отметь посадку или неявку пассажира после окончания ожидания.",
                   "Тәүҙә ултырыуҙы йәки көтөү ваҡыты үткәс килмәүҙе билдәлә.",
                   code="control_call_unresolved")


def deadline(booking: Booking) -> datetime | None:
    return booking.control_call_at + WAIT if booking.control_call_at is not None else None


def planned_pickup(ride: Ride, booking: Booking, entry=None) -> datetime | None:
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


def reset(booking: Booking) -> dict:
    return {"control_call_at": None, "control_call_epoch": booking.control_call_epoch + 1}
