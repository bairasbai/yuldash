"""Система «Справедливость»: инциденты (двусторонние споры по поездкам), standing, политика.

Обе стороны слышимы (due process): заявитель описывает → обвинённый объясняется → админ решает
соразмерно по лестнице и объясняет обеим. Дополняет анонимные жалобы (Report), не заменяет.
Приватность: телефон второй стороны участникам НЕ отдаём — только админу в /admin/incidents.
Фото-доказательства: /upload/evidence → URL в evidence_urls (заявитель) / respondent_evidence_urls
(обвинённый); файлы приватны, выдача — /secure/evidence/{name} только сторонам спора и админу.
"""
import os
from datetime import datetime
from typing import Annotated, List, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException
from pydantic import BaseModel, Field, model_serializer, model_validator
from sqlalchemy import or_
from sqlmodel import Session, select, update

from .. import ride_control_call, ride_reschedule, ride_seats, rideshare_detour_cases, rideshare_disruption, rideshare_overbooking
from .. import rideshare_child_restraint, rideshare_detour_duty, rideshare_detour_owner_response, trip_wake
from .. import promo_ride, taxi_boarding_dispute, taxi_payment_dispute
from ..config import settings
from ..db import get_session
from ..logs import admin_action
from ..errors import herr
from ..antifraud import moderate_open_text, moderate_text, record_open_text_flag
from ..models import Booking, BookingStatus, Incident, InstantOrder, ParcelDelivery, Ride, RideStatus, User, UserRole
from ..private_images import private_image_response
from ..safety_logic import (
    INCIDENT_TYPES, SEVERE_TYPES, active_incidents_count, apply_incident_resolution,
    clamp, completed_trips_for, csv_from_urls, ensure_active, guard_own_evidence,
    incidents_last_hour, is_suspended,
    refresh_standing, reliability_for, urls_from_csv,
)
from ..security import current_user, require_telegram_admin
from ..services import (EVIDENCE_DIR, booking_and_ride_for_user, lock_booking_and_ride_for_user,
                        notify_admin_telegram, push_notification, send_recorded_notification,
                        stage_notification, user_rating)
from ..storage import get_storage
from ..timeutil import utcnow
from ..workday import local_now

router = APIRouter(tags=["incidents"])


# ----------------------------- Схемы -----------------------------
class IncidentIn(BaseModel):
    respondent_id: int
    type: str
    description: str = Field("", max_length=2000)
    booking_id: Optional[int] = None
    # Такси-заказ как контекст спора. `create_incident` умел это с прошлого раунда, но публичная
    # ручка поля не принимала — и пожаловаться на поездку в такси было технически НЕЛЬЗЯ
    # (единственный контекст = бронь попутки). Та же дыра, что была у посылок (аудит 2026-07-26).
    order_id: Optional[int] = None
    evidence_urls: Optional[List[str]] = Field(None, max_length=10)   # свои /secure/evidence-URL

    detour: Optional[rideshare_detour_cases.DetourReference] = None

    @model_validator(mode="before")
    @classmethod
    def payment_context(cls, data):
        if isinstance(data, dict) and data.get("type") == taxi_payment_dispute.INCIDENT_TYPE:
            # Остальные типы по-прежнему допускают лишние поля старых клиентов.
            if any(key not in cls.model_fields and value is not None for key, value in data.items()):
                raise herr(422, "Проверь данные обращения.", "Мөрәжәғәт мәғлүмәттәрен тикшер.")
        return data


class RespondIn(BaseModel):
    expected_detour_revision: Optional[int] = Field(None, ge=0)
    expected_child_restraint_revision: Optional[int] = Field(None, ge=0, strict=True)
    statement: str = Field("", max_length=2000)
    evidence_urls: Optional[List[str]] = Field(None, max_length=10)   # право на защиту — тоже с фото


class AppealIn(BaseModel):
    expected_detour_revision: Optional[int] = Field(None, ge=0)
    text: str = Field("", max_length=2000)


class ResolveIn(BaseModel):
    resolution: str = Field("", max_length=40)   # dismissed/warning/strike/suspend/ban/mutual_resolved
    fault: str = Field("", max_length=20)         # none/reporter/respondent/both/unclear
    note: str = Field("", max_length=2000)
    # Потолок 1 млн ₽ и не-отрицательно: политика денег-в-копейках (int4-границы, опечатки админа).
    compensation_kop: int = Field(0, ge=0, le=100_000_000)
    strike: bool = False
    suspend_days: Optional[int] = Field(None, ge=1, le=3650)
    exclude_rating: bool = False
    shield: bool = False
    expected_control_call_review_revision: Optional[int] = Field(None, ge=0, strict=True)
    expected_child_restraint_revision: Optional[int] = Field(None, ge=0, strict=True)
    expected_disruption_revision: Optional[int] = Field(None, ge=0)
    expected_detour_revision: Optional[int] = Field(None, ge=0)
    expected_boarding_revision: Optional[int] = Field(None, ge=0, strict=True)


class IncidentOut(BaseModel):
    id: int
    booking_id: Optional[int]
    type: str
    severe: bool
    status: str
    reporter_role: str
    description: str
    respondent_statement: str
    responded_at: Optional[datetime]
    resolution: str
    fault: str
    resolution_note: str
    compensation_kop: int
    appeal_text: str
    appeal_status: str
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime]
    my_role: str                 # reporter / respondent / admin
    other_name: str              # имя второй стороны (без телефона — приватность)
    evidence_urls: List[str] = []                # фото заявителя (/secure/evidence, видят стороны+админ)
    respondent_evidence_urls: List[str] = []     # фото обвинённого
    booking_route: Optional[str] = None
    child_restraint_revision: Optional[int] = None

    detour_context: Optional[rideshare_detour_cases.DetourEvidence] = None
    detour_revision: Optional[int] = None
    detour_owner_answer: Optional[rideshare_detour_owner_response.CaseAnswer] = None
    detour_owner_answer_target: Optional[rideshare_detour_owner_response.AnswerTarget] = None
    detour_followup: Optional[rideshare_detour_duty.Followup] = None

    @model_serializer(mode="wrap")
    def _serialize(self, serialize):
        result = serialize(self)
        if self.child_restraint_revision is None:
            result.pop("child_restraint_revision", None)
        if self.detour_owner_answer is None:
            result.pop("detour_owner_answer", None)
        if self.detour_owner_answer_target is None:
            result.pop("detour_owner_answer_target", None)
        if self.detour_context is None:
            result.pop("detour_context", None)
            result.pop("detour_revision", None)
            result.pop("detour_followup", None)
        return result


class AdminIncidentOut(BaseModel):
    id: int
    booking_id: Optional[int]
    type: str
    severe: bool
    status: str
    reporter_role: str
    # None = сторона удалила аккаунт: спор обезличен, но жив (см. account.py, 3.7-bis).
    reporter_id: Optional[int]
    reporter_name: str
    reporter_phone: str
    respondent_id: Optional[int]
    respondent_name: str
    respondent_phone: str
    description: str
    respondent_statement: str
    responded_at: Optional[datetime]
    resolution: str
    fault: str
    resolution_note: str
    compensation_kop: int
    appeal_text: str
    appeal_status: str
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime]
    evidence_urls: List[str] = []
    respondent_evidence_urls: List[str] = []
    booking_route: Optional[str] = None
    control_call_review_revision: Optional[int] = None
    taxi_boarding_revision: Optional[int] = None
    taxi_boarding_motion_detected: Optional[bool] = None
    child_restraint_revision: Optional[int] = None
    disruption_revision: Optional[int] = None
    disruption_at: Optional[datetime] = None
    disruption_pickup_at: Optional[datetime] = None
    detour_context: Optional[rideshare_detour_cases.DetourEvidence] = None
    detour_revision: Optional[int] = None
    detour_owner_answer: Optional[rideshare_detour_owner_response.CaseAnswer] = None
    detour_followup: Optional[rideshare_detour_duty.Followup] = None
    detour_followup_admin: Optional[rideshare_detour_duty.AdminFollowup] = None

    @model_serializer(mode="wrap")
    def _serialize(self, serialize):
        result = serialize(self)
        if self.child_restraint_revision is None:
            result.pop("child_restraint_revision", None)
        return result


# ----------------------------- Хелперы -----------------------------
def _lock_child_restraint_case(session: Session, inc: Incident) -> Incident:
    if inc.type != rideshare_child_restraint.INCIDENT_TYPE:
        return inc
    # SQLite игнорирует FOR UPDATE: пустой UPDATE захватывает write lock.
    # Не позволяем identity map или autoflush вернуть устаревший статус дела.
    with session.no_autoflush:
        if session.get_bind().dialect.name == "sqlite":
            session.execute(update(Incident).where(Incident.id == inc.id)
                            .values(status=Incident.status)
                            .execution_options(synchronize_session=False))
        locked = session.exec(
            select(Incident).where(Incident.id == inc.id).with_for_update()
            .execution_options(populate_existing=True)
        ).first()
    if locked is None:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    return locked


def _route_for(session: Session, booking_id: Optional[int]) -> Optional[str]:
    if not booking_id:
        return None
    b = session.get(Booking, booking_id)
    if not b:
        return None
    r = session.get(Ride, b.ride_id)
    return f"{r.from_city}→{r.to_city}" if r else None


def _context_route(session: Session, inc: Incident) -> Optional[str]:
    """Человеческая подпись спора: маршрут поездки, доставки или такси-заказа — что заполнено."""
    if inc.disruption_route:
        return inc.disruption_route
    if inc.booking_id:
        return _route_for(session, inc.booking_id)
    if inc.parcel_id:
        p = session.get(ParcelDelivery, inc.parcel_id)
        return f"📦 {p.from_city}→{p.to_city}" if p else None
    if inc.order_id:
        o = session.get(InstantOrder, inc.order_id)
        return f"🚕 {o.from_text or '?'}→{o.to_text or '?'}" if o else None
    return None


def _name(u: Optional[User]) -> str:
    return (u.name if u and u.name else "Пользователь")


# Сторона спора удалила аккаунт (её ссылка обезличена) — так и подписываем, чтобы админ
# не искал «Пользователя», которого больше нет.
# Одной строкой намеренно: это ПОДПИСЬ СТОРОНЫ в карточке спора, а не сообщение.
# Её читает и админ, и обе стороны разбора, язык которых мы тут не знаем;
# разложить её по языкам можно будет, когда карточка станет двуязычной целиком.
_GONE_NAME = "Удалённый аккаунт · Юйылған аккаунт"


def _party_name(session: Session, uid: Optional[int]) -> str:
    if uid is None:
        return _GONE_NAME
    return _name(session.get(User, uid))


def _public_reporter_role(inc: Incident) -> str:
    if rideshare_detour_cases.opened_on_completion(inc):
        return rideshare_detour_cases.AUTOMATIC_REPORTER_ROLE
    return inc.reporter_role


def _incident_out(session: Session, inc: Incident, viewer: User) -> IncidentOut:
    reporter_role = _public_reporter_role(inc)
    if viewer.id == inc.reporter_id:
        my_role, other_id = "reporter", inc.respondent_id
    elif viewer.id == inc.respondent_id:
        my_role, other_id = "respondent", inc.reporter_id
    else:
        my_role, other_id = "admin", inc.respondent_id
    return IncidentOut(
        id=inc.id, booking_id=inc.booking_id, type=inc.type,
        severe=inc.type in SEVERE_TYPES or rideshare_detour_cases.severe(inc),
        status=inc.status, reporter_role=reporter_role, description=inc.description,
        respondent_statement=inc.respondent_statement, responded_at=inc.responded_at,
        resolution=inc.resolution, fault=inc.fault, resolution_note=inc.resolution_note,
        compensation_kop=inc.compensation_kop, appeal_text=inc.appeal_text, appeal_status=inc.appeal_status,
        created_at=inc.created_at, updated_at=inc.updated_at, resolved_at=inc.resolved_at,
        # other_id может быть None: вторая сторона удалила аккаунт (спор обезличен, но жив).
        my_role=my_role, other_name="" if reporter_role == "system" and other_id is None else _party_name(session, other_id),
        evidence_urls=urls_from_csv(inc.evidence_urls),
        respondent_evidence_urls=urls_from_csv(inc.respondent_evidence_urls),
        booking_route=_context_route(session, inc),
        child_restraint_revision=(inc.child_restraint_revision if inc.type == rideshare_child_restraint.INCIDENT_TYPE else None),
        **_detour_fields(session, inc, viewer.id),
    )


def _detour_fields(
    session: Session, inc: Incident, viewer_id: int | None = None, *, admin_id: int | None = None,
) -> dict:
    if inc.type != rideshare_detour_cases.INCIDENT_TYPE:
        return {}
    context = rideshare_detour_cases.public_context(inc)
    fields = {"detour_context": context, "detour_revision": inc.detour_revision,
              **rideshare_detour_duty.fields(session, inc, admin_id)}
    answer = rideshare_detour_owner_response.case_answer(session, inc)
    if answer is not None:
        fields["detour_owner_answer"] = answer
    if viewer_id is not None and viewer_id == inc.reporter_id and inc.booking_id is not None:
        booking = session.get(Booking, inc.booking_id)
        ride = session.get(Ride, booking.ride_id) if booking is not None else None
        if booking is not None and booking.passenger_id == viewer_id and ride is not None:
            fields["detour_owner_answer_target"] = rideshare_detour_owner_response.target(
                session, booking, ride, context.kind, inc,
            )
    return fields


def create_incident(
    session: Session, *, reporter: User, respondent_id: int, type: str,
    description: str = "", booking_id: Optional[int] = None, reporter_role: str = "",
    background: Optional[BackgroundTasks] = None, rate_limit: bool = True,
    evidence_urls: Optional[List[str]] = None,
    parcel_id: Optional[int] = None, order_id: Optional[int] = None,
) -> Incident:
    """Создать инцидент со всеми проверками/побочками. Общая точка для /incidents, спора по
    доставке (parcels.py) и будущих авто-детектов.

    Контекст спора — ровно один из трёх: booking_id (попутка), order_id (такси-заказ),
    parcel_id (доставка). Раньше поддерживалась только попутка, поэтому заведённые типы
    parcel_damage/parcel_lost были недостижимы: код требовал booking_id и отвечал 400 (аудит 2026-07-26)."""
    if respondent_id == reporter.id:
        raise herr(400, "Нельзя пожаловаться на себя", "Үҙеңә ялыу яҙып булмай")
    # Приложить можно только СВОИ фото. Проверка стоит здесь, в общей точке: её зовут и
    # /incidents, и спор по доставке (parcels.py), и будущие авто-детекты — правило одно на всех.
    guard_own_evidence(evidence_urls, reporter.id)
    # Разбор отсутствия кресла создаёт команда отмены после проверки прибытия.
    if type not in INCIDENT_TYPES or type == rideshare_child_restraint.INCIDENT_TYPE:
        raise herr(400, "Неизвестный тип инцидента", "Билдәһеҙ хәл төрө")
    if type == rideshare_overbooking.INCIDENT_TYPE and (
        booking_id is None or order_id is not None or parcel_id is not None or not description.strip()
    ):
        raise herr(400, "Выбери подтверждённую бронь Попутки и опиши, что случилось.",
                   "Попуткалағы раҫланған бронде һайла ла, ни булғанын яҙ.")
    if not session.get(User, respondent_id):
        # Тот же текст, что у прочих 400 ниже: различимая 404 давала бы перебор живых user_id.
        raise herr(400, "Не удалось создать обращение — проверь данные", "Мөрәжәғәт булдырып булманы — мәғлүмәтте тикшер")
    if rate_limit and incidents_last_hour(session, reporter.id) >= settings.safety_incidents_per_hour:
        raise herr(429, "Слишком много обращений за час. Попробуй позже.", "Бер сәғәттә мөрәжәғәт артыҡ күп. Һуңыраҡ ҡабатла.")
    # Анти-харассмент: обычная жалоба привязывается к ОБЩЕЙ сущности (поездка/заказ/доставка) —
    # иначе можно завалить инцидентами любого, с кем не пересекался. Только SEVERE допускается
    # без привязки (важен сигнал). Участие сторон в заказе/доставке проверяет вызывающий роутер
    # (там уже есть доступ к объекту и его правилам приватности).
    has_context = booking_id is not None or parcel_id is not None or order_id is not None
    if not has_context and type not in SEVERE_TYPES:
        raise herr(400, "Жалоба привязывается к совместной поездке или доставке — выбери, о какой речь", "Ялыу бергә барған сәфәргә йәки илтеүгә бәйләнә — ҡайһыһы тураһында икәнен һайла")
    if booking_id is not None:
        booking, ride = booking_and_ride_for_user(session, booking_id, reporter)  # 403/404 если не участник
        if not reporter_role:
            reporter_role = "driver" if ride.driver_id == reporter.id else "passenger"
        if respondent_id not in (ride.driver_id, booking.passenger_id):
            raise herr(400, "Обвинённый не участвует в этой поездке", "Ғәйепләнеүсе был сәфәрҙә ҡатнашмай")
        if type == rideshare_overbooking.INCIDENT_TYPE:
            rideshare_overbooking.require_booked_passenger(booking, ride, reporter.id, respondent_id)
            # Повторы одного пассажира на PostgreSQL проверяются под одним замком брони.
            session.exec(select(Booking.id).where(Booking.id == booking_id).with_for_update()).first()

    # Повторное нажатие — то же самое обращение, а не новое (аудит 2026-08-08, волна 135).
    #
    # В деревне связь рвётся посреди отправки: человек жмёт «Пожаловаться», ответа не видит,
    # жмёт ещё раз. Раньше каждое нажатие заводило ОТДЕЛЬНОЕ дело: админ разбирал три
    # одинаковых обращения, а счётчик подтверждённых жалоб считал их как три разных случая —
    # то есть водитель мог получить паузу за одну ситуацию, просто потому что у пассажира
    # плохо ловило.
    #
    # Пока прежнее обращение ещё не разобрано, отдаём его же. Это не мешает пожаловаться
    # СНОВА, когда первое дело закрыто: новая ситуация — новое дело.
    открытое = session.exec(select(Incident).where(
        Incident.reporter_id == reporter.id,
        Incident.respondent_id == respondent_id,
        Incident.type == type,
        Incident.booking_id == booking_id,
        Incident.parcel_id == parcel_id,
        Incident.order_id == order_id,
        Incident.status.in_(("open", "awaiting_response", "under_review")),
    ).limit(1)).first()
    if открытое:
        return открытое

    severe = type in SEVERE_TYPES
    inc = Incident(
        booking_id=booking_id, parcel_id=parcel_id, order_id=order_id,
        reporter_id=reporter.id, respondent_id=respondent_id,
        type=type, reporter_role=reporter_role, description=clamp(description, 2000),
        evidence_urls=csv_from_urls(evidence_urls),   # владение проверено guard_own_evidence выше
        # severe → сразу на разбор человеком; иначе ждём объяснения обвинённого.
        status="under_review" if severe else "awaiting_response",
    )
    session.add(inc)
    session.commit()
    session.refresh(inc)
    # Текст спора читает вторая сторона — это такое же открытое поле, как отзыв, и оно
    # не проверялось. Спор и так место напряжённое; мат в нём мешает разобраться по сути.
    moderate_open_text(inc.description, reporter.id, place="incident", ref_id=inc.id, session=session)

    # Пуш обвинённому: приглашение объясниться (право на защиту). Исключение — SEVERE без общей
    # поездки: связь сторон не доказана, сначала жалобу видит человек (админ). Иначе это канал
    # харассмента: пуш «открыт спор» любому произвольному user_id, до 240/сутки с одного аккаунта.
    if not (severe and not has_context):
        # Именно push_notification, а не голый пуш: право на защиту не должно зависеть от того,
        # дошёл ли пуш. Телефон был выключен — человек молчит «сам», и разбор уходит к админу
        # без его версии (аудит 2026-08-08, волна 19). Запись в Центре уведомлений остаётся
        # и ведёт прямо в карточку разбора.
        push_notification(
            session, respondent_id, "safety",
            "Открыт разбор", "Тикшереү асылды",
            "По одной из поездок или доставок открыт спор. Опиши свою версию — это важно.",
            "Сәфәрҙәрҙең йәки ебәреүҙәрҙең береһе буйынса бәхәс асылды. Үҙ версияңды яҙ — был мөһим.",
            ref_kind="incident", ref_id=inc.id,
        )
    if severe:
        reporter_u = session.get(User, reporter.id)
        respondent_u = session.get(User, respondent_id)
        msg = (
            f"🛡️ SEVERE-инцидент (Юлдаш)\nТип: {type}\n"
            f"Заявитель: {_name(reporter_u)} ({reporter_u.phone if reporter_u else '—'})\n"
            f"Обвинён: {_name(respondent_u)} ({respondent_u.phone if respondent_u else '—'})\n"
            f"Поездка: {_route_for(session, booking_id) or '—'}\n"
            f"Суть: {clamp(description, 300) or '—'}"
        )
        if background is not None:
            background.add_task(notify_admin_telegram, msg)
        else:
            notify_admin_telegram(msg)
    return inc


def _add_detour_owner_statement(session: Session, incident: Incident, body: IncidentIn, owner_id: int) -> None:
    description = clamp(body.description, 2000)
    if not description and not body.evidence_urls:
        return
    if not description:
        raise herr(422, "Расскажи, что случилось", "Ни булғанын һөйлә")
    evidence = incident.evidence_urls
    if body.evidence_urls is not None:
        guard_own_evidence(body.evidence_urls, owner_id, already=evidence)
        evidence = csv_from_urls(body.evidence_urls)
    if description == incident.description and evidence == incident.evidence_urls:
        return
    if incident.status != "under_review":
        raise herr(409, "По разбору уже принято решение", "Тикшереү буйынса ҡарар ҡабул ителгән инде")
    if incident.description:
        # This request can be retried without a revision, so it must not replace an earlier statement.
        raise herr(409, "Пояснение уже сохранено. Открой обращение.",
                   "Аңлатма һаҡланған инде. Мөрәжәғәтте ас.", code="detour_case_owner_statement_saved")

    incident.description = description
    incident.evidence_urls = evidence
    rideshare_detour_cases.advance(incident, "under_review")
    session.add(incident)
    session.commit()
    record_open_text_flag(moderate_text(description), owner_id, place="incident", ref_id=incident.id, session=session)


def _file_detour_case(session: Session, body: IncidentIn, passenger: User) -> IncidentOut:
    if body.booking_id is None or body.detour is None or body.order_id is not None:
        raise herr(422, "Выбери бронь и согласованный заезд.", "Бронде һәм килешелгән өҫтәмә инеүҙе һайла.")
    _, ride = booking_and_ride_for_user(session, body.booking_id, passenger)
    ride_reschedule.lock_sqlite_ride(session, ride.id)
    booking, ride = lock_booking_and_ride_for_user(session, body.booking_id, passenger)
    if passenger.id != booking.passenger_id or body.respondent_id != ride.driver_id or passenger.id == ride.driver_id:
        raise herr(403, "Сообщить о заезде может пассажир этой брони.",
                   "Өҫтәмә инеү тураһында был брондең пассажиры хәбәр итә ала.")

    existing = rideshare_detour_cases.find_case(session, booking, body.detour)
    if existing is not None:
        can_add_statement = (rideshare_detour_cases.opened_on_completion(existing) or
                             rideshare_detour_owner_response.case_answer(session, existing) is not None)
        if can_add_statement:
            existing = rideshare_detour_cases.lock_case(session, existing.id)
        if existing.reporter_id != passenger.id or existing.respondent_id != ride.driver_id:
            raise herr(403, "Нет доступа к этому спору", "Был бәхәскә инеү юҡ")
        rideshare_detour_cases.require_same_proposal(existing, body.detour)
        if can_add_statement:
            _add_detour_owner_statement(session, existing, body, passenger.id)
        return _incident_out(session, existing, passenger)

    description = clamp(body.description, 2000)
    if not description:
        raise herr(422, "Расскажи, что случилось", "Ни булғанын һөйлә")
    if incidents_last_hour(session, passenger.id) >= settings.safety_incidents_per_hour:
        raise herr(429, "Слишком много обращений за час. Попробуй позже.",
                   "Бер сәғәттә мөрәжәғәт артыҡ күп. Һуңыраҡ ҡабатла.")
    guard_own_evidence(body.evidence_urls, passenger.id)
    context = rideshare_detour_cases.snapshot(booking, ride, body.detour, utcnow())
    inc = Incident(
        booking_id=booking.id, reporter_id=passenger.id, respondent_id=ride.driver_id,
        type=rideshare_detour_cases.INCIDENT_TYPE, reporter_role="passenger",
        description=description, evidence_urls=csv_from_urls(body.evidence_urls),
        status="under_review", detour_key=rideshare_detour_cases.case_key(booking, body.detour),
        detour_context_json=context,
    )
    session.add(inc)
    session.flush()
    rideshare_detour_cases.link_recorded_owner_responses(session, booking, body.detour, inc.id)
    notice = stage_notification(
        session, ride.driver_id, "safety", "Обращение по заезду", "Өҫтәмә инеү буйынса мөрәжәғәт",
        "Пассажир описал, что случилось. Расскажи свою версию.",
        "Пассажир ни булғанын яҙҙы. Үҙ яғыңдан һөйлә.",
        ref_kind="incident", ref_id=inc.id,
    )
    session.commit()
    record_open_text_flag(moderate_text(description), passenger.id, place="incident", ref_id=inc.id, session=session)
    send_recorded_notification(session, notice)
    return _incident_out(session, inc, passenger)


# ----------------------------- Инциденты: участники -----------------------------
@router.get("/instant/orders/{order_id}/payment-dispute")
def payment_dispute_summary(order_id: int, user: User = Depends(current_user),
                            session: Session = Depends(get_session)):
    return taxi_payment_dispute.summary(session, order_id, user.id)


def _require_payment_text_only(evidence_urls: Optional[List[str]]) -> None:
    if evidence_urls:
        raise herr(422, "Опиши расчёт без фото и банковских данных.",
                   "Түләүҙе фотоһыҙ һәм банк мәғлүмәттәренән тыш тасуирла.")


@router.post("/incidents", response_model=IncidentOut)
def file_incident(body: IncidentIn, background: BackgroundTasks,
                  user: User = Depends(current_user), session: Session = Depends(get_session)):
    # Пауза «Справедливости» закрывала разбор ЦЕЛИКОМ, и это оказалось перекосом (аудит
    # 2026-08-14, волна 63). Человека отстранили — а он в это время едет последнюю разрешённую
    # поездку (завершать её мы намеренно не мешаем), и водитель ведёт себя опасно. Сообщить
    # об этом он не мог: 403. При этом АНОНИМНАЯ жалоба (`/reports`) отстранённому была открыта
    # всегда — то есть «защита от мести» через этот канал и так не работала, а терялся именно
    # двусторонний разбор, где обе стороны слышимы и решает человек.
    #
    # Теперь пауза мешает только жалобе БЕЗ КОНТЕКСТА: пожаловаться «в воздух» на кого угодно
    # отстранённый не может (это и был бы канал мести), а про свою поездку, заказ или доставку —
    # может. Абьюз при этом закрыт тем же, чем и раньше: лимитом обращений в час, обязательной
    # привязкой к общей сущности и запретом жалобы на себя.
    if body.type == taxi_payment_dispute.INCIDENT_TYPE:
        if body.order_id is None or body.booking_id is not None or body.detour is not None:
            raise herr(422, "Проверь данные обращения.", "Мөрәжәғәт мәғлүмәттәрен тикшер.")
        _require_payment_text_only(body.evidence_urls)
        inc = taxi_payment_dispute.statement(session, body.order_id, user.id, body.respondent_id, body.description)
        return _incident_out(session, inc, user)
    if body.type == rideshare_detour_cases.INCIDENT_TYPE:
        return _file_detour_case(session, body, user)
    if body.type == taxi_boarding_dispute.INCIDENT_TYPE:
        raise herr(422, "Сообщи об ошибке на экране поездки.", "Хата тураһында сәфәр экранында хәбәр ит.")
    if body.detour is not None:
        raise herr(422, "Выбери обращение по согласованному заезду.", "Килешелгән өҫтәмә инеү буйынса мөрәжәғәтте һайла.")
    if body.booking_id is None and body.order_id is None:
        ensure_active(session, user.id)
    reporter_role = ""
    if body.order_id is not None:
        # Участие сторон в такси-заказе проверяем ЗДЕСЬ: create_incident этого не знает
        # (у него нет правил приватности заказа), а без проверки спор стал бы каналом
        # харассмента — можно было бы «привязаться» к чужой поездке.
        order = session.get(InstantOrder, body.order_id)
        if not order or user.id not in (order.passenger_id, order.driver_id):
            raise herr(403, "Это не твоя поездка", "Был һинең сәфәрең түгел")
        if body.respondent_id not in (order.passenger_id, order.driver_id):
            raise herr(400, "Обвинённый не участвует в этой поездке", "Ғәйепләнеүсе был сәфәрҙә ҡатнашмай")
        reporter_role = "driver" if order.driver_id == user.id else "passenger"
    inc = create_incident(
        session, reporter=user, respondent_id=body.respondent_id, type=body.type,
        description=body.description, booking_id=body.booking_id, order_id=body.order_id,
        reporter_role=reporter_role, background=background,
        evidence_urls=body.evidence_urls,
    )
    return _incident_out(session, inc, user)


@router.get("/incidents/mine", response_model=List[IncidentOut])
def my_incidents(user: User = Depends(current_user), session: Session = Depends(get_session)):
    rows = session.exec(
        select(Incident)
        .where(or_(Incident.reporter_id == user.id, Incident.respondent_id == user.id))
        .order_by(Incident.id.desc())
    ).all()
    return [_incident_out(session, inc, user) for inc in rows]


@router.get("/incidents/{incident_id}", response_model=IncidentOut)
def get_incident(incident_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    inc = session.get(Incident, incident_id)
    if not inc:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    if user.role != UserRole.admin and user.id not in (inc.reporter_id, inc.respondent_id):
        raise herr(403, "Нет доступа к этому спору", "Был бәхәскә инеү юҡ")
    return _incident_out(session, inc, user)


@router.post("/incidents/{incident_id}/respond", response_model=IncidentOut)
def respond_incident(incident_id: int, body: RespondIn,
                     user: User = Depends(current_user), session: Session = Depends(get_session)):
    inc = session.get(Incident, incident_id)
    if not inc:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    inc = _lock_child_restraint_case(session, inc)
    if user.id != inc.respondent_id:
        raise herr(403, "Объясниться может только вторая сторона", "Аңлатманы тик икенсе яҡ бирә ала")
    if inc.type == taxi_payment_dispute.INCIDENT_TYPE:
        _require_payment_text_only(body.evidence_urls)
        inc = taxi_payment_dispute.statement(session, inc.order_id, user.id, inc.reporter_id,
                                              body.statement, reply_id=incident_id)
        return _incident_out(session, inc, user)
    if inc.type == taxi_boarding_dispute.INCIDENT_TYPE:
        order = session.get(InstantOrder, inc.order_id) if inc.order_id is not None else None
        if order is None or order.boarding_dispute_id != inc.id:
            raise herr(409, "Спор уже закрыт", "Бәхәс ябылған инде")
        if body.evidence_urls:
            raise herr(422, "Фото передай через поддержку.", "Фотоны ярҙам хеҙмәте аша ебәр.")
        taxi_boarding_dispute.open_dispute(session, order.id, user.id, order.boarding_revision, body.statement)
        session.refresh(inc)
        return _incident_out(session, inc, user)
    if inc.type == ride_control_call.REVIEW:
        # SQLite игнорирует FOR UPDATE. Версию и ответ фиксируем одной транзакцией
        # только пока решение ещё не принято. Ошибка проверки откатывает обе записи.
        changed = session.execute(update(Incident).where(
            Incident.id == incident_id, Incident.respondent_id == user.id,
            Incident.status == "under_review",
        ).values(control_call_review_revision=Incident.control_call_review_revision + 1)).rowcount
        if not changed:
            raise herr(409, "Спор уже закрыт", "Бәхәс ябылған инде")
        session.refresh(inc)
    if inc.type == rideshare_detour_cases.INCIDENT_TYPE:
        return _respond_to_detour(session, incident_id, body, user)
    if inc.type == rideshare_disruption.INCIDENT_TYPE:
        return _respond_to_disruption(session, incident_id, body, user)
    if inc.status in ("resolved", "closed"):
        raise herr(409, "Спор уже закрыт", "Бәхәс ябылған инде")
    child_restraint = inc.type == rideshare_child_restraint.INCIDENT_TYPE
    if child_restraint and inc.status not in ("open", "awaiting_response", "under_review"):
        raise herr(409, "По разбору уже принято решение", "Тикшереү буйынса ҡарар ҡабул ителгән инде")
    statement = clamp(body.statement, 2000)
    evidence = inc.respondent_evidence_urls
    if body.evidence_urls is not None:   # право на защиту — с фото (только СВОИ)
        # Ранее приложенные файлы остаются своими даже без префикса владельца.
        guard_own_evidence(body.evidence_urls, user.id, already=evidence)
        evidence = csv_from_urls(body.evidence_urls)
    if child_restraint:
        repeated = (inc.responded_at is not None and statement == inc.respondent_statement
                    and evidence == inc.respondent_evidence_urls)
        expected = body.expected_child_restraint_revision
        if expected is not None and expected != inc.child_restraint_revision:
            if not repeated or expected + 1 != inc.child_restraint_revision:
                raise herr(409, "Разбор изменился. Обнови карточку перед отправкой.",
                           "Тикшереү үҙгәрҙе. Ебәрер алдынан карточканы яңырт.",
                           code="child_restraint_review_changed", current_revision=inc.child_restraint_revision)
        if repeated:
            return _incident_out(session, inc, user)
        inc.child_restraint_revision += 1
    text_flag = moderate_text(statement)
    inc.respondent_statement = statement
    inc.respondent_evidence_urls = evidence
    inc.responded_at = utcnow()
    inc.status = "under_review"
    inc.updated_at = utcnow()
    session.add(inc)
    session.commit()
    session.refresh(inc)
    # Журнал фиксирует свою транзакцию только после сохранения проверенного ответа.
    record_open_text_flag(text_flag, user.id, place="incident_reply", ref_id=inc.id, session=session)
    if inc.reporter_id is not None:   # заявитель мог удалить аккаунт — спор жив, писать некому
        push_notification(
            session, inc.reporter_id, "safety",
            "Ответ по спору", "Бәхәс буйынса яуап",
            "Вторая сторона описала свою версию.", "Икенсе яҡ үҙ версияһын яҙҙы.",
            ref_kind="incident", ref_id=inc.id,
        )
    return _incident_out(session, inc, user)


def _respond_to_detour(session: Session, incident_id: int, body: RespondIn, driver: User) -> IncidentOut:
    inc = rideshare_detour_cases.lock_case(session, incident_id)
    if inc.respondent_id != driver.id:
        raise herr(403, "Объясниться может только вторая сторона", "Аңлатманы тик икенсе яҡ бирә ала")
    rideshare_detour_cases.require_revision(inc, body.expected_detour_revision)
    if inc.status != "under_review":
        raise herr(409, "По разбору уже принято решение", "Тикшереү буйынса ҡарар ҡабул ителгән инде")
    statement = clamp(body.statement, 2000)
    evidence = inc.respondent_evidence_urls
    if body.evidence_urls is not None:
        guard_own_evidence(body.evidence_urls, driver.id, already=evidence)
        evidence = csv_from_urls(body.evidence_urls)
    if not statement and not evidence:
        raise herr(422, "Расскажи, что случилось", "Ни булғанын һөйлә")
    if inc.responded_at and statement == inc.respondent_statement and evidence == inc.respondent_evidence_urls:
        return _incident_out(session, inc, driver)

    inc.respondent_statement = statement
    inc.respondent_evidence_urls = evidence
    inc.responded_at = utcnow()
    rideshare_detour_cases.advance(inc, "under_review")
    session.add(inc)
    session.commit()
    record_open_text_flag(moderate_text(statement), driver.id, place="incident_reply", ref_id=incident_id, session=session)
    return _incident_out(session, inc, driver)


def _respond_to_disruption(session: Session, incident_id: int, body: RespondIn, driver: User) -> IncidentOut:
    inc = rideshare_disruption.lock_incident(session, incident_id)
    if inc is None or inc.respondent_id != driver.id:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    if inc.status not in rideshare_disruption.REVIEWABLE:
        raise herr(409, "По разбору уже принято решение", "Тикшереү буйынса ҡарар ҡабул ителгән инде")
    statement = clamp(body.statement, 2000)
    evidence = inc.respondent_evidence_urls
    if body.evidence_urls is not None:
        guard_own_evidence(body.evidence_urls, driver.id, already=evidence)
        evidence = csv_from_urls(body.evidence_urls)
    if not statement and not evidence:
        raise herr(422, "Расскажи, что случилось", "Ни булғанын һөйлә")
    if inc.responded_at and statement == inc.respondent_statement and evidence == inc.respondent_evidence_urls:
        return _incident_out(session, inc, driver)
    inc.respondent_statement = statement
    inc.respondent_evidence_urls = evidence
    inc.responded_at = inc.updated_at = utcnow()
    inc.status = "under_review"
    inc.disruption_revision += 1
    session.add(inc)
    session.commit()
    record_open_text_flag(moderate_text(statement), driver.id, place="incident_reply", ref_id=incident_id, session=session)
    return _incident_out(session, inc, driver)


@router.post("/incidents/{incident_id}/appeal", response_model=IncidentOut)
def appeal_incident(incident_id: int, body: AppealIn, background: BackgroundTasks,
                    user: User = Depends(current_user), session: Session = Depends(get_session)):
    inc = session.get(Incident, incident_id)
    if not inc:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    if inc.type == ride_control_call.REVIEW:
        raise herr(409, "По вопросу посадки обратись в поддержку.", "Ултырыу буйынса ярҙам хеҙмәтенә мөрәжәғәт ит.")
    if inc.type in (taxi_boarding_dispute.INCIDENT_TYPE, taxi_payment_dispute.INCIDENT_TYPE):
        if user.id not in (inc.reporter_id, inc.respondent_id):
            raise herr(404, "Спор не найден", "Бәхәс табылманы")
        raise herr(409, "Обратись в поддержку по этому спору.", "Был бәхәс буйынса ярҙам хеҙмәтенә мөрәжәғәт ит.")
    disruption = inc.type == rideshare_disruption.INCIDENT_TYPE
    detour = inc.type == rideshare_detour_cases.INCIDENT_TYPE
    inc = _lock_child_restraint_case(session, inc)
    if detour:
        inc = rideshare_detour_cases.lock_case(session, incident_id)
    if disruption:
        inc = rideshare_disruption.lock_incident(session, incident_id)
        if inc is None:
            raise herr(404, "Спор не найден", "Бәхәс табылманы")
    if user.id not in (inc.reporter_id, inc.respondent_id):
        raise herr(403, "Обжаловать может только участник спора", "Тик бәхәс ҡатнашыусыһы ялыу бирә ала")
    # Апелляция — только на ВЫНЕСЕННОЕ решение и только один раз. Без гейтов: «обжаловать» можно
    # было открытый/закрытый спор (перетирая статус), а повторные апелляции спамили админ-канал
    # в обход часового лимита подачи и держали спор вечно «активным».
    if inc.status != "resolved":
        raise herr(409, "Обжаловать можно только решённый спор", "Тик хәл ителгән бәхәскә ялыу бирелә")
    if inc.appeal_status:
        raise herr(409, "Апелляция по этому спору уже подана", "Был бәхәс буйынса ялыу бирелгән инде")
    appeal_text = clamp(body.text, 2000)
    if detour:
        rideshare_detour_cases.require_revision(inc, body.expected_detour_revision)
        if not appeal_text:
            raise herr(422, "Напиши причину апелляции", "Ялыуҙың сәбәбен яҙ")
        rideshare_detour_duty.end_review(session, inc, reopen=True)
        rideshare_detour_cases.advance(inc, "appealed")
    if disruption:
        if inc.resolution != rideshare_disruption.CONFIRMED:
            raise herr(409, "Разбор закрыт без нарушения", "Тикшереү ҡағиҙә боҙоуһыҙ ябылды")
        if not appeal_text:
            raise herr(422, "Напиши причину апелляции", "Ялыуҙың сәбәбен яҙ")
        inc.disruption_revision += 1
    inc.appeal_text = appeal_text
    inc.appeal_status = "requested"
    if inc.type == rideshare_child_restraint.INCIDENT_TYPE:
        inc.child_restraint_revision += 1
    if not detour:
        inc.status = "appealed"
        inc.updated_at = utcnow()
    session.add(inc)
    session.commit()
    session.refresh(inc)
    background.add_task(
        notify_admin_telegram,
        f"⚖️ Апелляция по спору #{inc.id} (Юлдаш). Тип: {inc.type}. Нужен разбор человеком.",
    )
    return _incident_out(session, inc, user)


@router.post("/incidents/{incident_id}/withdraw", response_model=IncidentOut)
def withdraw_incident(incident_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """«Мы решили миром» — заявитель закрывает спор без последствий (мир по умолчанию)."""
    inc = session.get(Incident, incident_id)
    if not inc:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    inc = _lock_child_restraint_case(session, inc)
    if user.id != inc.reporter_id:
        raise herr(403, "Закрыть спор миром может только заявитель", "Бәхәсте тыныслыҡ менән тик ялыу биреүсе яба ала")
    if inc.type == taxi_payment_dispute.INCIDENT_TYPE:
        raise herr(409, "Обратись в поддержку по этому спору.", "Был бәхәс буйынса ярҙам хеҙмәтенә мөрәжәғәт ит.")
    if inc.type == taxi_boarding_dispute.INCIDENT_TYPE:
        raise herr(409, "Посадку проверит поддержка.", "Ултырыуҙы ярҙам хеҙмәте тикшерер.")
    if inc.type == ride_control_call.REVIEW:
        raise herr(409, "Посадку проверит поддержка.", "Ултырыуҙы ярҙам хеҙмәте тикшерер.")
    if inc.type == rideshare_detour_cases.INCIDENT_TYPE:
        raise herr(409, "Обращение по заезду проверит модератор.",
                   "Өҫтәмә инеү буйынса мөрәжәғәтте модератор тикшерер.", code="detour_case_needs_review")
    if inc.status == "closed":
        return _incident_out(session, inc, user)
    # Мир — только ДО вердикта. После решения админа withdraw заявителя перетирал бы вердикт
    # (resolved-неявка выпадала из «Надёжности» и счёта эскалации — давление на заявителя
    # обнуляло наказание, при этом страйк в профиле оставался — рассинхрон).
    if inc.status not in ("open", "awaiting_response", "under_review"):
        raise herr(409, "Спор уже решён — оспорить можно апелляцией", "Бәхәс хәл ителгән — ялыу аша ғына ҡаршы сығып була")
    # Тяжёлые типы «миром» НЕ закрываются (аудит 2026-08-08, волна 126).
    #
    # Домогательство и небезопасное вождение — не частное дело двоих. Обвинённый звонит
    # женщине: «убери жалобу, разойдёмся миром», она жмёт — и дело исчезает у админа совсем
    # (во вкладках админки закрытых нет). Давление на заявителя не должно стирать сигнал
    # о человеке, который завтра повезёт кого-то ещё.
    #
    # Поэтому здесь фиксируем ПОЗИЦИЮ заявителя — «претензий не имею» — и оставляем разбор
    # админу. Тот же принцип, что у подтверждённой жалобы: наказание решает не пострадавший.
    child_restraint = inc.type == rideshare_child_restraint.INCIDENT_TYPE
    if inc.type in SEVERE_TYPES or child_restraint:
        agreement_note = "Заявитель сообщил, что претензий больше не имеет."
        if child_restraint and agreement_note in (inc.resolution_note or "").splitlines():
            return _incident_out(session, inc, user)
        inc.resolution_note = ((inc.resolution_note or "") + "\n" + agreement_note).strip()
        if child_restraint:
            inc.child_restraint_revision += 1
        inc.status = "under_review"
        inc.updated_at = utcnow()
        session.add(inc)
        session.commit()
        session.refresh(inc)
        for uid in (inc.reporter_id, inc.respondent_id):
            if uid is None:
                continue
            push_notification(
                session, uid, "safety",
                "Мы записали, что вы договорились", "Килешкәнегеҙҙе яҙып ҡуйҙыҡ",
                "Спасибо. По таким обращениям решение всё равно принимает Юлдаш: "
                "речь о безопасности других людей в дороге.",
                "Рәхмәт. Бындай мөрәжәғәттәр буйынса ҡарарҙы барыбер Юлдаш ҡабул итә: "
                "һүҙ юлдағы башҡа кешеләрҙең хәүефһеҙлеге тураһында.",
                ref_kind="incident", ref_id=inc.id,
            )
        return _incident_out(session, inc, user)
    inc.resolution = "mutual_resolved"
    inc.fault = "none"
    inc.status = "closed"
    inc.resolved_at = utcnow()
    inc.updated_at = inc.resolved_at
    session.add(inc)
    session.commit()
    session.refresh(inc)
    for uid in (inc.reporter_id, inc.respondent_id):
        if uid is None:          # сторона удалила аккаунт — писать некому
            continue
        push_notification(
            session, uid, "safety",
            "Спор закрыт миром", "Бәхәс тыныслыҡ менән ябылды",
            "Спасибо, что договорились по-соседски 🤝",
            "Күршеләрсә килешкәнегеҙ өсөн рәхмәт 🤝",
            ref_kind="incident", ref_id=inc.id,
        )
    return _incident_out(session, inc, user)


# ----------------------------- Фото-доказательства: приватная выдача -----------------------------
def _can_view_evidence(session: Session, user_id: int, name: str) -> bool:
    """Файл виден только СТОРОНАМ записи, к которой он приложен (или админу — проверка снаружи).

    Две записи держат приватные снимки: спор (доказательства заявителя и обвинённого) и посылка
    (фото «взял целой» / «отдал целой»). Второй случай тут не проверяли — курьер и отправитель
    получали 403 на СВОИ же снимки, и в обоих клиентах плитка с фото посылки стояла пустой
    (найдено при переносе экрана посылки в PWA, 13.09.2026). Ищем запись, где юзер — участник
    И имя файла встречается в одном из полей со ссылками."""
    row = session.exec(select(Incident.id).where(
        or_(Incident.reporter_id == user_id, Incident.respondent_id == user_id),
        or_(Incident.evidence_urls.contains(name), Incident.respondent_evidence_urls.contains(name)),
    )).first()
    if row is not None:
        return True
    row = session.exec(select(ParcelDelivery.id).where(
        or_(ParcelDelivery.sender_id == user_id, ParcelDelivery.courier_id == user_id),
        or_(ParcelDelivery.pickup_photo_url.contains(name), ParcelDelivery.delivery_photo_url.contains(name)),
    )).first()
    return row is not None


@router.get("/secure/evidence/{name}")
def secure_evidence(name: str, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Отдать фото-доказательство спора. Доступ: админ ИЛИ участник спора с этим файлом.
    На фото лица/номера/травмы — публичной раздачи нет по построению (область private/evidence).
    Файл выдаётся с адреса API после проверки доступа."""
    safe = os.path.basename(name)   # защита от path traversal
    if user.role != UserRole.admin and not _can_view_evidence(session, user.id, safe):
        raise herr(403, "Нет доступа к файлу", "Файлға инеү юҡ")
    return private_image_response(get_storage(), f"evidence/{safe}", os.path.join(EVIDENCE_DIR, safe))


# ----------------------------- Инциденты: админ -----------------------------
@router.get("/admin/incidents", response_model=List[AdminIncidentOut], response_model_exclude_unset=True)
def admin_incidents(
    status: Optional[str] = None, detour_queue: rideshare_detour_duty.Queue | None = None,
    user: User = Depends(require_telegram_admin), session: Session = Depends(get_session),
):
    q = select(Incident).order_by(Incident.id.desc())
    if status:
        q = q.where(Incident.status == status)
    if detour_queue:
        q = rideshare_detour_duty.filter_queue(q, detour_queue, user.id)
    rows = session.exec(q.limit(300)).all()
    cases = [(inc, _public_reporter_role(inc)) for inc in rows]
    ids: set = set()
    for inc, reporter_role in cases:
        # None = сторона удалила аккаунт (спор обезличен, но жив) — в выборку юзеров не берём.
        if reporter_role != "system" and inc.reporter_id is not None:
            ids.add(inc.reporter_id)
        if inc.respondent_id is not None:
            ids.add(inc.respondent_id)
    users = {u.id: u for u in session.exec(select(User).where(User.id.in_(ids))).all()} if ids else {}
    taxi_ids = {inc.order_id for inc in rows if inc.type == taxi_boarding_dispute.INCIDENT_TYPE and inc.order_id}
    taxis = {order.id: order for order in session.exec(select(InstantOrder).where(InstantOrder.id.in_(taxi_ids)))} if taxi_ids else {}
    out: List[AdminIncidentOut] = []
    for inc, reporter_role in cases:
        reporter_id = None if reporter_role == "system" else inc.reporter_id
        rep = users.get(reporter_id) if reporter_id is not None else None
        resp = users.get(inc.respondent_id) if inc.respondent_id is not None else None
        taxi = taxis.get(inc.order_id) if inc.type == taxi_boarding_dispute.INCIDENT_TYPE else None
        out.append(AdminIncidentOut(
            id=inc.id, booking_id=inc.booking_id, type=inc.type,
            severe=inc.type in SEVERE_TYPES or rideshare_detour_cases.severe(inc),
            status=inc.status, reporter_role=reporter_role,
            reporter_id=reporter_id,
            reporter_name=("" if reporter_role == "system" else _name(rep) if rep else _GONE_NAME),
            reporter_phone=(rep.phone if rep else ""),
            respondent_id=inc.respondent_id,
            respondent_name=(_name(resp) if inc.respondent_id is not None else _GONE_NAME),
            respondent_phone=(resp.phone if resp else ""),
            description=inc.description, respondent_statement=inc.respondent_statement,
            responded_at=inc.responded_at, resolution=inc.resolution, fault=inc.fault,
            resolution_note=inc.resolution_note, compensation_kop=inc.compensation_kop,
            appeal_text=inc.appeal_text, appeal_status=inc.appeal_status,
            created_at=inc.created_at, updated_at=inc.updated_at, resolved_at=inc.resolved_at,
            evidence_urls=urls_from_csv(inc.evidence_urls),
            respondent_evidence_urls=urls_from_csv(inc.respondent_evidence_urls),
            booking_route=_context_route(session, inc),
            **_detour_fields(session, inc, admin_id=user.id),
            **({"control_call_review_revision": inc.control_call_review_revision}
               if inc.type == ride_control_call.REVIEW else {}),
            **({"taxi_boarding_revision": inc.taxi_boarding_revision,
                "taxi_boarding_motion_detected": taxi_boarding_dispute.motion_detected(taxi) if taxi else None}
               if inc.type == taxi_boarding_dispute.INCIDENT_TYPE else {}),
            **({"child_restraint_revision": inc.child_restraint_revision}
               if inc.type == rideshare_child_restraint.INCIDENT_TYPE else {}),
            **({
                "disruption_revision": inc.disruption_revision,
                "disruption_at": inc.disruption_at,
                "disruption_pickup_at": inc.disruption_pickup_at,
            } if inc.type == rideshare_disruption.INCIDENT_TYPE else {}),
        ))
    return out


@router.get("/admin/incidents/{incident_id}/detour-reserves", response_model=list[rideshare_detour_duty.Reserve])
def detour_reserves(
    incident_id: int, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session),
):
    return rideshare_detour_duty.available_reserves(session, incident_id, user.id)


@router.post("/admin/incidents/{incident_id}/detour-followup", response_model=rideshare_detour_duty.DutyUpdate)
def update_detour_followup(
    incident_id: int, body: Annotated[rideshare_detour_duty.Action, Body(discriminator="action")],
    user: User = Depends(require_telegram_admin), session: Session = Depends(get_session),
):
    admin_id = user.id
    inc, changed = rideshare_detour_duty.apply(session, incident_id, admin_id, user.auth_epoch, body)
    if changed:
        admin_action(admin_id, "incident.detour_followup." + body.action, incident_id=incident_id)
    return rideshare_detour_duty.result(session, inc, admin_id)


@router.get("/admin/incidents/{incident_id}/detour-followup", response_model=rideshare_detour_duty.DutyUpdate)
def read_detour_followup(
    incident_id: int, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session),
):
    inc = rideshare_detour_duty.get_case(session, incident_id)
    return rideshare_detour_duty.result(session, inc, user.id)


def _resolve_call_review(session: Session, incident_id: int, body: ResolveIn, moderator: User) -> IncidentOut:
    note = clamp(body.note, 2000)
    if (body.resolution not in ("boarded", "not_boarded") or not note or body.fault not in ("", "none")
            or body.strike or body.suspend_days or body.exclude_rating or body.shield or body.compensation_kop):
        raise herr(422, "Укажи итог посадки и объяснение без санкций.",
                   "Язаһыҙ ултырыу һөҙөмтәһен һәм аңлатманы күрһәт.")
    # Порядок блокировок тот же, что у сверки водителя.
    ids = session.exec(select(Booking.ride_id, Booking.id).join(Incident, Incident.booking_id == Booking.id)
                       .where(Incident.id == incident_id)).first()
    if ids is None:
        raise herr(409, "Бронь недоступна.", "Бронь мөмкин түгел.")
    rid, bid = ids
    ride_reschedule.lock_sqlite_ride(session, rid)
    ride = session.exec(select(Ride).where(Ride.id == rid).with_for_update()).one()
    booking = session.exec(select(Booking).where(Booking.id == bid).with_for_update()).one()
    inc = session.exec(select(Incident).where(Incident.id == incident_id).with_for_update()).one()
    if moderator.id in (inc.reporter_id, inc.respondent_id):
        raise herr(403, "Нужен другой модератор.", "Икенсе модератор кәрәк.")
    if body.expected_control_call_review_revision != inc.control_call_review_revision:
        raise herr(409, "Появились новые сведения. Обнови обращение.",
                   "Яңы мәғлүмәт бар. Мөрәжәғәтте яңырт.", code="control_call_review_revision_changed")
    if (inc.status != "under_review" or not booking.control_call_review_pending
            or booking.status not in (BookingStatus.confirmed, BookingStatus.onboard)
            or ride.status not in (RideStatus.active, RideStatus.done)):
        raise herr(409, "Статус изменился. Обнови обращение.", "Хәл үҙгәрҙе. Мөрәжәғәтте яңырт.")
    now = utcnow()
    booking.control_call_review_pending = False
    booking.boarding_undo_request_id = None
    booking.boarding_undo_requested_at = None
    booking.boarding_undo_answer = None
    booking.control_call_boarding_final = body.resolution == "boarded"
    booking.control_call_at = None
    booking.control_call_epoch += 1
    if body.resolution == "boarded":
        booking.status = BookingStatus.done if ride.status == RideStatus.done else BookingStatus.onboard
        # A retrospective boarding decision cannot recover which vehicle was used.
        booking.onboard_at = booking.onboard_at or now
        if booking.status == BookingStatus.done:
            booking.done_at = now
            booking.boarding_vehicle = None
    else:
        booking.status = BookingStatus.cancelled
        booking.cancelled_at = now
        booking.onboard_at = None
        booking.boarding_vehicle = None
        booking.cancel_reason = "control_call_review"
        session.flush()
        ride_seats.release(session, ride.id, ride_seats.span(ride, booking.pickup_stop, booking.dropoff_stop),
                           booking.seats)
    inc.status = "resolved"
    inc.resolution = body.resolution
    inc.resolution_note = note
    inc.fault = "none"
    inc.resolved_at = inc.updated_at = now
    inc.resolved_by = moderator.id
    outcome = (("Пассажир сел в машину.", "Пассажир машинаға ултырҙы.") if body.resolution == "boarded"
               else ("Посадка не состоялась.", "Пассажир машинаға ултырманы."))
    notices = [
        stage_notification(
            session, party_id, "booking",
            "Поддержка уточнила посадку", "Ярҙам хеҙмәте ултырыуҙы аныҡланы",
            *outcome, ref_kind="booking", ref_id=bid,
        )
        for party_id in (inc.reporter_id, inc.respondent_id) if party_id is not None
    ]
    session.commit()
    trip_wake.poke(bid)
    admin_action(moderator.id, "incident.resolve", incident_id=incident_id, fault="none",
                 resolution=body.resolution, target_user=inc.respondent_id)
    for notice in notices:
        send_recorded_notification(session, notice)
    return _incident_out(session, inc, moderator)


def _resolve_detour_case(session: Session, incident_id: int, body: ResolveIn, moderator: User) -> IncidentOut:
    moderator_id, auth_epoch = moderator.id, moderator.auth_epoch
    inc, users = rideshare_detour_duty.lock_moderation_scope(
        session, incident_id, moderator_id, notify_participants=True,
    )
    moderator = users.get(moderator_id)
    if moderator is None or moderator.role != UserRole.admin or moderator.auth_epoch != auth_epoch:
        raise herr(403, "Нужны права администратора.", "Администратор хоҡуҡтары кәрәк.")
    rideshare_detour_cases.require_revision(inc, body.expected_detour_revision)
    if inc.status not in ("under_review", "appealed"):
        raise herr(409, "Спор уже решён", "Бәхәс хәл ителгән инде")
    if (body.resolution, body.fault) not in (
        (rideshare_detour_cases.CONFIRMED, "respondent"), ("dismissed", "none"),
    ) or body.strike or body.suspend_days or body.exclude_rating or body.shield or body.compensation_kop:
        raise herr(422, "Выбери решение по заезду", "Өҫтәмә инеү буйынса ҡарарҙы һайла")
    note = clamp(body.note, 2000)
    if not note:
        raise herr(422, "Объясни решение", "Ҡарарҙы аңлат")

    # Read the follow-up before mutating Incident so PostgreSQL writes the case once.
    rideshare_detour_duty.end_review(session, inc)
    if inc.status == "appealed":
        inc.appeal_status = "upheld" if inc.resolution == body.resolution else "overturned"
    inc.resolution = body.resolution
    inc.fault = body.fault
    inc.resolution_note = note
    inc.resolved_at = utcnow()
    inc.resolved_by = moderator.id
    rideshare_detour_cases.advance(inc, "resolved")
    session.add(inc)
    notices = [
        stage_notification(
            session, party_id, "safety", "Решение по заезду", "Өҫтәмә инеү буйынса ҡарар",
            "Модератор объяснил решение в обращении.", "Модератор мөрәжәғәттә ҡарарын аңлатты.",
            ref_kind="incident", ref_id=incident_id,
        )
        for party_id in (inc.reporter_id, inc.respondent_id) if party_id is not None
    ]
    session.commit()
    admin_action(moderator.id, "incident.resolve", incident_id=incident_id, fault=body.fault,
                 resolution=body.resolution, target_user=inc.respondent_id)
    for notice in notices:
        send_recorded_notification(session, notice)
    return _incident_out(session, inc, moderator)


def _resolve_disruption(session: Session, incident_id: int, body: ResolveIn, moderator: User) -> IncidentOut:
    inc = rideshare_disruption.lock_incident(session, incident_id)
    if inc is None:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    if body.expected_disruption_revision != inc.disruption_revision:
        raise herr(409, "Разбор изменился. Открой его заново.", "Тикшереү үҙгәрҙе. Уны яңынан ас.",
                   code="disruption_revision_changed")
    if inc.status not in (*rideshare_disruption.REVIEWABLE, "appealed"):
        raise herr(409, "Спор уже решён", "Бәхәс хәл ителгән инде")
    if (body.resolution, body.fault) not in (
        (rideshare_disruption.CONFIRMED, "respondent"), (rideshare_disruption.DISMISSED, "none"),
    ) or body.strike or body.suspend_days or body.exclude_rating or body.shield or body.compensation_kop:
        raise herr(422, "Выбери решение по отмене поездки", "Сәфәрҙе кире алыу буйынса ҡарарҙы һайла")
    note = clamp(body.note, 2000)
    if not note:
        raise herr(422, "Объясни решение", "Ҡарарҙы аңлат")
    notice = rideshare_disruption.resolve(session, inc, body.resolution, note, moderator.id)
    session.commit()
    admin_action(moderator.id, "incident.resolve", incident_id=incident_id, fault=body.fault,
                 resolution=body.resolution, target_user=inc.respondent_id)
    if notice is not None:
        send_recorded_notification(session, notice)
    return _incident_out(session, inc, moderator)


def _check_child_restraint_resolution(inc: Incident, body: ResolveIn, moderator_id: int) -> bool:
    """Validate the current revision or recognize an exact retry of the last decision."""
    expected = body.expected_child_restraint_revision
    note = clamp(body.note, 2000)
    allowed = ((body.resolution, body.fault) in (
        ("dismissed", "none"), ("warning", "respondent"), ("strike", "respondent"),
    ) and not (body.strike or body.suspend_days is not None or body.compensation_kop
               or body.exclude_rating or body.shield))
    if (inc.status == "resolved" and expected == inc.child_restraint_revision - 1
            and inc.resolved_by == moderator_id and allowed
            and (body.resolution, body.fault, note) == (inc.resolution, inc.fault, inc.resolution_note)):
        return True
    if expected != inc.child_restraint_revision:
        raise herr(409, "Разбор изменился. Обнови карточку перед решением.",
                   "Тикшереү үҙгәрҙе. Ҡарар алдынан карточканы яңырт.",
                   code="child_restraint_review_changed", current_revision=inc.child_restraint_revision)
    # И при апелляции решение однозначно: оправдание либо установленная вина.
    if inc.status not in ("open", "awaiting_response", "under_review", "appealed"):
        raise herr(409, "Спор уже решён", "Бәхәс хәл ителгән инде")
    if not allowed:
        raise herr(422, "Неизвестное решение по спору", "Бәхәс буйынса билдәһеҙ ҡарар")
    if not note:
        raise herr(422, "Объясни решение", "Ҡарарҙы аңлат")
    return False


def _resolve_taxi_boarding(session: Session, incident_id: int, body: ResolveIn, moderator: User) -> IncidentOut:
    if body.expected_boarding_revision is None:
        raise herr(409, "Обнови обращение перед решением.", "Ҡарар алдынан мөрәжәғәтте яңырт.")
    if body.compensation_kop or body.strike or body.suspend_days or body.exclude_rating or body.shield:
        raise herr(422, "Денежные решения и ограничения оформляются отдельно.",
                   "Түләү ҡарарҙары һәм сикләүҙәр айырым рәсмиләштерелә.")
    inc = taxi_boarding_dispute.resolve_dispute(
        session, incident_id, moderator, body.expected_boarding_revision, body.resolution, body.note,
    )
    if inc.resolution == taxi_boarding_dispute.VOID:
        # Решение уже сохранено. Возврат скидки идемпотентен и сохраняет обычный порядок блокировок.
        order = session.get(InstantOrder, inc.order_id)
        if order is not None:
            promo_ride.release(session, order)
            session.refresh(inc)
    return _incident_out(session, inc, moderator)


def _resolve_taxi_payment(session: Session, incident_id: int, body: ResolveIn, moderator: User) -> IncidentOut:
    if (body.resolution not in ("", "none", "dismissed") or body.fault not in ("", "none", "unclear")
            or body.compensation_kop or body.strike or body.suspend_days or body.exclude_rating or body.shield):
        raise herr(422, "Денежные решения и ограничения оформляются отдельно.",
                   "Түләү ҡарарҙары һәм сикләүҙәр айырым рәсмиләштерелә.")
    case = taxi_payment_dispute.resolve(session, incident_id, moderator, body.resolution or "none",
                                         body.fault or "none", body.note)
    return _incident_out(session, case, moderator)


# Заезд берёт блокировки пользователей до дела, как отзыв роли и удаление аккаунта.
@router.post("/admin/incidents/{incident_id}/resolve", response_model=IncidentOut)
def resolve_incident(incident_id: int, body: ResolveIn,
                     user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    incident_type = session.exec(select(Incident.type).where(Incident.id == incident_id)).first()
    if incident_type == taxi_payment_dispute.INCIDENT_TYPE:
        return _resolve_taxi_payment(session, incident_id, body, user)
    if incident_type == taxi_boarding_dispute.INCIDENT_TYPE:
        return _resolve_taxi_boarding(session, incident_id, body, user)
    if incident_type == ride_control_call.REVIEW:
        return _resolve_call_review(session, incident_id, body, user)
    if incident_type == rideshare_detour_cases.INCIDENT_TYPE:
        return _resolve_detour_case(session, incident_id, body, user)
    # В PostgreSQL блокируем спор до проверки статуса. Повторный запрос увидит
    # принятое решение и не начислит второй страйк. Блокировка профиля обвинённого
    # внутри apply_incident_resolution защищает только сам профиль.
    inc = session.exec(select(Incident).where(Incident.id == incident_id).with_for_update()).first()
    if not inc:
        raise herr(404, "Спор не найден", "Бәхәс табылманы")
    if inc.type == rideshare_disruption.INCIDENT_TYPE:
        return _resolve_disruption(session, incident_id, body, user)
    inc = _lock_child_restraint_case(session, inc)
    child_restraint = inc.type == rideshare_child_restraint.INCIDENT_TYPE
    if child_restraint and _check_child_restraint_resolution(inc, body, user.id):
        return _incident_out(session, inc, user)
    # Идемпотентность: уже решённый спор повторно не «дорешать» (двойной тап/ретрай иначе добавил бы страйк дважды).
    if inc.status in ("resolved", "closed"):
        raise herr(409, "Спор уже решён", "Бәхәс хәл ителгән инде")
    if body.resolution and body.resolution not in (
        "none", "warning", "strike", "suspend", "ban", "dismissed", "mutual_resolved",
    ):
        raise herr(422, "Неизвестное решение по спору", "Бәхәс буйынса билдәһеҙ ҡарар")
    if body.fault and body.fault not in ("none", "respondent", "reporter", "both", "unclear"):
        raise herr(422, "Неизвестная сторона вины", "Ғәйеп яғы билдәһеҙ")
    # Футган: карательные побочки ложатся ТОЛЬКО на обвинённого. «Виноват заявитель» + strike
    # наказал бы невиновного. Наказание лживого заявителя — встречным спором, где он respondent.
    # Поле «дней паузы» тоже карательное — и идёт по более приоритетной ветке, чем слово решения
    # (явные дни от админа > ban > лестница). Без него в условии разбор «жалоба не подтвердилась,
    # наговорил заявитель» с непочищенным числом в форме отключал ОПРАВДАННОГО на 30 дней и снимал
    # его завтрашние рейсы с извинениями пассажирам (волна 158). След в журнале при этом честный —
    # и потому особенно обидный: видно, что наказан не тот.
    if body.fault == "reporter" and (
        body.strike or body.suspend_days
        or body.resolution in ("warning", "strike", "suspend", "ban")
    ):
        raise HTTPException(422, "Вина на заявителе: наказание легло бы на обвинённого — заведи встречный спор")
    previous_due = None
    if inc.overbooking_rank_at is not None and rideshare_overbooking.confirmed_fault(inc):
        previous_due = rideshare_overbooking.active_penalties(
            session, utcnow(), driver_id=inc.respondent_id,
        ).get(inc.respondent_id)
    if child_restraint:
        inc.child_restraint_revision += 1
    inc, prof = apply_incident_resolution(
        session, inc, resolution=body.resolution, fault=body.fault, note=body.note,
        compensation_kop=body.compensation_kop, strike=body.strike, suspend_days=body.suspend_days,
        exclude_rating=body.exclude_rating, shield=body.shield, resolver_id=user.id,
        allow_automatic_suspension=not child_restraint,
    )
    # В журнале вердикта сохраняем, кого наказали, сумму компенсации и срок паузы (волна 150).
    admin_action(user.id, "incident.resolve", incident_id=incident_id, fault=body.fault,
                 resolution=body.resolution, strike=bool(body.strike),
                 target_user=inc.respondent_id,
                 compensation_kop=int(body.compensation_kop or 0),
                 suspend_days=int(body.suspend_days or 0))
    # Прозрачность: обе стороны получают решение с человеческим объяснением.
    #
    # Голым пушем это слать нельзя (аудит 2026-08-08, волна 19). Проверено пробой: человека
    # отстранили на 7 дней — в Центре уведомлений у него НОЛЬ записей, а пуш ушёл только
    # по-русски, хотя в профиле выбран башкирский. Пуш не дошёл (ночь, выключенный телефон) —
    # и человек не знает ни за что его наказали, ни на какой срок, ни куда идти спорить.
    note = inc.resolution_note or "Решение принято."
    rank_confirmed = inc.overbooking_rank_at is not None and rideshare_overbooking.confirmed_fault(inc)
    driver_due = None
    if inc.respondent_id and (rank_confirmed or previous_due):
        driver_due = rideshare_overbooking.active_penalties(
            session, utcnow(), driver_id=inc.respondent_id,
        ).get(inc.respondent_id)
    for uid in (inc.reporter_id, inc.respondent_id):
        if uid is None:          # сторона удалила аккаунт — писать некому
            continue
        body_ru, body_ba = note, note
        if uid == inc.respondent_id and driver_due and rank_confirmed:
            end = local_now(driver_due).strftime("%d.%m.%Y %H:%M")
            body_ru = f"До {end} по Уфе рейсы будут ниже в своей группе выдачи.\n{note}"
            body_ba = f"Өфө ваҡыты менән {end} тиклем рейстар үҙ төркөмөндә түбәнерәк күрһәтеләсәк.\n{note}"
        elif uid == inc.respondent_id and previous_due and not rank_confirmed and not driver_due:
            body_ru = f"Приоритет рейсов восстановлен.\n{note}"
            body_ba = f"Рейстарҙың өҫтөнлөгө тергеҙелде.\n{note}"
        push_notification(
            session, uid, "safety",
            "Решение по спору", "Бәхәс буйынса ҡарар",
            body_ru, body_ba,
            ref_kind="incident", ref_id=inc.id,
        )
    # Отстранение — отдельным письмом обвинённому: срок и что делать дальше. Без даты
    # «пауза» превращается в «забанили навсегда» на ощущениях, а это чаще всего неправда.
    if inc.respondent_id and prof is not None and prof.suspended_until:
        until = prof.suspended_until.strftime("%d.%m.%Y")
        push_notification(
            session, inc.respondent_id, "safety",
            "Аккаунт на паузе", "Иҫәп паузала",
            f"Пауза до {until}. После неё всё вернётся само. "
            "Не согласен — открой разбор и подай апелляцию.",
            f"{until} тиклем пауза. Унан һуң бөтәһе лә үҙе ҡайта. "
            "Риза түгелһең — тикшереүҙе асып, апелляция бир.",
            ref_kind="incident", ref_id=inc.id,
        )
    return _incident_out(session, inc, user)


# ----------------------------- Standing / политика -----------------------------
class StandingOut(BaseModel):
    standing: str
    strikes: int
    warnings: int
    reliability: int
    suspended_until: Optional[datetime]
    suspend_reason: str
    rating_shield: bool
    active_incidents: int
    can_act: bool


@router.get("/me/standing", response_model=StandingOut)
def my_standing(user: User = Depends(current_user), session: Session = Depends(get_session)):
    prof = refresh_standing(session, user.id)
    return StandingOut(
        standing=prof.standing, strikes=prof.strikes, warnings=prof.warnings,
        reliability=reliability_for(session, user.id),
        suspended_until=prof.suspended_until, suspend_reason=prof.suspend_reason,
        rating_shield=prof.rating_shield,
        active_incidents=active_incidents_count(session, user.id),
        can_act=not is_suspended(prof),
    )


class TrustOut(BaseModel):
    rating: float
    rating_count: int
    trips: int
    verified: bool
    reliability: int
    member_since: Optional[datetime]


@router.get("/users/{user_id}/trust", response_model=TrustOut)
def user_trust(user_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Публичный снимок доверия (карточка водителя/пассажира): рейтинг, поездки, Надёжность,
    «проверен», с нами с… Без телефона и приватного — только витрина."""
    target = session.get(User, user_id)
    if not target:
        raise herr(404, "Пользователь не найден", "Ҡулланыусы табылманы")
    avg, cnt = user_rating(session, user_id)
    return TrustOut(
        rating=round(avg, 1) if cnt > 0 else 0.0, rating_count=cnt,
        trips=completed_trips_for(session, user_id), verified=bool(target.verified),
        reliability=reliability_for(session, user_id), member_since=target.created_at,
    )


@router.get("/safety/policy")
def safety_policy():
    """Действующие пороги справедливости и сроки попутки для клиентов."""
    from .bookings import BOARDING_UNDO_WINDOW, NO_SHOW_WAIT
    from ..ride_control_call import WAIT
    from ..visibility import PROBLEM_REPORT_WINDOW

    return {
        "strikes_to_limit": settings.safety_strikes_to_limit,
        "strikes_to_suspend": settings.safety_strikes_to_suspend,
        "suspend_1_days": settings.safety_suspend_1_days,
        "suspend_2_days": settings.safety_suspend_2_days,
        "suspend_3_days": settings.safety_suspend_3_days,
        "strike_decay_days": settings.safety_strike_decay_days,
        "late_cancel_before_min": settings.safety_late_cancel_before_depart_min,
        "no_show_wait_min": int(NO_SHOW_WAIT.total_seconds() // 60),
        **({"control_call_wait_min": int(WAIT.total_seconds() // 60)} if settings.rideshare_control_call_enabled else {}),
        "boarding_undo_min": int(BOARDING_UNDO_WINDOW.total_seconds() // 60),
        "problem_report_hours": int(PROBLEM_REPORT_WINDOW.total_seconds() // 3600),
    }
