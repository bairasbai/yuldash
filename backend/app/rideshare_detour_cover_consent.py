"""Store a passenger's receipt for an explicitly accepted shortfall amount."""

from sqlmodel import Session, select

from . import idempotency
from .config import Settings
from .models import Booking, Ride
from .rideshare_detour_contribution_models import DetourContributionObservation, DetourContributionObservationMember
from .rideshare_detour_contribution_pledges import read_member_pledge_under_locks
from .rideshare_detour_contribution_read import FixedDetourContribution, LockedContributionGeometry
from .rideshare_detour_cover_models import DetourShortfallCoverConsent
from .rideshare_detour_group import iter_verified_detour_agreements


def cover_preview_enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled and config.rideshare_detour_shortfall_cover_preview_enabled
            and session.get_bind().dialect.name == "postgresql")


def cover_consent_enabled(session: Session, config: Settings) -> bool:
    return config.rideshare_detour_shortfall_cover_consent_enabled and cover_preview_enabled(session, config)


def cover_shortfall(contributions: list[FixedDetourContribution], agreements: dict) -> FixedDetourContribution | None:
    if len(contributions) != 1:
        return None
    result = contributions[0]
    if (result.minimum_status == "shortfall" and set(result.sides) == agreements.keys()
            and result.total_rubles <= result.maximum_rubles):
        return result
    return None


def cover_terms_key(
    session: Session, ride: Ride, booking: Booking, agreements: dict,
    geometry: LockedContributionGeometry, evidence: DetourContributionObservation, result: FixedDetourContribution,
    *, preparation_id: int | None = None,
) -> str | None:
    """Require current driver consent and match each receipt to the measured pledge."""
    if evidence.fixed_at is None and preparation_id is None:
        return None
    frozen = session.get(DetourContributionObservationMember, (evidence.id, booking.id), populate_existing=True)
    if frozen is None:
        return None
    passage = (evidence.branch_id, evidence.route_fingerprint, evidence.passage)
    members = tuple(iter_verified_detour_agreements(
        ride, (booking,), freeze_at=evidence.observed_at, current_passage=geometry.inputs.verify, only=passage,
    ))
    if {member.kind for member in members} != set(result.sides):
        return None
    pledge = read_member_pledge_under_locks(session, ride, booking, members, evidence.observed_at)
    if (pledge is None or pledge.cap_offer_id != frozen.cap_offer_id
            or pledge.maximum_rubles != result.maximum_rubles or pledge.travelers != frozen.traveler_count):
        return None
    if any(
        (side.proposal_id, side.proposal_version, side.offer_id) != saved
        for side, saved in (
            (pledge.pickup, (frozen.pickup_proposal_id, frozen.pickup_proposal_version, frozen.pickup_receipt_offer_id)),
            (pledge.dropoff, (frozen.dropoff_proposal_id, frozen.dropoff_proposal_version, frozen.dropoff_receipt_offer_id)),
        )
        if side is not None
    ):
        return None

    return idempotency.fingerprint(idempotency.Scope.BOOKING_DETOUR_SHORTFALL_COVER, booking.id, {
        "booking_created_at": booking.created_at, "owner": booking.passenger_id, "driver": ride.driver_id,
        "ride": ride.id, "departure": ride.depart_at, "meeting_version": booking.meet_version,
        "evidence": evidence.id, "proof": evidence.proof_fingerprint, "fixed_at": evidence.fixed_at,
        **({"preparation_id": preparation_id} if preparation_id is not None else {}),
        "total_rubles": result.total_rubles, "maximum_rubles": result.maximum_rubles, "cap": pledge.cap_offer_id,
        "agreements": [
            (side, agreements[side]["proposal_id"], agreements[side]["proposal_version"], agreements[side]["fallback"])
            for side in result.sides
        ],
    })


def read_cover_consent(
    session: Session, booking: Booking, owner_id: int, *, payload_hash: str,
) -> DetourShortfallCoverConsent | None:
    return session.exec(select(DetourShortfallCoverConsent).where(
        DetourShortfallCoverConsent.booking_id == booking.id, DetourShortfallCoverConsent.owner_id == owner_id,
        DetourShortfallCoverConsent.payload_hash == payload_hash,
    ).execution_options(populate_existing=True)).one_or_none()
