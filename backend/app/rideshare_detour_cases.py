"""Evidence for human review of a specific agreed detour."""

import json
from datetime import datetime
from hashlib import sha256

from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlmodel import Session, select

from . import rideshare_detour
from .cancel_reason_text import DETOUR_EMERGENCY_TEXT
from .errors import herr
from .models import Booking, BookingStatus, Incident, Notification, Ride
from .rideshare_detour_owner_models import DetourOwnerResponse
from .services import stage_notification
from .timeutil import utcnow
from .visibility import PROBLEM_REPORT_WINDOW

INCIDENT_TYPE = "rideshare_agreed_detour"
AUTOMATIC_REPORTER_ROLE = "system"
COMPLETION_ORIGIN = "trip_completion"
CONFIRMED = "detour_violation_confirmed"


class DetourReference(BaseModel):
    kind: rideshare_detour.DetourKind
    proposal_id: str = Field(min_length=1, max_length=40)
    proposal_version: int = Field(ge=1, strict=True)


class DetourEvidence(BaseModel):
    kind: rideshare_detour.DetourKind
    proposal_version: int
    agreed_at: datetime
    departed_at: datetime
    boarded_at: datetime | None
    cancelled_at: datetime | None
    completed_at: datetime | None
    passenger_confirmed_at: datetime | None
    driver_reported_emergency: str | None


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def case_key(booking: Booking, reference: DetourReference) -> str:
    return _digest(f"{booking.id}:{booking.created_at.isoformat()}:{reference.kind}:{reference.proposal_version}")


def find_case(session: Session, booking: Booking, reference: DetourReference) -> Incident | None:
    previous_key = _digest(f"{booking.id}:{reference.kind}:{reference.proposal_version}")
    return session.exec(select(Incident).where(
        Incident.booking_id == booking.id,
        Incident.detour_key.in_((case_key(booking, reference), previous_key)),
    )).first()


def opened_on_completion(incident: Incident) -> bool:
    if incident.type != INCIDENT_TYPE:
        return False
    if incident.reporter_role == AUTOMATIC_REPORTER_ROLE:
        return True
    if incident.reporter_id is not None or not incident.detour_context_json:
        return False
    context = json.loads(incident.detour_context_json)
    return isinstance(context, dict) and context.get("opened_by") == COMPLETION_ORIGIN


def can_review_at_completion(booking: Booking, ride: Ride) -> bool:
    return bool(booking.traveler_name) and booking.onboard_at is not None and ride.actual_departed_at is not None


def link_recorded_owner_responses(session: Session, booking: Booking, reference: DetourReference, incident_id: int) -> None:
    session.execute(update(DetourOwnerResponse).where(
        DetourOwnerResponse.booking_id == booking.id,
        DetourOwnerResponse.kind == reference.kind,
        DetourOwnerResponse.proposal_version == reference.proposal_version,
        DetourOwnerResponse.boarding_at == booking.onboard_at,
        DetourOwnerResponse.incident_id.is_(None),
        DetourOwnerResponse.effect == "recorded",
    ).values(incident_id=incident_id))


def stage_completion_cases(session: Session, booking: Booking, ride: Ride, now: datetime) -> list[Notification]:
    """Record missing confirmations under the completion transaction's ride and booking locks."""
    if not can_review_at_completion(booking, ride):
        return []
    notices = []
    for kind, term in rideshare_detour.visible_agreements(booking).items():
        if term.get("fulfilled_at") is not None:
            continue
        reference = DetourReference(kind=kind, proposal_id=term["proposal_id"], proposal_version=term["proposal_version"])
        existing = find_case(session, booking, reference)
        if existing is not None:
            require_same_proposal(existing, reference)
            link_recorded_owner_responses(session, booking, reference, existing.id)
            continue
        # Keep both participants attached for access and account erasure. The role records who opened the case.
        incident = Incident(
            booking_id=booking.id, reporter_id=booking.passenger_id, respondent_id=ride.driver_id, type=INCIDENT_TYPE,
            reporter_role=AUTOMATIC_REPORTER_ROLE, status="under_review", detour_key=case_key(booking, reference),
            detour_context_json=snapshot(booking, ride, reference, now, opened_by_completion=True),
        )
        session.add(incident)
        session.flush()
        link_recorded_owner_responses(session, booking, reference, incident.id)
        for party_id in (booking.passenger_id, ride.driver_id):
            notices.append(stage_notification(
                session, party_id, "safety", "Заезд требует проверки", "Өҫтәмә инеүҙе тикшерергә кәрәк",
                "Поездка закончилась. По заезду открыто обращение.",
                "Сәфәр тамамланды. Өҫтәмә инеү буйынса мөрәжәғәт асылды.",
                ref_kind="incident", ref_id=incident.id,
            ))
    return notices


def _require_current(matches: bool) -> None:
    if not matches:
        raise herr(409, "Условия заезда изменились. Открой бронь заново.",
                   "Өҫтәмә инеү шарттары үҙгәрҙе. Бронде яңынан ас.", code="detour_case_terms_changed")


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _report_rejection(booking: Booking, ride: Ride, kind: str, now: datetime) -> tuple[str, str, str] | None:
    departed = ride.actual_departed_at
    if departed is None or (kind == "dropoff" and booking.onboard_at is None):
        return ("detour_case_not_started", "Обращение по этому заезду пока недоступно.",
                "Был өҫтәмә инеү буйынса мөрәжәғәт әлегә мөмкин түгел.")
    if booking.status in (BookingStatus.done, BookingStatus.cancelled):
        ended = booking.done_at if booking.status == BookingStatus.done else booking.cancelled_at
        if ended is None or ended < departed or now >= ended + PROBLEM_REPORT_WINDOW:
            return ("detour_case_window_closed", "Срок обращения по этому заезду истёк.",
                    "Был өҫтәмә инеү буйынса мөрәжәғәт ваҡыты үтте.")
    elif booking.status not in (BookingStatus.confirmed, BookingStatus.onboard):
        return ("detour_case_not_started", "Сначала нужна подтверждённая бронь.", "Тәүҙә раҫланған бронь кәрәк.")
    return None


def report_options(booking: Booking, ride: Ride, now: datetime) -> list[dict]:
    terms = rideshare_detour.agreements(booking)
    return [
        {"kind": kind, "proposal_id": terms[kind]["proposal_id"], "proposal_version": terms[kind]["proposal_version"]}
        for kind in ("pickup", "dropoff")
        if kind in terms and _report_rejection(booking, ride, kind, now) is None
    ]


def snapshot(booking: Booking, ride: Ride, reference: DetourReference, now: datetime, *,
             opened_by_completion: bool = False) -> str:
    term = rideshare_detour.visible_agreements(booking).get(reference.kind)
    _require_current(term is not None and term["proposal_id"] == reference.proposal_id
                     and term["proposal_version"] == reference.proposal_version)
    rejection = _report_rejection(booking, ride, reference.kind, now)
    if rejection is not None:
        code, ru, ba = rejection
        raise herr(409, ru, ba, code=code)
    context = {
        "proposal_hash": _digest(reference.proposal_id),
        "kind": reference.kind,
        "proposal_version": reference.proposal_version,
        "agreed_at": term["confirmed_at"],
        "departed_at": _time(ride.actual_departed_at),
        "boarded_at": _time(booking.onboard_at),
        "cancelled_at": _time(booking.cancelled_at),
        "completed_at": _time(booking.done_at),
        "passenger_confirmed_at": term.get("fulfilled_at"),
        "driver_reported_emergency": booking.cancel_reason if booking.cancel_reason in DETOUR_EMERGENCY_TEXT else None,
    }
    if opened_by_completion:
        context["opened_by"] = COMPLETION_ORIGIN
    return json.dumps(context, ensure_ascii=False, sort_keys=True)


def require_same_proposal(incident: Incident, reference: DetourReference) -> None:
    context = json.loads(incident.detour_context_json)
    _require_current(context["proposal_hash"] == _digest(reference.proposal_id))


def public_context(incident: Incident) -> DetourEvidence:
    return DetourEvidence.model_validate_json(incident.detour_context_json)


def severe(incident: Incident) -> bool:
    return incident.type == INCIDENT_TYPE and incident.resolution == CONFIRMED and incident.fault == "respondent"


def lock_case(session: Session, incident_id: int) -> Incident:
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(Incident).where(Incident.id == incident_id)
                        .values(detour_revision=Incident.detour_revision)
                        .execution_options(synchronize_session=False))
    incident = session.exec(select(Incident).where(Incident.id == incident_id)
                            .with_for_update().execution_options(populate_existing=True)).first()
    if incident is None:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    return incident


def require_revision(incident: Incident, expected: int | None) -> None:
    if expected != incident.detour_revision:
        raise herr(409, "Разбор изменился. Открой его заново.",
                   "Тикшереү үҙгәрҙе. Уны яңынан ас.", code="detour_case_revision_changed")


def advance(incident: Incident, status: str) -> None:
    incident.status = status
    incident.updated_at = utcnow()
    incident.detour_revision += 1
