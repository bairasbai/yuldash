"""Ночная чистка сохраняет ответственность за посылку до явного возврата."""
from datetime import timedelta

from sqlmodel import Session

from app import cleanup
from app.cleanup import _rules, close_stale_parcels
from app.config import settings
from app.db import engine
from app.models import ParcelDelivery
from app.timeutil import utcnow


def _parcel(status: str, age_days: int, sender_id: int, courier_id: int | None = None) -> int:
    with Session(engine) as s:
        p = ParcelDelivery(sender_id=sender_id, courier_id=courier_id, status=status,
                           from_city="Баймак", to_city="Сибай",
                           created_at=utcnow() - timedelta(days=age_days))
        s.add(p)
        s.commit()
        s.refresh(p)
        return p.id


def test_old_order_return_started_today_survives_cleanup_and_can_be_confirmed(
    client, user_factory, monkeypatch,
):
    sender = user_factory("Отправитель")
    courier = user_factory("Курьер")
    age = settings.parcel_open_days + 5
    pid = _parcel("in_transit", age, sender["id"], courier["id"])
    expired = _parcel("created", age, sender["id"])
    started = client.post(f"/parcels/{pid}/return-start", headers=courier["auth"])
    assert started.status_code == 200, started.text

    notices = []
    monkeypatch.setattr(cleanup, "_notify_closed", lambda kind, rows: notices.extend(
        (kind, parcel_id, uid) for parcel_id, uid in rows
    ))
    now = utcnow()
    assert close_stale_parcels(now) == 1
    assert close_stale_parcels(now + timedelta(days=1)) == 0
    assert notices == [("parcel", expired, sender["id"])]

    with Session(engine) as s:
        parcel = s.get(ParcelDelivery, pid)
        assert (parcel.status, parcel.courier_id, parcel.returned_at) == (
            "returning", courier["id"], None,
        )
        assert s.get(ParcelDelivery, expired).status == "canceled"

    first = client.post(f"/parcels/{pid}/return-done", headers=courier["auth"])
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "returned"
    with Session(engine) as s:
        closed_at = s.get(ParcelDelivery, pid).returned_at
        assert closed_at is not None

    again = client.post(f"/parcels/{pid}/return-done", headers=courier["auth"])
    assert again.status_code == 200, again.text
    with Session(engine) as s:
        assert s.get(ParcelDelivery, pid).returned_at == closed_at


def test_fresh_returning_parcel_is_left_alone(user_factory):
    """Свежий возврат трогать нельзя — курьер прямо сейчас в пути к отправителю."""
    sender = user_factory("Отправитель2")
    pid = _parcel("returning", age_days=0, sender_id=sender["id"])

    close_stale_parcels()

    with Session(engine) as s:
        assert s.get(ParcelDelivery, pid).status == "returning"


def test_in_transit_is_still_left_alone(user_factory):
    """Проверка на месте: «везу получателю» автоматика по-прежнему НЕ трогает —
    посылка у человека в руках, и это решено осознанно."""
    sender = user_factory("Отправитель3")
    pid = _parcel("in_transit", age_days=settings.parcel_open_days + 5, sender_id=sender["id"])

    close_stale_parcels()

    with Session(engine) as s:
        assert s.get(ParcelDelivery, pid).status == "in_transit"


def test_cleanup_rule_covers_returned():
    """Возвращённые доставки должны попадать под ночную чистку наравне с остальными."""
    rule = next(r for r in _rules(utcnow()) if r[1] == "parceldelivery")
    where = rule[2]
    for status in ("delivered", "canceled", "returned"):
        assert f"'{status}'" in where, (
            f"статус «{status}» терминальный, но под чистку не попадает — такие строки копятся вечно"
        )
