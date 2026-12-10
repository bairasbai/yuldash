"""Persist one timely pricing observation per ride and passage."""

import json
from dataclasses import asdict
from hashlib import sha256

from sqlalchemy import delete
from sqlmodel import Session, select

from .config import Settings
from .rideshare_detour_contribution_measurement import (
    MeasuredDetourContribution, recheck_detour_contribution_under_locks,
)
from .rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from .rideshare_detour_contribution_pledges import DetourContributionPledge
from .rideshare_detour_fingerprint import detour_fingerprint
from .rideshare_detour_observation import (
    detour_observation_time, first_detour_observation_change, read_detour_observation,
)


def _member(
    observation_id: int, pledge: DetourContributionPledge, amounts: dict[int, int] | None,
) -> DetourContributionObservationMember:
    pickup, dropoff = pledge.pickup, pledge.dropoff
    return DetourContributionObservationMember(
        observation_id=observation_id, booking_id=pledge.booking_id, booking_meet_version=pledge.booking_meet_version,
        traveler_count=pledge.travelers, cap_offer_id=pledge.cap_offer_id, maximum_rubles=pledge.maximum_rubles,
        amount_rubles=None if amounts is None else amounts[pledge.booking_id],
        pickup_proposal_id=None if pickup is None else pickup.proposal_id,
        pickup_proposal_version=None if pickup is None else pickup.proposal_version,
        pickup_receipt_offer_id=None if pickup is None else pickup.offer_id,
        dropoff_proposal_id=None if dropoff is None else dropoff.proposal_id,
        dropoff_proposal_version=None if dropoff is None else dropoff.proposal_version,
        dropoff_receipt_offer_id=None if dropoff is None else dropoff.offer_id,
    )


def store_detour_contribution_observation(
    session: Session, measured: MeasuredDetourContribution, *, config: Settings,
) -> DetourContributionObservation | None:
    """Atomically replace an open observation after rechecking its evidence under locks."""
    rechecked = recheck_detour_contribution_under_locks(session, measured, config=config)
    if rechecked is None:
        return None
    capture, quote = rechecked
    request = capture.request
    composition = read_detour_observation(session, request.ride_id)
    if (composition is None or not composition.changes_tracked
            or composition.cutoff_at != capture.cutoff_at or composition.planned_depart_at != request.planned_depart_at
            or composition.reference_revision != capture.reference_revision
            or composition.policy_generation != capture.policy_generation
            or composition.axes_fingerprint != capture.policy.axes_fingerprint
            or composition.ride_terms_version != request.ride_terms_version
            or capture.checked_at < composition.observed_at):
        return None
    members = tuple(member for member in composition.members if member.passage == request.passage)
    if members != request.members or first_detour_observation_change(session, request.ride_id) is not None:
        return None

    graph = sha256(measured.road.data_version.encode("utf-8")).hexdigest()
    branch, path, passage = request.passage
    fields = {
        "ride_id": request.ride_id, "branch_id": branch, "route_fingerprint": path, "passage": passage,
        "ride_terms_version": request.ride_terms_version, "composition_generation": composition.generation,
        "planned_depart_at": request.planned_depart_at, "cutoff_at": capture.cutoff_at,
        "policy_generation": capture.policy_generation, "reference_revision": capture.reference_revision,
        "rate_generation": capture.policy.rate.generation, "rubles_per_km": capture.policy.rate.rubles_per_km,
        "road_fingerprint": measured.road.route_fingerprint, "graph_fingerprint": graph,
        "total_rubles": quote.total_rubles, "member_count": len(capture.pledges),
        "split_available": quote.shares_rubles is not None,
        "confirmed_travelers": sum(pledge.travelers for pledge in capture.pledges),
        "minimum_travelers": request.minimum_travelers,
    }
    junction = request.junction_candidate
    # Keep existing fingerprints for observations without a junction.
    if junction is not None:
        fields["junction_proof_json"] = json.dumps(asdict(junction), separators=(",", ":"), allow_nan=False)
    proof = detour_fingerprint("shared-detour-contribution-v2", {
        **fields, "pledges": [asdict(pledge) for pledge in capture.pledges], "amounts": quote.shares_rubles,
    })
    fields.update(junction_checked=True, junction_proof_json=fields.get("junction_proof_json"))
    row = session.exec(select(DetourContributionObservation).where(
        DetourContributionObservation.ride_id == request.ride_id,
        DetourContributionObservation.branch_id == branch,
        DetourContributionObservation.route_fingerprint == path,
        DetourContributionObservation.passage == passage,
    ).with_for_update().execution_options(populate_existing=True)).one_or_none()
    observed_at = detour_observation_time(session)
    if not capture.checked_at <= observed_at < capture.cutoff_at:
        return None
    if row is not None and row.proof_fingerprint == proof:
        if row.fixed_at is None:
            row.junction_checked = True
        return row
    if row is not None and (row.fixed_at is not None or row.observed_at > observed_at):
        return None
    if row is None:
        row = DetourContributionObservation(**fields, observed_at=observed_at, proof_fingerprint=proof)
        session.add(row)
        session.flush()
    else:
        session.execute(delete(DetourContributionObservationMember).where(
            DetourContributionObservationMember.observation_id == row.id,
        ))
        row.sqlmodel_update({**fields, "observed_at": observed_at, "proof_fingerprint": proof})
    for pledge in capture.pledges:
        session.add(_member(row.id, pledge, quote.shares_rubles))
    session.flush()
    return row
