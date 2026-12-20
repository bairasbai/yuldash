"""Seal an internal detour membership snapshot in the caller's ride transaction."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlmodel import Session, select

from . import geo, rideshare_detour
from .config import Settings
from .models import Booking, BookingStatus, PickupPoint, Ride, RideCategory, RideStatus
from .ride_reschedule import lock_sqlite_ride
from .rideshare_detour_group import OpenDetourMember, PassageVerifier, iter_open_detour_members
from .rideshare_detour_measurement import read_address_measurement_policy
from .rideshare_detour_osrm import DetourMeasurementUnavailable
from .rideshare_detour_route import AddressAxis, current_shared_branch_passage, select_shared_address_axis
from .rideshare_detour_snapshot_models import DetourGroupSnapshot, DetourGroupSnapshotMember


SnapshotReason = Literal["scheduled", "early_departure"]
DETOUR_FREEZE_LEAD = timedelta(minutes=120)
DETOUR_PASSENGER_CATEGORIES = (RideCategory.regular, RideCategory.hospital, RideCategory.urgent)


@dataclass(frozen=True, repr=False)
class SealedDetourGroup:
    ride_id: int
    ride_terms_version: int
    planned_depart_at: datetime
    cutoff_at: datetime
    captured_at: datetime
    reason: str
    members: tuple[OpenDetourMember, ...]


def lock_detour_snapshot_ride(session: Session, ride_id: int) -> Ride | None:
    """Acquire the ride lock before taking any Booking or PickupPoint locks."""
    lock_sqlite_ride(session, ride_id)
    return session.exec(select(Ride).where(Ride.id == ride_id)
                        .with_for_update().execution_options(populate_existing=True)).one_or_none()


def _snapshot_value(
    snapshot: DetourGroupSnapshot, members: Iterable[OpenDetourMember],
) -> SealedDetourGroup:
    return SealedDetourGroup(
        snapshot.ride_id, snapshot.ride_terms_version, snapshot.planned_depart_at,
        snapshot.cutoff_at, snapshot.captured_at, snapshot.reason,
        tuple(sorted(members, key=lambda member: (member.passage, member.booking_id))),
    )


def read_detour_snapshot(session: Session, ride_id: int) -> SealedDetourGroup | None:
    """Read the header and remaining members together, including an empty snapshot."""
    rows = session.exec(select(DetourGroupSnapshot, DetourGroupSnapshotMember).outerjoin(
        DetourGroupSnapshotMember, DetourGroupSnapshotMember.ride_id == DetourGroupSnapshot.ride_id,
    ).where(DetourGroupSnapshot.ride_id == ride_id).execution_options(populate_existing=True)).all()
    if not rows:
        return None
    return _snapshot_value(rows[0][0], (
        OpenDetourMember((member.branch_id, member.route_fingerprint, member.passage),
                         member.booking_id, member.traveler_count, member.booking_meet_version,
                         member.kind, member.proposal_version)
        for _, member in rows if member is not None
    ))


def _lock_current_landmarks(session: Session, bookings: Iterable[Booking]) -> dict[int, PickupPoint]:
    ids = {landmark_id for booking in bookings for landmark_id in (booking.meet_landmark_id, booking.alight_landmark_id)
           if type(landmark_id) is int and 0 < landmark_id <= 2_147_483_647}
    if not ids:
        return {}
    return {point.id: point for point in session.exec(
        select(PickupPoint).where(PickupPoint.id.in_(sorted(ids)), PickupPoint.is_seed.is_(True))
        .order_by(PickupPoint.id).with_for_update().execution_options(populate_existing=True),
    )}


@dataclass(frozen=True, repr=False)
class LockedDetourGroupInputs:
    cutoff_at: datetime
    bookings: Sequence[Booking]
    verify: PassageVerifier
    axis: AddressAxis
    landmarks: dict[int, PickupPoint]

    def members_before(self, ride: Ride, observed_at: datetime) -> tuple[OpenDetourMember, ...]:
        return tuple(iter_open_detour_members(ride, self.bookings, freeze_at=observed_at, current_passage=self.verify))


def lock_detour_group_inputs(
    session: Session, ride: Ride, *, config: Settings, locked_detours: Sequence[Booking] | None = None,
    catalog: dict | None = None, allow_departed_read: bool = False,
) -> LockedDetourGroupInputs | None:
    """Read group inputs after locking the ride and before any writes or landmark locks."""
    departed_read = (allow_departed_read and ride.status == RideStatus.active
                     and ride.actual_departed_at is not None and locked_detours is not None
                     and len(locked_detours) == 1 and locked_detours[0].ride_id == ride.id
                     and locked_detours[0].status == BookingStatus.confirmed
                     and locked_detours[0].onboard_at is None)
    if (type(ride.id) is not int or ride.id <= 0
            or ride.category not in DETOUR_PASSENGER_CATEGORIES
            or not (rideshare_detour.before_departure(ride) or departed_read)
            or type(ride.seats_total) is not int or ride.seats_total < 1
            or type(ride.terms_version) is not int or ride.terms_version < 0
            or not isinstance(ride.depart_at, datetime) or ride.depart_at.tzinfo is not None
            or ride.depart_at < datetime.min + DETOUR_FREEZE_LEAD):
        return None
    try:
        policy = read_address_measurement_policy(config)
        catalog = geo._entry(session) if catalog is None else catalog
        axis = select_shared_address_axis(ride, catalog, policy.axes)
    except DetourMeasurementUnavailable:
        return None
    if locked_detours is None:
        locked_detours = session.exec(select(Booking).where(
            Booking.ride_id == ride.id, Booking.status == BookingStatus.confirmed, Booking.route_detour.is_(True),
        ).order_by(Booking.id).with_for_update().execution_options(populate_existing=True)).all()
    landmarks = _lock_current_landmarks(session, locked_detours)

    def verify(booking, kind, _term):
        landmark_id = booking.meet_landmark_id if kind == "pickup" else booking.alight_landmark_id
        return current_shared_branch_passage(ride, booking, kind, catalog=catalog, axis=axis,
                                             landmark=landmarks.get(landmark_id))

    return LockedDetourGroupInputs(ride.depart_at - DETOUR_FREEZE_LEAD, locked_detours, verify, axis, landmarks)


def seal_detour_snapshot_under_ride_lock(
    session: Session,
    ride: Ride,
    *,
    clock: Callable[[], datetime],
    reason: SnapshotReason,
    config: Settings,
    locked_detours: Sequence[Booking] | None = None,
) -> SealedDetourGroup | None:
    """Read or seal the snapshot before mutating a freshly locked ride.

    Before any PickupPoint locks or writes, supply the full set of confirmed
    detour bookings locked in ID order, or let this function acquire them.
    A scheduled first seal requires the exact cutoff. Later rows cannot prove
    the history at the cutoff. Early departure seals before recording departure.
    """
    if reason not in ("scheduled", "early_departure"):
        raise ValueError("Invalid detour snapshot reason")
    if type(ride.id) is not int or ride.id <= 0:
        return None
    existing = read_detour_snapshot(session, ride.id)
    if existing is not None:
        return existing
    inputs = lock_detour_group_inputs(session, ride, config=config, locked_detours=locked_detours)
    if inputs is None:
        return None
    cutoff_at = inputs.cutoff_at
    captured_at = clock()
    if (not isinstance(captured_at, datetime) or captured_at.tzinfo is not None
            or (reason == "scheduled" and captured_at != cutoff_at)
            or (reason == "early_departure" and captured_at >= cutoff_at)):
        return None

    members = inputs.members_before(ride, captured_at)
    snapshot = DetourGroupSnapshot(ride_id=ride.id, ride_terms_version=ride.terms_version,
                                   planned_depart_at=ride.depart_at, cutoff_at=cutoff_at,
                                   captured_at=captured_at, reason=reason)
    return store_detour_group_snapshot(session, snapshot, members)


def store_detour_group_snapshot(
    session: Session, snapshot: DetourGroupSnapshot, members: Sequence[OpenDetourMember],
) -> SealedDetourGroup:
    session.add(snapshot)
    session.flush()
    for member in members:
        branch_id, route_fingerprint, passage = member.passage
        session.add(DetourGroupSnapshotMember(
            ride_id=snapshot.ride_id, branch_id=branch_id, route_fingerprint=route_fingerprint, passage=passage,
            booking_id=member.booking_id, traveler_count=member.traveler_count,
            booking_meet_version=member.booking_meet_version, kind=member.kind,
            proposal_version=member.proposal_version,
        ))
    session.flush()
    return _snapshot_value(snapshot, members)
