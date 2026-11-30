"""Atomic outcome slot for the attempt-aware Taxi Accept protocol.

This module neither accepts nor retires a live offer by itself. The caller owns
the SQL transaction and all admission and side-effect checks. Before adding
retirement or cleanup, bound attempt lifetime and retention together.
"""

import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal
from uuid import UUID

from sqlalchemy import DateTime, and_, func, literal, or_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import Session, select

from .models import InstantOrder
from .taxi_accept_attempt_models import TaxiAcceptAttempt


class Outcome(StrEnum):
    committed = "committed"
    retired = "retired"


@dataclass(frozen=True)
class AttemptKey:
    driver_id: int
    order_id: int
    attempt_id: str
    deadline: str
    revision: str

    def binding(self, secret: bytes) -> bytes:
        if not all(type(value) is int and 0 < value <= 2**31 - 1 for value in (self.driver_id, self.order_id)):
            raise ValueError("invalid identifier")
        parsed = UUID(self.attempt_id)
        if parsed.version != 4 or str(parsed) != self.attempt_id:
            raise ValueError("invalid attempt")
        if not 1 <= len(self.deadline) <= 40 or not re.fullmatch(r"[0-9a-f]{64}", self.revision):
            raise ValueError("invalid offer binding")
        value = [self.driver_id, self.order_id, self.attempt_id, self.deadline, self.revision]
        payload = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()
        return hmac.digest(secret, b"taxi-driver-accept-attempt\x00" + payload, "sha256")


def offer_attempt(secret: bytes, driver_id: int, order_id: int, deadline: str, revision: str) -> AttemptKey:
    """One database slot per exact offer for its current driver, not per HTTP request."""
    payload = json.dumps([driver_id, order_id, deadline, revision], ensure_ascii=True, separators=(",", ":")).encode()
    digest = hmac.digest(secret, b"taxi-driver-accept-slot-v2\x00" + payload, "sha256")
    return AttemptKey(driver_id, order_id, str(UUID(bytes=digest[:16], version=4)), deadline, revision)


def offer_proof(key: AttemptKey, secret: bytes) -> str:
    """Prove the exact offer was disclosed to this driver; not itself permission to retire it."""
    return hmac.digest(secret, b"taxi-driver-offer-proof-v2\x00" + key.binding(secret), "sha256").hex()


def valid_offer_proof(key: AttemptKey, secret: bytes, proof: str) -> bool:
    if not re.fullmatch(r"[0-9a-f]{64}", proof):
        return False
    return hmac.compare_digest(proof, offer_proof(key, secret))


_TABLE = TaxiAcceptAttempt.__table__
_C = _TABLE.c


def stage(session: Session, key: AttemptKey, secret: bytes, outcome: Outcome) -> bool:
    """First transaction claims the slot. Commit/rollback is the caller's job.

    A staged committed outcome must be rolled back unless the exact guarded
    assignment also succeeds in this transaction. A False return is never
    permission to continue a write. In the assignment/retirement protocol,
    both writers must serialize on the parent order before taking this slot.
    Never turn a staged write into externally visible evidence before commit.
    """
    dialect = session.get_bind().dialect.name
    if dialect not in ("sqlite", "postgresql"):
        raise NotImplementedError("unsupported Taxi Accept attempt database")
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = insert(_TABLE).values(
        driver_id=key.driver_id, order_id=key.order_id, attempt_id=key.attempt_id,
        binding=key.binding(secret), state=outcome.value,
    ).on_conflict_do_nothing(index_elements=(_C.driver_id, _C.order_id, _C.attempt_id)).returning(_C.attempt_id)
    return session.execute(stmt).scalar_one_or_none() == key.attempt_id


def read(session: Session, key: AttemptKey, secret: bytes) -> Outcome | None:
    """Missing/mismatched evidence is unknown, not rejection or retirement."""
    binding = key.binding(secret)
    row = session.exec(select(_C.binding, _C.state).where(
        _C.driver_id == key.driver_id, _C.order_id == key.order_id, _C.attempt_id == key.attempt_id,
    )).first()
    if row is None or not hmac.compare_digest(binding, row.binding):
        return None
    return Outcome(row.state)


def retire_expired(
    session: Session, key: AttemptKey, secret: bytes, proof: str, *, allow_cutoff: bool = False,
    successor_terms: tuple[ColumnElement[bool], ...] = (),
) -> Outcome | Literal["obsolete"] | None:
    """Freeze a disclosed offer after expiry or an atomically observed payment successor."""
    if not valid_offer_proof(key, secret, proof):
        return None
    try:
        deadline = datetime.fromisoformat(key.deadline)
        window_end = deadline + timedelta(hours=24)
    except (ValueError, OverflowError):
        return None
    if deadline.tzinfo is not None or deadline.isoformat() != key.deadline:
        return None

    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        # Accept uses this same lock before touching the evidence slot.
        locked = session.exec(select(InstantOrder.id).where(InstantOrder.id == key.order_id)
                              .with_for_update()).first()
        if locked is None:
            return None
        clock = func.timezone("UTC", func.clock_timestamp())
        expired = clock > literal(deadline, type_=DateTime())
        within_window = clock <= literal(window_end, type_=DateTime())
        insert = pg_insert
    elif dialect == "sqlite":
        # One write statement checks the clock, parent and slot in SQLite's writer transaction.
        # SQLite rounds timestamps to milliseconds: wait past an extra two milliseconds.
        clock = func.julianday("now")
        expired = clock > func.julianday(key.deadline, "+0.002 seconds")
        within_window = clock <= func.julianday(window_end.isoformat())
        insert = sqlite_insert
    else:
        raise NotImplementedError("unsupported Taxi Accept attempt database")
    values = select(
        literal(key.driver_id), InstantOrder.id, literal(key.attempt_id),
        literal(key.binding(secret)), literal(Outcome.retired.value),
    ).where(
        InstantOrder.id == key.order_id, within_window,
        or_(expired, and_(*successor_terms)) if successor_terms else expired,
    )
    stmt = insert(_TABLE).from_select(
        ["driver_id", "order_id", "attempt_id", "binding", "state"], values,
    ).on_conflict_do_nothing(index_elements=(_C.driver_id, _C.order_id, _C.attempt_id))
    session.execute(stmt)
    outcome = read(session, key, secret)
    if outcome is not None or not allow_cutoff:
        return outcome

    # After the per-attempt write window, keep at most one cutoff per order. It
    # only moves forward, under the same parent/writer lock, and v2 checks it at
    # the assignment UPDATE. This does not assert that Accept never happened.
    cutoff = InstantOrder.accept_v2_closed_through
    session.execute(update(InstantOrder).where(
        InstantOrder.id == key.order_id, expired, ~within_window,
        cutoff.is_(None) | (cutoff < deadline),
    ).values(accept_v2_closed_through=deadline).execution_options(synchronize_session=False))
    return "obsolete" if session.exec(select(InstantOrder.id).where(
        InstantOrder.id == key.order_id, cutoff >= deadline,
    )).first() is not None else None
