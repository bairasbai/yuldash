"""Спор о конкретной посадке. Дело и заказ меняются одной транзакцией."""

from datetime import datetime, timedelta

from sqlmodel import Session, select, update

from .errors import herr
from .logs import admin_action
from .models import (
    CommissionDebt, Incident, InstantOrder, InstantOrderStatus as S, LedgerEntry, Payment, User, UserRole,
)
from .timeutil import utcnow


INCIDENT_TYPE = "taxi_boarding_dispute"
RESTORE = "taxi_boarding_restore"
KEEP = "taxi_boarding_keep"
VOID = "taxi_boarding_no_trip"
# Как у Android-трека: смещение меньше 10 м на стоянке считаем шумом GPS.
MIN_BOARDING_MOVEMENT_KM = 0.01


def _changed():
    return herr(409, "Посадка изменилась. Обнови заказ.", "Ултырыу үҙгәрҙе. Заказды яңырт.",
                code="boarding_revision_changed")


def guard_order(order: InstantOrder, expected_revision: int | None = None, *, require_revision: bool = False) -> None:
    if order.boarding_dispute_id is not None:
        raise herr(409, "Поддержка проверяет посадку.", "Ярҙам хеҙмәте ултырыуҙы тикшерә.",
                   code="boarding_dispute_open")
    # Старые клиенты без версии безопасны до первого спора по заказу.
    if expected_revision is None:
        if require_revision and order.boarding_revision:
            raise _changed()
    elif type(expected_revision) is not int or expected_revision != order.boarding_revision:
        raise _changed()


def motion_detected(order: InstantOrder) -> bool:
    """След или остановка в пути исключают откат. Пустой след не доказывает отсутствие движения."""
    return (float(order.driven_km or 0) >= MIN_BOARDING_MOVEMENT_KM
            or order.stop_started_at is not None or order.stop_revision != 0)


def _lock_order(session: Session, order_id: int, *, moderator_id: int | None = None) -> InstantOrder:
    if session.get_bind().dialect.name == "sqlite":
        # SQLite игнорирует FOR UPDATE. Сначала занимаем запись, затем читаем свежие данные.
        session.execute(update(InstantOrder).where(InstantOrder.id == order_id)
                        .values(boarding_revision=InstantOrder.boarding_revision))
    if moderator_id is not None:
        session.get(User, moderator_id, with_for_update=True, populate_existing=True)
    order = session.get(InstantOrder, order_id, with_for_update=True, populate_existing=True)
    if order is None:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    return order


def _require_unsettled(session: Session, order: InstantOrder) -> None:
    if order.status != S.onboard or order.onboard_at is None or order.driver_id is None:
        raise _changed()
    if (order.paid or order.done_at is not None or order.price_final is not None or any(
        session.exec(select(table.id).where(table.order_id == order.id).limit(1)).first() is not None
        for table in (Payment, CommissionDebt, LedgerEntry)
    )):
        raise herr(409, "Расчёт требует отдельного разбора.", "Иҫәпләшеүҙе айырым тикшерергә кәрәк.",
                   code="boarding_settlement_review")


def _advance(session: Session, order: InstantOrder, dispute_id: int | None, **changes) -> None:
    result = session.execute(update(InstantOrder).where(
        InstantOrder.id == order.id, InstantOrder.status == S.onboard,
        InstantOrder.driver_id == order.driver_id, InstantOrder.passenger_id == order.passenger_id,
        InstantOrder.accepted_at == order.accepted_at, InstantOrder.reassigns == order.reassigns,
        InstantOrder.onboard_at == order.onboard_at, InstantOrder.boarding_dispute_id == order.boarding_dispute_id,
        InstantOrder.boarding_revision == order.boarding_revision,
    ).values(boarding_dispute_id=dispute_id, boarding_revision=order.boarding_revision + 1, **changes)
     .execution_options(synchronize_session=False))
    if result.rowcount != 1:
        session.rollback()
        raise _changed()


def _assignment(order: InstantOrder) -> dict:
    return {
        "accepted_at": order.accepted_at.isoformat() if order.accepted_at else None,
        "reassigns": order.reassigns,
        "onboard_at": order.onboard_at.isoformat(),
    }


def _check_case(order: InstantOrder, case: Incident | None) -> None:
    if (case is None or case.type != INCIDENT_TYPE or case.order_id != order.id
            or case.id != order.boarding_dispute_id or case.status != "under_review"
            or case.taxi_boarding_revision != order.boarding_revision
            or {case.reporter_id, case.respondent_id} != {order.driver_id, order.passenger_id}
            or (case.taxi_boarding_snapshot or {}).get("assignment") != _assignment(order)):
        raise _changed()


def pricing_pause(session: Session, order: InstantOrder, now: datetime) -> timedelta:
    if not order.boarding_reviewed:
        return timedelta()
    if order.onboard_at is None:
        raise _changed()
    cases = session.exec(select(Incident).where(
        Incident.order_id == order.id,
        Incident.type == INCIDENT_TYPE,
        Incident.status == "resolved",
        Incident.resolution == KEEP,
        Incident.taxi_boarding_revision == order.boarding_revision - 1,
    ).limit(2)).all()
    if len(cases) != 1:
        raise _changed()
    case = cases[0]
    snapshot = case.taxi_boarding_snapshot
    if (not isinstance(snapshot, dict)
            or snapshot.get("assignment") != _assignment(order)
            or snapshot.get("result_revision") != order.boarding_revision
            or case.resolved_at is None
            or not order.onboard_at <= case.created_at <= case.resolved_at <= now):
        raise _changed()
    return case.resolved_at - case.created_at


def open_dispute(session: Session, order_id: int, actor_user_id: int, expected_revision: int,
                 description: str = "") -> InstantOrder:
    order = _lock_order(session, order_id)
    if actor_user_id is None or actor_user_id not in (order.passenger_id, order.driver_id):
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    _require_unsettled(session, order)
    if order.boarding_reviewed:
        raise _changed()
    description = (description or "").strip()
    if len(description) > 2000:
        raise herr(422, "Сократи описание.", "Аңлатманы ҡыҫҡарт.")
    if type(expected_revision) is not int:
        raise _changed()
    if order.boarding_dispute_id is not None:
        case = session.get(Incident, order.boarding_dispute_id, with_for_update=True, populate_existing=True)
        _check_case(order, case)
        # Два участника могли одновременно отправить команду с одной исходной версией.
        if not case.taxi_boarding_snapshot["source_revision"] <= expected_revision <= order.boarding_revision:
            raise _changed()
        if actor_user_id == case.respondent_id and description and not case.respondent_statement:
            case.respondent_statement = description
            case.responded_at = case.updated_at = utcnow()
            case.taxi_boarding_revision += 1
            _advance(session, order, case.id)
    else:
        guard_order(order, expected_revision)
        passenger = actor_user_id == order.passenger_id
        case = Incident(
            type=INCIDENT_TYPE, order_id=order.id, status="under_review",
            reporter_id=actor_user_id, reporter_role="passenger" if passenger else "driver",
            respondent_id=order.driver_id if passenger else order.passenger_id, description=description,
            taxi_boarding_revision=order.boarding_revision + 1,
            taxi_boarding_snapshot={
                "assignment": _assignment(order), "source_revision": order.boarding_revision,
                "arriving_at": order.arriving_at.isoformat() if order.arriving_at else None,
                "waiting_started_at": order.waiting_started_at.isoformat() if order.waiting_started_at else None,
                "waiting_fee_kop": order.waiting_fee_kop, "wait_elapsed_s": order.boarding_wait_elapsed_s,
                "motion_at_open": motion_detected(order),
            },
        )
        session.add(case)
        session.flush()
        _advance(session, order, case.id)
    session.commit()
    session.refresh(order)
    return order


def resolve_dispute(session: Session, incident_id: int, moderator: User, expected_revision: int,
                    resolution: str, note: str) -> Incident:
    """RESTORE — явное заключение поддержки об ошибке до движения, без автоматического решения по GPS."""
    actor_id, epoch = moderator.id, moderator.auth_epoch
    order_id = session.exec(select(Incident.order_id).where(
        Incident.id == incident_id, Incident.type == INCIDENT_TYPE)).first()
    if order_id is None:
        raise herr(404, "Обращение не найдено.", "Мөрәжәғәт табылманы.")
    # Порядок блокировок PostgreSQL: права модератора, заказ, дело.
    order = _lock_order(session, order_id, moderator_id=actor_id)
    actor = session.get(User, actor_id)
    case = session.get(Incident, incident_id, with_for_update=True, populate_existing=True)
    if case is None or case.type != INCIDENT_TYPE or case.order_id != order.id:
        raise _changed()
    if (actor is None or actor.role != UserRole.admin or actor.auth_epoch != epoch
            or actor_id in (case.reporter_id, case.respondent_id, order.driver_id, order.passenger_id)):
        raise herr(403, "Нужен другой администратор.", "Икенсе администратор кәрәк.")
    note = (note or "").strip()
    if resolution not in (RESTORE, KEEP, VOID) or not note or len(note) > 2000:
        raise herr(422, "Укажи решение и его основание.", "Ҡарарҙы һәм уның нигеҙен күрһәт.")
    if type(expected_revision) is not int or case.taxi_boarding_revision != expected_revision:
        raise _changed()
    if (case.status == "resolved" and case.resolved_by == actor_id
            and case.resolution == resolution and case.resolution_note == note):
        # Как и при первом решении, освобождаем заказ до внешнего возврата промокода.
        session.commit()
        session.refresh(case)
        return case
    _require_unsettled(session, order)
    _check_case(order, case)
    now = utcnow()
    changes = {}
    if resolution == RESTORE:
        if motion_detected(order) or case.taxi_boarding_snapshot["motion_at_open"]:
            raise herr(409, "Есть признаки движения. Проверь обстоятельства поездки.",
                       "Хәрәкәт билдәләре бар. Сәфәр шарттарын тикшер.", code="boarding_motion_detected")
        elapsed = order.boarding_wait_elapsed_s
        if order.waiting_started_at is not None:
            elapsed += max(0, int((order.onboard_at - order.waiting_started_at).total_seconds()))
        # Старую сумму сохраняем. Следующий интервал начнётся только с нового подтверждения подачи.
        changes.update(status=S.arriving, arriving_at=now, onboard_at=None, waiting_started_at=None,
                       boarding_wait_elapsed_s=elapsed, stop_started_at=None)
    elif resolution == VOID:
        # Движение машины не доказывает присутствие пассажира. История осталась в снимке дела.
        changes.update(status=S.cancelled, cancelled_at=now, cancel_by="support",
                       cancel_reason="boarding_dispute_no_trip", onboard_at=None,
                       waiting_started_at=None, stop_started_at=None, boarding_wait_elapsed_s=0,
                       waiting_fee_kop=0, cancel_fee_kop=0, no_show=False,
                       pending_to_lat=None, pending_to_lng=None, pending_to_text="",
                       pending_price=None, pending_asked_at=None, pending_reason="")
    else:
        changes["boarding_reviewed"] = True
        if order.stop_started_at is not None:
            # Остановка продолжается, но часы спора не входят в платное ожидание.
            overlap_start = max(order.stop_started_at, case.created_at)
            if now > overlap_start:
                changes["stop_started_at"] = order.stop_started_at + (now - overlap_start)
    _advance(session, order, None, **changes)
    case.taxi_boarding_snapshot = {
        **case.taxi_boarding_snapshot, "motion_at_decision": motion_detected(order),
        "result_revision": expected_revision + 1,
    }
    case.status, case.resolution, case.resolution_note = "resolved", resolution, note
    case.fault, case.resolved_by = "none", actor_id
    case.resolved_at = case.updated_at = now
    session.commit()
    admin_action(actor_id, "incident.resolve", incident_id=incident_id, order_id=order_id,
                 resolution=resolution, revision=expected_revision)
    session.refresh(case)
    return case
