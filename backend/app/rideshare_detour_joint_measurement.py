"""Measure two agreed points without locks, then recheck under the writer's transaction."""

from dataclasses import dataclass
from typing import Literal

import httpx
from sqlalchemy.engine import Engine
from sqlmodel import Session

from .config import Settings
from .models import User
from .rideshare_detour_cap_api import DetourCapApiPolicy, read_detour_cap_api_policy
from .rideshare_detour_joint_authority import LockedJointDetourCapRequest, lock_current_joint_detour_cap_request
from .rideshare_detour_joint_cap import JointDetourCapEvidence, JointDetourCapQuote, quote_joint_detour_cap
from .rideshare_detour_osrm import DetourMeasurementUnavailable, SharedAddressRoadMeasurement, configured_osrm_router


JointDetourRole = Literal["passenger", "driver", "participant"]


@dataclass(frozen=True, repr=False)
class JointDetourCapIntent:
    booking_id: int
    pickup_proposal_id: str
    pickup_proposal_version: int
    dropoff_proposal_id: str
    dropoff_proposal_version: int


@dataclass(frozen=True, repr=False)
class JointDetourCapCapture:
    intent: JointDetourCapIntent
    actor_id: int
    role: JointDetourRole
    evidence: JointDetourCapEvidence
    policy: DetourCapApiPolicy


@dataclass(frozen=True, repr=False)
class MeasuredJointDetourCap(JointDetourCapCapture):
    road: SharedAddressRoadMeasurement


@dataclass(frozen=True, repr=False)
class LockedJointDetourCapQuote:
    current: LockedJointDetourCapRequest
    quote: JointDetourCapQuote


def lock_joint_detour_cap_intent(
    session: Session, intent: JointDetourCapIntent, user: User, *, role: JointDetourRole, config: Settings,
    require_passage: bool = True,
) -> LockedJointDetourCapRequest | None:
    if type(intent.booking_id) is not int or intent.booking_id < 1:
        return None
    return lock_current_joint_detour_cap_request(
        session, intent.booking_id, user, pickup_proposal_id=intent.pickup_proposal_id,
        pickup_proposal_version=intent.pickup_proposal_version, dropoff_proposal_id=intent.dropoff_proposal_id,
        dropoff_proposal_version=intent.dropoff_proposal_version, role=role, config=config,
        require_passage=require_passage,
    )


def measure_joint_detour_cap(
    engine: Engine,
    intent: JointDetourCapIntent,
    actor_id: int,
    *,
    role: JointDetourRole,
    config: Settings,
    transport: httpx.BaseTransport | None = None,
) -> MeasuredJointDetourCap | None:
    """Call before entering the writer's transaction. The private result is not a quote yet."""
    if engine.dialect.name != "postgresql" or type(actor_id) is not int or actor_id < 1:
        return None
    with Session(engine) as session:
        actor = session.get(User, actor_id)
        if actor is None:
            return None
        current = lock_joint_detour_cap_intent(session, intent, actor, role=role, config=config)
        if current is None:
            return None
        captured = JointDetourCapCapture(intent, actor_id, role, current.evidence, current.policy)

    return measure_captured_joint_detour_cap(captured, config=config, transport=transport)


def measure_captured_joint_detour_cap(
    captured: JointDetourCapCapture,
    *,
    config: Settings,
    transport: httpx.BaseTransport | None = None,
) -> MeasuredJointDetourCap | None:
    """Measure immutable authority after the transaction that captured it has closed."""
    effective = config.model_copy()
    try:
        if read_detour_cap_api_policy(effective) != captured.policy:
            return None
    except DetourMeasurementUnavailable:
        return None
    router = configured_osrm_router(effective, transport=transport)
    if router is None:
        return None
    route = captured.evidence.request
    try:
        road = router.measure_shared_address(
            route.before, route.pins, route.after, max_extra_seconds=captured.policy.address.max_extra_seconds,
        )
    except DetourMeasurementUnavailable:
        return None
    return MeasuredJointDetourCap(captured.intent, captured.actor_id, captured.role, captured.evidence, captured.policy, road)


def recheck_joint_detour_cap_under_locks(
    session: Session,
    intent: JointDetourCapIntent,
    user: User,
    measured: MeasuredJointDetourCap,
    *,
    role: JointDetourRole,
    config: Settings,
) -> LockedJointDetourCapQuote | None:
    """Revalidate a measurement before a write. The caller owns all commit and rollback decisions."""
    if type(user.id) is not int or user.id != measured.actor_id or role != measured.role or intent != measured.intent:
        return None
    current = lock_joint_detour_cap_intent(session, intent, user, role=role, config=config)
    if current is None or current.policy != measured.policy:
        return None
    quote = quote_joint_detour_cap(measured.evidence, current.evidence, measured.road, rate=current.policy.rate)
    return None if quote is None else LockedJointDetourCapQuote(current, quote)
