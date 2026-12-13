"""Private voluntary return to an agreed detour's original stop before departure."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import meeting_points, ride_stops, rideshare_detour
from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Ride
from .timeutil import utcnow


Decision = Literal["accept", "decline", "withdraw"]


class OfferTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offer_id: str = Field(min_length=1, max_length=40)
    kind: rideshare_detour.DetourKind
    agreement_id: str = Field(min_length=1, max_length=40)
    agreement_version: int = Field(ge=0, strict=True)


class NewOffer(OfferTarget):
    expected_revision: int = Field(ge=0, strict=True)


class AnswerOffer(OfferTarget):
    revision: int = Field(ge=1, strict=True)
    decision: Decision


class Offer(OfferTarget):
    fallback: str
    revision: int
    offered_at: str
    decision: Decision | None = None
    resolved_at: str | None = None

    def receipt(self) -> dict:
        return {"offer_id": self.offer_id, "revision": self.revision}


def _history(booking: Booking) -> list[Offer]:
    return [Offer.model_validate(item) for item in json.loads(booking.detour_fallback_offers_json or "[]")]


def _save(booking: Booking, history: list[Offer]) -> None:
    booking.detour_fallback_offers_json = json.dumps(
        [offer.model_dump() for offer in history], ensure_ascii=False,
    )


def _same_target(offer: Offer, target: OfferTarget) -> bool:
    return offer.model_dump(include=set(OfferTarget.model_fields)) == target.model_dump(
        include=set(OfferTarget.model_fields),
    )


def _can_change(booking: Booking, ride: Ride) -> bool:
    return (rideshare_detour.before_departure(ride)
            and booking.status == BookingStatus.confirmed and booking.onboard_at is None)


def _require_stage(booking: Booking, ride: Ride) -> None:
    if not _can_change(booking, ride):
        raise herr(409, "Перейти на запасную остановку можно до выезда и посадки.",
                   "Запас туҡталышҡа юлға сыҡҡансы һәм ултырғансы күсергә була.",
                   code="detour_fallback_stage")


def _not_available():
    return herr(404, "Переход на запасную остановку пока недоступен.",
                "Запас туҡталышҡа күсеү әлегә мөмкин түгел.", code="detour_fallback_unavailable")


def _stale():
    return herr(409, "Предложение изменилось. Обнови бронь.",
                "Тәҡдим үҙгәрҙе. Бронде яңырт.", code="detour_fallback_stale")


def _forbidden():
    return herr(403, "Это действие недоступно для твоей роли в поездке.",
                "Был ғәмәл сәфәрҙәге ролең өсөн мөмкин түгел.", code="detour_fallback_actor")


def _known_fallback(booking: Booking, ride: Ride, kind: str, agreement: dict,
                    *, catalog: dict | None = None) -> str | None:
    if agreement.get("fulfilled_at"):
        return None
    fallback = rideshare_detour.fallback_options(booking, ride).get(kind)
    if not fallback or fallback != agreement["fallback"] or ride_stops.stop_point(ride, fallback, entry=catalog) is None:
        return None
    return fallback


def _original_fallback(booking: Booking, ride: Ride, target: OfferTarget, *, catalog: dict | None = None) -> str | None:
    agreement = rideshare_detour.agreements(booking).get(target.kind)
    if (not agreement or agreement["proposal_id"] != target.agreement_id
            or agreement["proposal_version"] != target.agreement_version):
        return None
    return _known_fallback(booking, ride, target.kind, agreement, catalog=catalog)


def _pending(booking: Booking, ride: Ride, history: list[Offer], *, catalog: dict | None = None) -> Offer | None:
    if not history or not _can_change(booking, ride):
        return None
    last = history[-1]
    return last if last.decision is None and _original_fallback(booking, ride, last, catalog=catalog) == last.fallback else None


def has_pending_offer(booking: Booking, ride: Ride, *, catalog: dict) -> bool:
    return _pending(booking, ride, _history(booking), catalog=catalog) is not None


def restore_original_stop(booking: Booking, kind: rideshare_detour.DetourKind) -> None:
    for field, value in meeting_points.meeting_point_values(kind, None).items():
        setattr(booking, field, value)
    booking.meet_version += 1
    if kind == "pickup":
        booking.driver_phase = ""
        booking.arriving_at = None
        booking.arrival_verified = False
        booking.control_call_at = None
        booking.control_call_epoch += 1


def state(booking: Booking, ride: Ride, *, driver: bool) -> dict:
    _require_stage(booking, ride)
    history = _history(booking)
    pending = _pending(booking, ride, history)
    targets = []
    if (settings.rideshare_detour_fallback_enabled and rideshare_detour.enabled(booking, ride)
            and len(history) < settings.meeting_point_max_changes and pending is None):
        for kind, term in rideshare_detour.agreements(booking).items():
            fallback = _known_fallback(booking, ride, kind, term)
            if fallback is not None:
                targets.append({"kind": kind, "agreement_id": term["proposal_id"],
                                "agreement_version": term["proposal_version"], "fallback": fallback})
    if not targets and pending is None and not history:
        raise _not_available()
    return {
        "revision": len(history), "can_propose": driver and bool(targets),
        "targets": targets if driver else [], "pending": pending,
        "can_accept": not driver and pending is not None and not booking.meet_proposal,
    }


def read_receipt(booking: Booking, offer_id: str) -> dict | None:
    offer = next((item for item in _history(booking) if item.offer_id == offer_id), None)
    if offer is None:
        return None
    receipt = offer.receipt()
    if offer.decision is not None:
        receipt["decision"] = offer.decision
    return receipt


def propose(booking: Booking, ride: Ride, actor_id: int, body: NewOffer) -> dict:
    if actor_id != ride.driver_id:
        raise _forbidden()
    history = _history(booking)
    previous = next((offer for offer in history if offer.offer_id == body.offer_id), None)
    if previous:
        if not _same_target(previous, body) or previous.revision != body.expected_revision + 1:
            raise _stale()
        return previous.receipt()
    if not (settings.rideshare_detour_fallback_enabled and rideshare_detour.enabled(booking, ride)):
        raise _not_available()
    _require_stage(booking, ride)
    if len(history) != body.expected_revision:
        raise _stale()
    if _pending(booking, ride, history) is not None:
        raise herr(409, "Дождись ответа пассажира или отзови прежнее предложение.",
                   "Юлсының яуабын көт йәки элекке тәҡдимде кире ал.", code="detour_fallback_pending")
    if len(history) >= settings.meeting_point_max_changes:
        raise herr(409, "Достигнут предел предложений о смене места.",
                   "Урынды үҙгәртеү тәҡдимдәре сигенә етте.", code="detour_fallback_limit")
    fallback = _original_fallback(booking, ride, body)
    if fallback is None:
        raise _stale()
    offer = Offer(**body.model_dump(exclude={"expected_revision"}), fallback=fallback,
                  revision=body.expected_revision + 1, offered_at=utcnow().isoformat())
    history.append(offer)
    _save(booking, history)
    return offer.receipt()


def answer(booking: Booking, ride: Ride, actor_id: int, body: AnswerOffer) -> tuple[dict, bool]:
    expected_actor = ride.driver_id if body.decision == "withdraw" else booking.passenger_id
    if actor_id != expected_actor:
        raise _forbidden()
    history = _history(booking)
    offer = next((item for item in history if item.offer_id == body.offer_id), None)
    if offer is None or offer.revision != body.revision or not _same_target(offer, body):
        raise _stale()
    receipt = {**offer.receipt(), "decision": body.decision}
    if offer.decision is not None:
        if offer.decision != body.decision:
            raise _stale()
        return receipt, False

    _require_stage(booking, ride)
    if _pending(booking, ride, history) is not offer:
        raise _stale()
    accepted = body.decision == "accept"
    if accepted:
        if booking.meet_proposal:
            raise herr(409, "Сначала реши, что делать с открытым предложением места встречи.",
                       "Башта осрашыу урыны буйынса асыҡ тәҡдимде хәл ит.",
                       code="detour_fallback_meeting_pending")
        agreements = rideshare_detour.agreements(booking)
        del agreements[offer.kind]
        booking.detour_agreements_json = json.dumps(agreements, ensure_ascii=False, sort_keys=True) if agreements else ""

    offer.decision = body.decision
    offer.resolved_at = utcnow().isoformat()
    _save(booking, history)
    return receipt, accepted
