"""Count confirmed travelers for one shared detour passage before price fixation."""

import re
from collections.abc import Callable, Iterable
from datetime import datetime

from . import rideshare_detour
from .models import Booking, BookingStatus, Ride
from .rideshare_detour import DetourKind


def _passage_key(raw: object) -> tuple[str, str, int] | None:
    if not isinstance(raw, dict) or raw.keys() != {"branch_id", "route_fingerprint", "passage"}:
        return None
    branch_id, fingerprint, passage = raw["branch_id"], raw["route_fingerprint"], raw["passage"]
    if (not isinstance(branch_id, str) or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", branch_id) is None
            or not isinstance(fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
            or type(passage) is not int or passage < 1):
        return None
    return branch_id, fingerprint, passage


def _timely_agreement(term: dict, booked_stop: str | None, meet_version: int, freeze_at: datetime) -> bool:
    proposal = term.get("proposal_id")
    version = term.get("proposal_version")
    fallback = term.get("fallback")
    if (not isinstance(proposal, str) or not proposal.strip()
            or not isinstance(fallback, str) or not fallback.strip() or fallback != booked_stop
            or type(version) is not int or not 1 <= version < meet_version):
        return False
    confirmed = rideshare_detour._proof_time(term.get("confirmed_at"))
    proof = rideshare_detour._submission_proof(term.get("submission_proof"))
    return (confirmed is not None and proof is not None
            and datetime.fromisoformat(proof["submitted_at"]) <= confirmed < freeze_at)


def open_detour_group(
    ride: Ride,
    bookings: Iterable[Booking],
    *,
    passage: dict[str, int | str],
    freeze_at: datetime,
    current_passage: Callable[[Booking, DetourKind, dict], dict[str, int | str] | None],
) -> dict[int, int]:
    """Return current member booking IDs and traveler counts for a verified passage.

    Use current rows and call the verifier with the exact stored agreement. The
    verifier recomputes the passage for that booking side from trusted inputs.
    The caller controls the open/frozen lifecycle and uses the persisted result
    once fixed. The cutoff is in the server's naive UTC format.
    """
    target = _passage_key(passage)
    if (target is None or not isinstance(freeze_at, datetime) or freeze_at.tzinfo is not None
            or type(ride.id) is not int or ride.id <= 0
            or type(ride.seats_total) is not int or ride.seats_total < 1
            or not rideshare_detour.before_departure(ride)):
        return {}

    members: dict[int, int] = {}
    for booking in bookings:
        if (type(booking.id) is not int or booking.id <= 0 or booking.id in members
                or type(booking.ride_id) is not int or booking.ride_id != ride.id
                or booking.status != BookingStatus.confirmed or booking.onboard_at is not None
                or booking.route_detour is not True or type(booking.meet_version) is not int
                or type(booking.seats) is not int or not 1 <= booking.seats <= ride.seats_total):
            continue
        travelers = 1 if booking.traveler_count is None else booking.traveler_count
        if type(travelers) is not int or not 1 <= travelers <= booking.seats:
            continue
        try:
            terms = rideshare_detour.agreements(booking)
        except (TypeError, ValueError):
            continue
        if not isinstance(terms, dict):
            continue
        booked_stops: tuple[tuple[DetourKind, str | None], ...] = (
            ("pickup", booking.pickup_stop), ("dropoff", booking.dropoff_stop),
        )
        for kind, booked_stop in booked_stops:
            term = terms.get(kind)
            if (isinstance(term, dict) and _passage_key(term.get("shared_branch")) == target
                    and _timely_agreement(term, booked_stop, booking.meet_version, freeze_at)
                    and _passage_key(current_passage(booking, kind, term)) == target):
                members[booking.id] = travelers
                break
    return members
