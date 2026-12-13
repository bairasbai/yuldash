"""Validate a passenger's agreed fallback against the junction saved at the cutoff."""

from dataclasses import dataclass

from sqlmodel import Session

from . import idempotency, ride_reschedule, rideshare_detour, rideshare_detour_fallback
from .booking_payment import booking_has_payment_obligation
from .config import Settings
from .models import Booking, BookingStatus, Ride
from .rideshare_detour_contribution_models import DetourContributionObservation
from .rideshare_detour_contribution_read import (
    lock_current_contribution_geometry, read_fixed_detour_contributions_under_locks,
)
from .rideshare_detour_departure_preparation import read_prepared_booking_under_locks
from .rideshare_detour_group import _passage_key
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_route import resolve_shared_visit_plan


@dataclass(frozen=True)
class ShortfallJunction:
    stop: str
    side: rideshare_detour.DetourKind
    terms_key: str
    retained_evidence: tuple[rideshare_detour.DetourKind, int] | None = None


def shortfall_junction_enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled and config.rideshare_detour_shortfall_junction_enabled
            and session.get_bind().dialect.name == "postgresql")


def shortfall_junction_choice_enabled(session: Session, config: Settings) -> bool:
    return config.rideshare_detour_shortfall_junction_choice_enabled and shortfall_junction_enabled(session, config)


def read_shortfall_junction_under_locks(
    session: Session, ride: Ride, booking: Booking, *, config: Settings,
    side: rideshare_detour.DetourKind | None = None,
) -> ShortfallJunction | None:
    """Verify the prior stop and side with the Ride and Booking already locked."""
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
    if not isinstance(agreements, dict) or not agreements or set(agreements) - {"pickup", "dropoff"}:
        return None
    if side is None and len(agreements) != 1:
        return None
    kind = side if side is not None else next(iter(agreements))
    agreement = agreements.get(kind)
    if not isinstance(agreement, dict) or agreement.get("fulfilled_at"):
        return None
    fallback = rideshare_detour.fallback_options(booking, ride).get(kind)
    if not fallback or fallback != agreement.get("fallback"):
        return None

    preparation = read_prepared_booking_under_locks(session, ride, booking, config=config)
    prepared = preparation.results.get(booking.id)
    geometry = preparation.geometry if prepared is not None else lock_current_contribution_geometry(session, ride, booking, config)
    if geometry is None:
        return None
    try:
        if rideshare_detour_fallback.has_pending_offer(booking, ride, catalog=geometry.catalog):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    results = (prepared if prepared is not None else
               read_fixed_detour_contributions_under_locks(session, ride, booking, config=config, geometry=geometry))
    selected = [result for result in results if result.sides == (kind,)]
    if len(selected) != 1 or selected[0].minimum_status != "shortfall":
        return None
    retained_evidence = None
    if len(agreements) == 2:
        retained_side = "dropoff" if kind == "pickup" else "pickup"
        retained = [result for result in results if result.sides == (retained_side,)]
        if len(retained) != 1 or retained[0].observation_id == selected[0].observation_id:
            return None
        if prepared is None:
            retained_evidence = (retained_side, retained[0].observation_id)
    elif len(results) != 1:
        return None
    evidence = session.get(DetourContributionObservation, selected[0].observation_id, populate_existing=True)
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
    terms_key = idempotency.fingerprint(idempotency.Scope.BOOKING_DETOUR_SHORTFALL_JUNCTION, booking.id, {
        "booking_created_at": booking.created_at, "meeting_version": booking.meet_version, "departure": ride.depart_at,
        "side": kind, "fallback": fallback, "agreement_id": agreement["proposal_id"],
        "agreement_version": agreement["proposal_version"], "proof": evidence.proof_fingerprint,
        **({"preparation_id": preparation.preparation_id} if prepared is not None else {}),
    })
    return ShortfallJunction(fallback, kind, terms_key, retained_evidence)
