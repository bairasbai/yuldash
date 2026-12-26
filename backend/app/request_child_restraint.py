"""Preserve an explicit driver promise through acceptance of a rideshare offer."""

from hashlib import sha256
import hmac
import json

from pydantic import BaseModel
from sqlmodel import Session

from . import request_segments, ride_seats, rideshare_child_restraint_stock as stock, rideshare_disruption
from .config import settings
from .errors import herr
from .models import DriverProfile, Ride, RideRequest, RideStatus
from .schemas import ChildRestraintCount


class OfferReview(BaseModel):
    version: str
    ride_id: int
    child_restraint_request: ChildRestraintCount
    pickup_stop: str
    dropoff_stop: str
    vehicle: str
    price: int


def enabled() -> bool:
    return settings.rideshare_child_restraint_offer_enabled and stock.driver_choice_enabled()


def applies(req: RideRequest) -> bool:
    return req.child_seat and rideshare_disruption.is_passenger_category(req.category)


def refused(code: str):
    messages = {
        "details_required": (
            "Уточни, сколько кресел или бустеров нужно, прежде чем принимать отклик.",
            "Яуапты ҡабул итер алдынан нисә ултырғыс йәки бустер кәрәклеген билдәлә.",
        ),
        "ride_required": (
            "Для отклика с креслом выбери свой действующий рейс и укажи устройства в машине.",
            "Ултырғыс менән яуап биреү өсөн үҙ әүҙем рейсыңды һайла һәм машиналағы ҡорамалдарҙы күрһәт.",
        ),
        "offer_changed": (
            "Условия кресла, рейса или цены изменились. Проверь их и подтверди снова.",
            "Ултырғыс, рейс йәки хаҡ шарттары үҙгәрҙе. Уларҙы тикшереп яңынан раҫла.",
        ),
        "confirmation_required": (
            "Открой предложение с подтверждённым креслом и проверь условия перед принятием.",
            "Раҫланған ултырғыслы тәҡдимде ас һәм ҡабул итер алдынан шарттарҙы тикшер.",
        ),
        "unavailable": (
            "Кресло в отклике пока недоступно для этой заявки.",
            "Был ғаризаға яуапта ултырғыс әлегә мөмкин түгел.",
        ),
    }
    return herr(409, *messages[code], code=f"request_child_restraint_{code}")


def request_fields(count: ChildRestraintCount | None, seats: int, eligible: bool) -> dict[str, int | bool]:
    if count is None:
        return {"child_seat": False, "child_restraint_request_seats": 0, "child_restraint_request_boosters": 0}
    if not enabled() or not eligible:
        raise refused("unavailable")
    if not 1 <= count.seats + count.boosters <= seats:
        raise herr(422, "Укажи число устройств по числу пассажиров.", "Ҡорамалдар һанын юлсылар һанына ҡарап күрһәт.",
                   code="child_restraint_request_count")
    return {"child_seat": True, "child_restraint_request_seats": count.seats,
            "child_restraint_request_boosters": count.boosters}


def require_request(req: RideRequest) -> ChildRestraintCount:
    if not enabled() or not req.can_request_child_restraint:
        raise refused("unavailable")
    payload = req.child_restraint_request
    if payload is None:
        raise refused("details_required")
    count = ChildRestraintCount.model_validate(payload)
    if not 1 <= count.seats + count.boosters <= req.seats:
        raise refused("details_required")
    return count


def review(session: Session, req: RideRequest, ride: Ride, profile: DriverProfile | None,
           section: tuple[str, str], count: ChildRestraintCount, price: int) -> OfferReview:
    if (ride.id is None or ride.status != RideStatus.active or ride.actual_departed_at is not None or ride.no_minors
            or profile is None or stock.public_stock(ride, profile) is None):
        raise refused("ride_required")
    # The ride CAS version also changes on every reservation. Seat and device availability
    # are checked under locks; an unrelated reservation must not invalidate a promise.
    snapshot = (
        req.id, req.passenger_id, req.traveler_revision, count.seats, count.boosters,
        ride.driver_id, ride.id, ride.seats_total, request_segments.snapshot(ride, req),
        section, ride.child_restraint_vehicle_signature, ride.child_restraint_stock_seats,
        ride.child_restraint_stock_boosters, price,
    )
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()
    version = hmac.new(settings.jwt_secret.encode(), b"request-child-restraint-offer-v1\n" + payload, sha256).hexdigest()
    stock.require_offer_stock(session, ride, profile, count, ride_seats.span(ride, *section))
    make, model, _plate = stock.vehicle_identity(profile)
    return OfferReview(version=version, ride_id=ride.id, child_restraint_request=count,
                       pickup_stop=section[0] or ride.from_city, dropoff_stop=section[1] or ride.to_city,
                       vehicle=f"{make} {model}", price=price)
