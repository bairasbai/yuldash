"""Detour consent bound to the booking's existing private meeting points."""

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from . import ride_booking_policy, ride_stops
from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Ride, RideStatus
from .rideshare_detour_osrm import DetourMeasurement
from .timeutil import utcnow


EmergencyCause = Literal["accident", "breakdown", "impassable_road"]
DetourKind = Literal["pickup", "dropoff"]
ROUTE_LOCKED = (
    409, "Водитель закрыл приём новых заявок на заезд. Можно выбрать остановку по маршруту.",
    "Йөрөтөүсе өҫтәмә инеүгә яңы ғаризалар ҡабул итеүҙе япты. Маршруттағы туҡталышты һайларға була.",
)
TRAVELER_DETOUR_UNAVAILABLE_CODE = "booking_traveler_detour_unavailable"
TRAVELER_DETOUR_UNAVAILABLE = (
    409,
    "За другого пока можно забронировать только без заезда.",
    "Башҡа кеше өсөн әлегә юлдан ситкә инмәй генә бронларға була.",
)
OWNER_CONTACT_REQUIRED_CODE = "contact_confirmation_required"
OWNER_CONTACT_REQUIRED = (
    409, "Для этого ответа сначала свяжись с пассажиром.",
    "Был яуап өсөн тәүҙә юлсы менән бәйләнешкә ин.",
)


def require_new_passenger_detour(traveler_name: str | None) -> None:
    if traveler_name is not None:
        raise herr(*TRAVELER_DETOUR_UNAVAILABLE, code=TRAVELER_DETOUR_UNAVAILABLE_CODE)


def require_owner_contact(claimed: bool) -> None:
    if not claimed:
        raise herr(*OWNER_CONTACT_REQUIRED, code=OWNER_CONTACT_REQUIRED_CODE)


def enabled(booking: Booking, ride: Ride) -> bool:
    return (settings.rideshare_detour_agreement_enabled and booking.route_detour
            and ride_booking_policy.uses_v52_policy(ride))


def before_departure(ride: Ride) -> bool:
    return ride.status == RideStatus.active and ride.actual_departed_at is None


def close_requests_refusal(ride: Ride) -> tuple[int, str, str, str] | None:
    if not (settings.rideshare_detour_route_lock_enabled and settings.rideshare_detour_agreement_enabled
            and ride_booking_policy.uses_v52_policy(ride)):
        return (404, "Закрытие заявок на заезд пока недоступно.",
                "Өҫтәмә инеүгә ғаризаларҙы ябыу әлегә мөмкин түгел.", "detour_route_lock_unavailable")
    if ride.status != RideStatus.active:
        return (409, "Поездка не активна", "Сәфәр актив түгел", "trip_inactive")
    if ride.actual_departed_at is not None:
        return (409, "Рейс уже выехал.", "Рейс юлға сыҡҡан инде.", "detour_departed")
    return None


def require_open(booking: Booking, ride: Ride) -> None:
    if not enabled(booking, ride):
        raise herr(404, "Согласование заезда недоступно", "Өҫтәмә инеүҙе килешеү мөмкин түгел",
                   code="detour_unavailable")
    if not before_departure(ride):
        raise herr(409, "После выезда условия заезда не меняются",
                   "Юлға сыҡҡас, өҫтәмә инеү шарттары үҙгәрмәй", code="detour_departed")


def _submission_deadline(ride: Ride) -> datetime | None:
    minutes = settings.rideshare_detour_request_deadline_minutes
    return None if minutes is None else ride.depart_at - timedelta(minutes=minutes)


def submission_window_open(ride: Ride, now: datetime) -> bool:
    deadline = _submission_deadline(ride)
    return deadline is None or now <= deadline


def require_submission_window(ride: Ride, now: datetime) -> datetime | None:
    """Return the exact deadline used to admit this request."""
    deadline = _submission_deadline(ride)
    if deadline is not None and now > deadline:
        raise herr(409, "Срок запроса на заезд прошёл. Уточни место встречи в чате.",
                   "Өҫтәмә инеүҙе һорау ваҡыты үтте. Осрашыу урынын чатта аныҡла.",
                   code="detour_request_deadline")
    return deadline


def require_requests_open(ride: Ride) -> None:
    if ride.detour_requests_closed_at is not None:
        raise herr(*ROUTE_LOCKED, code="detour_route_locked")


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


def request_fallbacks(booking: Booking, ride: Ride, fallbacks: dict[str, str], now: datetime) -> dict[str, str]:
    if (booking.traveler_name is not None or not enabled(booking, ride)
            or not before_departure(ride) or ride.detour_requests_closed_at is not None
            or not submission_window_open(ride, now)
            or booking.meet_changes >= settings.meeting_point_max_changes):
        return {}
    if booking.status == BookingStatus.confirmed:
        return fallbacks
    if booking.status == BookingStatus.onboard and "dropoff" in fallbacks:
        return {"dropoff": fallbacks["dropoff"]}
    return {}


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


def boarding_token(booking: Booking) -> str | None:
    return booking.onboard_at.isoformat() if booking.onboard_at is not None else None


def _fulfilled_at(term: dict, boarding: str | None) -> str | None:
    if boarding is not None and term.get("fulfilled_boarding_at") == boarding:
        return term.get("fulfilled_at")
    return None


def visible_agreements(booking: Booking) -> dict:
    terms = agreements(booking)
    boarding = boarding_token(booking)
    for term in terms.values():
        if _fulfilled_at(term, boarding) is None:
            term.pop("fulfilled_at", None)
        term.pop("fulfilled_boarding_at", None)
        term.pop("shared_branch", None)
        term.pop("submission_proof", None)
        term.pop("road_measurement", None)
    return terms


def fulfillment_options(booking: Booking, ride: Ride, terms: dict) -> list[DetourKind]:
    if booking.status != BookingStatus.onboard or booking.onboard_at is None or ride.status != RideStatus.active:
        return []
    available: list[DetourKind] = []
    if "pickup" in terms and not terms["pickup"].get("fulfilled_at"):
        available.append("pickup")
    if "dropoff" in terms and not terms["dropoff"].get("fulfilled_at") and ride.actual_departed_at is not None:
        available.append("dropoff")
    return available


def record_fulfillment(booking: Booking, ride: Ride, kind: DetourKind, proposal_id: str,
                       proposal_version: int, expected_boarding: str, *, contacted_traveler: bool,
                       owner_answer_path_required: bool = False, before_record: Callable[[], None] | None = None) -> str:
    terms = agreements(booking)
    term = terms.get(kind)
    if (term is None or term["proposal_id"] != proposal_id
            or term["proposal_version"] != proposal_version):
        raise herr(409, "Условия заезда изменились. Обнови бронь.",
                   "Өҫтәмә инеү шарттары үҙгәрҙе. Бронде яңырт.", code="detour_fulfillment_stale")
    boarding = boarding_token(booking)
    previous = _fulfilled_at(term, boarding)
    if previous is not None and expected_boarding == boarding:
        return previous
    if booking.status != BookingStatus.onboard or boarding is None or ride.status != RideStatus.active:
        raise herr(409, "Подтверждение заезда доступно после посадки в активном рейсе.",
                   "Өҫтәмә инеүҙе әүҙем рейсҡа ултырғандан һуң раҫлап була.", code="detour_fulfillment_onboard")
    if boarding != expected_boarding:
        raise herr(409, "Отметка посадки изменилась. Обнови бронь.",
                   "Ултырыу билдәһе үҙгәрҙе. Бронде яңырт.", code="detour_fulfillment_stale")
    if kind == "dropoff" and ride.actual_departed_at is None:
        raise herr(409, "Подтверждение высадки доступно после выезда.",
                   "Төшөүҙе юлға сыҡҡандан һуң раҫлап була.", code="detour_fulfillment_before_departure")

    if booking.traveler_name is not None:
        require_owner_contact(contacted_traveler)
        if owner_answer_path_required:
            raise herr(409, "Открой карточку заезда, чтобы оставить ответ.",
                       "Яуап ҡалдырыу өсөн өҫтәмә инеү карточкаһын ас.",
                       code="detour_owner_response_requires_command")

    if before_record is not None:
        before_record()
    fulfilled_at = utcnow().isoformat()
    term.update(fulfilled_at=fulfilled_at, fulfilled_boarding_at=boarding)
    booking.detour_agreements_json = json.dumps(terms, ensure_ascii=False, sort_keys=True)
    return fulfilled_at


def require_completion(booking: Booking) -> None:
    boarding = boarding_token(booking)
    if any(_fulfilled_at(term, boarding) is None for term in agreements(booking).values()):
        raise herr(409, "Пассажир ещё не подтвердил заезд. Если нужна помощь, обратись в поддержку.",
                   "Юлсы өҫтәмә инеүҙе әле раҫламаны. Ярҙәм кәрәк булһа, ярҙам хеҙмәтенә мөрәжәғәт ит.",
                   code="detour_fulfillment_required")


def _proof_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    # The submission server writes canonical timestamps in the app's naive UTC format.
    return moment if moment.tzinfo is None and moment.isoformat() == value else None


def _submission_proof(raw: object) -> dict | None:
    if not isinstance(raw, dict) or raw.keys() != {"submitted_at", "deadline_at"}:
        return None
    submitted = _proof_time(raw["submitted_at"])
    if submitted is None:
        return None
    if raw["deadline_at"] is not None:
        deadline = _proof_time(raw["deadline_at"])
        if deadline is None or submitted > deadline:
            return None
    return raw


def road_measurement_proof(measurement: DetourMeasurement) -> dict[str, str] | None:
    """Keep the adapter's Decimal values exact in booking JSON."""
    metrics = {"extra_meters": measurement.extra_meters, "extra_seconds": measurement.extra_seconds}
    if any(type(value) is not Decimal or not value.is_finite() or value < 0 for value in metrics.values()):
        return None
    return {key: str(value) for key, value in metrics.items()}


def approved_terms(booking: Booking, kind: str, proposal: dict, base_version: int,
                   *, shared_branch: dict[str, int | str] | None = None,
                   road_measurement: dict[str, str] | None = None, confirmed_at: datetime | None = None) -> str:
    terms = agreements(booking)
    terms[kind] = {
        "proposal_id": proposal["proposal_id"],
        "proposal_version": base_version,
        "fallback": proposal["detour_fallback"],
        "confirmed_at": (utcnow() if confirmed_at is None else confirmed_at).isoformat(),
    }
    proof = _submission_proof(proposal.get("submission_proof"))
    if proof is not None:
        terms[kind]["submission_proof"] = proof
    if shared_branch is not None:
        terms[kind]["shared_branch"] = shared_branch
    if road_measurement is not None:
        terms[kind]["road_measurement"] = road_measurement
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
