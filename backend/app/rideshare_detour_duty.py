"""Duty assignment and handoff for agreed detour reviews."""

from datetime import datetime, timezone
import re
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_
from sqlmodel import Session, select

from . import rideshare_detour_cases as cases
from .antifraud import moderate_text
from .errors import herr
from .models import Incident, User, UserRole
from .rideshare_detour_duty_models import DetourReviewFollowup
from .services import stage_notification
from .timeutil import client_dt_to_utc, utcnow

ACTIVE_STATUSES = ("under_review", "appealed")
Queue = Literal["unassigned", "due", "handoff_to_me"]
PUBLIC_CONTACT = re.compile(r"\b(?:https?://|www\.|t\.me/)|[\w.+-]+@[\w.-]+\.[\w-]+", re.IGNORECASE)


class DutyAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_detour_revision: int = Field(ge=0, strict=True)


class Claim(DutyAction):
    action: Literal["claim"]


class Schedule(DutyAction):
    action: Literal["schedule"]
    delay_reason: str = Field(max_length=500)
    next_review_at: AwareDatetime

    @field_validator("next_review_at", mode="before")
    @classmethod
    def require_time_with_offset(cls, value):
        if not isinstance(value, (str, datetime)):
            raise ValueError("Use an ISO datetime with a UTC offset")
        if isinstance(value, str) and "T" not in value:
            raise ValueError("Use an ISO datetime with a UTC offset")
        return value


class OfferHandoff(DutyAction):
    action: Literal["offer_handoff"]
    reserve_id: int = Field(gt=0, strict=True)


class AcceptHandoff(DutyAction):
    action: Literal["accept_handoff"]


Action = Claim | Schedule | OfferHandoff | AcceptHandoff


class Followup(BaseModel):
    assigned: bool
    responsible_name: str
    delay_reason: str
    next_review_at: datetime | None


class AdminFollowup(BaseModel):
    responsible_id: int | None
    offered_to_id: int | None
    can_claim: bool
    can_update: bool
    can_accept: bool


class DutyUpdate(BaseModel):
    id: int
    status: str
    detour_revision: int
    detour_followup: Followup
    detour_followup_admin: AdminFollowup


class Reserve(BaseModel):
    id: int
    name: str


def _eligible(user: User | None, incident: Incident) -> bool:
    return user is not None and user.role == UserRole.admin and user.id not in (
        incident.reporter_id, incident.respondent_id,
    )


def _active_admin(session: Session, user_id: int | None, incident: Incident) -> int | None:
    if user_id is not None and _eligible(session.get(User, user_id), incident):
        return user_id
    return None


def fields(session: Session, incident: Incident, admin_id: int | None = None) -> dict:
    followup = session.get(DetourReviewFollowup, incident.id)
    active = incident.status in ACTIVE_STATUSES
    responsible = _active_admin(session, followup.responsible_id, incident) if followup else None
    name = session.get(User, responsible).name if responsible is not None else ""
    first_name = name.split(maxsplit=1)[0] if name.strip() and not (moderate_text(name) or PUBLIC_CONTACT.search(name)) else ""
    next_review = followup.next_review_at if followup and active else None
    result = {
        "detour_followup": Followup(
            assigned=responsible is not None,
            responsible_name=first_name,
            delay_reason=followup.delay_reason if next_review is not None else "",
            next_review_at=next_review.replace(tzinfo=timezone.utc) if next_review is not None else None,
        ),
    }
    if admin_id is not None:
        may_act = active and admin_id not in (incident.reporter_id, incident.respondent_id)
        offered = _active_admin(session, followup.handoff_to_id, incident) if active and responsible else None
        result["detour_followup_admin"] = AdminFollowup(
            responsible_id=responsible,
            offered_to_id=offered,
            can_claim=may_act and responsible is None,
            can_update=may_act and responsible == admin_id,
            can_accept=may_act and offered == admin_id,
        )
    return result


def filter_queue(query, queue: Queue, admin_id: int):
    duty = DetourReviewFollowup
    # A dangling or no-longer eligible user cannot keep a case out of the queue.
    eligible = select(User.id).where(
        User.id == duty.responsible_id, User.role == UserRole.admin,
        or_(Incident.reporter_id.is_(None), User.id != Incident.reporter_id),
        or_(Incident.respondent_id.is_(None), User.id != Incident.respondent_id),
    ).correlate(Incident, duty).exists()
    query = query.outerjoin(duty, duty.incident_id == Incident.id).where(
        Incident.type == cases.INCIDENT_TYPE, Incident.status.in_(ACTIVE_STATUSES),
    )
    if queue == "unassigned":
        return query.where(~eligible)
    if queue == "due":
        return query.where(duty.next_review_at <= utcnow())
    return query.where(duty.handoff_to_id == admin_id, eligible)


def get_case(session: Session, incident_id: int) -> Incident:
    incident = session.get(Incident, incident_id)
    if incident is None or incident.type != cases.INCIDENT_TYPE:
        raise herr(404, "Разбор заезда не найден", "Өҫтәмә инеү тикшереүе табылманы")
    return incident


def result(session: Session, incident: Incident, admin_id: int) -> DutyUpdate:
    return DutyUpdate(id=incident.id, status=incident.status, detour_revision=incident.detour_revision,
                      **fields(session, incident, admin_id))


def available_reserves(session: Session, incident_id: int, admin_id: int) -> list[Reserve]:
    incident = get_case(session, incident_id)
    if not fields(session, incident, admin_id)["detour_followup_admin"].can_update:
        raise herr(403, "Передать разбор может ответственный", "Тикшереүҙе яуаплы кеше тапшыра ала")
    excluded = {uid for uid in (admin_id, incident.reporter_id, incident.respondent_id) if uid is not None}
    admins = session.exec(select(User).where(User.role == UserRole.admin, User.id.not_in(excluded))
                          .order_by(User.id)).all()
    return [Reserve(id=admin.id, name=admin.name) for admin in admins]


def lock_moderation_scope(
    session: Session, incident_id: int, actor_id: int, *,
    notify_participants: bool = False, reserve_id: int | None = None,
) -> tuple[Incident, dict[int, User]]:
    sqlite = session.get_bind().dialect.name == "sqlite"
    incident = cases.lock_case(session, incident_id) if sqlite else get_case(session, incident_id)
    if incident.type != cases.INCIDENT_TYPE:
        raise herr(404, "Разбор заезда не найден", "Өҫтәмә инеү тикшереүе табылманы")
    ids = {actor_id}
    if notify_participants:
        ids.update(uid for uid in (incident.reporter_id, incident.respondent_id) if uid is not None)
    if reserve_id is not None:
        ids.add(reserve_id)
    query = select(User).where(User.id.in_(ids)).order_by(User.id).execution_options(populate_existing=True)
    # User → Incident, the same order used by account deletion and role revocation.
    if not sqlite:
        query = query.with_for_update(key_share=True)
    users = {user.id: user for user in session.exec(query).all()}
    if not sqlite:
        incident = cases.lock_case(session, incident_id)
    return incident, users


def _clear_offer(followup: DetourReviewFollowup) -> None:
    followup.handoff_to_id = None
    followup.handoff_offered_at = None


def end_review(session: Session, incident: Incident, *, reopen: bool = False) -> None:
    followup = session.get(DetourReviewFollowup, incident.id)
    if followup is None:
        return
    _clear_offer(followup)
    if reopen:
        followup.responsible_id = None
        followup.accepted_at = None
        followup.delay_reason = ""
        followup.next_review_at = None


def clear_assignment_for_user(session: Session, user_id: int) -> None:
    query = select(Incident).join(DetourReviewFollowup, DetourReviewFollowup.incident_id == Incident.id)
    incidents = session.exec(query.where(or_(
        DetourReviewFollowup.responsible_id == user_id, DetourReviewFollowup.handoff_to_id == user_id,
    )).order_by(Incident.id).with_for_update(of=Incident).execution_options(populate_existing=True)).all()
    for incident in incidents:
        followup = session.get(DetourReviewFollowup, incident.id, populate_existing=True)
        if followup.responsible_id == user_id:
            followup.responsible_id = None
            followup.accepted_at = None
            _clear_offer(followup)
        elif followup.handoff_to_id == user_id:
            _clear_offer(followup)
        else:
            continue
        cases.advance(incident, incident.status)


def _stage_delay(session: Session, incident: Incident, followup: DetourReviewFollowup, body: Schedule) -> bool:
    reason = body.delay_reason.strip()
    if not reason or moderate_text(reason) or PUBLIC_CONTACT.search(reason):
        raise herr(422, "Укажи причину задержки без контактов и ссылок",
                   "Һуңлау сәбәбен бәйләнеш мәғлүмәттәрен һәм һылтанмаларҙы яҙмайынса күрһәт",
                   code="detour_delay_reason_required")
    next_review = client_dt_to_utc(body.next_review_at)
    if next_review <= utcnow():
        raise herr(422, "Укажи будущее время сверки", "Киләсәктәге тикшереү ваҡытын күрһәт",
                   code="detour_next_review_in_past")
    if (followup.delay_reason, followup.next_review_at) == (reason, next_review):
        return False
    followup.delay_reason, followup.next_review_at = reason, next_review
    for user_id in (incident.reporter_id, incident.respondent_id):
        if user_id is not None:
            stage_notification(
                session, user_id, "safety", "Следующая сверка по заезду", "Өҫтәмә инеү буйынса киләһе тикшереү",
                "Причина задержки и время следующей сверки указаны в обращении.",
                "Һуңлау сәбәбе һәм киләһе тикшереү ваҡыты мөрәжәғәттә күрһәтелгән.",
                ref_kind="incident", ref_id=incident.id,
            )
    return True


def apply(session: Session, incident_id: int, actor_id: int, auth_epoch: int, action: Action) -> tuple[Incident, bool]:
    incident, users = lock_moderation_scope(
        session, incident_id, actor_id, notify_participants=isinstance(action, Schedule),
        reserve_id=action.reserve_id if isinstance(action, OfferHandoff) else None,
    )
    actor = users.get(actor_id)
    if not _eligible(actor, incident) or actor.auth_epoch != auth_epoch:
        raise herr(403, "Разбор ведёт дежурный вне поездки", "Тикшереүҙе сәфәрҙә ҡатнашмаған дежур кеше алып бара")
    cases.require_revision(incident, action.expected_detour_revision)
    if incident.status not in ACTIVE_STATUSES:
        raise herr(409, "Разбор уже закрыт", "Тикшереү ябылған инде", code="detour_case_closed")
    followup = session.get(DetourReviewFollowup, incident_id, populate_existing=True)
    if followup is None:
        followup = DetourReviewFollowup(incident_id=incident_id)
    responsible = _active_admin(session, followup.responsible_id, incident)
    if isinstance(action, Claim):
        if responsible == actor_id:
            return incident, False
        if responsible is not None:
            raise herr(409, "У разбора уже есть ответственный", "Тикшереү өсөн яуаплы кеше бар инде",
                       code="detour_duty_already_assigned")
        followup.responsible_id, followup.accepted_at = actor_id, utcnow()
        _clear_offer(followup)
    elif isinstance(action, AcceptHandoff):
        if responsible is None or followup.handoff_to_id != actor_id:
            raise herr(409, "Предложение передачи недоступно", "Тапшырыу тәҡдиме юҡ",
                       code="detour_handoff_unavailable")
        followup.responsible_id, followup.accepted_at = actor_id, utcnow()
        _clear_offer(followup)
    else:
        if responsible != actor_id:
            raise herr(403, "Изменить сопровождение может ответственный",
                       "Оҙатыуҙы яуаплы кеше үҙгәртә ала", code="detour_duty_not_responsible")
        if isinstance(action, Schedule):
            if not _stage_delay(session, incident, followup, action):
                return incident, False
        else:
            if action.reserve_id == actor_id or not _eligible(users.get(action.reserve_id), incident):
                raise herr(422, "Выбери другого дежурного вне поездки",
                           "Сәфәрҙә ҡатнашмаған башҡа дежур кешене һайла", code="detour_reserve_ineligible")
            if followup.handoff_to_id == action.reserve_id:
                return incident, False
            followup.handoff_to_id, followup.handoff_offered_at = action.reserve_id, utcnow()
    cases.advance(incident, incident.status)
    session.add(followup)
    session.commit()
    return incident, True
