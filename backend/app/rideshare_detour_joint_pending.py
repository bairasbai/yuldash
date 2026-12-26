"""Private passenger offer and consent for one shared detour covering both points."""

from dataclasses import asdict, dataclass
from datetime import datetime
from secrets import token_urlsafe

from sqlmodel import Session, select

from .config import Settings
from .models import User
from .rideshare_detour_cap_api import read_detour_cap_api_policy
from .rideshare_detour_fingerprint import detour_fingerprint
from .rideshare_detour_joint_authority import LockedJointDetourCapRequest
from .rideshare_detour_joint_cap_models import JointDetourCapReceipt, PendingJointDetourCap
from .rideshare_detour_joint_measurement import (
    JointDetourCapIntent,
    JointDetourRole,
    MeasuredJointDetourCap,
    lock_joint_detour_cap_intent,
    recheck_joint_detour_cap_under_locks,
)
from .rideshare_detour_observation import detour_observation_time
from .rideshare_detour_osrm import DetourMeasurementUnavailable, SharedAddressRoadMeasurement


@dataclass(frozen=True, repr=False)
class JointDetourOfferStatus:
    offer_id: str
    maximum_rubles: int
    shown_at: datetime
    expires_at: datetime
    passenger_confirmed_at: datetime | None


def joint_detour_cap_enabled(config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_joint_cap_enabled
            and config.rideshare_detour_shared_measurement_enabled)


def _pending(session: Session, booking_id: int) -> PendingJointDetourCap | None:
    # The booking lock serializes creation even when there is no pending row to lock yet.
    return session.exec(select(PendingJointDetourCap).where(
        PendingJointDetourCap.booking_id == booking_id,
    ).with_for_update().execution_options(populate_existing=True)).one_or_none()


def current_joint_offer_time_under_locks(
    session: Session, current: LockedJointDetourCapRequest, config: Settings,
) -> datetime | None:
    try:
        if not joint_detour_cap_enabled(config) or read_detour_cap_api_policy(config) != current.policy:
            return None
    except DetourMeasurementUnavailable:
        return None
    now = detour_observation_time(session)
    return now if current.evidence.observed_at <= now < current.evidence.cutoff_at else None


def _snapshot_fingerprint(current: LockedJointDetourCapRequest) -> str:
    evidence = asdict(current.evidence)
    del evidence["observed_at"]
    policy = current.policy
    return detour_fingerprint("joint-detour-snapshot-v1", {
        "evidence": evidence,
        "axes": policy.axes_fingerprint,
        "max_extra_seconds": policy.address.max_extra_seconds,
        "osrm_url": policy.address.osrm_url,
        "osrm_max_snap_meters": policy.address.osrm_max_snap_meters,
        "quote_seconds": policy.quote_lifetime.total_seconds(),
    })


def joint_detour_road_fingerprint(road: SharedAddressRoadMeasurement) -> str:
    return detour_fingerprint("joint-detour-road-v1", asdict(road))


def _matches(
    row: PendingJointDetourCap, current: LockedJointDetourCapRequest, now: datetime, snapshot_fingerprint: str,
) -> bool:
    evidence, rate = current.evidence, current.policy.rate
    return (
        row.booking_id == current.booking.id
        and (row.pickup_receipt_offer_id, row.dropoff_receipt_offer_id) == (evidence.pickup.offer_id, evidence.dropoff.offer_id)
        and (row.pickup_proposal_version, row.dropoff_proposal_version)
        == (evidence.pickup.proposal_version, evidence.dropoff.proposal_version)
        and (row.rate_generation, row.rubles_per_km) == (rate.generation, rate.rubles_per_km)
        and row.snapshot_fingerprint == snapshot_fingerprint
        and row.shown_at <= now < row.expires_at <= evidence.cutoff_at
        and (row.passenger_confirmed_at is None or row.passenger_confirmed_at <= now)
    )


def _status(row: PendingJointDetourCap) -> JointDetourOfferStatus:
    return JointDetourOfferStatus(row.id, row.maximum_rubles, row.shown_at, row.expires_at, row.passenger_confirmed_at)


def offer_joint_detour_cap_under_locks(
    session: Session, intent: JointDetourCapIntent, user: User, measured: MeasuredJointDetourCap, *, config: Settings,
) -> JointDetourOfferStatus | None:
    """Recheck a passenger's trusted measurement and show one exact offer. Caller owns the transaction."""
    if not joint_detour_cap_enabled(config):
        return None
    locked = recheck_joint_detour_cap_under_locks(session, intent, user, measured, role="passenger", config=config)
    if locked is None:
        return None
    current, quote = locked.current, locked.quote
    evidence = current.evidence
    accepted = session.exec(select(JointDetourCapReceipt.offer_id).where(
        JointDetourCapReceipt.booking_id == intent.booking_id,
        JointDetourCapReceipt.pickup_proposal_version == evidence.pickup.proposal_version,
        JointDetourCapReceipt.dropoff_proposal_version == evidence.dropoff.proposal_version,
    )).one_or_none()
    if accepted is not None:
        return None

    row = _pending(session, intent.booking_id)
    now = current_joint_offer_time_under_locks(session, current, config)
    if now is None:
        return None
    snapshot = _snapshot_fingerprint(current)
    road = joint_detour_road_fingerprint(quote.road)
    if row is not None:
        if (_matches(row, current, now, snapshot) and row.road_fingerprint == road
                and row.maximum_rubles == quote.maximum_rubles):
            return _status(row)
        session.delete(row)
        session.flush()

    row = PendingJointDetourCap(
        id=token_urlsafe(18), booking_id=intent.booking_id,
        pickup_receipt_offer_id=evidence.pickup.offer_id, dropoff_receipt_offer_id=evidence.dropoff.offer_id,
        pickup_proposal_version=evidence.pickup.proposal_version, dropoff_proposal_version=evidence.dropoff.proposal_version,
        rate_generation=quote.rate.generation, rubles_per_km=quote.rate.rubles_per_km,
        maximum_rubles=quote.maximum_rubles, snapshot_fingerprint=snapshot, road_fingerprint=road,
        shown_at=now, expires_at=min(now + current.policy.quote_lifetime, evidence.cutoff_at),
    )
    session.add(row)
    session.flush()
    return _status(row)


def current_pending_joint_offer_under_locks(
    session: Session, current: LockedJointDetourCapRequest, config: Settings, *, require_new_passage: bool = False,
) -> tuple[PendingJointDetourCap, datetime] | None:
    row = _pending(session, current.booking.id)
    fingerprint = _snapshot_fingerprint(current) if row is not None else ""
    now = current_joint_offer_time_under_locks(session, current, config)
    if require_new_passage and (
        row is None or row.passenger_confirmed_at is None or now is None or not _matches(row, current, now, fingerprint)
    ):
        current.require_passage(session, config)
        # Seasonal admission can wait on the current driver profile. Check the
        # offer's own expiry and timestamp the consent only after that wait.
        now = current_joint_offer_time_under_locks(session, current, config)
    if row is None or now is None or not _matches(row, current, now, fingerprint):
        return None
    return row, now


def _open_offer(
    session: Session, intent: JointDetourCapIntent, user: User, config: Settings, *, role: JointDetourRole,
) -> tuple[PendingJointDetourCap, datetime] | None:
    if not joint_detour_cap_enabled(config):
        return None
    current = lock_joint_detour_cap_intent(session, intent, user, role=role, config=config, require_passage=False)
    if current is None:
        return None
    opened = current_pending_joint_offer_under_locks(session, current, config, require_new_passage=True)
    if opened is None:
        return None
    row, now = opened
    if user.id == current.evidence.driver_id and row.passenger_confirmed_at is None:
        return None
    return row, now


def read_joint_detour_cap_under_locks(
    session: Session, intent: JointDetourCapIntent, user: User, *, config: Settings, offer_id: str | None = None,
) -> JointDetourOfferStatus | None:
    """Read the current offer, or an exact offer after an ambiguous reply, for a participant."""
    opened = _open_offer(session, intent, user, config, role="participant")
    if opened is None:
        return None
    row, _ = opened
    return _status(row) if offer_id is None or row.id == offer_id else None


def accept_joint_detour_cap_under_locks(
    session: Session, intent: JointDetourCapIntent, user: User, *, offer_id: str, maximum_rubles: int, config: Settings,
) -> JointDetourOfferStatus | None:
    """Record the first exact passenger consent. The driver still has to confirm fresh evidence separately."""
    if not isinstance(offer_id, str) or type(maximum_rubles) is not int:
        return None
    opened = _open_offer(session, intent, user, config, role="passenger")
    if opened is None:
        return None
    row, now = opened
    if row.id != offer_id or row.maximum_rubles != maximum_rubles:
        return None
    if row.passenger_confirmed_at is None:
        row.passenger_confirmed_at = now
        session.flush()
    return _status(row)
