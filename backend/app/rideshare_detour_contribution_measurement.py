"""Measure a group under an exact, timely set of previously agreed contribution limits."""

from dataclasses import dataclass, field
from datetime import datetime

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlmodel import Session

from .config import Settings
from .rideshare_detour_cap import _MAX_CAP_RUBLES
from .rideshare_detour_cap_api import DetourCapApiPolicy, read_detour_cap_api_policy
from .rideshare_detour_contribution_pledges import DetourContributionPledge, read_detour_contribution_pledges_under_locks
from .rideshare_detour_group import PassageKey
from .rideshare_detour_observation import detour_observation_time
from .rideshare_detour_osrm import DetourMeasurementUnavailable, SharedAddressRoadMeasurement, configured_osrm_router
from .rideshare_detour_quote import DetourContributionQuote, quote_detour_contribution
from .rideshare_detour_shared_measurement import lock_shared_detour_road_request
from .rideshare_detour_shared_request import SharedDetourRouteRequest, shared_road_matches_request
from .rideshare_detour_shares import DetourShareRequest


@dataclass(frozen=True, repr=False)
class DetourContributionCapture:
    request: SharedDetourRouteRequest
    pledges: tuple[DetourContributionPledge, ...]
    policy: DetourCapApiPolicy
    policy_generation: int
    reference_revision: int
    cutoff_at: datetime
    checked_at: datetime = field(compare=False)


@dataclass(frozen=True, repr=False)
class MeasuredDetourContribution:
    capture: DetourContributionCapture
    road: SharedAddressRoadMeasurement


def _contribution_policy(config: Settings) -> DetourCapApiPolicy | None:
    if not config.rideshare_detour_contribution_observation_enabled or not config.rideshare_detour_shared_measurement_enabled:
        return None
    try:
        return read_detour_cap_api_policy(config)
    except DetourMeasurementUnavailable:
        return None


def _capture_under_locks(
    session: Session, ride_id: int, passage: PassageKey, config: Settings,
) -> DetourContributionCapture | None:
    policy = _contribution_policy(config)
    if policy is None:
        return None
    locked = lock_shared_detour_road_request(session, ride_id, passage, config)
    if locked is None:
        return None
    snapshot = locked.snapshot
    pledges = read_detour_contribution_pledges_under_locks(
        session, locked.ride, {booking.id: booking for booking in locked.bookings},
        snapshot.request, now=snapshot.checked_at,
    )
    if pledges is None:
        return None
    # Reading receipts can take time after the road request was captured.
    checked = detour_observation_time(session)
    if not snapshot.checked_at <= checked < snapshot.cutoff_at:
        return None
    return DetourContributionCapture(
        snapshot.request, pledges, policy, snapshot.policy_generation, snapshot.reference_revision,
        snapshot.cutoff_at, checked,
    )


def measure_detour_contribution(
    engine: Engine, ride_id: int, passage: PassageKey, *, config: Settings,
    transport: httpx.BaseTransport | None = None,
) -> MeasuredDetourContribution | None:
    """Read under locks, then release the transaction before OSRM is called."""
    if engine.dialect.name != "postgresql" or type(ride_id) is not int or ride_id < 1:
        return None
    effective = config.model_copy()
    with Session(engine) as session:
        session.execute(text("SET LOCAL lock_timeout = '200ms'"))
        session.execute(text("SET LOCAL statement_timeout = '750ms'"))
        captured = _capture_under_locks(session, ride_id, passage, effective)
    if captured is None:
        return None
    router = configured_osrm_router(effective, transport=transport)
    if router is None:
        return None
    request = captured.request
    try:
        road = router.measure_shared_address(
            request.before, request.pins, request.after, max_extra_seconds=captured.policy.address.max_extra_seconds,
        )
    except DetourMeasurementUnavailable:
        return None
    return MeasuredDetourContribution(captured, road)


def recheck_detour_contribution_under_locks(
    session: Session, measured: MeasuredDetourContribution, *, config: Settings,
) -> tuple[DetourContributionCapture, DetourContributionQuote] | None:
    """Revalidate both sides of the measurement before any caller saves the evidence."""
    captured, road = measured.capture, measured.road
    request = captured.request
    current = _capture_under_locks(session, request.ride_id, request.passage, config.model_copy())
    if (current is None or current != captured or current.checked_at < captured.checked_at
            or not shared_road_matches_request(road, current.request)):
        return None
    shares = [DetourShareRequest(pledge.booking_id, pledge.travelers, pledge.maximum_rubles) for pledge in current.pledges]
    try:
        total = quote_detour_contribution(road.measurement, rubles_per_km=current.policy.rate.rubles_per_km, requests=shares)
    except ValueError:
        return None
    if total.total_rubles > _MAX_CAP_RUBLES:
        return None
    return current, total
