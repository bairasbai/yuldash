"""Preserve evidence for the untouched side across one explicit junction choice."""

import json
from hashlib import sha256

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .models import Booking
from .rideshare_detour import DetourKind, agreements


class JunctionTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    before_version: int = Field(ge=0)
    after_version: int = Field(gt=0)
    side: DetourKind
    observation_id: int = Field(gt=0)
    agreement_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


def _fingerprint(booking: Booking, side: DetourKind, agreement: dict) -> str:
    if side == "pickup":
        point = (booking.pickup_stop, booking.meet_lat, booking.meet_lng, booking.meet_landmark_id)
    else:
        point = (booking.dropoff_stop, booking.alight_lat, booking.alight_lng, booking.alight_landmark_id)
    raw = json.dumps([side, point, agreement], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def read_transition(booking: Booking, terms: dict) -> JunctionTransition | None:
    if not booking.detour_junction_transition_json:
        return None
    try:
        result = JunctionTransition.model_validate_json(booking.detour_junction_transition_json)
    except ValidationError:
        return None
    if result.after_version != booking.meet_version or result.before_version + 1 != result.after_version:
        return None
    if tuple(terms) != (result.side,) or not isinstance(terms[result.side], dict):
        return None
    if result.agreement_fingerprint != _fingerprint(booking, result.side, terms[result.side]):
        return None
    return result


def record_transition(booking: Booking, original_version: int, retained: tuple[DetourKind, int] | None) -> None:
    if retained is None:
        booking.detour_junction_transition_json = ""
        return
    side, observation_id = retained
    terms = agreements(booking)
    if tuple(terms) != (side,) or booking.meet_version != original_version + 1:
        raise RuntimeError("Junction choice did not preserve the verified side")
    booking.detour_junction_transition_json = JunctionTransition(
        before_version=original_version, after_version=booking.meet_version, side=side,
        observation_id=observation_id, agreement_fingerprint=_fingerprint(booking, side, terms[side]),
    ).model_dump_json()
