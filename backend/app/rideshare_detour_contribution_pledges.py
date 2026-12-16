"""Read the exact agreed maximum of each booking in a proposed shared detour."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

from sqlmodel import Session

from . import rideshare_detour
from .models import Booking, Ride
from .rideshare_detour_cap import _MAX_CAP_RUBLES
from .rideshare_detour_cap_receipt import read_detour_cap_receipt
from .rideshare_detour_group import OpenDetourMember
from .rideshare_detour_joint_cap import JointDetourSide, accepted_detour_cap_side
from .rideshare_detour_joint_driver import joint_detour_receipt_for_pair_under_locks
from .rideshare_detour_shared_request import SharedDetourRouteRequest


@dataclass(frozen=True, repr=False)
class DetourContributionPledge:
    booking_id: int
    booking_meet_version: int
    travelers: int
    pickup: JointDetourSide | None
    dropoff: JointDetourSide | None
    cap_offer_id: str
    maximum_rubles: int


def read_member_pledge_under_locks(
    session: Session, ride: Ride, booking: Booking, members: tuple[OpenDetourMember, ...], now: datetime,
) -> DetourContributionPledge | None:
    terms = rideshare_detour.agreements(booking)
    first = members[0]
    if booking.meet_version != first.booking_meet_version:
        return None
    sides = {}
    maximum = None
    for member in members:
        term = terms.get(member.kind)
        if not isinstance(term, dict) or term.get("proposal_version") != member.proposal_version or member.kind in sides or (
            member.booking_meet_version, member.traveler_count, member.passage
        ) != (first.booking_meet_version, first.traveler_count, first.passage):
            return None
        receipt = read_detour_cap_receipt(session, member.booking_id, member.kind, member.proposal_version)
        side = accepted_detour_cap_side(receipt, member, term, booking, ride)
        if side is None or receipt is None or receipt.driver_confirmed_at >= now:
            return None
        sides[member.kind] = side
        maximum = receipt.maximum_rubles

    pickup, dropoff = sides.get("pickup"), sides.get("dropoff")
    cap_offer_id = next(iter(sides.values())).offer_id
    if pickup is not None and dropoff is not None:
        joint = joint_detour_receipt_for_pair_under_locks(session, ride, booking, pickup, dropoff)
        if joint is None or joint.driver_confirmed_at >= now:
            return None
        cap_offer_id, maximum = joint.offer_id, joint.maximum_rubles
    if type(maximum) is not int or not 0 <= maximum <= _MAX_CAP_RUBLES:
        return None
    return DetourContributionPledge(
        first.booking_id, first.booking_meet_version, first.traveler_count, pickup, dropoff, cap_offer_id, maximum,
    )


def read_detour_contribution_pledges_under_locks(
    session: Session,
    ride: Ride,
    bookings: Mapping[int, Booking],
    request: SharedDetourRouteRequest,
    *,
    now: datetime,
) -> tuple[DetourContributionPledge, ...] | None:
    """Use all verified sides of a fresh road request and fail closed on any missing price proof."""
    if (request.ride_id != ride.id or request.ride_terms_version != ride.terms_version
            or not isinstance(now, datetime) or now.tzinfo is not None or now >= request.cutoff_at):
        return None
    if not request.members or not request.agreements:
        return None
    members = [(member.booking_id, member.booking_meet_version, member.traveler_count) for member in request.members]
    agreements = sorted((agreement for agreement, _ in request.agreements), key=lambda side: side.booking_id)
    pledges = []
    if any(agreement.passage != request.passage for agreement in agreements):
        return None
    for booking_id, pair in groupby(agreements, key=lambda side: side.booking_id):
        booking = bookings.get(booking_id)
        if booking is None or booking.id != booking_id or booking.ride_id != ride.id:
            return None
        pledge = read_member_pledge_under_locks(session, ride, booking, tuple(pair), now)
        if pledge is None:
            return None
        pledges.append(pledge)
    if sorted(members) != [(pledge.booking_id, pledge.booking_meet_version, pledge.travelers) for pledge in pledges]:
        return None
    return tuple(pledges)
