"""V5.2 timing rules for direct rideshare bookings."""

from datetime import datetime, time, timedelta, timezone

from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Ride, RideCategory
from .ride_stops import parse_stops
from .ride_timetable import boarding_minutes
from .workday import local_now

RIDE_ALREADY_DEPARTED = (
    409, "Рейс уже выехал. Водитель больше не подтверждает заявки.",
    "Рейс юлға сыҡҡан инде. Йөрөтөүсе бүтән заявкаларҙы раҫламай.",
)
WINDOW_CLOSED = (
    409, "Срок ручного подтверждения этой заявки уже истёк.",
    "Был заявканы ҡулдан раҫлау ваҡыты үткән инде.",
)
PICKUP_REQUIRED = (409, "Выбери место посадки для заявки.", "Заявка өсөн ултырыу урынын һайла.")
PICKUP_TIME_MISSING = (
    409, "Водитель ещё не указал время посадки на этой остановке.",
    "Йөрөтөүсе был туҡталышта ултырыу ваҡытын әле күрһәтмәгән.",
)
SEATS_TAKEN = (409, "Свободных мест для этой заявки уже нет.", "Был заявка өсөн буш урындар юҡ инде.")
MODE_CHANGED = (409, "Условия бронирования изменились. Проверь их и подтверди ещё раз.",
                "Бронләү шарттары үҙгәрҙе. Уларҙы тикшер ҙә тағы раҫла.")
FINAL_REFUSALS = {
    "booking_mode_changed": MODE_CHANGED,
    "manual_booking_ride_departed": RIDE_ALREADY_DEPARTED,
    "manual_booking_window_closed": WINDOW_CLOSED,
    "manual_booking_pickup_required": PICKUP_REQUIRED,
    "manual_booking_pickup_time_missing": PICKUP_TIME_MISSING,
    "manual_booking_seats_taken": SEATS_TAKEN,
}


def uses_v52_policy(ride: Ride) -> bool:
    return settings.rideshare_booking_policy_v52 and ride.category not in (RideCategory.parcel, RideCategory.cargo)


def traveler_count_enabled() -> bool:
    return (
        settings.rideshare_enabled
        and settings.rideshare_booking_policy_v52
        and settings.rideshare_booking_traveler_count_enabled
    )


def boarding_assistance_enabled() -> bool:
    return settings.rideshare_enabled and settings.rideshare_booking_policy_v52 and settings.rideshare_boarding_assistance_enabled


def boarding_assistance_visible(booking: Booking) -> bool:
    return booking.boarding_assistance and booking.status in (
        BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard,
    )


def needs_manual_confirmation(ride: Ride, now: datetime, *, passenger_needs_review: bool) -> bool:
    if passenger_needs_review or ride.women_only:
        return True
    local_departure = local_now(ride.depart_at)
    departure_clock = local_departure.time()
    if departure_clock < time(5) or departure_clock >= time(23):
        return True
    if departure_clock < time(8, 30):
        prior_evening = datetime.combine(local_departure.date() - timedelta(days=1), time(22))
        return local_now(now) >= prior_evening
    return False


def booking_mode(ride: Ride, now: datetime, *, passenger_needs_review: bool = False) -> str | None:
    if not uses_v52_policy(ride):
        return None
    return "manual" if needs_manual_confirmation(ride, now, passenger_needs_review=passenger_needs_review) else "instant"


def public_booking_timing(ride: Ride, now: datetime) -> dict:
    """Public route-only policy; request options remain private and are checked on POST."""
    if not uses_v52_policy(ride):
        return dict(requires_manual_confirmation=None, instant_booking_ends_at=None, booking_server_at=None)
    local_departure = local_now(ride.depart_at)
    boundary = None
    if time(5) <= local_departure.time() < time(8, 30):
        local_boundary = datetime.combine(local_departure.date() - timedelta(days=1), time(22))
        boundary = local_boundary - (local_now(now) - now)

    def wire(value: datetime | None) -> str | None:
        return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if value is not None else None

    return dict(requires_manual_confirmation=needs_manual_confirmation(ride, now, passenger_needs_review=False),
                instant_booking_ends_at=wire(boundary), booking_server_at=wire(now))


def mode_changed(ride: Ride, now: datetime, *, passenger_needs_review: bool = False):
    return herr(*MODE_CHANGED, code="booking_mode_changed",
                booking_mode=booking_mode(ride, now, passenger_needs_review=passenger_needs_review),
                **public_booking_timing(ride, now))


def require_unchanged_roadway_pin(booking: Booking) -> None:
    if booking.roadway_pin is not None:
        raise herr(409, "В этой брони уже согласованы безопасная точка, цена и время. Для новых условий нужна новая бронь.",
                   "Был брондә хәүефһеҙ нөктә, хаҡ һәм ваҡыт килешелгән. Яңы шарттар өсөн яңы бронь кәрәк.",
                   code="roadway_pin_booking_fixed")


def manual_request_deadline(ride: Ride, pickup_stop: str | None, now: datetime, entry=None, *,
                            agreed_pickup_at: datetime | None = None) -> datetime:
    if ride.actual_departed_at is not None:
        raise herr(*RIDE_ALREADY_DEPARTED, code="manual_booking_ride_departed")
    pickup_at = agreed_pickup_at
    if pickup_at is None:
        if pickup_stop is None:
            raise herr(*PICKUP_REQUIRED, code="manual_booking_pickup_required")
        pickup_at = ride.depart_at
        if pickup_stop:
            stops = parse_stops(ride, entry)
            offsets = boarding_minutes(ride, entry)
            if not offsets or pickup_stop not in stops:
                raise herr(*PICKUP_TIME_MISSING, code="manual_booking_pickup_time_missing")
            pickup_at += timedelta(minutes=offsets[stops.index(pickup_stop)])
    deadline = min(now + timedelta(hours=2), pickup_at - timedelta(minutes=10))
    if deadline <= now:
        raise herr(*WINDOW_CLOSED, code="manual_booking_window_closed")
    return deadline
