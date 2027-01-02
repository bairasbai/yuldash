"""Passenger-requested early exit, separate from refusing a route change."""

from typing import Literal

from pydantic import BaseModel, Field
from sqlmodel import Session

from . import debt, instant_service, promo_ride, services
from .errors import herr
from .models import InstantOrder, InstantOrderStatus as S
from .timeutil import utcnow


class EarlyExitIn(BaseModel):
    action: Literal["request", "withdraw", "decline", "confirm"]
    version: int = Field(ge=0, strict=True)
    boarding_revision: int = Field(ge=0, strict=True)
    reassigns: int = Field(ge=0, strict=True)


TRANSITION = {
    "request": "pending",
    "withdraw": "withdrawn",
    "decline": "declined",
    "confirm": "confirmed",
}

NOTICES = {
    "request": (
        "Пассажир просит закончить поездку раньше", "Юлсы сәфәрҙе иртәрәк тамамлауҙы һорай",
        "Подтверди высадку, когда пассажир выйдет из машины.",
        "Юлсы машинанан төшкәс, төшөүен раҫла.",
    ),
    "decline": (
        "Водитель не подтвердил просьбу", "Йөрөтөүсе үтенесте раҫламаны",
        "Поездка продолжается.", "Сәфәр дауам итә.",
    ),
    "confirm": (
        "Поездка завершена досрочно", "Сәфәр иртәрәк тамамланды",
        "Итог доступен в чеке.", "Йомғаҡ чекта күренә.",
    ),
}


def apply(session: Session, order: InstantOrder, body: EarlyExitIn) -> None:
    current = instant_service.early_exit_payload(order)
    next_state = TRANSITION[body.action]
    if current["version"] == body.version + 1 and current["state"] == next_state:
        return
    if current["version"] != body.version:
        raise herr(409, "Просьба изменилась. Проверь поездку ещё раз.",
                   "Үтенес үҙгәрҙе. Сәфәрҙе яңынан тикшер.")
    pending = current["state"] == "pending"
    if order.status != S.onboard or pending != (body.action != "request"):
        raise herr(409, "Сейчас это действие недоступно.", "Был ғәмәл әлегә мөмкин түгел.")

    instant_service.set_early_exit_state(order, next_state)
    session.add(order)
    commission = None
    if body.action == "confirm":
        instant_service.prepare_early_finish(session, order, "passenger_request", utcnow())
        session.flush()
        promo_ride.reclamp(session, order, commit=False)
        session.refresh(order)
        commission = debt.accrue_for_order(session, order, commit=False)

    note = None
    if body.action in NOTICES:
        recipient = order.driver_id if body.action == "request" else order.passenger_id
        if recipient is not None:
            note = services.stage_notification(
                session, recipient, "ride", *NOTICES[body.action],
                ref_kind="instant", ref_id=order.id,
            )
    session.commit()
    if note is not None:
        services.send_recorded_notification(session, note)
    if commission is not None and not instant_service.notify_pay_now_debt(session, commission):
        instant_service.notify_debt_near_block(session, commission)
