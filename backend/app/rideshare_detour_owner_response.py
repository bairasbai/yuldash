"""A booking owner's answer for one already agreed pickup or drop-off."""

from datetime import datetime
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from . import rideshare_detour as detour, rideshare_detour_cases as cases
from . import rideshare_detour_seasonal as seasonal
from .config import settings
from .errors import herr
from .models import Booking, BookingStatus, Incident, Notification, Ride, RideStatus
from .rideshare_detour_owner_models import DetourOwnerResponse
from .services import stage_notification
from .timeutil import utcnow


Outcome = Literal["fulfilled", "not_fulfilled", "cannot_verify"]
REFUSALS = {
    detour.OWNER_CONTACT_REQUIRED_CODE: detour.OWNER_CONTACT_REQUIRED,
    "detour_owner_response_changed": (
        409, "Сведения о заезде изменились. Открой его заново.",
        "Өҫтәмә инеү мәғлүмәттәре үҙгәрҙе. Уны яңынан ас.",
    ),
    "detour_owner_response_closed": (
        409, "Ответ уже сохранён. Если нужно, дополни обращение.",
        "Яуап һаҡланған инде. Кәрәк булһа, мөрәжәғәтте тулыландыр.",
    ),
    "detour_owner_case_decided": (
        409, "По обращению уже принято решение. Его можно обжаловать.",
        "Мөрәжәғәт буйынса ҡарар ҡабул ителгән. Уға ялыу биреп була.",
    ),
}


class OwnerAnswer(cases.DetourReference):
    model_config = ConfigDict(extra="forbid")

    outcome: Outcome
    boarding_at: str = Field(min_length=1, max_length=40)
    contacted_traveler: bool = Field(False, strict=True)
    expected_owner_response_version: int = Field(ge=0, strict=True)
    expected_detour_revision: int | None = Field(None, ge=0, strict=True)


class AnswerTarget(cases.DetourReference):
    booking_id: int
    boarding_at: str
    expected_owner_response_version: int
    expected_detour_revision: int | None


class CaseAnswer(BaseModel):
    outcome: Outcome
    boarding_at: datetime
    responded_at: datetime
    contact_claimed: bool


def _key(owner_id: int, request_key: str) -> str:
    return sha256(f"{owner_id}:{request_key}".encode()).hexdigest()


def refusal(code: str):
    return herr(*REFUSALS[code], code=code)


def _receipt(row: DetourOwnerResponse) -> dict:
    return {
        "kind": row.kind,
        "outcome": row.outcome,
        "effect": row.effect,
        "version": row.version,
        "responded_at": row.responded_at.isoformat(),
        "incident_id": row.incident_id if row.effect == "under_review" else None,
    }


def read_receipt(session: Session, booking: Booking, owner_id: int, request_key: str) -> dict | None:
    row = session.get(DetourOwnerResponse, _key(owner_id, request_key))
    if row is None or row.booking_id != booking.id or row.owner_id != owner_id:
        return None
    return _receipt(row)


def _latest(session: Session, booking: Booking, reference: cases.DetourReference) -> DetourOwnerResponse | None:
    return session.exec(select(DetourOwnerResponse).where(
        DetourOwnerResponse.booking_id == booking.id,
        DetourOwnerResponse.kind == reference.kind,
        DetourOwnerResponse.proposal_version == reference.proposal_version,
        DetourOwnerResponse.boarding_at == booking.onboard_at,
    ).order_by(DetourOwnerResponse.version.desc()).limit(1)).first()


def requires_answer_command(session: Session, booking: Booking, reference: cases.DetourReference) -> bool:
    return cases.find_case(session, booking, reference) is not None or _latest(session, booking, reference) is not None


def case_answer(session: Session, incident: Incident) -> CaseAnswer | None:
    row = session.exec(select(DetourOwnerResponse).where(
        DetourOwnerResponse.incident_id == incident.id,
    ).order_by(DetourOwnerResponse.responded_at.desc(), DetourOwnerResponse.key_hash).limit(1)).first()
    if row is None:
        return None
    return CaseAnswer(
        outcome=row.outcome, boarding_at=row.boarding_at, responded_at=row.responded_at,
        contact_claimed=row.contact_claimed,
    )


def target(session: Session, booking: Booking, ride: Ride, kind: detour.DetourKind,
           incident: Incident | None = None) -> AnswerTarget | None:
    boarding_at = detour.boarding_token(booking)
    term = detour.visible_agreements(booking).get(kind)
    if booking.traveler_name is None or boarding_at is None or term is None:
        return None
    if kind == "dropoff" and ride.actual_departed_at is None:
        return None
    if booking.status != BookingStatus.onboard and not (booking.status == BookingStatus.done and incident is not None):
        return None
    reference = cases.DetourReference(kind=kind, proposal_id=term["proposal_id"], proposal_version=term["proposal_version"])
    if incident is None:
        incident = cases.find_case(session, booking, reference)
    if incident is not None:
        if incident.status != "under_review" or incident.detour_key is None:
            return None
        if cases.public_context(incident).proposal_version != reference.proposal_version:
            return None
    elif term.get("fulfilled_at"):
        return None
    previous = _latest(session, booking, reference)
    if previous is not None and previous.outcome != "cannot_verify":
        return None
    return AnswerTarget(
        **reference.model_dump(), booking_id=booking.id, boarding_at=boarding_at,
        expected_owner_response_version=previous.version if previous is not None else 0,
        expected_detour_revision=incident.detour_revision if incident is not None else None,
    )


def _review_case(session: Session, booking: Booking, ride: Ride, body: OwnerAnswer) -> Incident | None:
    incident = cases.find_case(session, booking, body)
    if incident is None:
        if body.expected_detour_revision is not None:
            raise refusal("detour_owner_response_changed")
        return None
    incident = cases.lock_case(session, incident.id)
    cases.require_same_proposal(incident, body)
    if (incident.reporter_id != booking.passenger_id or incident.respondent_id != ride.driver_id
            or incident.detour_revision != body.expected_detour_revision):
        raise refusal("detour_owner_response_changed")
    if incident.status != "under_review":
        raise refusal("detour_owner_case_decided")
    return incident


def _open_case(session: Session, booking: Booking, ride: Ride, body: OwnerAnswer) -> Incident:
    incident = Incident(
        booking_id=booking.id, reporter_id=booking.passenger_id, respondent_id=ride.driver_id,
        reporter_role="passenger", type=cases.INCIDENT_TYPE, status="under_review",
        detour_key=cases.case_key(booking, body),
        detour_context_json=cases.snapshot(booking, ride, body, utcnow()),
    )
    session.add(incident)
    session.flush()
    return incident


def apply_answer(session: Session, booking: Booking, ride: Ride, body: OwnerAnswer,
                 request_key: str) -> tuple[dict, Notification | None]:
    """The caller holds the ride and booking rows and owns the transaction."""
    if booking.traveler_name is None:
        raise herr(404, "Здесь нет ответа за другого пассажира.",
                   "Бында башҡа юлсы өсөн яуап юҡ.", code="detour_owner_response_unavailable")
    term = detour.visible_agreements(booking).get(body.kind)
    if (term is None or term["proposal_id"] != body.proposal_id or term["proposal_version"] != body.proposal_version
            or booking.onboard_at is None or body.boarding_at != detour.boarding_token(booking)):
        raise refusal("detour_owner_response_changed")
    existing = _review_case(session, booking, ride, body)
    onboard_now = booking.status == BookingStatus.onboard and ride.status == RideStatus.active
    if not onboard_now and not (booking.status == BookingStatus.done and existing is not None):
        raise refusal("detour_owner_response_changed")
    if body.kind == "dropoff" and ride.actual_departed_at is None:
        raise refusal("detour_owner_response_changed")
    previous = _latest(session, booking, body)
    version = previous.version if previous is not None else 0
    if body.expected_owner_response_version != version:
        raise refusal("detour_owner_response_changed")
    if previous is not None and (previous.outcome != "cannot_verify" or body.outcome == "cannot_verify"):
        raise refusal("detour_owner_response_closed")
    if body.outcome != "cannot_verify":
        detour.require_owner_contact(body.contacted_traveler)
    if term.get("fulfilled_at") and existing is None:
        raise refusal("detour_owner_response_closed")

    now = utcnow()
    effect = "recorded"
    if existing is None and body.outcome == "fulfilled":
        detour.record_fulfillment(
            booking, ride, body.kind, body.proposal_id, body.proposal_version, body.boarding_at,
            contacted_traveler=body.contacted_traveler,
            before_record=lambda: seasonal.require_stored_side(session, ride, booking, body.kind, config=settings, now=now),
        )
        effect = "fulfilled"
    elif existing is None and ride.actual_departed_at is not None:
        existing = _open_case(session, booking, ride, body)
    notice = None
    if existing is not None:
        effect = "under_review"
        cases.link_recorded_owner_responses(session, booking, body, existing.id)
        cases.advance(existing, "under_review")
        session.add(existing)
        notice = stage_notification(
            session, ride.driver_id, "safety", "Ответ заказчика по заезду", "Заказ биреүсенең өҫтәмә инеү буйынса яуабы",
            "В обращении появился ответ. Открой его, чтобы посмотреть.",
            "Мөрәжәғәттә яуап барлыҡҡа килде. Ҡарау өсөн уны ас.",
            ref_kind="incident", ref_id=existing.id,
        )
    answer = DetourOwnerResponse(
        key_hash=_key(booking.passenger_id, request_key), booking_id=booking.id,
        incident_id=existing.id if existing is not None else None, owner_id=booking.passenger_id,
        kind=body.kind, proposal_version=body.proposal_version, boarding_at=booking.onboard_at,
        version=version + 1, outcome=body.outcome, effect=effect, contact_claimed=body.contacted_traveler, responded_at=now,
    )
    session.add(answer)
    return _receipt(answer), notice
