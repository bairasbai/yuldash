"""Private driver-refusal commands and immutable passenger decisions."""

import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from .. import rideshare_detour, rideshare_detour_driver_refusal as refusal, rideshare_detour_fallback as fallback
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..models import Booking, Ride, User
from ..rideshare_detour_junction_transition import record_transition
from ..security import bearer, lock_authenticated_user
from ..services import is_blocked, lock_booking_and_ride_for_user
from ..timeutil import utcnow
from .bookings import _cancel_booking
from .private_booking import PrivateBookingRoute


router = APIRouter(tags=["meeting"], route_class=PrivateBookingRoute)
_PATH = "/bookings/{booking_id}/detour/driver-refusal"
_KEY = r"^[0-9a-f]{64}$"
Token = Annotated[str, Field(min_length=1, max_length=40)]
TermsKey = Annotated[str, Field(pattern=_KEY, min_length=64, max_length=64)]


class NewRefusal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refusal_id: Token
    kind: rideshare_detour.DetourKind
    agreement_id: Token
    agreement_version: int = Field(ge=0, strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    terms_key: TermsKey


class AnswerRefusal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refusal_id: Token
    revision: int = Field(ge=1, strict=True)
    terms_key: TermsKey
    decision: fallback.RefusalDecision
    junction_terms_key: TermsKey | None = None


def _unavailable(status: int, code: str):
    return herr(status, "Действие больше недоступно. Обнови бронь.",
                "Ғәмәл хәҙер мөмкин түгел. Бронде яңырт.", code=f"detour_driver_refusal_{code}")


def _require_enabled(session: Session) -> None:
    if not refusal.enabled(session, settings):
        raise _unavailable(404, "off")


def _lock(session: Session, credentials: HTTPAuthorizationCredentials, booking_id: int) -> tuple[User, Booking, Ride]:
    user, _ = lock_authenticated_user(credentials, session, no_key_update=True)
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if is_blocked(session, booking.passenger_id, ride.driver_id):
        raise _unavailable(403, "actor")
    return user, booking, ride


def _find(history: list[fallback.StoredOffer], refusal_id: str) -> fallback.StoredOffer | None:
    return next((item for item in history if item.offer_id == refusal_id), None)


def _current_refusal_key(
    previous: fallback.DriverRefusal, ride: Ride, booking: Booking, terms: dict,
) -> str | None:
    term = terms.get(previous.kind)
    if (not term or term.get("fulfilled_at") or term["proposal_id"] != previous.agreement_id
            or term["proposal_version"] != previous.agreement_version):
        return None
    return refusal.refusal_terms_key(ride, booking, previous.kind, terms, previous.revision)


@router.get(_PATH)
def read_driver_refusal(
    booking_id: int, credentials: HTTPAuthorizationCredentials = Depends(bearer),
    session: Session = Depends(get_session),
):
    _require_enabled(session)
    user, booking, ride = _lock(session, credentials, booking_id)
    config = settings.model_copy()
    history = fallback.read_history(booking)
    revision = sum(isinstance(item, fallback.DriverRefusal) for item in history)
    state = {"revision": revision, "targets": [], "pending": None, "can_choose": False}
    driver = user.id == ride.driver_id
    terms = refusal.current_agreements(booking)
    active = fallback.pending_offer(booking, ride, history)
    if (active is None and not rideshare_detour.before_departure(ride) and history
            and isinstance(history[-1], fallback.DriverRefusal) and history[-1].decision is None):
        active = history[-1]

    if isinstance(active, fallback.DriverRefusal):
        junction = None
        choices = []
        if (_current_refusal_key(active, ride, booking, terms) == active.terms_key
                and refusal.can_choose(session, booking, ride)):
            choices.append("cancel_without_penalty")
            junction = refusal.read_junction_under_locks(
                session, ride, booking, config, active.kind, terms, active.terms_key,
            )
            if junction is not None:
                choices.append("junction")
        state.update(
            pending={
                **active.receipt(), "agreement_id": active.agreement_id, "agreement_version": active.agreement_version,
                "terms_key": active.terms_key, "junction_stop": junction.stop if junction else None,
                "junction_terms_key": junction.terms_key if junction else None, "choices": choices,
            },
            can_choose=not driver and bool(choices),
        )
    elif active is None and driver and refusal.applicable(booking, ride):
        for side, term in terms.items():
            if term.get("fulfilled_at"):
                continue
            key = refusal.refusal_terms_key(ride, booking, side, terms, revision + 1)
            junction = refusal.read_junction_under_locks(session, ride, booking, config, side, terms, key)
            state["targets"].append({
                "kind": side, "agreement_id": term["proposal_id"], "agreement_version": term["proposal_version"],
                "junction_stop": junction.stop if junction else None, "base_price_rubles": booking.price, "terms_key": key,
            })

    _require_enabled(session)
    return state


@router.get(_PATH + "/receipt")
def read_driver_refusal_receipt(
    booking_id: int, refusal_id: Annotated[str, Query(min_length=1, max_length=40)],
    credentials: HTTPAuthorizationCredentials = Depends(bearer), session: Session = Depends(get_session),
):
    _, booking, _ = _lock(session, credentials, booking_id)
    previous = _find(fallback.read_history(booking), refusal_id)
    if not isinstance(previous, fallback.DriverRefusal):
        raise _unavailable(404, "receipt_missing")
    return previous.receipt()


@router.post(_PATH)
def propose_driver_refusal(
    booking_id: int, body: NewRefusal, credentials: HTTPAuthorizationCredentials = Depends(bearer),
    session: Session = Depends(get_session),
):
    user, booking, ride = _lock(session, credentials, booking_id)
    if user.id != ride.driver_id:
        raise _unavailable(403, "actor")
    history = fallback.read_history(booking)
    existing = _find(history, body.refusal_id)
    if existing is not None:
        if (not isinstance(existing, fallback.DriverRefusal) or existing.revision != body.expected_revision + 1
                or existing.kind != body.kind or existing.agreement_id != body.agreement_id
                or existing.agreement_version != body.agreement_version or existing.terms_key != body.terms_key):
            raise _unavailable(409, "changed")
        return existing.receipt()

    _require_enabled(session)
    if not refusal.applicable(booking, ride):
        raise _unavailable(409, "stage")
    revision = sum(isinstance(item, fallback.DriverRefusal) for item in history) + 1
    if body.expected_revision + 1 != revision or fallback.pending_offer(booking, ride, history) is not None:
        raise _unavailable(409, "changed")
    previous = fallback.DriverRefusal(
        offer_id=body.refusal_id, kind=body.kind, agreement_id=body.agreement_id,
        agreement_version=body.agreement_version, revision=revision, terms_key=body.terms_key,
        offered_at=utcnow().isoformat(), fallback=None, base_price_rubles=booking.price,
    )
    terms = refusal.current_agreements(booking)
    if _current_refusal_key(previous, ride, booking, terms) != body.terms_key:
        raise _unavailable(409, "changed")
    junction = refusal.read_junction_under_locks(
        session, ride, booking, settings.model_copy(), body.kind, terms, body.terms_key,
    )
    previous.fallback = junction.stop if junction else None
    _require_enabled(session)
    history.append(previous)
    fallback.save_history(booking, history)
    session.commit()
    return previous.receipt()


@router.post(_PATH + "/answer")
def answer_driver_refusal(
    booking_id: int, body: AnswerRefusal, credentials: HTTPAuthorizationCredentials = Depends(bearer),
    session: Session = Depends(get_session),
):
    user, booking, ride = _lock(session, credentials, booking_id)
    if user.id != booking.passenger_id:
        raise _unavailable(403, "actor")
    history = fallback.read_history(booking)
    previous = _find(history, body.refusal_id)
    if (not isinstance(previous, fallback.DriverRefusal)
            or (previous.revision, previous.terms_key) != (body.revision, body.terms_key)):
        raise _unavailable(409, "changed")
    if previous.decision is not None:
        if (previous.decision, previous.answer_junction_terms_key) != (body.decision, body.junction_terms_key):
            raise _unavailable(409, "changed")
        return previous.receipt()

    _require_enabled(session)
    if not refusal.can_choose(session, booking, ride):
        raise _unavailable(409, "stage")
    terms = refusal.current_agreements(booking)
    if (fallback.pending_offer(booking, ride, history) is not previous
            or _current_refusal_key(previous, ride, booking, terms) != body.terms_key):
        raise _unavailable(409, "changed")

    result = None
    if body.decision == "junction":
        junction = refusal.read_junction_under_locks(
            session, ride, booking, settings.model_copy(), previous.kind, terms, body.terms_key,
        )
        if junction is None or junction.terms_key != body.junction_terms_key:
            raise _unavailable(409, "junction_changed")
        _require_enabled(session)
        previous_version = booking.meet_version
        del terms[previous.kind]
        booking.detour_agreements_json = json.dumps(terms, ensure_ascii=False, sort_keys=True) if terms else ""
        fallback.restore_original_stop(booking, previous.kind)
        record_transition(booking, previous_version, junction.retained_evidence)
        previous.fallback = junction.stop
    else:
        if body.junction_terms_key is not None:
            raise _unavailable(409, "changed")
        _require_enabled(session)
        result = _cancel_booking(booking_id, None, user, session, attempts=1, keyed=True, detour_driver_refusal=True)

    previous.decision = body.decision
    previous.resolved_at = utcnow().isoformat()
    previous.answer_junction_terms_key = body.junction_terms_key
    fallback.save_history(booking, history)
    session.commit()
    if result is not None and result.after_commit is not None:
        result.after_commit()
    return previous.receipt()
