"""Read the current address and routing policy for the private detour offer commands."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal

from sqlmodel import Session, select

from . import geo, rideshare_detour, rideshare_detour_seasonal as seasonal
from .config import Settings, settings
from .errors import herr
from .models import Booking, PickupPoint, Ride, User
from .rideshare_detour_cap import ConfirmedDetourCap, DetourRate
from .rideshare_detour_group import _passage_key
from .rideshare_detour_measurement import AddressMeasurementPolicy, read_address_measurement_policy
from .rideshare_detour_observation import detour_observation_time, detour_reference_revision
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_route import (
    AddressDetourAnswer, AddressDetourSnapshot, prepare_address_detour_snapshot, resolve_shared_visit_plan,
    select_address_axis,
)
from .rideshare_detour_scheduled_policy import active_scheduled_policy, scheduled_policy_fingerprint
from .rideshare_detour_snapshot import DETOUR_FREEZE_LEAD
from .rideshare_detour_snapshot_models import DetourGroupObservation, DetourGroupSnapshot
from .services import lock_booking_and_ride_for_user


@dataclass(frozen=True, repr=False)
class DetourCapApiPolicy:
    address: AddressMeasurementPolicy
    rate: DetourRate
    quote_lifetime: timedelta
    axes_fingerprint: str


@dataclass(frozen=True, repr=False)
class DetourCapRequestEvidence:
    snapshot: AddressDetourSnapshot
    policy_generation: int
    reference_revision: int
    cutoff_at: datetime
    authority: str


@dataclass(frozen=True, repr=False)
class LockedDetourCapRequest:
    ride: Ride
    booking: Booking
    evidence: DetourCapRequestEvidence
    checked_at: datetime
    shared_route_available: bool = False

    def require_passage(self, session: Session, config: Settings) -> None:
        proposal = json.loads(self.evidence.snapshot.raw_proposal)
        seasonal.require_available(session, self.ride, seasonal.proposal_choices(self.booking, proposal),
                                   config=config, now=self.checked_at)


def _configured_positive(value: int | str | None) -> int:
    if isinstance(value, str) and len(value) <= 10 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 1 <= value <= 2_147_483_647:
        raise DetourMeasurementUnavailable("detour_cap_policy_unavailable")
    return value


def read_detour_cap_api_policy(config: Settings) -> DetourCapApiPolicy:
    if (not config.rideshare_enabled or not config.rideshare_detour_cap_receipts_enabled
            or not config.rideshare_detour_cap_http_enabled):
        raise DetourMeasurementUnavailable("detour_cap_policy_unavailable")
    rate = DetourRate(
        _configured_positive(config.rideshare_detour_cap_rate_generation),
        _configured_positive(config.rideshare_detour_cap_rubles_per_km),
    )
    lifetime = timedelta(seconds=_configured_positive(config.rideshare_detour_cap_quote_seconds))
    return DetourCapApiPolicy(read_address_measurement_policy(config), rate, lifetime, scheduled_policy_fingerprint(config))


def detour_cap_mode(session: Session, config: Settings) -> Literal["required", "unavailable"] | None:
    """Tell clients whether a new detour answer must carry a cap offer."""
    if not config.rideshare_detour_cap_http_enabled:
        return None
    try:
        policy = read_detour_cap_api_policy(config)
    except DetourMeasurementUnavailable:
        return "unavailable"
    connection = session.connection()
    if connection.dialect.name != "postgresql" or connection.get_isolation_level() != "READ COMMITTED":
        return "unavailable"
    active = active_scheduled_policy(session)
    if active is None or active[1] != policy.axes_fingerprint or detour_reference_revision(session) is None:
        return "unavailable"
    return "required"


def detour_cap_receipt_out(cap: ConfirmedDetourCap) -> dict:
    """The minimal receipt needed for exact client reconciliation."""
    return {"offer_id": cap.offer_id, "maximum_rubles": cap.maximum_rubles,
            "proposal_version": cap.proposal_version, "kind": cap.kind}


def detour_cap_decrease_enabled(config: Settings) -> bool:
    """Only advertise possible sharing when the configured process can measure and fix it."""
    return (config.rideshare_enabled and config.rideshare_detour_shared_measurement_enabled
            and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_scheduled_observation_enabled
            and config.rideshare_detour_scheduled_seal_enabled)


def _authority(
    policy: DetourCapApiPolicy, generation: int, revision: int, cutoff: datetime,
) -> str:
    # Keep the proof private. The raw route config and internal OSRM origin are never stored in the offer.
    parts = (
        "detour-cap-authority-v1", generation, revision, cutoff.isoformat(), policy.axes_fingerprint,
        policy.address.osrm_url, policy.address.osrm_max_snap_meters, policy.address.max_extra_seconds,
        policy.quote_lifetime.total_seconds(),
    )
    return sha256(json.dumps(parts, separators=(",", ":")).encode("ascii")).hexdigest()


def _lock_curated_landmark(session: Session, snapshot: AddressDetourSnapshot) -> bool:
    if snapshot.landmark_id is None:
        return True
    point = session.exec(select(PickupPoint).where(PickupPoint.id == snapshot.landmark_id)
                         .with_for_update().execution_options(populate_existing=True)).one_or_none()
    return point is not None and point.is_seed is True and (point.lat, point.lng) == snapshot.pin


def _has_timely_shared_route(ride: Ride, snapshot: AddressDetourSnapshot, catalog: dict, now: datetime) -> bool:
    passage = _passage_key(snapshot.shared_branch_passage())
    if passage is None:
        return False
    proof = rideshare_detour._submission_proof(json.loads(snapshot.raw_proposal).get("submission_proof"))
    if proof is None or datetime.fromisoformat(proof["submitted_at"]) > now:
        return False
    try:
        visit_plan = resolve_shared_visit_plan(ride, catalog, snapshot.axis, passage)
    except DetourMeasurementUnavailable:
        return False
    return snapshot.landmark_id in visit_plan.landmark_ids


def lock_current_detour_cap_request(
    session: Session, booking_id: int, user: User, *, proposal_id: str, base_version: int,
    role: Literal["passenger", "driver", "participant"], policy: DetourCapApiPolicy, check_shared_route: bool = False,
    require_passage: bool = True,
) -> LockedDetourCapRequest | None:
    """Acquire current booking and road inputs in their normal PostgreSQL lock order."""
    connection = session.connection()
    if connection.dialect.name != "postgresql" or connection.get_isolation_level() != "READ COMMITTED":
        return None
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if (role == "passenger" and user.id != booking.passenger_id) or (role == "driver" and user.id != ride.driver_id):
        raise herr(403, "Нет доступа к этой брони", "Был урын һаҡлауға инеү юҡ")
    rideshare_detour.require_new_passenger_detour(booking.traveler_name)
    if booking.meet_version != base_version or session.get(DetourGroupSnapshot, ride.id) is not None:
        return None
    active = active_scheduled_policy(session)
    revision = detour_reference_revision(session)
    if active is None or active[1] != policy.axes_fingerprint or revision is None:
        return None

    catalog = geo.fresh_catalog(session)
    try:
        axis = select_address_axis(ride, catalog, policy.address.axes)
        snapshot = prepare_address_detour_snapshot(
            ride, booking, AddressDetourAnswer(ride.driver_id, proposal_id, base_version, True, True),
            catalog=catalog, axis=axis, agreement_enabled=True, v52_policy_enabled=True,
        )
    except DetourMeasurementUnavailable:
        return None
    if (not _lock_curated_landmark(session, snapshot) or detour_reference_revision(session, shared_lock=True) != revision
            or active_scheduled_policy(session, shared_lock=True) != active
            or not isinstance(ride.depart_at, datetime) or ride.depart_at.tzinfo is not None
            or ride.depart_at < datetime.min + DETOUR_FREEZE_LEAD):
        return None
    cutoff = ride.depart_at - DETOUR_FREEZE_LEAD
    prior = session.get(DetourGroupObservation, ride.id)
    if prior is not None:
        cutoff = min(cutoff, prior.cutoff_at)
    now = detour_observation_time(session)
    if now >= cutoff or (prior is not None and now < prior.observed_at):
        return None
    evidence = DetourCapRequestEvidence(snapshot, active[0], revision, cutoff, _authority(policy, active[0], revision, cutoff))
    shared_route_available = check_shared_route and _has_timely_shared_route(ride, snapshot, catalog, now)
    current = LockedDetourCapRequest(ride, booking, evidence, now, shared_route_available=shared_route_available)
    if require_passage:
        current.require_passage(session, settings)
    return current
