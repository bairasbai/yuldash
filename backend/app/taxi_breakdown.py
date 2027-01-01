"""Finish an interrupted taxi trip using the existing early settlement."""

from datetime import datetime, timedelta, timezone

from pydantic import AwareDatetime, BaseModel, Field
from sqlmodel import Session, select

from . import debt, instant_service, promo_ride, services
from .models import DriverProfile, InstantOrder
from .timeutil import utcnow


class BreakdownStopIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    measured_at: AwareDatetime
    shared: bool = Field(strict=True)


class BreakdownIn(BaseModel):
    boarding_revision: int = Field(ge=0, strict=True)
    reassigns: int = Field(ge=0, strict=True)
    stop: BreakdownStopIn | None = None


def _shared_stop(order: InstantOrder, stop: BreakdownStopIn | None, now: datetime) -> dict | None:
    if stop is None or not stop.shared or order.onboard_at is None:
        return None
    measured_at = stop.measured_at.astimezone(timezone.utc).replace(tzinfo=None)
    if measured_at < order.onboard_at or not now - timedelta(seconds=60) <= measured_at <= now:
        return None
    return {"lat": stop.lat, "lng": stop.lng}


def finish(session: Session, order: InstantOrder, stop: BreakdownStopIn | None) -> None:
    now = utcnow()
    # The driver's consented fix is for the customer's next pickup. The fare keeps its existing inputs.
    shared_stop = _shared_stop(order, stop, now)
    instant_service.prepare_early_finish(session, order, "breakdown", now)
    order.breakdown_stop = shared_stop
    session.flush()
    promo_ride.reclamp(session, order, commit=False)
    session.refresh(order)
    commission = debt.accrue_for_order(session, order, commit=False)
    note = services.stage_notification(
        session, order.passenger_id, "ride", "Машина сломалась в пути", "Машина юлда ватылды",
        "Водитель досрочно завершил поездку. Расчёт доступен в заказе. Если сумма вызывает вопрос, обратись в поддержку.",
        "Йөрөтөүсе сәфәрҙе иртәрәк тамамланы. Иҫәпте заказда ҡарап була. Сумма буйынса һорау булһа, ярҙам хеҙмәтенә мөрәжәғәт ит.",
        ref_kind="instant", ref_id=order.id,
    )
    driver = session.exec(select(DriverProfile).where(DriverProfile.user_id == order.driver_id)).first()
    if driver is not None:
        instant_service.driver_go_offline(session, driver)
    session.commit()
    services.send_recorded_notification(session, note)
    if not instant_service.notify_pay_now_debt(session, commission):
        instant_service.notify_debt_near_block(session, commission)
