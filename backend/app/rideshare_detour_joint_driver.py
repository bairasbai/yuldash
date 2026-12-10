"""Fresh driver consent and the immutable receipt for one joint detour offer."""

import re
from dataclasses import dataclass
from datetime import datetime

import httpx
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from .config import Settings
from .errors import herr
from .models import Booking, Ride, User
from .rideshare_detour_cap import _MAX_CAP_RUBLES
from .rideshare_detour_joint_authority import LockedJointDetourCapRequest
from .rideshare_detour_joint_cap import JointDetourSide
from .rideshare_detour_joint_cap_models import JointDetourCapReceipt
from .rideshare_detour_joint_measurement import (
    JointDetourCapCapture,
    JointDetourCapIntent,
    MeasuredJointDetourCap,
    lock_joint_detour_cap_intent,
    measure_captured_joint_detour_cap,
    recheck_joint_detour_cap_under_locks,
)
from .rideshare_detour_joint_pending import (
    current_pending_joint_offer_under_locks,
    joint_detour_cap_enabled,
    joint_detour_road_fingerprint,
)
from .services import lock_booking_and_ride_for_user


@dataclass(frozen=True, repr=False)
class JointDetourDriverAnswer:
    intent: JointDetourCapIntent
    offer_id: str
    maximum_rubles: int


@dataclass(frozen=True, repr=False)
class PreparedJointDetourDriverAnswer:
    answer: JointDetourDriverAnswer
    actor_id: int
    measured: MeasuredJointDetourCap | None


@dataclass(frozen=True, repr=False)
class JointDetourReceiptStatus:
    offer_id: str
    maximum_rubles: int
    pickup_proposal_version: int
    dropoff_proposal_version: int
    shown_at: datetime
    expires_at: datetime
    passenger_confirmed_at: datetime
    driver_confirmed_at: datetime


def _valid_offer_id(offer_id: str) -> bool:
    return isinstance(offer_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{24}", offer_id) is not None


def _valid_answer(answer: JointDetourDriverAnswer) -> bool:
    intent = answer.intent
    return (
        _valid_offer_id(answer.offer_id)
        and type(answer.maximum_rubles) is int and 0 <= answer.maximum_rubles <= _MAX_CAP_RUBLES
        and type(intent.booking_id) is int and intent.booking_id > 0
        and all(type(version) is int and version > 0 for version in (intent.pickup_proposal_version, intent.dropoff_proposal_version))
        and all(isinstance(pid, str) and pid.strip() for pid in (intent.pickup_proposal_id, intent.dropoff_proposal_id))
    )


def _driver_booking(session: Session, booking_id: int, user: User) -> tuple[Booking, Ride]:
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if user.id != ride.driver_id:
        raise herr(403, "Отвечать на предложение может только водитель",
                   "Тәҡдимгә тик йөрөтөүсе яуап бирә ала")
    return booking, ride


def _receipt(session: Session, booking: Booking, ride: Ride, offer_id: str) -> JointDetourCapReceipt | None:
    receipt = session.exec(select(JointDetourCapReceipt).where(
        JointDetourCapReceipt.booking_id == booking.id, JointDetourCapReceipt.offer_id == offer_id,
    ).execution_options(populate_existing=True)).one_or_none()
    if receipt is None or (receipt.ride_id, receipt.passenger_id, receipt.driver_id) != (
        ride.id, booking.passenger_id, ride.driver_id,
    ):
        return None
    return receipt


def _status(receipt: JointDetourCapReceipt) -> JointDetourReceiptStatus:
    return JointDetourReceiptStatus(
        receipt.offer_id, receipt.maximum_rubles, receipt.pickup_proposal_version, receipt.dropoff_proposal_version,
        receipt.shown_at, receipt.expires_at, receipt.passenger_confirmed_at, receipt.driver_confirmed_at,
    )


def _exact_replay(receipt: JointDetourCapReceipt, answer: JointDetourDriverAnswer) -> JointDetourReceiptStatus | None:
    intent = answer.intent
    exact = (
        (receipt.pickup_proposal_id, receipt.pickup_proposal_version) == (intent.pickup_proposal_id, intent.pickup_proposal_version)
        and (receipt.dropoff_proposal_id, receipt.dropoff_proposal_version)
        == (intent.dropoff_proposal_id, intent.dropoff_proposal_version)
        and receipt.maximum_rubles == answer.maximum_rubles
    )
    return _status(receipt) if exact else None


def read_joint_detour_receipt(
    session: Session, booking_id: int, user: User, offer_id: str,
) -> JointDetourReceiptStatus | None:
    """Return an exact historical receipt to a participant, including when new offers are disabled."""
    if not _valid_offer_id(offer_id) or type(booking_id) is not int or booking_id < 1:
        return None
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    receipt = _receipt(session, booking, ride, offer_id)
    return None if receipt is None else _status(receipt)


def joint_detour_receipt_for_pair_under_locks(
    session: Session, ride: Ride, booking: Booking, pickup: JointDetourSide, dropoff: JointDetourSide,
) -> JointDetourCapReceipt | None:
    """Read the receipt that binds these exact accepted sides to the current participants."""
    receipt = session.exec(select(JointDetourCapReceipt).where(
        JointDetourCapReceipt.booking_id == booking.id,
        JointDetourCapReceipt.pickup_proposal_version == pickup.proposal_version,
        JointDetourCapReceipt.dropoff_proposal_version == dropoff.proposal_version,
    ).execution_options(populate_existing=True)).one_or_none()
    if receipt is None or (
        receipt.ride_id, receipt.passenger_id, receipt.driver_id,
        receipt.pickup_proposal_id, receipt.dropoff_proposal_id,
        receipt.pickup_receipt_offer_id, receipt.dropoff_receipt_offer_id,
    ) != (
        ride.id, booking.passenger_id, ride.driver_id, pickup.proposal_id, dropoff.proposal_id,
        pickup.offer_id, dropoff.offer_id,
    ):
        return None
    return receipt


def current_joint_detour_receipt_under_locks(
    session: Session, current: LockedJointDetourCapRequest,
) -> JointDetourReceiptStatus | None:
    evidence = current.evidence
    receipt = joint_detour_receipt_for_pair_under_locks(
        session, current.ride, current.booking, evidence.pickup, evidence.dropoff,
    )
    return None if receipt is None else _status(receipt)


def prepare_joint_detour_driver_answer(
    engine: Engine, answer: JointDetourDriverAnswer, actor_id: int, *,
    config: Settings, transport: httpx.BaseTransport | None = None,
) -> JointDetourReceiptStatus | PreparedJointDetourDriverAnswer | None:
    """Inspect the passenger's exact consent, close the read transaction, then measure the route."""
    if engine.dialect.name != "postgresql" or not _valid_answer(answer) or type(actor_id) is not int or actor_id < 1:
        return None
    intent = answer.intent
    with Session(engine) as session:
        user = session.get(User, actor_id)
        if user is None:
            return None
        booking, ride = _driver_booking(session, intent.booking_id, user)
        receipt = _receipt(session, booking, ride, answer.offer_id)
        if receipt is not None:
            return _exact_replay(receipt, answer)
        if not joint_detour_cap_enabled(config):
            return None
        current = lock_joint_detour_cap_intent(session, intent, user, role="driver", config=config)
        if current is None:
            return None
        pending = current_pending_joint_offer_under_locks(session, current, config)
        if pending is None:
            return None
        row, _ = pending
        if row.id != answer.offer_id or row.maximum_rubles != answer.maximum_rubles or row.passenger_confirmed_at is None:
            return None
        captured = JointDetourCapCapture(intent, actor_id, "driver", current.evidence, current.policy)

    measured = (
        measure_captured_joint_detour_cap(captured, config=config, transport=transport)
        if joint_detour_cap_enabled(config) else None
    )
    return PreparedJointDetourDriverAnswer(answer, actor_id, measured)


def store_joint_detour_driver_answer_under_locks(
    session: Session, prepared: PreparedJointDetourDriverAnswer, user: User, *, config: Settings,
) -> JointDetourReceiptStatus | None:
    """Recheck or replay and atomically consume the offer. The caller owns the commit."""
    answer = prepared.answer
    if user.id != prepared.actor_id or not _valid_answer(answer):
        return None
    intent = answer.intent
    booking, ride = _driver_booking(session, intent.booking_id, user)
    receipt = _receipt(session, booking, ride, answer.offer_id)
    if receipt is not None:
        return _exact_replay(receipt, answer)
    if prepared.measured is None or not joint_detour_cap_enabled(config):
        return None
    locked = recheck_joint_detour_cap_under_locks(session, intent, user, prepared.measured, role="driver", config=config)
    if locked is None:
        return None
    current, quote = locked.current, locked.quote
    pending = current_pending_joint_offer_under_locks(session, current, config)
    if pending is None:
        return None
    row, now = pending
    if (
        row.id != answer.offer_id or row.passenger_confirmed_at is None
        or row.maximum_rubles != answer.maximum_rubles or row.maximum_rubles != quote.maximum_rubles
        or row.road_fingerprint != joint_detour_road_fingerprint(quote.road)
    ):
        return None
    evidence = current.evidence
    receipt = JointDetourCapReceipt(
        offer_id=row.id, booking_id=booking.id, ride_id=ride.id,
        passenger_id=evidence.passenger_id, driver_id=evidence.driver_id,
        pickup_receipt_offer_id=row.pickup_receipt_offer_id, dropoff_receipt_offer_id=row.dropoff_receipt_offer_id,
        pickup_proposal_id=evidence.pickup.proposal_id, dropoff_proposal_id=evidence.dropoff.proposal_id,
        pickup_proposal_version=row.pickup_proposal_version, dropoff_proposal_version=row.dropoff_proposal_version,
        rate_generation=row.rate_generation, rubles_per_km=row.rubles_per_km, maximum_rubles=row.maximum_rubles,
        snapshot_fingerprint=row.snapshot_fingerprint, road_fingerprint=row.road_fingerprint,
        shown_at=row.shown_at, expires_at=row.expires_at, passenger_confirmed_at=row.passenger_confirmed_at,
        driver_confirmed_at=now,
    )
    session.add(receipt)
    session.delete(row)
    session.flush()
    return _status(receipt)
