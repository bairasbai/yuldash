"""Driver-confirmed boarding times, aligned with the ride's visible stops."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from .errors import herr
from .ride_stops import parse_stops, split_raw


INVALID_TIMETABLE = (
    400,
    "Укажи время каждой остановки по порядку, после выезда.",
    "Һәр туҡталыштың ваҡытын сығыуҙан һуң, тәртип буйынса күрһәт.",
)


def _valid(ride, minutes: list[int], entry=None) -> bool:
    if not minutes:
        return True
    stops = split_raw(ride.waypoints)
    if len(minutes) != len(stops) or stops != parse_stops(ride, entry):
        return False
    previous = 0
    for value in minutes:
        if type(value) is not int or value <= previous:
            return False
        previous = value
    try:
        ride.depart_at + timedelta(minutes=previous)
    except OverflowError:
        return False
    return True


def encode(ride, minutes: list[int]) -> str:
    if not _valid(ride, minutes):
        raise herr(*INVALID_TIMETABLE, code="stop_boarding_times_invalid")
    return json.dumps(minutes) if minutes else ""


def boarding_minutes(ride, entry=None) -> list[int]:
    raw = getattr(ride, "stop_boarding_minutes_json", "")
    if not raw:
        return []
    try:
        minutes = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return minutes if isinstance(minutes, list) and _valid(ride, minutes, entry) else []


def roadway_pickup_at(booking) -> datetime | None:
    terms = getattr(booking, "roadway_pin", None)
    return datetime.fromisoformat(terms["pickup"]["scheduled_at"]).replace(tzinfo=None) if terms is not None else None


def roadway_has_pin(booking, role: str) -> bool:
    terms = getattr(booking, "roadway_pin", None)
    return terms is not None and terms[role]["kind"] == "roadway_stop"


def confirmed_pickup_time(ride, departure: datetime | None, stop: str | None, offsets: list[int], entry=None) -> datetime | None:
    """Use the confirmed timetable. Older bookings on routes with stops may have no chosen stop."""
    if departure is None:
        return None
    stops = parse_stops(ride, entry)
    if stop == "" or (stop is None and not stops):
        return departure
    if stop not in stops or len(offsets) != len(stops):
        return None
    return departure + timedelta(minutes=offsets[stops.index(stop)])
