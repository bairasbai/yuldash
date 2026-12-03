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
from .models import Booking, BookingStatus, Incident, Ride
from .timeutil import utcnow
from .visibility import PROBLEM_REPORT_WINDOW

INCIDENT_TYPE = "rideshare_agreed_detour"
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
    return _digest(f"{booking.id}:{reference.kind}:{reference.proposal_version}")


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


def snapshot(booking: Booking, ride: Ride, reference: DetourReference, now: datetime) -> str:
    term = rideshare_detour.visible_agreements(booking).get(reference.kind)
    _require_current(term is not None and term["proposal_id"] == reference.proposal_id
                     and term["proposal_version"] == reference.proposal_version)
    rejection = _report_rejection(booking, ride, reference.kind, now)
    if rejection is not None:
        code, ru, ba = rejection
        raise herr(409, ru, ba, code=code)
    return json.dumps({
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
    }, ensure_ascii=False, sort_keys=True)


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
