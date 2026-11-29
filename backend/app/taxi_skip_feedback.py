"""Record optional Skip feedback without touching the live dispatch state."""

import hmac
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import literal
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, select

from .models import InstantOrder, OfferDecline
from .timeutil import utcnow

RECEIPT_PATTERN = r"^[1-9][0-9]{0,11}\.[0-9a-f]{64}\.[0-9a-f]{64}$"


def _digest(secret: bytes, domain: bytes, *values: int | str) -> str:
    payload = "|".join(map(str, values)).encode("ascii")
    return hmac.digest(secret, domain + b"\x00" + payload, "sha256").hex()


def issue(secret: bytes, driver_id: int, order_id: int, deadline: str, revision: str) -> str:
    """Issue only after the exact Skip's release committed successfully."""
    expiry = datetime.fromisoformat(deadline).replace(tzinfo=UTC) + timedelta(minutes=5)
    timestamp = int(expiry.timestamp())
    slot = _digest(secret, b"taxi-skip-feedback-slot-v1", driver_id, order_id, deadline, revision)
    signature = _digest(secret, b"taxi-skip-feedback-receipt-v1", driver_id, order_id, timestamp, slot)
    return f"{timestamp}.{slot}.{signature}"


def _slot(secret: bytes, driver_id: int, order_id: int, receipt: str) -> str | None:
    if not re.fullmatch(RECEIPT_PATTERN, receipt):
        return None
    timestamp, slot, signature = receipt.split(".")
    if int(timestamp) <= int(utcnow().replace(tzinfo=UTC).timestamp()):
        return None
    expected = _digest(secret, b"taxi-skip-feedback-receipt-v1", driver_id, order_id, int(timestamp), slot)
    return slot if hmac.compare_digest(signature, expected) else None


def record(session: Session, secret: bytes, driver_id: int, order_id: int,
           receipt: str, reason: str) -> bool:
    slot = _slot(secret, driver_id, order_id, receipt)
    if slot is None:
        return False
    dialect = session.get_bind().dialect.name
    if dialect not in ("sqlite", "postgresql"):
        raise NotImplementedError("unsupported Taxi Skip feedback database")
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    table = OfferDecline.__table__
    # First reason wins. Never store the receipt signature or update the order itself.
    values = select(InstantOrder.id, literal(driver_id), literal(reason), literal(slot),
                    literal(utcnow())).where(InstantOrder.id == order_id)
    session.execute(
        insert(table).from_select(["order_id", "driver_id", "reason", "feedback_slot", "created_at"], values)
        .on_conflict_do_nothing(index_elements=(table.c.feedback_slot,))
    )
    session.commit()
    return True
