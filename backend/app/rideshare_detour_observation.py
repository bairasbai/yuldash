"""Record a checked group before the scheduled cutoff, without certifying its history."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import delete, text
from sqlmodel import Session, select

from . import geo
from .config import Settings
from .models import Booking, BookingStatus, Ride
from .rideshare_detour_group import OpenDetourMember
from .rideshare_detour_scheduled_policy import active_scheduled_policy, scheduled_policy_fingerprint
from .rideshare_detour_snapshot import lock_detour_group_inputs
from .rideshare_detour_snapshot_models import (
    DetourGroupObservation, DetourGroupObservationChange, DetourGroupObservationMember, DetourGroupSnapshot,
    DetourReferenceRevision,
)
from .timeutil import utcnow


@dataclass(frozen=True, repr=False)
class ObservedDetourGroup:
    ride_id: int
    ride_terms_version: int
    planned_depart_at: datetime
    cutoff_at: datetime
    observed_at: datetime
    axes_fingerprint: str
    generation: int
    changes_tracked: bool
    reference_revision: int | None
    policy_generation: int | None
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
        observation.cutoff_at, observation.observed_at, observation.axes_fingerprint,
        observation.generation, observation.changes_tracked, observation.reference_revision,
        observation.policy_generation, members,
    )


def first_detour_observation_change(session: Session, ride_id: int) -> datetime | None:
    """Read the first recorded mutation for the current generation, if any."""
    return session.exec(select(DetourGroupObservationChange.first_change_at).join(
        DetourGroupObservation, DetourGroupObservation.ride_id == DetourGroupObservationChange.ride_id,
    ).where(
        DetourGroupObservation.ride_id == ride_id,
        DetourGroupObservationChange.generation == DetourGroupObservation.generation,
    )).one_or_none()


def detour_observation_time(session: Session) -> datetime:
    """Use the database clock that timestamps PostgreSQL mutation markers."""
    if session.get_bind().dialect.name == "postgresql":
        return session.execute(text("SELECT clock_timestamp() AT TIME ZONE 'UTC'")).scalar_one()
    return utcnow()


def detour_reference_revision(session: Session, *, shared_lock: bool = False) -> int | None:
    query = select(DetourReferenceRevision.revision).where(DetourReferenceRevision.id == 1)
    if shared_lock:
        query = query.with_for_update(read=True)
    return session.exec(query).one_or_none()


def lock_observed_ride_bookings(session: Session, ride_id: int):
    # A mutation can make a previously ineligible booking eligible.
    return session.exec(select(Booking).where(Booking.ride_id == ride_id).order_by(Booking.id)
                        .with_for_update().execution_options(populate_existing=True)).all()


def record_detour_observation_under_ride_lock(
    session: Session, ride: Ride, *, config: Settings, clock: Callable[[], datetime] | None = None,
) -> ObservedDetourGroup | None:
    """Record a candidate in the caller's transaction, before taking other row locks or making changes."""
    if (type(ride.id) is not int or ride.id <= 0 or not config.rideshare_enabled
            or not config.rideshare_detour_scheduled_observation_enabled):
        return None
    if session.exec(select(DetourGroupSnapshot.ride_id).where(DetourGroupSnapshot.ride_id == ride.id)).first() is not None:
        return None
    previous = session.get(DetourGroupObservation, ride.id, populate_existing=True)
    config = config.model_copy()
    bookings = lock_observed_ride_bookings(session, ride.id)
    detours = [booking for booking in bookings if booking.route_detour and booking.status == BookingStatus.confirmed]
    # Each revision read needs its own READ COMMITTED visibility. Never hold the revision row while locking landmarks.
    connection = session.connection()
    track_references = (connection.dialect.name == "postgresql"
                        and connection.get_isolation_level() == "READ COMMITTED")
    revision = detour_reference_revision(session) if track_references else None
    policy = active_scheduled_policy(session) if revision is not None else None
    fingerprint = scheduled_policy_fingerprint(config)
    catalog = geo.fresh_catalog(session) if revision is not None else None
    inputs = lock_detour_group_inputs(session, ride, config=config, locked_detours=detours, catalog=catalog)
    if inputs is None or (revision is not None and detour_reference_revision(session) != revision):
        return None
    generation = None
    if policy is not None and policy[1] == fingerprint and active_scheduled_policy(session) == policy:
        generation = policy[0]
    observed_at = detour_observation_time(session) if clock is None else clock()
    if (not isinstance(observed_at, datetime) or observed_at.tzinfo is not None
            or observed_at >= inputs.cutoff_at
            or (previous is not None and not previous.observed_at <= observed_at < previous.cutoff_at)):
        return None

    members = inputs.members_before(ride, observed_at)
    if previous is None:
        previous = DetourGroupObservation(ride_id=ride.id)
    else:
        session.execute(delete(DetourGroupObservationMember).where(DetourGroupObservationMember.ride_id == ride.id))
        session.execute(delete(DetourGroupObservationChange).where(DetourGroupObservationChange.ride_id == ride.id))
        previous.generation += 1
    previous.ride_terms_version = ride.terms_version
    previous.planned_depart_at = ride.depart_at
    previous.cutoff_at = inputs.cutoff_at
    previous.observed_at = observed_at
    previous.axes_fingerprint = fingerprint
    previous.reference_revision = revision
    previous.policy_generation = generation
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
