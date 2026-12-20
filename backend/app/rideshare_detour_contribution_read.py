"""Project a sealed contribution for the current participant of a detour booking."""

from dataclasses import asdict, dataclass
from typing import Literal

from sqlalchemy import and_, or_
from sqlmodel import Session, select

from . import geo, rideshare_detour
from .config import Settings
from .models import Booking, BookingStatus, Ride, RideStatus
from .rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from .rideshare_detour_group import PassageKey, _passage_key
from .rideshare_detour_junction_transition import read_transition
from .rideshare_detour_observation import detour_reference_revision
from .rideshare_detour_scheduled_policy import active_scheduled_policy, scheduled_policy_fingerprint
from .rideshare_detour_snapshot import LockedDetourGroupInputs, lock_detour_group_inputs
from .rideshare_detour_snapshot_models import DetourGroupSnapshot, DetourGroupSnapshotMember


@dataclass(frozen=True)
class FixedDetourContribution:
    observation_id: int
    sides: tuple[rideshare_detour.DetourKind, ...]
    confirmed_travelers: int
    minimum_travelers: int | None
    minimum_status: Literal["unknown", "shortfall", "met"]
    total_rubles: int
    maximum_rubles: int
    split_available: bool
    share_rubles: int | None

    def public_state(self) -> dict:
        values = asdict(self)
        values.pop("observation_id")
        return values


def current_contribution_sides(
    terms: dict, passage: PassageKey, pledge: DetourContributionObservationMember,
) -> tuple[rideshare_detour.DetourKind, ...]:
    sides = []
    for kind, proposal_id, proposal_version in (
        ("pickup", pledge.pickup_proposal_id, pledge.pickup_proposal_version),
        ("dropoff", pledge.dropoff_proposal_id, pledge.dropoff_proposal_version),
    ):
        term = terms.get(kind)
        route = _passage_key(term.get("shared_branch")) if isinstance(term, dict) else None
        if route != passage:
            if proposal_id is not None:
                return ()
            continue
        if (proposal_id is None or term.get("proposal_id") != proposal_id
                or type(term.get("proposal_version")) is not int or term["proposal_version"] != proposal_version):
            return ()
        sides.append(kind)
    return tuple(sides)


@dataclass(frozen=True, repr=False)
class LockedContributionGeometry:
    inputs: LockedDetourGroupInputs
    catalog: dict
    reference_revision: int
    policy_generation: int


def lock_current_contribution_geometry(
    session: Session, ride: Ride, booking: Booking, config: Settings, *, allow_departed_read: bool = False,
) -> LockedContributionGeometry | None:
    if session.connection().get_isolation_level() != "READ COMMITTED":
        return None
    revision = detour_reference_revision(session)
    policy = active_scheduled_policy(session)
    if revision is None or policy is None or policy[1] != scheduled_policy_fingerprint(config):
        return None
    catalog = geo.fresh_catalog(session)
    inputs = lock_detour_group_inputs(
        session, ride, config=config, locked_detours=(booking,), catalog=catalog,
        allow_departed_read=allow_departed_read,
    )
    # Follow the existing lock order: Ride, Booking, landmarks, reference revision, policy.
    if (inputs is None or detour_reference_revision(session, shared_lock=True) != revision
            or active_scheduled_policy(session, shared_lock=True) != policy):
        return None
    return LockedContributionGeometry(inputs, catalog, revision, policy[0])


def read_fixed_detour_contributions_under_locks(
    session: Session, ride: Ride, booking: Booking, *, config: Settings,
    geometry: LockedContributionGeometry | None = None,
    for_fare_agreement: bool = False,
) -> list[FixedDetourContribution]:
    """Use the exact previous proof only while the authorized booking can still act."""
    if (ride.status != RideStatus.active or (ride.actual_departed_at is not None and not for_fare_agreement)
            or not booking.route_detour
            or booking.status != BookingStatus.confirmed or booking.onboard_at is not None):
        return []
    terms = rideshare_detour.agreements(booking)
    if not isinstance(terms, dict) or not terms:
        return []

    price = DetourContributionObservation
    pledge = DetourContributionObservationMember
    snapshot = DetourGroupSnapshot
    member = DetourGroupSnapshotMember
    transition = read_transition(booking, terms)
    current_version = pledge.booking_meet_version == booking.meet_version
    if transition is not None:
        current_version = or_(current_version, and_(
            price.id == transition.observation_id,
            pledge.booking_meet_version == transition.before_version,
        ))
    rows = session.exec(
        select(price, pledge, member)
        .select_from(price)
        .join(pledge, pledge.observation_id == price.id)
        .join(snapshot, snapshot.ride_id == price.ride_id)
        .join(member, and_(
            member.ride_id == price.ride_id, member.branch_id == price.branch_id,
            member.route_fingerprint == price.route_fingerprint, member.passage == price.passage,
            member.booking_id == pledge.booking_id,
        ))
        .where(
            price.ride_id == ride.id, price.ride_terms_version <= ride.terms_version,
            price.planned_depart_at == ride.depart_at, price.confirmed_travelers.is_not(None),
            pledge.booking_id == booking.id, current_version,
            snapshot.ride_terms_version == price.ride_terms_version,
            snapshot.planned_depart_at == price.planned_depart_at, snapshot.cutoff_at == price.cutoff_at,
            snapshot.captured_at == price.fixed_at, snapshot.reason == price.fixed_reason,
            member.booking_meet_version == pledge.booking_meet_version, member.traveler_count == pledge.traveler_count,
        )
        .order_by(price.passage, price.branch_id)
        .execution_options(populate_existing=True)
    ).all()
    # Seat reservation and release bump terms_version even when the route is identical.
    needs_geometry_check = any(
        evidence.ride_terms_version != ride.terms_version or entry.booking_meet_version != booking.meet_version
        for evidence, entry, _ in rows
    )
    if needs_geometry_check and geometry is None:
        geometry = lock_current_contribution_geometry(
            session, ride, booking, config, allow_departed_read=for_fare_agreement,
        )
    results = []
    for evidence, entry, sealed in rows:
        if for_fare_agreement and entry.traveler_count != (booking.traveler_count or 1):
            continue
        passage = (evidence.branch_id, evidence.route_fingerprint, evidence.passage)
        sides = current_contribution_sides(terms, passage, entry)
        sealed_version = entry.pickup_proposal_version if sealed.kind == "pickup" else entry.dropoff_proposal_version
        if sealed.kind not in sides or sealed.proposal_version != sealed_version:
            continue
        transitioned = entry.booking_meet_version != booking.meet_version
        if transitioned and (
            transition is None or sides != (transition.side,) or geometry is None
            or evidence.reference_revision != geometry.reference_revision
            or evidence.policy_generation != geometry.policy_generation
        ):
            continue
        if (transitioned or evidence.ride_terms_version != ride.terms_version) and (
            geometry is None
            or any(_passage_key(geometry.inputs.verify(booking, side, terms[side])) != passage for side in sides)
        ):
            continue
        minimum = evidence.minimum_travelers
        confirmed = evidence.confirmed_travelers
        status = "unknown" if minimum is None else "shortfall" if confirmed < minimum else "met"
        results.append(FixedDetourContribution(
            evidence.id, sides, confirmed, minimum, status, evidence.total_rubles, entry.maximum_rubles,
            evidence.split_available, entry.amount_rubles if status == "met" and evidence.split_available else None,
        ))
    return results
