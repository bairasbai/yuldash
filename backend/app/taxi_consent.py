"""Цена до назначения машины. Сервер принимает только собственное предложение."""
import json
from uuid import uuid4

from sqlalchemy import update
from sqlmodel import Session

from . import promo_ride, taxi_preorder
from .errors import herr
from .models import InstantOrder, InstantOrderStatus as S
from .timeutil import utcnow


def changed():
    return herr(409, "Цена изменилась. Проверь новый расчёт.", "Хаҡ үҙгәрҙе. Яңы иҫәпте тикшер.",
                code="price_changed")


def check_estimate(session: Session, owner: int, est: dict, limit: int) -> None:
    price = int(est["price"])
    preview = promo_ride.preview(session, owner, price, promo_ride.discountable_rub_from_estimate(est))
    if price * 100 - preview["promo_discount_kop"] > limit:
        raise changed()


def stage_order(session: Session, order: InstantOrder, limit: int) -> None:
    # Повторяем проверку после фактического захвата скидки, до первого commit.
    order.fare_consent = "{}"
    session.flush()
    try:
        discount = promo_ride.consume(session, order.passenger_id, order, commit=False)
    except promo_ride.PromoConflict:
        session.rollback()
        raise changed() from None
    if order.price_estimate * 100 - discount > limit:
        session.rollback()
        raise changed()


def _offer(order):
    return [order.current_offer_driver_id, str(order.offered_at), str(order.offer_expires_at)]


def current(order: InstantOrder) -> dict | None:
    if not order.fare_consent:
        return None
    item = json.loads(order.fare_consent)
    if not item or item.get("discount_released") or item["previous_kop"] != promo_ride.payable_kop(order):
        return None
    if not taxi_preorder.time_left(order, utcnow()):
        return None
    if item["reason"] == "scheduled":
        return item if order.status == S.scheduled else None
    if (order.status == S.offered and order.pickup_pending and item["offer"] == _offer(order)
            and order.offer_expires_at and order.offer_expires_at > utcnow()):
        return item
    return None


def payload(order, role):
    item = current(order)
    if not item:
        return {}
    if item.get("approved"):
        return {"price_consent_approved_kop": item["total_kop"]} if role == "passenger" else {}
    if role == "passenger":
        return {"price_consent": {k: item[k] for k in ("id", "reason", "previous_kop", "total_kop")}}
    return {"price_consent_waiting": True} if role == "driver" else {}


def _write(session, order, item, recipient):
    from .services import stage_notification, send_recorded_notification, _notify_storm

    now = utcnow()
    claim = update(InstantOrder).where(
        InstantOrder.id == order.id, InstantOrder.status == order.status,
        InstantOrder.fare_consent == order.fare_consent,
        InstantOrder.price_estimate == order.price_estimate,
        taxi_preorder.before_deadline(now),
    )
    if order.status == S.offered:
        claim = claim.where(InstantOrder.current_offer_driver_id == order.current_offer_driver_id,
                            InstantOrder.offered_at == order.offered_at,
                            InstantOrder.offer_expires_at == order.offer_expires_at,
                            InstantOrder.offer_expires_at > utcnow())
    if session.execute(claim.values(fare_consent=json.dumps(item))).rowcount != 1:
        session.rollback()
        order = taxi_preorder.expire_if_due(session, order)
        if taxi_preorder.is_closed(order):
            raise taxi_preorder.closed_error()
        raise changed()
    if (late := taxi_preorder.rollback_expired_write(session, order)) is not None:
        if taxi_preorder.is_closed(late):
            raise taxi_preorder.closed_error()
        raise changed()
    if item.get("approved"):
        title = ("Цена подтверждена", "Хаҡ раҫланды")
        body = ("Проверь заказ и прими его, если ещё готов ехать.",
                "Заказды тикшер һәм барырға әҙер булһаң, ҡабул ит.")
    else:
        title = ("Цена изменилась", "Хаҡ үҙгәрҙе")
        body = ("Открой заказ и проверь новую сумму.", "Заказды ас һәм яңы хаҡты тикшер.")
    push = not _notify_storm(session, recipient, "instant", order.id)
    note = stage_notification(session, recipient, "ride", *title, *body, ref_kind="instant", ref_id=order.id)
    session.commit()
    session.refresh(order)
    if push:
        send_recorded_notification(session, note)


def requires_approval(session, order, total, reason, approved_limit=None):
    if order.fare_consent is None or total <= promo_ride.payable_kop(order):
        return False
    item = current(order)
    if item:
        if (item.get("approved") or approved_limit == item["total_kop"]) and total <= item["total_kop"]:
            return False
        if total == item["total_kop"]:
            return True
    proposal = dict(id=str(uuid4()), reason=reason, previous_kop=promo_ride.payable_kop(order),
                    total_kop=total)
    if reason == "pickup":
        proposal["offer"] = _offer(order)
    _write(session, order, proposal, order.passenger_id)
    return True


def approve(session, order, proposal_id, limit):
    from .instant_service import activate_scheduled

    order = taxi_preorder.expire_if_due(session, order)
    if taxi_preorder.is_closed(order):
        return order
    item = current(order)
    if not item or item["id"] != proposal_id or item["total_kop"] != limit:
        raise changed()
    if item["reason"] == "scheduled":
        return activate_scheduled(session, order, manual=True, approved_limit=limit)
    if not item.get("approved"):
        _write(session, order, dict(item, approved=True), order.current_offer_driver_id)
    return order


def route_total(order: InstantOrder, ride_rub: int) -> int:
    """Та же база, что set_ride_price + reclamp, без отдельной платы за ожидание."""
    from .compensation import compensation_rub

    discount = promo_ride.cap_for_price(order.promo_discount_kop, ride_rub)
    return (ride_rub + compensation_rub(order)) * 100 - discount


def check_route(order: InstantOrder, total: int, limit: int | None) -> None:
    if limit is None:
        if order.fare_consent is None:
            return  # старые клиенты и заказы
        limit = promo_ride.payable_kop(order)
    if total > limit:
        raise changed()
