"""Допуск к приёму заказа для расчёта форы в ленте доставки."""

from datetime import datetime

from sqlalchemy import func
from sqlmodel import Session, select

from . import pretrip, quality, taxi, workday
from .config import settings
from .models import InstantOrder, InstantOrderStatus, ParcelDelivery


def orders_with_eligible_competition(
    session: Session, orders_by_courier: dict[int, set[int]], now: datetime,
) -> set[int]:
    """Карточки, доступные хотя бы одному приоритетному сопернику, который может их принять."""
    from .routers.courier import couriers_blocked_by_commission

    courier_ids = list(orders_by_courier)
    capacity = int(settings.flood_carrying_parcels_max)
    if not courier_ids or capacity <= 0:
        return set()

    full = set(session.exec(
        select(ParcelDelivery.courier_id)
        .where(
            ParcelDelivery.courier_id.in_(courier_ids),
            ParcelDelivery.status.in_(("accepted", "in_transit", "returning")),
        )
        .group_by(ParcelDelivery.courier_id)
        .having(func.count() >= capacity)
    ).all())
    busy = set(session.exec(
        select(InstantOrder.driver_id).where(
            InstantOrder.driver_id.in_(courier_ids),
            InstantOrder.status.in_((
                InstantOrderStatus.accepted, InstantOrderStatus.arriving, InstantOrderStatus.onboard,
            )),
        ).distinct()
    ).all())
    eligible = [courier_id for courier_id in courier_ids if courier_id not in full and courier_id not in busy]
    for blocked_ids in (
        quality.severe_review_driver_ids, taxi.expired_document_driver_ids,
        pretrip.pretrip_blocked_driver_ids, workday.rest_blocked_driver_ids,
    ):
        if not eligible:
            return set()
        blocked = blocked_ids(session, eligible, now)
        eligible = [courier_id for courier_id in eligible if courier_id not in blocked]

    debt_blocked = couriers_blocked_by_commission(session, eligible)
    remaining = set().union(*orders_by_courier.values())
    contested = set()
    for courier_id in eligible:
        if courier_id in debt_blocked:
            continue
        newly_contested = orders_by_courier[courier_id] & remaining
        contested.update(newly_contested)
        remaining.difference_update(newly_contested)
        if not remaining:
            break
    return contested
