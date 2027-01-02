"""Версии участников о расчёте за завершённое такси. Финансовых операций здесь нет."""

from sqlmodel import Session, select, update

from .antifraud import moderate_open_text
from .config import settings
from .errors import herr
from .logs import admin_action
from .models import Incident, InstantOrder, InstantOrderStatus, User, UserRole
from .safety_logic import incidents_last_hour
from .services import send_recorded_notification, stage_notification
from .taxi_boarding_dispute import guard_order
from .timeutil import utcnow

# Отдельный путь, не добавлять в общие INCIDENT_TYPES (их использует и доставка).
INCIDENT_TYPE = "taxi_payment_dispute"


def _reserve_write(session: Session) -> None:
    if session.get_bind().dialect.name == "sqlite":
        # SQLite игнорирует FOR UPDATE. Занимаем запись до чтения, не изменяя строк.
        session.execute(update(Incident).where(Incident.id.is_(None)).values(status=Incident.status))


def _order(session: Session, order_id: int, actor_id: int, *, lock: bool = False) -> InstantOrder:
    order = session.get(InstantOrder, order_id, with_for_update=lock, populate_existing=True)
    if not order or actor_id not in (order.passenger_id, order.driver_id):
        raise herr(403, "Это не твоя поездка", "Был һинең сәфәрең түгел")
    guard_order(order)
    if order.status != InstantOrderStatus.done or not order.driver_id or order.driver_id == order.passenger_id:
        raise herr(409, "Нужна завершённая поездка с водителем.", "Водитель менән тамамланған сәфәр кәрәк.")
    return order


def _case(session: Session, order_id: int, *, lock: bool = False) -> Incident | None:
    query = select(Incident).where(Incident.order_id == order_id, Incident.type == INCIDENT_TYPE)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.exec(query).first()


def summary(session: Session, order_id: int, actor_id: int) -> dict:
    _order(session, order_id, actor_id)
    case = _case(session, order_id)
    if case and actor_id not in (case.reporter_id, case.respondent_id):
        raise herr(403, "Нет доступа к этому спору", "Был бәхәскә инеү юҡ")
    return {"id": case.id if case else None, "status": case.status if case else None}


def statement(session: Session, order_id: int, actor_id: int, other_id: int | None, text: str,
              *, reply_id: int | None = None) -> Incident:
    """Первый POST любой стороны и явный ответ сохраняют по одной версии на участника."""
    text = text.strip()
    if not text:
        raise herr(422, "Опиши, что случилось.", "Ни булғанын яҙ.")
    _reserve_write(session)
    # До создания дела обе стороны синхронизируются на заказе. Далее решение и ответ
    # всегда читают дело заново под одной блокировкой, в том числе после ожидания.
    order = _order(session, order_id, actor_id, lock=True)
    passenger = actor_id == order.passenger_id
    if other_id != (order.driver_id if passenger else order.passenger_id):
        raise herr(400, "Обвинённый не участвует в этой поездке", "Ғәйепләнеүсе был сәфәрҙә ҡатнашмай")
    case = _case(session, order_id, lock=True)
    if reply_id is not None and (not case or case.id != reply_id or case.respondent_id != actor_id):
        raise herr(403, "Объясниться может только вторая сторона", "Аңлатманы тик икенсе яҡ бирә ала")
    if case:
        if {actor_id, other_id} != {case.reporter_id, case.respondent_id}:
            raise herr(403, "Нет доступа к этому спору", "Был бәхәскә инеү юҡ")
        reporter = case.reporter_id == actor_id
        if text == (case.description if reporter else case.respondent_statement):
            return case
        if reporter or case.responded_at or case.respondent_statement or case.status not in (
            "awaiting_response", "under_review",
        ):
            raise herr(409, "Новый текст не сохранён. Открой разбор и проверь ответ.",
                       "Яңы текст һаҡланманы. Тикшереүҙе ас та яуапты тикшер.",
                       code="taxi_payment_dispute_changed")
        case.respondent_statement = text
        case.updated_at = case.responded_at = utcnow()
        case.status = "under_review"
        message = ("Ответ по спору", "Бәхәс буйынса яуап",
                   "Вторая сторона описала свою версию.", "Икенсе яҡ үҙ версияһын яҙҙы.")
        place = "incident_reply"
    else:
        if incidents_last_hour(session, actor_id) >= settings.safety_incidents_per_hour:
            raise herr(429, "Слишком много обращений за час. Попробуй позже.",
                       "Бер сәғәттә мөрәжәғәт артыҡ күп. Һуңыраҡ ҡабатла.")
        case = Incident(order_id=order_id, type=INCIDENT_TYPE, reporter_id=actor_id,
                        respondent_id=other_id, reporter_role="passenger" if passenger else "driver",
                        description=text, status="awaiting_response")
        session.add(case)
        session.flush()
        message = ("Открыт разбор", "Тикшереү асылды",
                   "По одной из поездок или доставок открыт спор. Опиши свою версию — это важно.",
                   "Сәфәрҙәрҙең йәки ебәреүҙәрҙең береһе буйынса бәхәс асылды. Үҙ версияңды яҙ — был мөһим.")
        place = "incident"
    notice = stage_notification(session, other_id, "safety", *message, ref_kind="incident", ref_id=case.id)
    session.commit()
    send_recorded_notification(session, notice)
    moderate_open_text(text, actor_id, place=place, ref_id=case.id, session=session)
    return case


def resolve(session: Session, case_id: int, moderator: User, resolution: str, fault: str, note: str) -> Incident:
    actor_id, epoch = moderator.id, moderator.auth_epoch
    _reserve_write(session)
    actor = session.get(User, actor_id, with_for_update=True, populate_existing=True)
    case = session.get(Incident, case_id, with_for_update=True, populate_existing=True)
    if not case or case.type != INCIDENT_TYPE:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    if (not actor or actor.role != UserRole.admin or actor.auth_epoch != epoch
            or actor_id in (case.reporter_id, case.respondent_id)):
        raise herr(403, "Нет доступа к этому спору", "Был бәхәскә инеү юҡ")
    note = note.strip()
    if not note:
        raise herr(422, "Объясни решение", "Ҡарарҙы аңлат")
    if case.status == "resolved" and (case.resolved_by, case.resolution, case.fault, case.resolution_note) == (
            actor_id, resolution, fault, note):
        return case
    if case.status not in ("awaiting_response", "under_review"):
        raise herr(409, "Спор уже решён", "Бәхәс хәл ителгән инде")
    case.status, case.resolved_by = "resolved", actor_id
    case.resolution, case.fault, case.resolution_note = resolution, fault, note
    case.updated_at = case.resolved_at = utcnow()
    notices = [
        stage_notification(session, uid, "safety", "Решение по спору", "Бәхәс буйынса ҡарар",
                           "Открой разбор, чтобы прочитать ответ.", "Яуапты уҡыр өсөн тикшереүҙе ас.",
                           ref_kind="incident", ref_id=case_id)
        for uid in (case.reporter_id, case.respondent_id) if uid is not None
    ]
    session.commit()
    admin_action(actor_id, "incident.resolve", incident_id=case_id, resolution=resolution, fault=fault)
    for notice in notices:
        send_recorded_notification(session, notice)
    return case
