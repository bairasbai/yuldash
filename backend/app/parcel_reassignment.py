"""Preserve a parcel quote and separate the expenses of released couriers."""
from datetime import datetime

from sqlalchemy import BigInteger, func, update

from .instant_service import capped_waiting_kop
from sqlmodel import Field, Session, SQLModel, select

from .models import ParcelDelivery
from .timeutil import utcnow


class ParcelCourierRelease(SQLModel, table=True):
    __tablename__ = "parcel_courier_release"

    id: int | None = Field(default=None, primary_key=True)
    parcel_id: int = Field(foreign_key="parceldelivery.id", ondelete="CASCADE", index=True)
    courier_id: int | None = Field(default=None, foreign_key="user.id", ondelete="SET NULL", index=True)
    source: str = Field(max_length=12)
    accepted_at: datetime | None = None
    released_at: datetime
    service_price_kop: int = Field(sa_type=BigInteger)
    pickup_fee_kop: int = Field(sa_type=BigInteger)
    pickup_km: float
    waiting_started_at: datetime | None = None
    waiting_sender_kop: int = Field(sa_type=BigInteger)
    waiting_receiver_kop: int = Field(sa_type=BigInteger)
    open_waiting_kop: int | None = Field(default=None, sa_type=BigInteger)


def first_service_price(parcel_id):
    return (select(ParcelCourierRelease.service_price_kop)
            .where(ParcelCourierRelease.parcel_id == parcel_id)
            .order_by(ParcelCourierRelease.id).limit(1))


def reassigned_service_price(session: Session, parcel: ParcelDelivery) -> int | None:
    if parcel.delivery_type == "poputka" or parcel.id is None:
        return None
    return session.exec(first_service_price(parcel.id)).first()


def reassigned_prices(session: Session, parcel_ids: list[int]) -> dict[int, int]:
    if not parcel_ids:
        return {}
    price = first_service_price(ParcelDelivery.id).correlate(ParcelDelivery).scalar_subquery()
    return {pid: amount for pid, amount in session.exec(
        select(ParcelDelivery.id, price).where(ParcelDelivery.id.in_(parcel_ids))
    ) if amount is not None}


def courier_service_price(parcel: ParcelDelivery, reassigned_price: int | None) -> int:
    return parcel.delivery_price_kop if reassigned_price is None else reassigned_price


_CUSTODY_AMOUNTS = (ParcelDelivery.goods_actual_kop, ParcelDelivery.delivery_attempts,
                    ParcelDelivery.return_fee_kop, ParcelDelivery.cancel_fee_kop)
_CUSTODY_DATES = (ParcelDelivery.settled_at, ParcelDelivery.returned_at, ParcelDelivery.delivered_at)


def has_committed_custody(parcel: ParcelDelivery) -> bool:
    return parcel.settled or any(getattr(parcel, field.key) for field in (*_CUSTODY_AMOUNTS, *_CUSTODY_DATES))


def custody_free_conditions():
    return (
        ParcelDelivery.settled.is_not(True),
        *(func.coalesce(field, 0) == 0 for field in _CUSTODY_AMOUNTS),
        *(field.is_(None) for field in _CUSTODY_DATES),
    )


def has_legacy_courier_state(parcel: ParcelDelivery) -> bool:
    return (parcel.delivery_type != "poputka"
            and (not parcel.pickup_pending and parcel.distance_km > 0
                 or bool(parcel.pickup_fee_kop or parcel.pickup_km or parcel.pickup_enroute
                         or parcel.waiting_started_at or parcel.waiting_sender_kop
                         or parcel.waiting_receiver_kop)))


def service_price_before_courier_expenses(parcel: ParcelDelivery) -> int:
    return max(0, parcel.delivery_price_kop - parcel.pickup_fee_kop
               - parcel.waiting_sender_kop - parcel.waiting_receiver_kop)


def _reset_costs(parcel: ParcelDelivery) -> dict:
    return {
        "pickup_fee_kop": 0, "pickup_km": 0.0, "pickup_enroute": False,
        "pickup_pending": parcel.delivery_type != "poputka" and parcel.distance_km > 0,
        "waiting_started_at": None, "waiting_sender_kop": 0, "waiting_receiver_kop": 0,
    }


def _released_assignment(session: Session, parcel: ParcelDelivery, source: str) -> ParcelCourierRelease:
    service_price = reassigned_service_price(session, parcel)
    if service_price is None:
        service_price = service_price_before_courier_expenses(parcel)
    legacy = source == "legacy"
    now = utcnow()
    waiting_total = parcel.waiting_sender_kop + parcel.waiting_receiver_kop
    open_waiting = None if legacy else max(
        0, capped_waiting_kop(waiting_total, parcel.waiting_started_at, now) - waiting_total
    )
    return ParcelCourierRelease(
        parcel_id=parcel.id, courier_id=None if legacy else parcel.courier_id,
        source=source, accepted_at=None if legacy else parcel.accepted_at,
        released_at=now, service_price_kop=service_price, open_waiting_kop=open_waiting,
        pickup_fee_kop=parcel.pickup_fee_kop, pickup_km=parcel.pickup_km,
        waiting_started_at=parcel.waiting_started_at, waiting_sender_kop=parcel.waiting_sender_kop,
        waiting_receiver_kop=parcel.waiting_receiver_kop,
    )


def release_assignment(session: Session, parcel: ParcelDelivery, source: str, reason: str) -> bool:
    """Archive and reset in the same transaction. The assignment must still be releasable."""
    if parcel.status != "accepted" or has_committed_custody(parcel):
        return False
    expense = (_released_assignment(session, parcel, source)
               if parcel.delivery_type != "poputka" else None)
    result = session.execute(
        update(ParcelDelivery).where(
            ParcelDelivery.id == parcel.id, ParcelDelivery.status == "accepted",
            ParcelDelivery.courier_id == parcel.courier_id,
            ParcelDelivery.accepted_at == parcel.accepted_at,
            *custody_free_conditions(),
        ).values(
            **_reset_costs(parcel), status="created", courier_id=None, accepted_at=None,
            pickup_photo_url="", return_reason=reason,
        )
    )
    if result.rowcount != 1:
        return False
    if expense is not None:
        session.add(expense)
    return True


def archive_legacy_costs(session: Session, parcel: ParcelDelivery) -> None:
    """The old release cleared the courier id, so the historical expense has no owner."""
    session.add(_released_assignment(session, parcel, "legacy"))
    for field, value in _reset_costs(parcel).items():
        setattr(parcel, field, value)
    parcel.pickup_photo_url = ""
