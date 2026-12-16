"""Seal an observed plan after the cutoff only while its recorded evidence holds."""

from collections.abc import Callable
from datetime import datetime

from sqlmodel import Session

from .config import Settings
from .models import Ride
from .rideshare_detour_contribution_freeze import freeze_group_contribution_under_ride_lock
from .rideshare_detour_measurement import read_address_measurement_policy
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_observation import (
    detour_observation_time, detour_reference_revision, first_detour_observation_change, lock_observed_ride_bookings,
    read_detour_observation,
)
from .rideshare_detour_scheduled_policy import active_scheduled_policy, scheduled_policy_fingerprint
from .rideshare_detour_snapshot import SealedDetourGroup, read_detour_snapshot, store_detour_group_snapshot
from .rideshare_detour_snapshot_models import DetourGroupSnapshot


def seal_observed_detour_group_under_ride_lock(
    session: Session, ride: Ride, *, config: Settings, clock: Callable[[], datetime] | None = None,
) -> SealedDetourGroup | None:
    """Use the stored composition after locking a fresh Ride, before any changes."""
    if (not config.rideshare_enabled or not config.rideshare_detour_scheduled_observation_enabled
            or not config.rideshare_detour_scheduled_seal_enabled or type(ride.id) is not int or ride.id <= 0):
        return None
    connection = session.connection()
    if connection.dialect.name != "postgresql" or connection.get_isolation_level() != "READ COMMITTED":
        return None
    existing = read_detour_snapshot(session, ride.id)
    if existing is not None:
        return existing

    config = config.model_copy()
    try:
        read_address_measurement_policy(config)
    except DetourMeasurementUnavailable:
        return None
    lock_observed_ride_bookings(session, ride.id)
    revision = detour_reference_revision(session, shared_lock=True)
    policy = active_scheduled_policy(session, shared_lock=True)
    observation = read_detour_observation(session, ride.id)
    if (observation is None or not observation.changes_tracked or observation.reference_revision is None
            or observation.policy_generation is None or observation.reference_revision != revision
            or policy != (observation.policy_generation, observation.axes_fingerprint)
            or scheduled_policy_fingerprint(config) != observation.axes_fingerprint):
        return None
    first_change = first_detour_observation_change(session, ride.id)
    captured_at = detour_observation_time(session) if clock is None else clock()
    if (not isinstance(captured_at, datetime) or captured_at.tzinfo is not None
            or captured_at < observation.cutoff_at
            or (first_change is not None and first_change <= observation.cutoff_at)):
        return None

    snapshot = DetourGroupSnapshot(
        ride_id=observation.ride_id, ride_terms_version=observation.ride_terms_version,
        planned_depart_at=observation.planned_depart_at, cutoff_at=observation.cutoff_at,
        captured_at=captured_at, reason="scheduled",
    )
    sealed = store_detour_group_snapshot(session, snapshot, observation.members)
    freeze_group_contribution_under_ride_lock(session, sealed, config=config)
    return sealed
