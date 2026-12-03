"""Detour consent bound to the booking's existing private meeting points."""

import json
from typing import Literal

from . import ride_booking_policy, ride_stops
from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Ride, RideStatus
from .timeutil import utcnow


EmergencyCause = Literal["accident", "breakdown", "impassable_road"]


def enabled(booking: Booking, ride: Ride) -> bool:
    return (settings.rideshare_detour_agreement_enabled and booking.route_detour
            and ride_booking_policy.uses_v52_policy(ride))


def require_open(booking: Booking, ride: Ride) -> None:
    if not enabled(booking, ride):
        raise herr(404, "Согласование заезда недоступно", "Өҫтәмә инеүҙе килешеү мөмкин түгел",
                   code="detour_unavailable")
    if ride.status != RideStatus.active or ride.actual_departed_at is not None:
        raise herr(409, "После выезда условия заезда не меняются",
                   "Юлға сыҡҡас, өҫтәмә инеү шарттары үҙгәрмәй", code="detour_departed")


def fallback_options(booking: Booking, ride: Ride) -> dict[str, str]:
    """Only the booked pickup/dropoff can be a fallback in the first phase."""
    stops = ride_stops.parse_stops(ride)
    result = {}
    for kind, stop, end in (("pickup", booking.pickup_stop, ride.from_city),
                            ("dropoff", booking.dropoff_stop, ride.to_city)):
        if stop in stops:
            result[kind] = stop
        elif stop == "" or (stop is None and not ride_stops.ride_has_stops_raw(ride)):
            result[kind] = end
    return result


def require_fallback(booking: Booking, ride: Ride, kind: str, choice: str, point) -> str:
    require_open(booking, ride)
    if booking.status not in (BookingStatus.confirmed, BookingStatus.onboard):
        raise herr(409, "Сначала нужна подтверждённая бронь", "Тәүҙә раҫланған бронь кәрәк",
                   code="detour_booking_unconfirmed")
    fallback = fallback_options(booking, ride).get(kind)
    if not fallback or choice != fallback:
        raise herr(409, "Проверь запасную остановку по этой брони",
                   "Был брондәге запас туҡталышты тикшер", code="detour_fallback_changed")
    if point is None or point[0] is None or point[1] is None:
        raise herr(400, "Поставь точку заезда на карте", "Картала өҫтәмә инеү урынын күрһәт",
                   code="detour_point_required")
    return fallback


def agreements(booking: Booking) -> dict:
    return json.loads(booking.detour_agreements_json) if booking.detour_agreements_json else {}


def approved_terms(booking: Booking, kind: str, proposal: dict, base_version: int) -> str:
    terms = agreements(booking)
    terms[kind] = {
        "proposal_id": proposal["proposal_id"],
        "proposal_version": base_version,
        "fallback": proposal["detour_fallback"],
        "confirmed_at": utcnow().isoformat(),
    }
    return json.dumps(terms, ensure_ascii=False, sort_keys=True)


def protected_after_departure(booking: Booking, ride: Ride, *, kind: str | None = None) -> bool:
    if ride.actual_departed_at is None or booking.status not in (BookingStatus.confirmed, BookingStatus.onboard):
        return False
    terms = agreements(booking)
    return bool(terms) if kind is None else kind in terms


def require_emergency_driver(driver: bool) -> None:
    if not driver:
        raise herr(403, "Причину аварийной отмены указывает водитель рейса.",
                   "Ғәҙәттән тыш кире алыуҙың сәбәбен рейс йөрөтөүсеһе күрһәтә.",
                   code="detour_emergency_driver_required")


def cancellation_reason(protected: bool, cause: EmergencyCause | None) -> str | None:
    if protected and cause is None:
        raise herr(409, "Рейс выехал, заезд согласован. При аварии или непроезде выбери аварийную отмену.",
                   "Рейс юлға сыҡты, өҫтәмә инеү килешелгән. Авария булһа йәки юлдан үтеп булмаһа, ғәҙәттән тыш кире алыуҙы һайла.",
                   code="detour_emergency_required")
    if cause is not None:
        if not protected:
            raise herr(409, "Аварийная отмена заезда недоступна. Проверь условия брони.",
                       "Өҫтәмә инеүҙе ғәҙәттән тыш кире алыу мөмкин түгел. Бронь шарттарын тикшер.",
                       code="detour_emergency_unavailable")
        return "detour_emergency_" + cause
    return None


def require_pickup_review(booking: Booking, ride: Ride) -> None:
    if protected_after_departure(booking, ride, kind="pickup"):
        raise herr(409, "После выезда спор о посадке с заездом разбирает поддержка.",
                   "Юлға сыҡҡас, өҫтәмә инеп ултыртыу буйынса бәхәсте ярҙам хеҙмәте ҡарай.",
                   code="detour_pickup_review_required")


def protect_agreed_point(booking: Booking, kind: str) -> None:
    if kind in agreements(booking):
        raise herr(409, "Для согласованного заезда нужно новое согласие",
                   "Килешелгән өҫтәмә инеү өсөн яңынан ризалыҡ кәрәк", code="detour_agreed_point")
