"""Evaluate and acknowledge a verified shortfall before the scheduled cutoff."""

from dataclasses import dataclass, field
from hashlib import sha256
import json
from typing import Literal

from sqlmodel import Session, select

from . import geo, ride_booking_policy, ride_reschedule, rideshare_detour, rideshare_detour_fallback
from .booking_payment import booking_has_payment_obligation
from .config import Settings
from .errors import herr
from .models import Booking, BookingStatus, Ride
from .rideshare_detour_contribution_freeze import validated_contributions_under_ride_lock
from .rideshare_detour_contribution_models import DetourContributionObservation
from .rideshare_detour_contribution_pledges import read_member_pledge_under_locks
from .rideshare_detour_contribution_read import (
    FixedDetourContribution, LockedContributionGeometry, current_contribution_sides,
)
from .rideshare_detour_cover_consent import cover_consent_enabled, cover_shortfall, cover_terms_key
from .rideshare_detour_cover_models import DetourShortfallCoverConsent
from .rideshare_detour_group import OpenDetourMember, PassageKey, iter_verified_detour_agreements
from .rideshare_detour_observation import detour_observation_time, detour_reference_revision
from .rideshare_detour_preparation_models import DetourDeparturePreparation
from .rideshare_detour_scheduled_policy import active_scheduled_policy, scheduled_policy_fingerprint
from .rideshare_detour_snapshot import DETOUR_FREEZE_LEAD, lock_detour_group_inputs, read_detour_snapshot
from .services import is_blocked


PreparationState = Literal["clear", "preparation_required", "passenger_choice_pending", "ready", "scheduled"]
UNAVAILABLE = ("Подготовка к досрочному выезду недоступна.", "Иртәрәк юлға сығырға әҙерләнеү мөмкин түгел.")


@dataclass(frozen=True, repr=False)
class DeparturePreparation:
    state: PreparationState
    preparation_id: int | None = None
    pending: frozenset[int] = frozenset()
    results: dict[int, list[FixedDetourContribution]] = field(default_factory=dict)
    geometry: LockedContributionGeometry | None = None

    def driver_state(self) -> dict:
        return {"state": self.state, "preparation_id": self.preparation_id, "pending_bookings": len(self.pending)}

    def passenger_state(self, booking_id: int) -> dict:
        contributions = self.results.get(booking_id, [])
        shortfalls = [
            {"sides": result.sides, "confirmed_travelers": result.confirmed_travelers,
             "minimum_travelers": result.minimum_travelers}
            for result in contributions if result.minimum_status == "shortfall"
        ]
        return {"preparation_id": self.preparation_id if shortfalls else None, "shortfalls": shortfalls,
                "choice_pending": booking_id in self.pending and self.preparation_id is not None}


def departure_preparation_enabled(session: Session, config: Settings) -> bool:
    return (config.rideshare_enabled and config.rideshare_detour_early_departure_preparation_enabled
            and config.rideshare_detour_contribution_observation_enabled
            and config.rideshare_detour_contribution_read_enabled
            and session.get_bind().dialect.name == "postgresql")


def booking_has_preparation_choice(session: Session, ride: Ride, booking: Booking) -> bool:
    """Early preparation requires access to the existing free cancellation as a fallback."""
    return (rideshare_detour.enabled(booking, ride) and booking.status == BookingStatus.confirmed
            and booking.onboard_at is None and not booking.no_show and not ride_reschedule.pending(booking)
            and booking.driver_phase not in ("departed", "arriving")
            and not booking_has_payment_obligation(session, booking))


def _cover_resolves(
    session: Session, ride: Ride, booking: Booking, preparation_id: int, geometry: LockedContributionGeometry,
    results: list[FixedDetourContribution], evidence_by_id: dict[int, DetourContributionObservation],
    config: Settings,
) -> bool:
    if not cover_consent_enabled(session, config) or is_blocked(session, booking.passenger_id, ride.driver_id):
        return False
    agreements = rideshare_detour.agreements(booking)
    amount = cover_shortfall(results, agreements)
    if amount is None or booking.meet_proposal or any(term.get("fulfilled_at") for term in agreements.values()):
        return False
    try:
        if rideshare_detour_fallback.has_pending_offer(booking, ride, catalog=geometry.catalog):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    key = cover_terms_key(
        session, ride, booking, agreements, geometry, evidence_by_id[amount.observation_id], amount,
        preparation_id=preparation_id,
    )
    receipt = session.get(DetourShortfallCoverConsent, (booking.id, key), populate_existing=True) if key else None
    return (receipt is not None and receipt.owner_id == booking.passenger_id
            and receipt.observation_id == amount.observation_id
            and (receipt.total_rubles, receipt.maximum_rubles) == (amount.total_rubles, amount.maximum_rubles))


def read_departure_preparation_under_ride_lock(
    session: Session, ride: Ride, *, config: Settings, acknowledge: bool = False,
    locked_detours: list[Booking] | None = None,
) -> DeparturePreparation:
    """Use only a current pre-cutoff witness, with the same locks as the contribution worker."""
    if (not departure_preparation_enabled(session, config) or not rideshare_detour.before_departure(ride)
            or not ride_booking_policy.uses_v52_policy(ride)):
        return DeparturePreparation("clear")
    cutoff = ride.depart_at - DETOUR_FREEZE_LEAD
    if detour_observation_time(session) >= cutoff or read_detour_snapshot(session, ride.id) is not None:
        return DeparturePreparation("scheduled")
    if (not config.rideshare_detour_shortfall_cancel_enabled
            or session.connection().get_isolation_level() != "READ COMMITTED"):
        return DeparturePreparation("clear")

    revision = detour_reference_revision(session)
    policy = active_scheduled_policy(session)
    if revision is None or policy is None or policy[1] != scheduled_policy_fingerprint(config):
        return DeparturePreparation("clear")
    catalog = geo.fresh_catalog(session)
    inputs = lock_detour_group_inputs(session, ride, config=config, locked_detours=locked_detours, catalog=catalog)
    if (inputs is None or detour_reference_revision(session, shared_lock=True) != revision
            or active_scheduled_policy(session, shared_lock=True) != policy):
        return DeparturePreparation("clear")
    now = detour_observation_time(session)
    if now >= cutoff:
        return DeparturePreparation("scheduled")
    geometry = LockedContributionGeometry(inputs, catalog, revision, policy[0])
    members = inputs.members_before(ride, now)
    witnesses = validated_contributions_under_ride_lock(
        session, ride_id=ride.id, ride_terms_version=ride.terms_version, planned_depart_at=ride.depart_at,
        cutoff_at=cutoff, threshold=now, members=members, config=config,
    )

    bookings = {booking.id: booking for booking in inputs.bookings}
    verified: dict[tuple[int, PassageKey], list[OpenDetourMember]] = {}
    for member in iter_verified_detour_agreements(ride, inputs.bookings, freeze_at=now, current_passage=inputs.verify):
        verified.setdefault((member.booking_id, member.passage), []).append(member)
    results: dict[int, list[FixedDetourContribution]] = {}
    evidence_by_id = {}
    for evidence, pledges in witnesses:
        confirmed, minimum = evidence.confirmed_travelers, evidence.minimum_travelers
        if confirmed is None:
            continue
        passage = (evidence.branch_id, evidence.route_fingerprint, evidence.passage)
        status = "unknown" if minimum is None else "shortfall" if confirmed < minimum else "met"
        projected = {}
        for pledge in pledges:
            booking = bookings[pledge.booking_id]
            agreements = rideshare_detour.agreements(booking)
            sides = current_contribution_sides(agreements, passage, pledge)
            verified_members = tuple(verified.get((booking.id, passage), ()))
            if not sides or set(sides) != {member.kind for member in verified_members}:
                break
            current = read_member_pledge_under_locks(session, ride, booking, verified_members, evidence.observed_at)
            if (current is None or current.cap_offer_id != pledge.cap_offer_id
                    or current.maximum_rubles != pledge.maximum_rubles
                    or (current.pickup.offer_id if current.pickup is not None else None) != pledge.pickup_receipt_offer_id
                    or (current.dropoff.offer_id if current.dropoff is not None else None) != pledge.dropoff_receipt_offer_id):
                break
            projected[booking.id] = FixedDetourContribution(
                evidence.id, sides, confirmed, minimum, status, evidence.total_rubles,
                pledge.maximum_rubles, evidence.split_available, pledge.amount_rubles,
            )
        else:
            for booking_id, result in projected.items():
                results.setdefault(booking_id, []).append(result)
            evidence_by_id[evidence.id] = evidence

    affected = {
        booking_id: items for booking_id, items in results.items()
        if any(item.minimum_status == "shortfall" for item in items)
        and booking_has_preparation_choice(session, ride, bookings[booking_id])
    }
    if not affected:
        return DeparturePreparation("clear")

    manifest = json.dumps({
        "ride": ride.id, "driver": ride.driver_id, "ride_terms_version": ride.terms_version,
        "departure": ride.depart_at.isoformat(), "cutoff": cutoff.isoformat(),
        "reference_revision": revision, "policy_generation": policy[0],
        "bookings": [
            [booking_id, bookings[booking_id].passenger_id, bookings[booking_id].meet_version,
             bookings[booking_id].created_at.isoformat(),
             [[item.observation_id, evidence_by_id[item.observation_id].proof_fingerprint, item.sides,
               item.confirmed_travelers, item.minimum_travelers, item.total_rubles, item.maximum_rubles] for item in items]]
            for booking_id, items in sorted(affected.items())
        ],
    }, sort_keys=True, separators=(",", ":"))
    key = sha256(manifest.encode()).hexdigest()
    saved = session.exec(select(DetourDeparturePreparation).where(
        DetourDeparturePreparation.ride_id == ride.id, DetourDeparturePreparation.proof_key == key,
    )).one_or_none()
    now = detour_observation_time(session)
    if now >= cutoff:
        return DeparturePreparation("scheduled")
    if saved is None and acknowledge:
        saved = DetourDeparturePreparation(ride_id=ride.id, proof_key=key, proof_manifest=manifest,
                                           prepared_at=now, cutoff_at=cutoff)
        session.add(saved)
        session.flush()
    if saved is None:
        return DeparturePreparation("preparation_required", pending=frozenset(affected))
    pending = frozenset(booking_id for booking_id, items in affected.items() if not _cover_resolves(
        session, ride, bookings[booking_id], saved.id, geometry, items, evidence_by_id, config,
    ))
    return DeparturePreparation("passenger_choice_pending" if pending else "ready", saved.id, pending,
                                affected, geometry)


def require_early_departure_choice_under_ride_lock(
    session: Session, ride: Ride, *, config: Settings, locked_detours: list[Booking],
) -> None:
    state = read_departure_preparation_under_ride_lock(session, ride, config=config, locked_detours=locked_detours).state
    if state == "preparation_required":
        raise herr(409, "Сначала подготовь досрочный выезд.", "Тәүҙә иртәрәк юлға сығырға әҙерлән.",
                   code="detour_departure_preparation_required")
    if state == "passenger_choice_pending":
        raise herr(409, "Дождись выбора пассажира.", "Юлсының һайлауын көт.",
                   code="detour_departure_passenger_choice_pending")


def read_prepared_booking_under_locks(
    session: Session, ride: Ride, booking: Booking, *, config: Settings,
) -> DeparturePreparation:
    if (not departure_preparation_enabled(session, config) or not config.rideshare_detour_shortfall_cancel_enabled
            or not booking_has_preparation_choice(session, ride, booking)):
        return DeparturePreparation("clear")
    return read_departure_preparation_under_ride_lock(session, ride, config=config)
