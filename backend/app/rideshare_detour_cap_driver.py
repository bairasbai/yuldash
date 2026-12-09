"""Verify the driver's exact detour consent and support atomic receipt capture."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete
from sqlmodel import Session

from .config import Settings, settings
from .errors import herr
from .models import Booking, Ride, User
from .rideshare_detour_cap import ConfirmedDetourCap, DetourCapConfirmation, confirm_detour_cap
from .rideshare_detour_cap_api import LockedDetourCapRequest, lock_current_detour_cap_request, read_detour_cap_api_policy
from .rideshare_detour_cap_models import PendingDetourCap
from .rideshare_detour_cap_pending import load_accepted_detour_cap_under_locks, read_detour_cap_under_locks
from .rideshare_detour_cap_receipt import read_detour_cap_receipt_for_offer, store_detour_cap_after_agreement_under_locks
from .rideshare_detour_observation import detour_observation_time
from .rideshare_detour_osrm import DetourMeasurementUnavailable, SharedAddressRoadMeasurement, configured_osrm_router
from .services import lock_booking_and_ride_for_user


@dataclass(frozen=True, repr=False)
class DriverCapAnswer:
    proposal_id: str
    base_version: int
    offer_id: str
    maximum_rubles: int


@dataclass(frozen=True, repr=False)
class ReplayedDetourCapAnswer:
    ride: Ride
    cap: ConfirmedDetourCap


@dataclass(frozen=True, repr=False)
class VerifiedDetourCapAnswer:
    current: LockedDetourCapRequest
    cap: ConfirmedDetourCap
    road: SharedAddressRoadMeasurement
    config: Settings
    confirmed_at: datetime


def _unavailable() -> DetourMeasurementUnavailable:
    return DetourMeasurementUnavailable("detour_cap_unavailable")


def _read_replay(
    session: Session, booking: Booking, ride: Ride, answer: DriverCapAnswer,
) -> ReplayedDetourCapAnswer | None:
    cap = read_detour_cap_receipt_for_offer(session, booking.id, answer.offer_id)
    if cap is None:
        return None
    if (cap.ride_id != ride.id or cap.driver_id != ride.driver_id or cap.passenger_id != booking.passenger_id
            or cap.proposal_id != answer.proposal_id or cap.proposal_version != answer.base_version
            or cap.maximum_rubles != answer.maximum_rubles):
        raise _unavailable()
    return ReplayedDetourCapAnswer(ride, cap)


def _participants(session: Session, booking_id: int, user: User) -> tuple[Booking, Ride]:
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Отвечать на предложение может только водитель",
                   "Тәҡдимгә тик йөрөтөүсе яуап бирә ала")
    return booking, ride


def prepare_driver_cap_answer(
    session: Session, booking_id: int, user: User, answer: DriverCapAnswer,
) -> ReplayedDetourCapAnswer | VerifiedDetourCapAnswer:
    """Do the external read with no locks, then keep the verified inputs locked for the CAS."""
    booking, ride = _participants(session, booking_id, user)
    replay = _read_replay(session, booking, ride, answer)
    if replay is not None:
        return replay
    config = settings.model_copy()
    policy = read_detour_cap_api_policy(config)
    current = lock_current_detour_cap_request(
        session, booking_id, user, proposal_id=answer.proposal_id, base_version=answer.base_version, role="driver", policy=policy,
    )
    if current is None:
        raise _unavailable()

    evidence = current.evidence
    driver_id, checked_at = user.id, current.checked_at
    offer = read_detour_cap_under_locks(
        session, current.ride, current.booking, evidence.snapshot, rate=policy.rate,
        user_id=driver_id, config=config, authority=evidence.authority,
    )
    if offer is None or offer.id != answer.offer_id or offer.maximum_rubles != answer.maximum_rubles:
        raise _unavailable()

    session.rollback()
    router = configured_osrm_router(config)
    if router is None:
        raise _unavailable()
    snap = evidence.snapshot
    try:
        road = router.measure_shared_address(
            snap.context.before, (snap.pin,), snap.context.after, max_extra_seconds=policy.address.max_extra_seconds,
        )
    except DetourMeasurementUnavailable:
        road = None

    booking, ride = _participants(session, booking_id, user)
    replay = _read_replay(session, booking, ride, answer)
    if replay is not None:
        return replay
    final_config = settings.model_copy()
    final_policy = read_detour_cap_api_policy(final_config)
    if road is None or final_policy != policy:
        raise _unavailable()
    current = lock_current_detour_cap_request(
        session, booking_id, user, proposal_id=answer.proposal_id, base_version=answer.base_version, role="driver",
        policy=final_policy,
    )
    if current is None or current.evidence != evidence or current.checked_at < checked_at:
        raise _unavailable()
    loaded = load_accepted_detour_cap_under_locks(
        session, current.ride, current.booking, current.evidence.snapshot, road, rate=final_policy.rate,
        offer_id=answer.offer_id, user_id=driver_id, config=final_config, authority=evidence.authority,
    )
    if loaded is None:
        raise _unavailable()
    now = detour_observation_time(session)
    driver = DetourCapConfirmation(answer.offer_id, driver_id, answer.maximum_rubles, now)
    cap = confirm_detour_cap(
        loaded.offer, current.evidence.snapshot, current.booking, road, rate=final_policy.rate,
        passenger=loaded.passenger, driver=driver, now=now,
    )
    if cap is None or not current.checked_at <= now < evidence.cutoff_at:
        raise _unavailable()
    return VerifiedDetourCapAnswer(current, cap, road, final_config, now)


def finalize_driver_cap_after_agreement(session: Session, verified: VerifiedDetourCapAnswer) -> ConfirmedDetourCap:
    """Write the proof and consume the offer in the unchanged transaction that staged the agreement."""
    cap = verified.cap
    booking = session.get(Booking, cap.booking_id, populate_existing=True)
    if booking is None:
        raise _unavailable()
    stored = store_detour_cap_after_agreement_under_locks(
        session, verified.current.ride, booking, cap,
        road=verified.road, now=verified.confirmed_at, config=verified.config,
    )
    if stored != cap:
        raise _unavailable()
    deleted = session.execute(delete(PendingDetourCap).where(
        PendingDetourCap.id == cap.offer_id, PendingDetourCap.booking_id == cap.booking_id,
        PendingDetourCap.kind == cap.kind, PendingDetourCap.proposal_version == cap.proposal_version,
    ))
    if deleted.rowcount != 1:
        raise _unavailable()
    return stored
