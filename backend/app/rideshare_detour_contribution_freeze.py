"""Freeze only complete, timely contribution evidence when the detour composition is sealed."""

from datetime import datetime

from sqlmodel import Session, select

from .config import Settings
from .rideshare_detour_cap_api import read_detour_cap_api_policy
from .rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from .rideshare_detour_group import OpenDetourMember
from .rideshare_detour_observation import (
    detour_reference_revision, first_detour_observation_change, read_detour_observation,
)
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_scheduled_policy import active_scheduled_policy
from .rideshare_detour_snapshot import SealedDetourGroup


def _matches_members(
    session: Session, row: DetourContributionObservation, members: tuple[OpenDetourMember, ...],
) -> list[DetourContributionObservationMember] | None:
    passage = (row.branch_id, row.route_fingerprint, row.passage)
    expected = {member.booking_id: member for member in members if member.passage == passage}
    measured = session.exec(select(DetourContributionObservationMember).where(
        DetourContributionObservationMember.observation_id == row.id,
    ).order_by(DetourContributionObservationMember.booking_id).execution_options(populate_existing=True)).all()
    if len(expected) != len(measured) or len(measured) != row.member_count:
        return None
    confirmed_travelers = sum(member.traveler_count for member in expected.values())
    if row.confirmed_travelers is not None and row.confirmed_travelers != confirmed_travelers:
        return None
    amounts = []
    for pledge in measured:
        member = expected.get(pledge.booking_id)
        if member is None or (member.booking_meet_version, member.traveler_count) != (
            pledge.booking_meet_version, pledge.traveler_count,
        ):
            return None
        version = pledge.pickup_proposal_version if member.kind == "pickup" else pledge.dropoff_proposal_version
        if member.proposal_version != version:
            return None
        amounts.append(pledge.amount_rubles)
    if row.split_available:
        return list(measured) if all(type(amount) is int for amount in amounts) and sum(amounts) == row.total_rubles else None
    return list(measured) if all(amount is None for amount in amounts) else None


def validated_contributions_under_ride_lock(
    session: Session, *, ride_id: int, ride_terms_version: int, planned_depart_at: datetime,
    cutoff_at: datetime, threshold: datetime, members: tuple[OpenDetourMember, ...], config: Settings,
) -> list[tuple[DetourContributionObservation, list[DetourContributionObservationMember]]]:
    """Check measurements against the caller's locked, verified composition."""
    if (not config.rideshare_detour_contribution_observation_enabled
            or session.get_bind().dialect.name != "postgresql"):
        return []
    try:
        policy = read_detour_cap_api_policy(config)
    except DetourMeasurementUnavailable:
        return []

    observation = read_detour_observation(session, ride_id)
    if observation is None or not observation.changes_tracked:
        return []
    revision = detour_reference_revision(session, shared_lock=True)
    scheduled = active_scheduled_policy(session, shared_lock=True)
    changed = first_detour_observation_change(session, ride_id)
    if (scheduled != (observation.policy_generation, policy.axes_fingerprint)
            or revision != observation.reference_revision
            or observation.axes_fingerprint != policy.axes_fingerprint
            or observation.ride_terms_version != ride_terms_version
            or observation.planned_depart_at != planned_depart_at
            or observation.cutoff_at != cutoff_at
            or (changed is not None and changed <= threshold)):
        return []

    rows = session.exec(select(DetourContributionObservation).where(
        DetourContributionObservation.ride_id == ride_id,
        DetourContributionObservation.fixed_at.is_(None),
        DetourContributionObservation.composition_generation == observation.generation,
        DetourContributionObservation.policy_generation == observation.policy_generation,
        DetourContributionObservation.reference_revision == revision,
        DetourContributionObservation.ride_terms_version == ride_terms_version,
        DetourContributionObservation.planned_depart_at == planned_depart_at,
        DetourContributionObservation.cutoff_at == cutoff_at,
        DetourContributionObservation.observed_at < threshold,
        DetourContributionObservation.rate_generation == policy.rate.generation,
        DetourContributionObservation.rubles_per_km == policy.rate.rubles_per_km,
    ).order_by(DetourContributionObservation.id).with_for_update().execution_options(populate_existing=True)).all()
    return [(row, measured) for row in rows if (measured := _matches_members(session, row, members)) is not None]


def freeze_group_contribution_under_ride_lock(
    session: Session, snapshot: SealedDetourGroup, *, config: Settings,
) -> None:
    """Leave absent or insufficient evidence unavailable without changing the ride or booking."""
    threshold = snapshot.cutoff_at if snapshot.reason == "scheduled" else snapshot.captured_at
    for row, _ in validated_contributions_under_ride_lock(
        session, ride_id=snapshot.ride_id, ride_terms_version=snapshot.ride_terms_version,
        planned_depart_at=snapshot.planned_depart_at, cutoff_at=snapshot.cutoff_at, threshold=threshold,
        members=snapshot.members, config=config,
    ):
        row.fixed_at = snapshot.captured_at
        row.fixed_reason = snapshot.reason
