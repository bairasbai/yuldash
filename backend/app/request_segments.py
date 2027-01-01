"""Точный участок опубликованного рейса для заявки — общий для ленты, подбора и принятия."""
from __future__ import annotations

import json
from datetime import timedelta

from . import stop_search
from .features import DELIVERY_RIDE_CATEGORIES
from .geo import snapshot_cached
from .models import RideStatus
from .ride_seats import free_on, max_free, span
from .ride_timetable import boarding_minutes
from .timeutil import local_date, utcnow

LIVE_RESPONSE_STATUSES = ("offered", "countered")
RESPONSE_TERMS = ("status", "price", "current_price", "last_offer_by", "bargain_rounds", "bargain_history",
                  "traveler_driver_consent", "traveler_owner_waiting")
REQUEST_FIELDS = ("from_city", "to_city", "seats", "desired_at", "category", "only_trusted", "women_only",
                  "child_seat", "pets", "wheelchair", "baggage", "non_smoking", "air_conditioner")
RIDE_FIELDS = ("driver_id", "from_city", "to_city", "waypoints", "depart_at", "category", "only_trusted",
               "women_only", "child_seat", "pets_allowed", "baggage", "smoking", "air_conditioner")


def wheelchair_vehicle_unconfirmed(request) -> bool:
    # У рейса Попутки пока нет проверенной возможности перевозки.
    return request.category not in DELIVERY_RIDE_CATEGORIES and (
        getattr(request, "wheelchair", False) or getattr(request, "wheelchair_type", None) is not None
    )


def segment(ride, req, entry=None, memo=None):
    """Каноническая пара (посадка, высадка); пустая строка означает начало/конец.

    `memo` — словарь на ОДИН запрос (лента, подбор): тяжёлая часть — сверка маршрута рейса с городами
    заявки — зависит только от маршрута рейса (откуда, куда, остановки) и городов заявки, а не от
    самого рейса или заявки: у соседних заявок города повторяются, у рейсов одной линии маршрут один.
    Дешёвые проверки выше (статус, дата, места, пожелания) в кэш не идут: они зависят от строки."""
    if (ride.status != RideStatus.active or ride.boarding_closed or ride.depart_at is None
            or ride.depart_at < utcnow() - timedelta(hours=2)
            # RS-02 А: сперва дешёвый потолок «хоть на одном участке», точный free_on — после
            # вычисления участка ниже.
            or max_free(ride) < req.seats or ride.category != req.category):
        return None
    if req.desired_at is not None and local_date(req.desired_at) != local_date(ride.depart_at):
        return None
    for wanted, offered in (("child_seat", "child_seat"), ("pets", "pets_allowed"),
                            ("baggage", "baggage"), ("air_conditioner", "air_conditioner")):
        if getattr(req, wanted, False) and not getattr(ride, offered, False):
            return None
    if getattr(req, "non_smoking", False) and getattr(ride, "smoking", False):
        return None
    # У Ride пока нет подтверждённого признака доступности для коляски. Не обещаем её автоматически.
    if getattr(req, "wheelchair", False) or wheelchair_vehicle_unconfirmed(req):
        return None
    entry = entry if entry is not None else snapshot_cached()
    # route_fit читает у рейса только откуда/куда/остановки — по ним и ключ (Fit неизменяем).
    key = (ride.from_city, ride.to_city, ride.waypoints, req.from_city, req.to_city)
    if memo is not None and key in memo:
        fit = memo[key]
    else:
        fit = stop_search.route_fit(ride, stop_search.variants(None, req.from_city, entry),
                                    stop_search.variants(None, req.to_city, entry), entry, strict=True)
        if memo is not None:
            memo[key] = fit
    if not fit.ok or (not fit.matched_from_start and fit.matched_stop is None):
        return None
    if not fit.matched_to_end and fit.matched_dropoff_stop is None:
        return None
    pair = ("" if fit.matched_from_start else fit.matched_stop,
            "" if fit.matched_to_end else fit.matched_dropoff_stop)
    # Точная проверка мест на участке заявки (RS-02 А): потолок выше — лишь отсев явного лишнего.
    if free_on(ride, span(ride, pair[0], pair[1], entry)) < req.seats:
        return None
    return pair


def snapshot(ride, req) -> str:
    """Фиксируем существенные условия, не местa/статус: они проверяются заново при принятии."""
    def encode(value):
        if hasattr(value, "isoformat"):
            return value.isoformat()
        return value.value if hasattr(value, "value") else value

    ride_terms = {k: encode(getattr(ride, k, None)) for k in RIDE_FIELDS}
    minutes = boarding_minutes(ride)
    if minutes:
        ride_terms["stop_boarding_minutes"] = minutes
    return json.dumps({"request": {k: encode(getattr(req, k, None)) for k in REQUEST_FIELDS}, "ride": ride_terms},
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))
