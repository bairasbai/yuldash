"""One moderated disruption per ride and a separate, reversible publication restriction."""

from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import aliased
from sqlmodel import Session, select, update

from .config import settings
from .errors import herr
from .geo import snapshot_cached
from .models import Booking, BookingStatus, Incident, Notification, Ride, RideCategory, User
from .rideshare_replacement import LATE_WINDOW, agreed_pickup
from .services import stage_notification
from .timeutil import utcnow
from .workday import local_now


INCIDENT_TYPE = "rideshare_driver_disruption"
CONFIRMED = "late_disruption_confirmed"
DISMISSED = "dismissed"
LOOKBACK = timedelta(days=30)
RESTRICTION = timedelta(days=3)
RANK_PERIOD = timedelta(days=7)
NON_PASSENGER_CATEGORIES = (RideCategory.parcel, RideCategory.cargo)
BLOCKED_CODE = "rideshare_publication_restricted"
REVIEWABLE = ("open", "awaiting_response", "under_review")


def is_passenger_category(category: RideCategory) -> bool:
    return category not in NON_PASSENGER_CATEGORIES


def enabled() -> bool:
    return settings.rideshare_disruption_enabled


def record(session: Session, booking: Booking, ride: Ride, now: datetime) -> Notification | None:
    """The caller owns the ride and the original confirmed booking rows in the cancellation transaction."""
    if not enabled() or booking.status != BookingStatus.confirmed or not is_passenger_category(ride.category):
        return None
    pickup = agreed_pickup(ride, booking, snapshot_cached())
    if pickup is None or not timedelta() <= pickup - now <= LATE_WINDOW:
        return None
    if session.exec(select(Incident.id).where(Incident.disruption_ride_id == ride.id)).first() is not None:
        return None
    incident = Incident(
        booking_id=booking.id, respondent_id=ride.driver_id, type=INCIDENT_TYPE, reporter_role="system",
        status="awaiting_response", disruption_ride_id=ride.id, disruption_at=now,
        disruption_pickup_at=pickup, disruption_route=f"{ride.from_city} → {ride.to_city}",
        created_at=now, updated_at=now,
    )
    session.add(incident)
    session.flush()
    return stage_notification(
        session, ride.driver_id, "safety", "Разбор отмены поездки", "Сәфәрҙе кире алыуҙы тикшереү",
        "Бронь отменена перед посадкой. Открой разбор и расскажи, что случилось.",
        "Бронь ултырыу алдынан кире алынды. Тикшереүҙе ас һәм ни булғанын һөйлә.",
        ref_kind="incident", ref_id=incident.id,
    )


def lock_driver(session: Session, driver_id: int) -> None:
    # PostgreSQL permits unrelated foreign-key inserts while the driver decision is serialized.
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(User).where(User.id == driver_id).values(name=User.name)
                        .execution_options(synchronize_session=False))
    else:
        session.exec(select(User.id).where(User.id == driver_id).with_for_update(key_share=True)).first()


def lock_incident(session: Session, incident_id: int) -> Incident | None:
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(Incident).where(Incident.id == incident_id)
                        .values(disruption_revision=Incident.disruption_revision)
                        .execution_options(synchronize_session=False))
    return session.exec(select(Incident).where(Incident.id == incident_id)
                        .with_for_update().execution_options(populate_existing=True)).first()


def _confirmed(case):
    return (case.type == INCIDENT_TYPE, case.resolution == CONFIRMED, case.fault == "respondent",
            case.status.in_(("resolved", "appealed")), case.disruption_confirmed_at.is_not(None))


def active_rank_penalties(session: Session, now: datetime, *, driver_id: int | None = None) -> dict[int, datetime]:
    if not enabled():
        return {}
    query = select(Incident.respondent_id, func.max(Incident.disruption_confirmed_at)).where(
        Incident.respondent_id.is_not(None),
        Incident.disruption_confirmed_at > now - RANK_PERIOD,
        Incident.disruption_confirmed_at <= now,
        *_confirmed(Incident),
    )
    if driver_id is not None:
        query = query.where(Incident.respondent_id == driver_id)
    starts = session.exec(query.group_by(Incident.respondent_id)).all()
    return {driver: started + RANK_PERIOD for driver, started in starts}


def active_restrictions(session: Session, now: datetime, driver_ids: set[int]) -> dict[int, datetime]:
    if not enabled() or not driver_ids:
        return {}
    partner = aliased(Incident)
    rows = session.exec(select(Incident.respondent_id, Incident.disruption_restriction_at).join(
        partner, partner.id == Incident.disruption_partner_id,
    ).where(
        Incident.respondent_id.in_(driver_ids), partner.respondent_id == Incident.respondent_id,
        Incident.disruption_restriction_at > now - RESTRICTION,
        Incident.disruption_restriction_at <= now,
        *_confirmed(Incident), *_confirmed(partner),
    )).all()
    until = {}
    for driver_id, started in rows:
        end = started + RESTRICTION
        until[driver_id] = max(until.get(driver_id, end), end)
    return until


def blocks_offer(offer, request, restrictions: dict[int, datetime]) -> bool:
    return (is_passenger_category(request.category) and offer.ride_id is None
            and offer.status in ("offered", "countered") and offer.driver_id in restrictions)


def require_publication(session: Session, driver_id: int, category: RideCategory, *, lock: bool, disclose: bool = True) -> None:
    if not enabled() or not is_passenger_category(category):
        return
    if lock:
        lock_driver(session, driver_id)
    end = active_restrictions(session, utcnow(), {driver_id}).get(driver_id)
    if end is None:
        return
    if not disclose:
        raise herr(409, "Отклик недоступен", "Яуап мөмкин түгел", code="request_offer_unavailable")
    local_end = local_now(end).strftime("%d.%m.%Y %H:%M")
    raise herr(
        409,
        f"Новые поездки Попутки недоступны до {local_end} по Уфе. Решение можно посмотреть в разделе «Разборы».",
        f"Попутканың яңы сәфәрҙәре Өфө ваҡыты менән {local_end} тиклем мөмкин түгел. Ҡарарҙы «Тикшереүҙәр» бүлегендә ҡара.",
        code=BLOCKED_CODE, until=end.isoformat() + "Z",
    )


def _start_restriction(session: Session, incident: Incident, now: datetime) -> None:
    lower = now - LOOKBACK
    if incident.disruption_at is None or not lower <= incident.disruption_at <= now:
        return
    if active_restrictions(session, now, {incident.respondent_id}):
        return
    other = session.exec(select(Incident.id).where(
        Incident.respondent_id == incident.respondent_id, Incident.id != incident.id,
        Incident.disruption_at >= lower, Incident.disruption_at <= now,
        *_confirmed(Incident),
    ).order_by(Incident.disruption_at.desc(), Incident.id.desc()).limit(1)).first()
    if other is not None:
        incident.disruption_restriction_at = now
        incident.disruption_partner_id = other


def resolve(session: Session, incident: Incident, decision: str, note: str, moderator_id: int) -> Notification | None:
    driver_id = incident.respondent_id
    if driver_id is not None:
        lock_driver(session, driver_id)
    now = utcnow()
    prior = active_restrictions(session, now, {driver_id}).get(driver_id) if driver_id is not None else None
    prior_rank = active_rank_penalties(session, now, driver_id=driver_id).get(driver_id) if driver_id is not None else None
    if incident.status == "appealed":
        incident.appeal_status = "upheld" if incident.resolution == decision else "overturned"
    incident.resolution = decision
    incident.resolution_note = note
    incident.fault = "respondent" if decision == CONFIRMED else "none"
    incident.status = "resolved"
    incident.resolved_by = moderator_id
    incident.resolved_at = now
    incident.updated_at = now
    incident.disruption_revision += 1
    if decision == CONFIRMED and incident.disruption_confirmed_at is None:
        incident.disruption_confirmed_at = now
        if enabled() and driver_id is not None:
            _start_restriction(session, incident, now)
    session.add(incident)
    session.flush()
    if driver_id is None:
        return None
    end = active_restrictions(session, now, {driver_id}).get(driver_id)
    ru, ba = "Решение по отмене можно посмотреть в разделе «Разборы».", "Кире алыу буйынса ҡарарҙы «Тикшереүҙәр» бүлегендә ҡара."
    if end is not None:
        local_end = local_now(end).strftime("%d.%m.%Y %H:%M")
        ru = f"Новые поездки Попутки недоступны до {local_end} по Уфе. Открой решение, чтобы узнать причину."
        ba = f"Попутканың яңы сәфәрҙәре Өфө ваҡыты менән {local_end} тиклем мөмкин түгел. Сәбәбен белер өсөн ҡарарҙы ас."
    elif prior is not None:
        ru, ba = "Новые публикации Попутки снова доступны.", "Попуткала яңы иғландар биреү яңынан мөмкин."
    rank_end = active_rank_penalties(session, now, driver_id=driver_id).get(driver_id)
    if rank_end is not None:
        until = local_now(rank_end).strftime("%d.%m.%Y %H:%M")
        ru += f"\nЗа поздний срыв до {until} по Уфе рейсы будут ниже в своей группе выдачи."
        ba += f"\nҺуңлап кире алыу арҡаһында Өфө ваҡыты менән {until} тиклем рейстар үҙ төркөмөндә түбәнерәк күрһәтеләсәк."
    elif prior_rank is not None:
        ru += "\nОграничение приоритета за поздний срыв снято."
        ba += "\nҺуңлап кире алыу өсөн өҫтөнлөк сикләүе бөтөрөлдө."
    return stage_notification(
        session, driver_id, "safety", "Решение по отмене поездки", "Сәфәрҙе кире алыу буйынса ҡарар",
        ru, ba, ref_kind="incident", ref_id=incident.id,
    )
