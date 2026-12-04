"""Lock and retire the open offers affected by editing a ride's waypoints."""

from sqlalchemy import update
from sqlmodel import Session, select

from .config import settings
from .errors import herr
from .models import Notification, RequestResponse, Ride, RideCategory, RideRequest, RideStatus
from .request_segments import LIVE_RESPONSE_STATUSES
from .services import stage_notification


def available(ride: Ride) -> bool:
    return settings.rideshare_edit_stops_enabled and ride.category not in (RideCategory.parcel, RideCategory.cargo)


def driver_capability(ride: Ride, has_bookings: bool) -> bool | None:
    if available(ride):
        return ride.status == RideStatus.active and ride.actual_departed_at is None and not has_bookings
    return None


def _open_offers(ride_id: int):
    return (RequestResponse.ride_id == ride_id, RequestResponse.status.in_(LIVE_RESPONSE_STATUSES))


def lock_offer_requests(session: Session, ride_id: int, driver_id: int) -> set[int] | None:
    if session.get_bind().dialect.name == "sqlite":
        # SQLite has one writer. Take that lock before any route or offer is read.
        session.exec(update(Ride).where(Ride.id == ride_id, Ride.driver_id == driver_id)
                     .values(terms_version=Ride.terms_version).execution_options(synchronize_session=False))
        return None

    request_ids = (
        select(RequestResponse.request_id)
        .join(Ride, Ride.id == RequestResponse.ride_id)
        .where(*_open_offers(ride_id), Ride.driver_id == driver_id)
    )
    # Offer acceptance takes the request, the offer, then the ride.
    locked = session.exec(select(RideRequest.id).where(RideRequest.id.in_(request_ids))
                          .order_by(RideRequest.id).with_for_update()).all()
    return set(locked)


def _offers_changed():
    return herr(409, "Предложения по этому рейсу изменились. Обнови поездку и попробуй снова.",
                "Был рейс буйынса тәҡдимдәр үҙгәрҙе. Сәфәрҙе яңырт та ҡабаттан ҡара.",
                code="ride_stops_offers_changed")


def close_offers(
    session: Session, ride_id: int, locked_requests: set[int] | None, drop_offers: bool,
) -> list[Notification]:
    offers = session.exec(
        select(RequestResponse.id, RequestResponse.request_id, RideRequest.passenger_id)
        .join(RideRequest, RideRequest.id == RequestResponse.request_id)
        .where(*_open_offers(ride_id))
        .order_by(RequestResponse.id)
    ).all()
    if not offers:
        return []
    request_ids = {request_id for _, request_id, _ in offers}
    if locked_requests is not None and not request_ids <= locked_requests:
        raise _offers_changed()
    if not drop_offers:
        raise herr(409, "У рейса есть открытые предложения. Закрыть их и изменить остановки?",
                   "Рейстың асыҡ тәҡдимдәре бар. Уларҙы ябырға һәм туҡталыштарҙы үҙгәртергә?",
                   code="ride_stops_offers_open", offers_count=len(offers))

    changed = session.exec(update(RequestResponse).where(
        *_open_offers(ride_id), RequestResponse.request_id.in_(request_ids),
        RequestResponse.id.in_([offer_id for offer_id, _, _ in offers]),
    ).values(status="closed").execution_options(synchronize_session=False))
    if changed.rowcount != len(offers):
        session.rollback()
        raise _offers_changed()
    passengers = {request_id: passenger_id for _, request_id, passenger_id in offers}
    return [stage_notification(
        session, passenger_id, "ride", "Водитель изменил остановки", "Йөрөтөүсе туҡталыштарҙы үҙгәртте",
        "Предложение закрыто. Твоя заявка открыта для других откликов.",
        "Тәҡдим ябылды. Ғаризаң башҡа яуаптар өсөн асыҡ.",
        ref_kind="request", ref_id=request_id,
    ) for request_id, passenger_id in passengers.items()]
