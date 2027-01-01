"""Durable result of a passenger's instant order submission. No route or phone stored."""
from hashlib import sha256
import json

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, select

from .errors import herr
from .models import InstantOrder, TaxiOrderAttempt, User


def lock_passenger(session: Session, owner: int) -> None:
    if session.exec(select(User.id).where(User.id == owner).with_for_update()).first() is None:
        raise herr(401, "Войди ещё раз", "Тағы бер тапҡыр ин")


def fingerprint(body) -> str:
    fields = body.model_dump(mode="json")
    # Preserve stored digests when legacy fields already identify the guest or the order is direct.
    if not fields.get("for_other") or fields["for_name"].strip() or fields["for_phone"].strip():
        fields.pop("for_other", None)
    data = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return sha256(data.encode()).hexdigest()


def reserve(session: Session, owner: int, key: str, digest: str | None = None) -> bool:
    # Единственный победитель даже в SQLite, где SELECT FOR UPDATE не блокирует.
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    statement = insert(TaxiOrderAttempt).values(
        passenger_id=owner, request_key=key, body_hash=digest
    ).on_conflict_do_nothing(index_elements=["passenger_id", "request_key"])
    return session.execute(statement).rowcount == 1


def read(session: Session, owner: int, key: str) -> TaxiOrderAttempt | None:
    return session.get(TaxiOrderAttempt, (owner, key), populate_existing=True)


def replay(session: Session, owner: int, key: str, digest: str) -> InstantOrder | None:
    attempt = read(session, owner, key)
    if attempt is None:
        return None
    if attempt.order_id is None or attempt.body_hash != digest:
        raise herr(409, "Проверь результат предыдущей попытки",
                   "Алдағы ынтылыштың һөҙөмтәһен тикшер", code="taxi_attempt_conflict")
    order = session.get(InstantOrder, attempt.order_id, populate_existing=True)
    if order is None or order.passenger_id != owner:
        raise herr(409, "Заказ недоступен", "Заказды асып булмай", code="taxi_attempt_closed")
    return order


def result(session: Session, owner: int, key: str, *, close: bool) -> dict:
    if close:
        lock_passenger(session, owner)
        reserve(session, owner, key)
    row = read(session, owner, key)
    order_id = row.order_id if row else None
    status = "committed" if order_id is not None else "closed" if row else "unknown"
    if close:
        session.commit()
    return {"status": status, "order_id": order_id}
