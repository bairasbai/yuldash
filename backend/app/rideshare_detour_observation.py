"""Record a checked group before the scheduled cutoff, without certifying its history."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Literal

from sqlalchemy import delete
from sqlmodel import Session, select

from .config import Settings
from .models import Ride
from .rideshare_detour_group import OpenDetourMember
from .rideshare_detour_snapshot import lock_detour_group_inputs
from .rideshare_detour_snapshot_models import DetourGroupObservation, DetourGroupObservationMember, DetourGroupSnapshot


@dataclass(frozen=True, repr=False)
class ObservedDetourGroup:
    ride_id: int
    ride_terms_version: int
    planned_depart_at: datetime
    cutoff_at: datetime
    observed_at: datetime
    axes_fingerprint: str
    members: tuple[OpenDetourMember, ...]

    @property
    def continuity_confirmed(self) -> Literal[False]:
        return False


def read_detour_observation(session: Session, ride_id: int) -> ObservedDetourGroup | None:
    """Read a complete candidate, distinguishing a checked empty group from lost members."""
    rows = session.exec(select(DetourGroupObservation, DetourGroupObservationMember).outerjoin(
        DetourGroupObservationMember,
        DetourGroupObservationMember.ride_id == DetourGroupObservation.ride_id,
    ).where(DetourGroupObservation.ride_id == ride_id).execution_options(populate_existing=True)).all()
    if not rows:
        return None
    observation = rows[0][0]
    members = tuple(sorted(
        (OpenDetourMember((row.branch_id, row.route_fingerprint, row.passage), row.booking_id,
                         row.traveler_count, row.booking_meet_version, row.kind, row.proposal_version)
         for _, row in rows if row is not None),
        key=lambda member: (member.passage, member.booking_id),
    ))
    if len(members) != observation.member_count:
        return None
    return ObservedDetourGroup(
        observation.ride_id, observation.ride_terms_version, observation.planned_depart_at,
        observation.cutoff_at, observation.observed_at, observation.axes_fingerprint, members,
    )


def record_detour_observation_under_ride_lock(
    session: Session, ride: Ride, *, clock: Callable[[], datetime], config: Settings,
) -> ObservedDetourGroup | None:
    """Record a candidate in the caller's transaction, before taking other row locks or making changes."""
    if (type(ride.id) is not int or ride.id <= 0 or not config.rideshare_enabled
            or not config.rideshare_detour_scheduled_observation_enabled):
        return None
    if session.exec(select(DetourGroupSnapshot.ride_id).where(DetourGroupSnapshot.ride_id == ride.id)).first() is not None:
        return None
    previous = session.get(DetourGroupObservation, ride.id, populate_existing=True)
    inputs = lock_detour_group_inputs(session, ride, config=config)
    if inputs is None:
        return None
    observed_at = clock()
    if (not isinstance(observed_at, datetime) or observed_at.tzinfo is not None
            or observed_at >= inputs.cutoff_at
            or (previous is not None and not previous.observed_at <= observed_at < previous.cutoff_at)):
        return None

    members = inputs.members_before(ride, observed_at)
    fingerprint = sha256(config.rideshare_detour_address_axes.encode("utf-8")).hexdigest()
    if previous is None:
        previous = DetourGroupObservation(ride_id=ride.id)
    else:
        session.execute(delete(DetourGroupObservationMember).where(DetourGroupObservationMember.ride_id == ride.id))
    previous.ride_terms_version = ride.terms_version
    previous.planned_depart_at = ride.depart_at
    previous.cutoff_at = inputs.cutoff_at
    previous.observed_at = observed_at
    previous.axes_fingerprint = fingerprint
    previous.member_count = len(members)
    session.add(previous)
    session.flush()
    session.add_all(DetourGroupObservationMember(
        ride_id=ride.id, branch_id=member.passage[0], route_fingerprint=member.passage[1], passage=member.passage[2],
        booking_id=member.booking_id, traveler_count=member.traveler_count, booking_meet_version=member.booking_meet_version,
        kind=member.kind, proposal_version=member.proposal_version,
    ) for member in members)
    session.flush()
    return read_detour_observation(session, ride.id)
