"""Prepare the choices for an explicit driver refusal of an agreed detour."""

import json
from dataclasses import dataclass
from hashlib import sha256

from sqlmodel import Session

from . import ride_reschedule, rideshare_detour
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
from .rideshare_detour_snapshot_models import DetourGroupSnapshot


@dataclass(frozen=True)
class RefusalJunction:
    stop: str
    terms_key: str
    retained_evidence: tuple[rideshare_detour.DetourKind, int] | None


def enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_agreement_enabled
            and config.rideshare_detour_driver_refusal_enabled and session.get_bind().dialect.name == "postgresql")


def applicable(booking: Booking, ride: Ride) -> bool:
    return (rideshare_detour.enabled(booking, ride) and rideshare_detour.before_departure(ride)
            and booking.status == BookingStatus.confirmed and booking.onboard_at is None and not booking.no_show
            and booking.driver_phase not in ("departed", "arriving") and not booking.meet_proposal
            and not ride_reschedule.pending(booking))


def current_agreements(booking: Booking) -> dict:
    try:
        terms = rideshare_detour.agreements(booking)
    except (TypeError, ValueError):
        return {}
    if not isinstance(terms, dict) or any(
        kind not in ("pickup", "dropoff") or not isinstance(term, dict)
        or not isinstance(term.get("proposal_id"), str) or type(term.get("proposal_version")) is not int
        for kind, term in terms.items()
    ):
        return {}
    return terms


def can_choose(session: Session, booking: Booking, ride: Ride) -> bool:
    return applicable(booking, ride) and not booking_has_payment_obligation(session, booking)


def _fingerprint(*parts) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def refusal_terms_key(
    ride: Ride, booking: Booking, side: rideshare_detour.DetourKind, terms: dict, revision: int,
) -> str:
    return _fingerprint(
        "driver_refusal", ride.id, ride.driver_id, ride.depart_at.isoformat(), booking.id,
        booking.passenger_id, booking.created_at.isoformat(), booking.meet_version, revision, side, terms,
        booking.pickup_stop, booking.dropoff_stop, booking.seats, booking.price, booking.pay_amount,
    )


def read_junction_under_locks(
    session: Session, ride: Ride, booking: Booking, config: Settings, side: rideshare_detour.DetourKind,
    terms: dict, refusal_key: str,
) -> RefusalJunction | None:
    """Validate the booked stop and direction without conditioning the refusal on a minimum."""
    term = terms[side]
    fallback = term.get("fallback")
    if (not fallback or fallback != rideshare_detour.fallback_options(booking, ride).get(side)
            or booking.pay_amount not in (None, booking.price)):
        return None

    geometry = lock_current_contribution_geometry(session, ride, booking, config)
    if geometry is None:
        return None
    passage = _passage_key(geometry.inputs.verify(booking, side, term))
    if passage is None or passage != _passage_key(term.get("shared_branch")):
        return None

    other = "dropoff" if side == "pickup" else "pickup"
    other_term = terms.get(other)
    if other_term is not None:
        other_passage = _passage_key(geometry.inputs.verify(booking, other, other_term))
        if other_passage is None or other_passage == passage or other_passage != _passage_key(other_term.get("shared_branch")):
            return None
    try:
        junction = resolve_shared_visit_plan(ride, geometry.catalog, geometry.inputs.axis, passage).junction_candidate
        if junction is None or not junction.matches_fallback(ride, fallback, geometry.catalog):
            return None
    except DetourMeasurementUnavailable:
        return None

    proof = junction.proof_json()
    retained = None
    evidence_fingerprint = None
    snapshot = session.get(DetourGroupSnapshot, ride.id, populate_existing=True)
    if snapshot is not None and snapshot.planned_depart_at == ride.depart_at:
        results = read_fixed_detour_contributions_under_locks(session, ride, booking, config=config, geometry=geometry)
        selected = [result for result in results if result.sides == (side,)]
        if len(selected) != 1 or len(results) != len(terms):
            return None
        evidence = session.get(DetourContributionObservation, selected[0].observation_id, populate_existing=True)
        if (evidence is None or not evidence.junction_checked or evidence.junction_proof_json != proof
                or evidence.reference_revision != geometry.reference_revision
                or evidence.policy_generation != geometry.policy_generation
                or (evidence.branch_id, evidence.route_fingerprint, evidence.passage) != passage):
            return None
        evidence_fingerprint = evidence.proof_fingerprint
        if other_term is not None:
            other_result = next((result for result in results if result.sides == (other,)), None)
            if other_result is None or other_result.observation_id == evidence.id:
                return None
            retained = (other, other_result.observation_id)

    key = _fingerprint(
        "driver_refusal_junction", refusal_key, passage, fallback, proof, geometry.reference_revision,
        geometry.policy_generation, evidence_fingerprint, retained,
    )
    return RefusalJunction(fallback, key, retained)
