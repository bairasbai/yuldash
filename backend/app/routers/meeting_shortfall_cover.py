"""Read and accept the full fixed detour contribution after a proven shortfall."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from .. import idempotency, ride_reschedule, rideshare_detour, rideshare_detour_fallback
from ..booking_payment import booking_has_payment_obligation
from ..config import Settings, settings
from ..db import get_session
from ..errors import herr
from ..models import Booking, BookingStatus, Ride, User
from ..rideshare_detour_contribution_models import DetourContributionObservation
from ..rideshare_detour_contribution_read import (
    lock_current_contribution_geometry, read_fixed_detour_contributions_under_locks,
)
from ..rideshare_detour_cover_consent import (
    cover_consent_enabled, cover_preview_enabled, cover_shortfall, cover_terms_key,
)
from ..rideshare_detour_cover_models import DetourShortfallCoverConsent
from ..rideshare_detour_departure_preparation import read_prepared_booking_under_locks
from ..rideshare_detour_group import _passage_key
from ..security import bearer, current_user, lock_authenticated_user
from ..services import is_blocked, lock_booking_and_ride_for_user
from ..timeutil import utcnow
from .private_booking import PrivateBookingRoute


router = APIRouter(tags=["meeting"], route_class=PrivateBookingRoute)
_TERMS = r"^[0-9a-f]{64}$"
_CHANGED = "detour_shortfall_cover_changed"
_OFF = "detour_shortfall_cover_consent_off"
_UNAVAILABLE = ("Действие больше недоступно.", "Ғәмәл хәҙер мөмкин түгел.")


class ShortfallCoverPreview(BaseModel):
    sides: tuple[rideshare_detour.DetourKind, ...]
    total_rubles: int
    maximum_rubles: int
    terms_key: str | None = None
    observation_id: int = Field(exclude=True)


class CoverConsentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    terms_key: str = Field(min_length=64, max_length=64, pattern=_TERMS)
    total_rubles: int = Field(ge=0, le=2_147_483_647, strict=True)


def _read_locked(session: Session, ride: Ride, booking: Booking, config: Settings) -> ShortfallCoverPreview | None:
    if (not cover_preview_enabled(session, config) or not rideshare_detour.enabled(booking, ride)
            or not rideshare_detour.before_departure(ride) or booking.status != BookingStatus.confirmed
            or booking.onboard_at is not None or booking.no_show or booking.driver_phase in ("departed", "arriving")
            or booking.meet_proposal or ride_reschedule.pending(booking)
            or booking_has_payment_obligation(session, booking)):
        return None
    try:
        agreements = rideshare_detour.agreements(booking)
    except (TypeError, ValueError):
        return None
    if (not isinstance(agreements, dict) or not agreements
            or any(side not in ("pickup", "dropoff") or not isinstance(term, dict) or term.get("fulfilled_at")
                   for side, term in agreements.items())):
        return None

    preparation = read_prepared_booking_under_locks(session, ride, booking, config=config)
    prepared = preparation.results.get(booking.id)
    geometry = preparation.geometry if prepared is not None else lock_current_contribution_geometry(session, ride, booking, config)
    if geometry is None:
        return None
    try:
        if rideshare_detour_fallback.has_pending_offer(booking, ride, catalog=geometry.catalog):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    results = (prepared if prepared is not None else
               read_fixed_detour_contributions_under_locks(session, ride, booking, config=config, geometry=geometry))
    result = cover_shortfall(results, agreements)
    if result is None:
        return None

    evidence = session.get(DetourContributionObservation, result.observation_id, populate_existing=True)
    if (evidence is None or evidence.reference_revision != geometry.reference_revision
            or evidence.policy_generation != geometry.policy_generation):
        return None
    passage = (evidence.branch_id, evidence.route_fingerprint, evidence.passage)
    if any(_passage_key(geometry.inputs.verify(booking, side, agreements[side])) != passage for side in result.sides):
        return None

    key = None
    if cover_consent_enabled(session, config) and not is_blocked(session, booking.passenger_id, ride.driver_id):
        key = cover_terms_key(
            session, ride, booking, agreements, geometry, evidence, result,
            preparation_id=preparation.preparation_id if prepared is not None else None,
        )
    return ShortfallCoverPreview(sides=result.sides, total_rubles=result.total_rubles, maximum_rubles=result.maximum_rubles,
                                 terms_key=key, observation_id=result.observation_id)


def _unavailable(status: int, code: str):
    return herr(status, *_UNAVAILABLE, code=code)


@router.get("/bookings/{booking_id}/detour/shortfall/cover-preview", response_model_exclude_none=True)
def preview_shortfall_cover(
    booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
) -> ShortfallCoverPreview:
    if not cover_preview_enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_cover_preview_off")
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise _unavailable(403, "detour_shortfall_cover_passenger")
    preview = _read_locked(session, ride, booking, settings.model_copy())
    if not cover_preview_enabled(session, settings):
        raise _unavailable(404, "detour_shortfall_cover_preview_off")
    if preview is None:
        raise _unavailable(409, "detour_shortfall_cover_unavailable")
    if not cover_consent_enabled(session, settings):
        preview.terms_key = None
    return preview


def _lock_owner(session: Session, credentials: HTTPAuthorizationCredentials, booking_id: int) -> tuple[Booking, Ride]:
    # Serialize account revocation without blocking foreign-key reads for ride commands.
    user, _ = lock_authenticated_user(credentials, session, no_key_update=True)
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id or is_blocked(session, user.id, ride.driver_id):
        raise _unavailable(403, "detour_shortfall_cover_passenger")
    return booking, ride


def _cover_receipt(session: Session, booking: Booking, terms_key: str) -> DetourShortfallCoverConsent | None:
    receipt = session.get(DetourShortfallCoverConsent, (booking.id, terms_key), populate_existing=True)
    return receipt if receipt is not None and receipt.owner_id == booking.passenger_id else None


@router.get("/bookings/{booking_id}/detour/shortfall/cover-receipt")
def read_shortfall_cover_receipt(
    booking_id: int, terms_key: Annotated[str, Query(pattern=_TERMS, min_length=64, max_length=64)],
    credentials: HTTPAuthorizationCredentials = Depends(bearer), session: Session = Depends(get_session),
):
    if session.get_bind().dialect.name != "postgresql":
        raise _unavailable(404, "detour_shortfall_cover_receipt_missing")
    booking, _ = _lock_owner(session, credentials, booking_id)
    receipt = _cover_receipt(session, booking, terms_key)
    if receipt is None:
        raise _unavailable(404, "detour_shortfall_cover_receipt_missing")
    return receipt.public_receipt()


@router.post("/bookings/{booking_id}/commands/v1/accept-detour-shortfall-cover")
def accept_shortfall_cover(
    booking_id: int, body: CoverConsentIn,
    intent: Annotated[idempotency.CommandInput, Depends(idempotency.require_wire_command)],
    user: User = Depends(current_user), credentials: HTTPAuthorizationCredentials = Depends(bearer),
    session: Session = Depends(get_session),
):
    command = intent.command(idempotency.Scope.BOOKING_DETOUR_SHORTFALL_COVER, booking_id, body)

    def apply() -> idempotency.Applied:
        if not cover_consent_enabled(session, settings):
            raise _unavailable(404, _OFF)
        booking, ride = _lock_owner(session, credentials, booking_id)
        preview = _read_locked(session, ride, booking, settings.model_copy())
        if not cover_consent_enabled(session, settings):
            raise _unavailable(404, _OFF)
        if preview is None or (preview.terms_key, preview.total_rubles) != (body.terms_key, body.total_rubles):
            raise _unavailable(409, _CHANGED)
        receipt = session.get(DetourShortfallCoverConsent, (booking.id, body.terms_key), populate_existing=True)
        if receipt is None:
            receipt = DetourShortfallCoverConsent(
                booking_id=booking.id, terms_key=body.terms_key, owner_id=user.id,
                observation_id=preview.observation_id, payload_hash=command.payload_hash,
                sides=",".join(preview.sides), total_rubles=preview.total_rubles, maximum_rubles=preview.maximum_rubles,
                accepted_at=utcnow(),
            )
            session.add(receipt)
        elif receipt.owner_id != booking.passenger_id or receipt.payload_hash != command.payload_hash:
            raise _unavailable(409, _CHANGED)
        return idempotency.Applied(booking.id, booking.created_at, receipt.public_receipt())

    def replay(current: dict) -> dict:
        booking, _ = _lock_owner(session, credentials, booking_id)
        receipt = _cover_receipt(session, booking, current["terms_key"])
        if receipt is None:
            raise _unavailable(404, "detour_shortfall_cover_receipt_missing")
        return receipt.public_receipt()

    return idempotency.execute(
        session, user.id, command, apply, replay_response=replay,
        final_refusals={_CHANGED: (409, *_UNAVAILABLE)},
        rejected_response=lambda code: _unavailable(409, code) if code == _CHANGED else None,
    )
