"""Validate a passenger's agreed fallback against the junction saved at the cutoff."""

from sqlmodel import Session

from . import ride_reschedule, rideshare_detour, rideshare_detour_fallback
from .booking_payment import booking_has_payment_obligation
from .config import Settings
from .models import Booking, BookingStatus, Ride
from .rideshare_detour_contribution_models import DetourContributionObservation
from .rideshare_detour_contribution_read import (
    lock_current_contribution_geometry, read_fixed_detour_contributions_under_locks,
)
from .rideshare_detour_group import _passage_key
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_route import resolve_shared_visit_plan


def shortfall_junction_enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled and config.rideshare_detour_shortfall_junction_enabled
            and session.get_bind().dialect.name == "postgresql")


def read_shortfall_junction_under_locks(
    session: Session, ride: Ride, booking: Booking, *, config: Settings,
) -> dict[str, str] | None:
    """Return just the prior stop and side with the Ride and Booking already locked."""
    if (not shortfall_junction_enabled(session, config) or not rideshare_detour.enabled(booking, ride)
            or not rideshare_detour.before_departure(ride) or booking.status != BookingStatus.confirmed
            or booking.onboard_at is not None or booking.no_show or booking.driver_phase in ("departed", "arriving")
            or booking.meet_proposal or ride_reschedule.pending(booking)
            or booking_has_payment_obligation(session, booking)):
        return None
    try:
        agreements = rideshare_detour.agreements(booking)
    except (TypeError, ValueError):
        return None
    if not isinstance(agreements, dict) or len(agreements) != 1:
        return None
    kind, agreement = next(iter(agreements.items()))
    if kind not in ("pickup", "dropoff") or not isinstance(agreement, dict) or agreement.get("fulfilled_at"):
        return None
    fallback = rideshare_detour.fallback_options(booking, ride).get(kind)
    if not fallback or fallback != agreement.get("fallback"):
        return None

    geometry = lock_current_contribution_geometry(session, ride, booking, config)
    if geometry is None:
        return None
    try:
        if rideshare_detour_fallback.has_pending_offer(booking, ride, catalog=geometry.catalog):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    results = read_fixed_detour_contributions_under_locks(session, ride, booking, config=config, geometry=geometry)
    if len(results) != 1 or results[0].minimum_status != "shortfall" or results[0].sides != (kind,):
        return None
    evidence = session.get(DetourContributionObservation, results[0].observation_id, populate_existing=True)
    if (evidence is None or not evidence.junction_checked or not evidence.junction_proof_json
            or evidence.reference_revision != geometry.reference_revision
            or evidence.policy_generation != geometry.policy_generation):
        return None

    passage = (evidence.branch_id, evidence.route_fingerprint, evidence.passage)
    if _passage_key(geometry.inputs.verify(booking, kind, agreement)) != passage:
        return None
    try:
        junction = resolve_shared_visit_plan(ride, geometry.catalog, geometry.inputs.axis, passage).junction_candidate
        if (junction is None or evidence.junction_proof_json != junction.proof_json()
                or not junction.matches_fallback(ride, fallback, geometry.catalog)):
            return None
    except DetourMeasurementUnavailable:
        return None
    return {"stop": fallback, "side": kind}
