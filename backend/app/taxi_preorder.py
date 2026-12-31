"""Единое окно подбора машины для предзаказа."""
from datetime import datetime, timedelta

from sqlalchemy import update
from sqlmodel import Session, select

from .config import settings
from .models import InstantOrder
from .models import InstantOrderStatus as S
from .timeutil import utcnow

TIMEOUT_REASON = "scheduled_pickup_timeout"
TIMEOUT_TITLE = ("Время предзаказа прошло", "Алдан заказдың ваҡыты үтте")
TIMEOUT_BODY = (
    "Машина не назначена. Предзаказ закрыт без сбора.",
    "Машина тәғәйенләнмәне. Алдан заказ түләүһеҙ ябылды.",
)
OPEN_STATUSES = (S.scheduled, S.created, S.searching, S.offered)


def window() -> timedelta:
    return timedelta(minutes=settings.scheduled_pickup_window_min)


def deadline(order: InstantOrder) -> datetime | None:
    return order.scheduled_at + window() if order.scheduled_at is not None else None


def time_left(order: InstantOrder, now: datetime) -> bool:
    until = deadline(order)
    return until is None or now < until


def before_deadline(now: datetime):
    return InstantOrder.scheduled_at.is_(None) | (InstantOrder.scheduled_at > now - window())


def due(now: datetime):
    return (
        (InstantOrder.scheduled_at <= now - window())
        & InstantOrder.driver_id.is_(None)
        & (InstantOrder.status.in_(OPEN_STATUSES)
           | ((InstantOrder.status == S.expired) & InstantOrder.wait_until.is_not(None)))
    )


def is_closed(order: InstantOrder) -> bool:
    return order.status == S.expired and order.cancel_reason == TIMEOUT_REASON


def closed_error():
    from .errors import herr

    return herr(409, *TIMEOUT_TITLE, code=TIMEOUT_REASON)


def guard_search_window(session: Session, order: InstantOrder) -> InstantOrder:
    now = utcnow()
    if order.driver_id is None and not time_left(order, now):
        order = expire_if_due(session, order, now)
        if order.driver_id is None:
            raise closed_error()
    return order


def rollback_expired_write(session: Session, order: InstantOrder) -> InstantOrder | None:
    """После UPDATE строка могла быть получена уже за границей срока."""
    now = utcnow()
    if time_left(order, now):
        return None
    session.rollback()
    return expire_if_due(session, order, now)


def expire_if_due(session: Session, order: InstantOrder, now: datetime | None = None) -> InstantOrder:
    """Запись причины и уведомления выигрывают вместе, ровно у одного вызова."""
    now = now or utcnow()
    if (time_left(order, now) or order.driver_id is not None
            or (order.status not in OPEN_STATUSES and not (order.status == S.expired and order.wait_until))):
        return order
    from . import promo_ride
    from .services import send_recorded_notification, stage_notification

    oid, passenger_id = order.id, order.passenger_id
    result = session.execute(update(InstantOrder).where(
        InstantOrder.id == oid, due(now),
    ).values(status=S.expired, expired_at=now, cancel_by="system", cancel_reason=TIMEOUT_REASON,
             wait_until=None, current_offer_driver_id=None, offer_expires_at=None))
    if result.rowcount != 1:
        return session.get(InstantOrder, oid, populate_existing=True)
    note = stage_notification(session, passenger_id, "taxi", *TIMEOUT_TITLE, *TIMEOUT_BODY,
                              ref_kind="instant", ref_id=oid)
    had_discount = order.promo_discount_kop > 0
    session.commit()
    if had_discount:
        promo_ride.release(session, order)
    send_recorded_notification(session, note)
    return session.get(InstantOrder, oid, populate_existing=True)


def expire_due(session: Session, now: datetime, *, passenger_id: int | None = None,
               limit: int = 200, dry_run: bool = False) -> list[int]:
    query = select(InstantOrder).where(due(now))
    if passenger_id is not None:
        query = query.where(InstantOrder.passenger_id == passenger_id)
    rows = session.exec(query.order_by(InstantOrder.scheduled_at, InstantOrder.id).limit(limit)).all()
    if dry_run:
        return [order.id for order in rows]
    closed = []
    for order in rows:
        fresh = expire_if_due(session, order, now)
        if is_closed(fresh):
            closed.append(fresh.id)
    return closed
