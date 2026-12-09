"""Explicitly register a generation of the settings used for scheduled detour membership."""

from hashlib import sha256

from sqlmodel import Session, select

from .config import Settings
from .rideshare_detour_measurement import read_address_measurement_policy
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_snapshot_models import DetourScheduledPolicy


def scheduled_policy_fingerprint(config: Settings) -> str:
    # The prefix versions the group-validation rules independently of config deployment.
    return sha256(b"yuldash-detour-scheduled-policy-v1\n" + config.rideshare_detour_address_axes.encode("utf-8")).hexdigest()


def active_scheduled_policy(session: Session, *, shared_lock: bool = False) -> tuple[int, str] | None:
    query = select(DetourScheduledPolicy.generation, DetourScheduledPolicy.fingerprint).where(
        DetourScheduledPolicy.id == 1, DetourScheduledPolicy.generation > 0,
    )
    if shared_lock:
        query = query.with_for_update(read=True)
    row = session.exec(query).one_or_none()
    if row is None or row[1] is None:
        return None
    return row[0], row[1]


def activate_scheduled_detour_policy(
    session: Session, config: Settings, *, expected_generation: int,
) -> tuple[int, str] | None:
    """Explicit operator step in the caller's transaction; observers never call it."""
    if (session.get_bind().dialect.name != "postgresql" or type(expected_generation) is not int
            or expected_generation < 0):
        return None
    effective = config.model_copy()
    try:
        read_address_measurement_policy(effective)
    except DetourMeasurementUnavailable:
        return None
    fingerprint = scheduled_policy_fingerprint(effective)
    policy = session.exec(select(DetourScheduledPolicy).where(DetourScheduledPolicy.id == 1)
                          .with_for_update().execution_options(populate_existing=True)).one_or_none()
    if policy is None or policy.generation != expected_generation:
        return None
    if policy.fingerprint != fingerprint:
        policy.generation += 1
        policy.fingerprint = fingerprint
        session.flush()
    return policy.generation, fingerprint
