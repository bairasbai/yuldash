"""Expose an accepted roster without exposing invitation data or contact details."""

from sqlmodel import Session, select

from .models import Block, DriverProfile, Ride, RideStatus, SafetyProfile, User
from .observability import scrub_text
from .rideshare_codriver_eligibility import has_driver_clearance
from .rideshare_codriver_models import RideCodriverInvitation
from .rideshare_pilot_route import codriver_route_allowed
from .safety_logic import is_verified_female_driver
from .schemas import CodriverPublicOut, RideOut
from .timeutil import utcnow


CrewView = dict[str, CodriverPublicOut | int]


def _crew_fields(ride: Ride, codriver: User, verified: bool, profile: DriverProfile | None) -> CrewView:
    fields = {
        "codriver": CodriverPublicOut(name=scrub_text(codriver.name), verified=verified),
        "codriver_crew_version": ride.terms_version,
    }
    if not verified or not is_verified_female_driver(codriver, profile):
        fields["driver_is_woman"] = False
    return fields


def _accepted_for_rides(ride_ids: list[int] | None):
    query = select(RideCodriverInvitation, Ride).join(Ride, Ride.id == RideCodriverInvitation.ride_id).where(
        RideCodriverInvitation.status == "accepted",
    )
    if ride_ids is not None:
        query = query.where(Ride.id.in_(ride_ids))
    return query


def private_crew_cards(session: Session, ride_ids: list[int]) -> dict[int, CrewView]:
    """Only call with rides the current recipient is already entitled to see."""
    if not ride_ids:
        return {}
    rows = session.exec(_accepted_for_rides(ride_ids)
                        .join(User, User.id == RideCodriverInvitation.invitee_id)
                        .outerjoin(DriverProfile, DriverProfile.user_id == User.id)
                        .outerjoin(SafetyProfile, SafetyProfile.user_id == User.id)
                        .add_columns(User, DriverProfile, SafetyProfile)).all()
    now = utcnow()
    return {
        ride.id: _crew_fields(ride, member, has_driver_clearance(member, profile, standing, ride.women_only, now), profile)
        for _, ride, member, profile, standing in rows
    }


def market_crew_cards(
    session: Session, viewer_id: int | None, ride_ids: list[int] | None = None, *, women_only: bool = False,
) -> dict[int, CrewView | None]:
    """A missing row means ordinary ride, and a null value means the public ride must be hidden."""
    if ride_ids == []:
        return {}
    rows = session.exec(_accepted_for_rides(ride_ids).where(Ride.status == RideStatus.active)).all()
    if not rows:
        return {}
    members = {ride.driver_id for _, ride in rows} | {item.invitee_id for item, _ in rows if item.invitee_id is not None}
    people = {row.id: row for row in session.exec(select(User).where(User.id.in_(members)))}
    profiles = {row.user_id: row for row in session.exec(select(DriverProfile).where(DriverProfile.user_id.in_(members)))}
    standings = {row.user_id: row for row in session.exec(select(SafetyProfile).where(SafetyProfile.user_id.in_(members)))}
    block_ids = members if viewer_id is None else members | {viewer_id}
    blocks = {frozenset(pair) for pair in session.exec(select(Block.user_id, Block.blocked_user_id).where(
        Block.user_id.in_(block_ids), Block.blocked_user_id.in_(block_ids),
    ))}
    now = utcnow()
    cards = {}
    for item, ride in rows:
        second = people.get(item.invitee_id)
        profile = profiles.get(item.invitee_id)
        verified = has_driver_clearance(second, profile, standings.get(item.invitee_id), women_only or ride.women_only, now)
        if second is not None and viewer_id == ride.driver_id and not women_only:
            cards[ride.id] = _crew_fields(ride, second, verified, profile)
            continue
        if (second is None or viewer_id == second.id or not verified or not codriver_route_allowed(ride)
                or not has_driver_clearance(people.get(ride.driver_id), profiles.get(ride.driver_id),
                                            standings.get(ride.driver_id), women_only or ride.women_only, now)
                or frozenset((ride.driver_id, second.id)) in blocks
                or frozenset((viewer_id, second.id)) in blocks):
            cards[ride.id] = None
            continue
        cards[ride.id] = _crew_fields(ride, second, verified, profile)
    return cards


def apply_crew_cards(items, cards: dict[int, CrewView | None]):
    if not cards:
        return items
    result = []
    for item in items:
        ride_id = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
        if ride_id not in cards:
            result.append(item)
            continue
        fields = cards[ride_id]
        if fields is None:
            continue
        if isinstance(item, RideOut):
            item = item.model_copy(update=fields)
        elif isinstance(item, dict):
            item = item | fields
        result.append(item)
    return result
