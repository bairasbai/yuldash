"""Guest booking identity for new and existing taxi orders."""

from sqlalchemy import func, or_

from .models import InstantOrder


def booked_for_guest(order: InstantOrder) -> bool:
    return bool(order.for_other or order.for_name.strip() or order.for_phone.strip())


def guest_order_condition():
    return or_(
        InstantOrder.for_other.is_(True),
        func.trim(InstantOrder.for_name) != "",
        func.trim(InstantOrder.for_phone) != "",
    )
