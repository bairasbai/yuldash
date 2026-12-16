"""Measure a shared detour only while its current PostgreSQL inputs remain valid."""

from dataclasses import dataclass, field
from datetime import datetime

import httpx
from sqlalchemy.engine import Engine
from sqlmodel import Session

from . import geo
from .config import Settings, settings
from .models import Booking, BookingStatus, Ride
from .rideshare_detour_group import PassageKey
from .rideshare_detour_measurement import AddressMeasurementPolicy, read_address_measurement_policy
from .rideshare_detour_observation import (
    detour_observation_time, detour_reference_revision, lock_observed_ride_bookings,
)
from .rideshare_detour_osrm import (
    DetourMeasurementUnavailable, SharedAddressRoadMeasurement, configured_osrm_router,
)
from .rideshare_detour_scheduled_policy import active_scheduled_policy, scheduled_policy_fingerprint
from .rideshare_detour_shared_request import SharedDetourRouteRequest, prepare_shared_detour_request
from .rideshare_detour_snapshot import lock_detour_group_inputs, lock_detour_snapshot_ride
from .rideshare_detour_snapshot_models import DetourGroupObservation, DetourGroupSnapshot


@dataclass(frozen=True, repr=False)
class _CurrentRoadRequest:
    request: SharedDetourRouteRequest
    policy_generation: int
    reference_revision: int
    cutoff_at: datetime
    checked_at: datetime = field(compare=False)


@dataclass(frozen=True, repr=False)
class MeasuredCurrentSharedDetour:
    """The verified measurement time and inputs; use a fresh check before any future write."""

    request: SharedDetourRouteRequest
    road: SharedAddressRoadMeasurement
    policy_generation: int
    reference_revision: int
    checked_at: datetime


@dataclass(frozen=True, repr=False)
class LockedSharedDetourRoadRequest:
    snapshot: _CurrentRoadRequest
    ride: Ride
    bookings: tuple[Booking, ...]


def lock_shared_detour_road_request(
    session: Session, ride_id: int, passage: PassageKey, config: Settings,
) -> LockedSharedDetourRoadRequest | None:
    """Capture the verified group under Ride, Booking, landmark and policy locks."""
    if session.connection().get_isolation_level() != "READ COMMITTED":
        return None
    ride = lock_detour_snapshot_ride(session, ride_id)
    if ride is None or session.get(DetourGroupSnapshot, ride_id) is not None:
        return None
    prior = session.get(DetourGroupObservation, ride_id)
    bookings = lock_observed_ride_bookings(session, ride_id)
    detours = [booking for booking in bookings if booking.route_detour and booking.status == BookingStatus.confirmed]
    policy = active_scheduled_policy(session)
    revision = detour_reference_revision(session)
    if policy is None or policy[1] != scheduled_policy_fingerprint(config) or revision is None:
        return None
    catalog = geo.fresh_catalog(session)
    group = lock_detour_group_inputs(session, ride, config=config, locked_detours=detours, catalog=catalog)
    if group is None:
        return None
    # Landmark locks must come before either settings lock. Keep both through the input capture.
    if (detour_reference_revision(session, shared_lock=True) != revision
            or active_scheduled_policy(session, shared_lock=True) != policy):
        return None
    now = detour_observation_time(session)
    if prior is not None and (now < prior.observed_at or now >= prior.cutoff_at):
        return None
    request = prepare_shared_detour_request(
        ride, detours, passage=passage, axis=group.axis, catalog=catalog, landmarks=group.landmarks, observed_at=now,
    )
    if request is None:
        return None
    cutoff_at = request.cutoff_at if prior is None else min(request.cutoff_at, prior.cutoff_at)
    snapshot = _CurrentRoadRequest(request, policy[0], revision, cutoff_at, now)
    return LockedSharedDetourRoadRequest(snapshot, ride, tuple(detours))


def _snapshot(
    engine: Engine, ride_id: int, passage: PassageKey, config: Settings,
) -> _CurrentRoadRequest | None:
    with Session(engine) as session:
        locked = lock_shared_detour_road_request(session, ride_id, passage, config)
        return None if locked is None else locked.snapshot


def _measurement_policy(config: Settings) -> AddressMeasurementPolicy | None:
    if not config.rideshare_enabled or not config.rideshare_detour_shared_measurement_enabled:
        return None
    try:
        return read_address_measurement_policy(config)
    except DetourMeasurementUnavailable:
        return None


def measure_current_shared_detour(
    engine: Engine, ride_id: int, passage: PassageKey, *,
    config: Settings = settings, transport: httpx.BaseTransport | None = None,
) -> MeasuredCurrentSharedDetour | None:
    """Return a private route measurement only if both sides of the network call agree."""
    if engine.dialect.name != "postgresql" or type(ride_id) is not int or ride_id <= 0:
        return None
    initial_config = config.model_copy()
    policy = _measurement_policy(initial_config)
    if policy is None:
        return None
    before = _snapshot(engine, ride_id, passage, initial_config)
    if before is None:
        return None
    router = configured_osrm_router(initial_config, transport=transport)
    if router is None:
        return None
    request = before.request
    try:
        road = router.measure_shared_address(
            request.before, request.pins, request.after, max_extra_seconds=policy.max_extra_seconds,
        )
    except DetourMeasurementUnavailable:
        return None

    final_config = config.model_copy()
    if _measurement_policy(final_config) != policy:
        return None
    after = _snapshot(engine, ride_id, passage, final_config)
    if after is None or after != before or after.checked_at < before.checked_at:
        return None
    return MeasuredCurrentSharedDetour(after.request, road, after.policy_generation, after.reference_revision, after.checked_at)
