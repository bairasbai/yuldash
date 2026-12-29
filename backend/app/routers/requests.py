"""Заявки пассажира + матчинг заявки с поездками + отклики водителей (см. backend.md §4)."""
from datetime import datetime, timedelta
from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import and_, func, or_, text, update
from sqlmodel import Session, select

from .. import request_child_restraint, ride_reschedule, rideshare_child_restraint_stock, rideshare_disruption, rideshare_pilot_route
from ..config import settings
from ..request_segments import LIVE_RESPONSE_STATUSES, wheelchair_vehicle_unconfirmed
from ..db import get_session
from ..errors import herr
from ..flood import TOO_FAST_CREATING, TOO_MANY_REQUESTS, guard_burst, guard_open_items
from ..geo import name_variants
from ..logs import admin_action, log
from ..models import (
    Booking, BookingStatus, DeviceToken, DriverProfile, Notification, RequestResponse, Ride, RideCategory,
    RideRequest, RideStatus, User, UserRole,
)
from ..visibility import FEED_MAX, booking_contacts_open, hidden_author_ids, visible_rides
from ..observability import scrub_text
from ..relative_phone_comment import strip_legacy_relative_phone
from ..schemas import ChildRestraintCount, RideOut
from ..security import current_user, gen_otp, require_telegram_admin
from ..services import (
    CITY_COORDS, geocode_city, haversine_km, is_blocked, notify_admin_telegram,
    notify_map_changed, notify_request_watchers, public_rides_payload, push_notification,
    drivers_bundle, record_pickup_choice, rides_out, send_recorded_notification, stage_notification, users_rating_agg,
)
from ..safety_logic import (account_paused, ensure_active, may_ride_together,
                            MSG_WOMEN_ONLY_RESPOND, guard_women_only)
from ..antifraud import moderate_open_text
from ..features import (
    DELIVERY_RIDE_CATEGORIES, delivery_categories_when_open, guard_delivery_ride, guard_ride_creation,
    guard_rideshare, rideshare_off_for,
)
from ..timeutil import client_dt_to_utc, local_date, local_day_bounds_utc, utcnow
from .. import workday as workday_mod
from ..trust_service import INSIDER_LEVEL, trust_level
from .. import request_segments
from ..request_traveler import (
    TravelerConfirmationIn, normalize_traveler_name, request_traveler_mode, traveler_acceptance_hash,
    traveler_booking_fields, traveler_confirmation_required, traveler_offer_version, traveler_request_departure,
)
from ..idempotency import IdempotencyKey, validate_key
from ..rideshare_participation import lock_personal_commitments, require_available_for_another_ride, require_codriver_consent
from .. import ride_seats            # RS-02 А: места по участкам — единая дверь записи
from ..geo import snapshot_cached
from ..safety_logic import GENDER_FEMALE, gender_of


def _city_match(column, session, city: str):
    """Условие «этот город» с учётом ОБОИХ написаний — русского и башкирского.

    Приложение подставляет название на языке человека: башкироязычный водитель публикует
    «Баймаҡ», русскоязычная пассажирка ищет «Баймак». Сравнение строк как есть их не сводило,
    и половина жителей района не видела поездки другой половины (аудит 2026-08-08, волна 92).
    """
    variants = name_variants(session, city)
    if not variants:
        return None
    # autoescape: «%» и «_» в имени — буквы, а не шаблон LIKE (как в ленте поездок, 18.10.2026).
    conds = [column.contains(v, autoescape=True) for v in variants]
    return conds[0] if len(conds) == 1 else or_(*conds)

router = APIRouter(tags=["requests"])

# Окно, в котором повторная отправка того же содержимого — это тот же самый тап.
# Столько же, сколько у посылок и поездок: одно правило — одно число.
_DUPLICATE_WINDOW_SEC = 60
WheelchairType = Literal["folded", "seated"]


def _wheelchair_refusal() -> HTTPException:
    return herr(409, "Подходящая машина пока не подтверждена. Можно обратиться в помощь.",
                "Яраҡлы машина әлегә раҫланмаған. Ярдамға мөрәжәғәт итә алаһың.",
                code="request_wheelchair_vehicle_unconfirmed")


class RequestIn(BaseModel):
    # max_length: город идёт в индексированные колонки и в каждую ленту — без лимита
    # аутентифицированный юзер раздувает БД/ответы мегабайтным «городом» (паритет с RideIn).
    from_city: str = Field(..., max_length=120)
    to_city: str = Field(..., max_length=120)
    desired_at: Optional[datetime] = None
    seats: int = Field(1, ge=1, le=8)                       # ≥1 место, разумный потолок (защита от мусора/минуса)
    max_price: Optional[int] = Field(None, ge=0, le=1_000_000)
    category: RideCategory = RideCategory.regular
    with_kids: bool = False
    baggage: bool = False
    women_only: bool = False        # предпочтения пассажира (условия поездки)
    child_seat: bool = False
    child_restraint_request: ChildRestraintCount | None = None
    pets: bool = False
    wheelchair: bool = False
    wheelchair_type: WheelchairType | None = None
    non_smoking: bool = False
    air_conditioner: bool = False
    only_trusted: bool = False       # «только для своих» — заявку берут лишь водители L3
    comment: str = Field("", max_length=2000)
    for_relative_name: Optional[str] = Field(None, max_length=120)
    voice_url: Optional[str] = Field(None, max_length=500)
    transcript: Optional[str] = Field(None, max_length=4000)
    pickup_point_id: Optional[int] = None   # F14: выбранная точка сбора (у заявки нет своей pickup-колонки — только пополняем usage справочника)
    assisted: bool = False   # заявка из «помощь»-режима (пожилой/голос/за близкого) — НЕ храним, только уведомляем админа

    @model_validator(mode="after")
    def include_wheelchair_requirement(self) -> "RequestIn":
        if self.wheelchair_type is not None:
            if self.category in DELIVERY_RIDE_CATEGORIES:
                raise herr(422, "Выбор типа коляски доступен в Попутке.", "Коляска төрөн Попуткала һайлап була.",
                            code="request_wheelchair_type_unavailable")
            self.wheelchair = True
        return self


class RequestForAnotherIn(RequestIn):
    for_relative_name: str = Field(max_length=120)

    @field_validator("for_relative_name")
    @classmethod
    def validate_traveler(cls, value: str) -> str:
        return normalize_traveler_name(value)


def _visible_request_text(body: "RequestIn") -> str:
    """Свободный текст объявления, который видит лента водителей."""
    parts = ((body.comment or "").strip(),
             (body.transcript or "").strip())
    return "\n".join(p for p in parts if p)


def _open_category_conds():
    """Заявки закрытых направлений скрываем до разбиения выдачи."""
    if not settings.rideshare_enabled:
        return [RideRequest.category.in_(delivery_categories_when_open())]
    if settings.parcels_enabled:
        return []
    return [RideRequest.category.notin_(DELIVERY_RIDE_CATEGORIES)]


def live_request_conds():
    """Условия «заявка ещё живая»: активная И время не прошло.

    Зачем отдельной функцией. Раньше везде стояло просто `status == "active"`, а закрывать
    заявку по времени было нечем — и «нужна машина завтра в 8» трёхмесячной давности вечно
    висела в ленте водителей (аудит 2026-08-06). Ночная чистка (`cleanup.close_past_requests`)
    закрывает такие раз в сутки, но лента обязана переставать их показывать СРАЗУ: между
    чистками сутки, а человек уезжает раньше.

    Два срока, потому что случая два: у заявки с временем считаем от него (плюс запас — выехать
    могли позже, чем просили), у заявки без времени («когда-нибудь на неделе») — от создания."""
    now = utcnow()
    time_cut = now - timedelta(hours=settings.request_grace_hours)
    created_cut = now - timedelta(days=settings.request_no_time_days)
    return [
        RideRequest.status == "active",
        or_(
            and_(RideRequest.desired_at.is_not(None), RideRequest.desired_at >= time_cut),
            and_(RideRequest.desired_at.is_(None), RideRequest.created_at >= created_cut),
        ),
    ]


def _recent_twin_request(session: Session, passenger_id: int, body: RequestIn, traveler_origin: str | None):
    """Только что созданная ПОЛНОСТЬЮ такая же заявка — тот же самый тап.
    Сравниваем весь смысл заявки: поменял хоть одно поле — это новая заявка."""
    fields = body.model_dump(exclude={"assisted", "pickup_point_id"})
    recent = session.exec(
        select(RideRequest).where(
            RideRequest.passenger_id == passenger_id,
            RideRequest.status == "active",
            RideRequest.created_at >= utcnow() - timedelta(seconds=_DUPLICATE_WINDOW_SEC),
        ).order_by(RideRequest.id.desc()).limit(20)
    ).all()
    for r in recent:
        if r.traveler_origin == traveler_origin and all(getattr(r, k, None) == v for k, v in fields.items()):
            return r
    return None


@router.post("/requests", response_model=RideRequest)
def create_request(body: RequestIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    origin = None if (body.for_relative_name or "").strip() else "self"
    return _create_request(body, user, session, origin)


@router.get("/requests/capabilities")
def request_capabilities():
    return {"for_another": True, "child_restraint_offer": request_child_restraint.enabled()}


@router.post("/requests/for-another", response_model=RideRequest)
def create_request_for_another(
    body: RequestForAnotherIn, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    return _create_request(body, user, session, "other")


def _create_request(body: RequestIn, user: User, session: Session, traveler_origin: str | None):
    child_fields = {}
    if body.child_restraint_request is not None:
        child_fields = request_child_restraint.request_fields(
            body.child_restraint_request, body.seats, traveler_origin == "self" and body.category == RideCategory.regular,
        )
        body.child_seat = True
    # Заявка «посылка/груз» — та же новая доставка, что и поездка этой категории: выключатель
    # посылок закрывает и её (приёмка волны 1, 16.10.2026; замок — `features.py`).
    guard_delivery_ride(body.category)
    pilot = rideshare_pilot_route.active_policy()
    pilot_issue = pilot.issue(body.from_city, body.to_city, body.category) if pilot is not None else None
    closed = rideshare_off_for(body.category) or pilot_issue is not None
    ensure_active(session, user.id)   # пауза лестницы «Справедливости» (§2) блокирует новую заявку
    # Анти-флуд: каждая заявка будит пушем водителей, караулящих это направление
    # (notify_request_watchers ниже). Без потолка один человек рассылал их сотнями (аудит 2026-08-06).
    # Считаем ЖИВЫЕ, а не просто активные: иначе пятнадцать прошлогодних заявок запирали бы
    # человека навсегда — потолок превращался в пожизненный запрет.
    guard_open_items(session, RideRequest.id, RideRequest.passenger_id == user.id,
                     *live_request_conds(),
                     limit=settings.flood_active_requests_max,
                     ru=TOO_MANY_REQUESTS[0], ba=TOO_MANY_REQUESTS[1])
    # …и потолок на ТЕМП. Тот, что выше, считает живые заявки — а отмена освобождает место,
    # и цикл «создал → отменил» шёл бесконечно. Каждая заявка «нужна помощь» уходит Александру
    # в Telegram: 40 заявок = 40 сообщений, и настоящий срочный вызов тонет среди них
    # (проверено запросом, аудит 2026-08-12, волна 49). Отменённые из счёта не исчезают.
    guard_burst(session, RideRequest.id, RideRequest.created_at, RideRequest.passenger_id == user.id,
                per_minute=settings.flood_create_per_minute,
                ru=TOO_FAST_CREATING[0], ba=TOO_FAST_CREATING[1])
    # Телефон близкого от старых клиентов («Телефон близкого: …», «Заказ за близкого · …») —
    # убираем ДО модерации, двойного тапа, записи и Telegram админу: сервер не верит клиенту (§8).
    body.comment = strip_legacy_relative_phone(body.comment)
    # Модерация открытого поля. Комментарий заявки видит вся лента водителей района — это
    # публичное объявление, а не личный чат. Проверка стояла на правке заявки (edit_request),
    # на отклике и на заявке от админа, а на самом создании её не было: пока человек не зайдёт
    # и не отредактирует заявку, ни счётчик меток, ни админ-пульс о тексте не узнают
    # (аудит 2026-08-07). Как везде: ПОМЕЧАЕМ, текст не режем и сохранение не рвём.
    #
    # Открытая расшифровка проверяется вместе с комментарием. Имя близкого хранится в своей заявке.
    if not closed:
        moderate_open_text(_visible_request_text(body), user.id)
    # Желаемое время → наивный UTC (разбор №2): без этого заявка «на 10:00» жила в ленте
    # до 17:00 по Уфе. Время без пояса от старых версий приложения считаем местным.
    body.desired_at = client_dt_to_utc(body.desired_at)
    # Геокодим концы маршрута (для карты водителя и радиус-поиска заявок) — как у POST /rides.
    frm = to = (None, None)
    if not closed:
        frm = geocode_city(body.from_city) or (None, None)
        to = geocode_city(body.to_city) or (None, None)
    # Двойной тап (аудит 2026-08-06). Тот же гард, что у посылок с 2026-08-03: лаг сети или
    # авто-ретрай POST при обрыве — и в ленте водителей две одинаковые заявки. Водители
    # откликаются на обе, пассажир разбирается с двумя переписками об одной поездке.
    # Дедуп по содержимому в коротком окне; «поправил и отправил заново» отличается полем
    # и проходит как новая. Лочим строку пассажира — иначе два запроса пройдут SELECT разом.
    session.exec(select(User).where(User.id == user.id).with_for_update()).first()
    twin = _recent_twin_request(session, user.id, body, traveler_origin)
    if twin is not None:
        return twin
    guard_rideshare(body.category)
    rideshare_pilot_route.require_admitted(pilot_issue)

    values = body.model_dump(exclude={"assisted", "pickup_point_id", "child_restraint_request"})
    values.update(child_fields)
    req = RideRequest(
        passenger_id=user.id,
        traveler_origin=traveler_origin,
        **values,
        from_lat=frm[0], from_lng=frm[1], to_lat=to[0], to_lng=to[1],
    )
    session.add(req)
    session.commit()
    session.refresh(req)
    # F14: выбрана точка сбора из подсказок → поднимаем её в справочнике (usage_count).
    if body.pickup_point_id:
        record_pickup_choice(session, city=req.from_city, point_id=body.pickup_point_id)
    notify_map_changed()   # новая заявка → оранжевый маркер появится на карте live
    if not wheelchair_vehicle_unconfirmed(req):
        notify_request_watchers(session, req)   # G3: пуш водителям, караулящим это направление (best-effort)
    # Срочно/помощь — сразу уведомляем админа, чтобы не упустить время (пожилому может быть нужно срочно).
    if body.assisted or req.category == RideCategory.urgent:
        notify_admin_telegram(
            f"🆕 Заявка — нужна помощь{' (СРОЧНО)' if req.category == RideCategory.urgent else ''}\n"
            f"От: {user.name or user.phone}\n{req.from_city} → {req.to_city}\n"
            f"{req.comment or '—'}\n→ Кабинет админа → Отклики по заявке #{req.id}"
        )
    return req


@router.get("/requests/near")
def requests_near(
    from_city: Optional[str] = None,
    to_city: Optional[str] = None,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    radius_km: Optional[float] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Активные заявки пассажиров рядом — водитель видит, кто ищет попутку на его маршруте (зеркало /rides/near).
    Координаты клиента (lat/lng) → дистанция до точки отправления заявки + опц. фильтр радиуса.
    Приватность: отдаём только город/точку отправления + имя, без телефона/точного адреса."""
    # Карта предлагает немедленный отклик. Закрытые заявки остаются в обычной ленте и у пассажира.
    q = select(RideRequest).where(
        *live_request_conds(), *_open_category_conds(),
        or_(RideRequest.category.in_(DELIVERY_RIDE_CATEGORIES),
            and_(RideRequest.wheelchair.is_not(True), RideRequest.wheelchair_type.is_(None))),
    )
    if from_city:
        cond = _city_match(RideRequest.from_city, session, from_city)
        if cond is not None:
            q = q.where(cond)
    if to_city:
        cond = _city_match(RideRequest.to_city, session, to_city)
        if cond is not None:
            q = q.where(cond)
    # PostGIS-префильтр по радиусу (postgres + координаты) — как у /rides/near; иначе Python-haversine ниже.
    if lat is not None and lng is not None and radius_km is not None and session.bind.dialect.name == "postgresql":
        try:
            ids = [row[0] for row in session.execute(text(
                "SELECT id FROM riderequest WHERE from_lat IS NULL OR "
                "ST_DWithin(ST_MakePoint(from_lng, from_lat)::geography, "
                "ST_MakePoint(:lng, :lat)::geography, :r)"
            ), {"lng": lng, "lat": lat, "r": radius_km * 1000.0}).all()]
            q = q.where(RideRequest.id.in_(ids)) if ids else q.where(RideRequest.id.is_(None))
        except Exception as e:  # noqa: BLE001 — нет PostGIS/ошибка → Python-фолбэк ниже
            session.rollback()  # снять aborted-транзакцию, иначе следующий запрос упадёт InFailedSqlTransaction
            log.warning(f"[GEO] requests PostGIS prefilter skipped: {type(e).__name__}")   # в str(e) — SQL с координатами
    reqs = session.exec(q.order_by(RideRequest.id.desc())).all()
    pilot = rideshare_pilot_route.active_policy()
    if pilot is not None:
        reqs = [request for request in reqs if pilot.allows_route(request)]
    pax = {u.id: u for u in session.exec(select(User).where(User.id.in_({r.passenger_id for r in reqs}))).all()} if reqs else {}
    is_insider = trust_level(session, user) >= INSIDER_LEVEL   # заявки «только для своих» видит лишь L3
    # Кого не показываем: заблокированные + пассажиры на паузе §2. Общим множеством, как в
    # ленте водителя. Раньше тут стояла только блокировка, и заявка человека на паузе висела
    # «рядом» как живая — принять отклик он всё равно не может (аудит 2026-08-08, волна 72).
    hidden = hidden_author_ids(session, user)
    items: list = []
    for r in reqs:
        if r.passenger_id in hidden and (user is None or r.passenger_id != user.id):
            continue
        if getattr(r, "only_trusted", False) and not is_insider and r.passenger_id != user.id:
            continue
        dist = None
        if lat is not None and lng is not None:
            c = (r.from_lat, r.from_lng) if r.from_lat is not None and r.from_lng is not None else CITY_COORDS.get(r.from_city)
            if c:
                dist = round(haversine_km(lat, lng, c[0], c[1]), 1)
        if radius_km is not None and dist is not None and dist > radius_km:
            continue
        passenger = pax.get(r.passenger_id)
        items.append({
            "id": r.id,
            "passenger_name": (passenger.name if passenger else "") or "Пассажир",
            "from_city": r.from_city,
            "to_city": r.to_city,
            # Приватность (152-ФЗ): отдаём ОКРУГЛённую точку (~1 км), не точный адрес пассажира.
            # Достаточно для маркера/радиуса; точную точку встречи стороны согласуют в чате.
            "from_lat": round(r.from_lat, 2) if r.from_lat is not None else None,
            "from_lng": round(r.from_lng, 2) if r.from_lng is not None else None,
            "desired_at": r.desired_at,
            "seats": r.seats,
            "child_seat": request_child_restraint.applies(r),
            "child_restraint_request": r.child_restraint_request,
            # Тот же свободный текст, что в ленте (`/requests/feed`), и та же мойка: маркер
            # «ищет попутку» видит любой вошедший, а в комментарии бывают адрес и чужой
            # телефон («за маму, звони 917…»). Раньше лента мылась, а карта — нет (приёмка
            # PR168, 17.10). Свой текст человек видит целиком.
            "comment": r.comment if r.passenger_id == user.id else scrub_text(r.comment or ""),
            "distance_km": dist,
        })
    total = len(items)
    if limit is not None:
        items = items[max(0, offset):max(0, offset) + max(1, min(limit, 200))]
    return {"count": total, "items": items}


class AdminRequestIn(BaseModel):
    phone: str = Field(..., max_length=32)
    name: str = Field("", max_length=120)
    from_city: str = Field(..., max_length=120)
    to_city: str = Field(..., max_length=120)
    desired_at: Optional[datetime] = None
    seats: int = Field(1, ge=1, le=8)
    comment: str = Field("", max_length=2000)


@router.post("/admin/request-for-phone", response_model=RideRequest)
def admin_request_for_phone(body: AdminRequestIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Админ создаёт заявку ЗА пользователя по телефону (после звонка «перезвоните мне»).
    Находит/создаёт юзера по номеру → заводит заявку → водители видят её как обычную."""
    guard_rideshare()
    rideshare_pilot_route.require_new_route(body.from_city, body.to_city, RideCategory.regular)
    phone = body.phone.strip()
    if not phone:
        raise herr(400, "Нужен телефон", "Телефон кәрәк")
    target = session.exec(select(User).where(User.phone == phone)).first()
    if not target:
        target = User(phone=phone, name=body.name or "Пользователь", verified=False)
        session.add(target)
        session.commit()
        session.refresh(target)
    # Модерация открытого поля. В личном чате попутки телефон не трогаем (соседи так и
    # договариваются), но заявку и отклик видят ВСЕ — это уже публичное объявление,
    # и номер там висит для кого угодно. Помечаем, текст не меняем, сохранение не рвём.
    # Исключение одно — телефон близкого в формате старых клиентов: его меняем на метку (§8).
    body.comment = strip_legacy_relative_phone(body.comment)
    moderate_open_text(body.comment, target.id, place="request", session=session)
    req = RideRequest(
        passenger_id=target.id, from_city=body.from_city, to_city=body.to_city,
        desired_at=client_dt_to_utc(body.desired_at), seats=body.seats, comment=body.comment,
        for_relative_name=(body.name or None),
        traveler_origin="self",
    )
    session.add(req)
    session.commit()
    session.refresh(req)
    # Действие ЗА человека: админ мог и завести ему аккаунт по звонку. Телефон в лог не идёт (§8),
    # только идентификаторы — по ним всё поднимается из базы (аудит 2026-08-06).
    admin_action(user.id, "request.create_for_user", request_id=req.id, target_user=target.id)
    return req


@router.get("/requests/mine", response_model=List[RideRequest])
def my_requests(
    limit: Optional[int] = None,        # пагинация (опц., None = все — обратносовместимо)
    offset: int = 0,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    q = select(RideRequest).where(RideRequest.passenger_id == user.id)
    if limit is not None:   # порядок добавляем только при пагинации (дефолт — как было)
        q = q.order_by(RideRequest.id.desc()).offset(max(0, offset)).limit(max(1, min(limit, 200)))
    return session.exec(q).all()


class RequestEditIn(BaseModel):
    """F3: правка своей активной заявки. Все поля опциональны — меняется только присланное."""
    from_city: Optional[str] = Field(None, max_length=120)
    to_city: Optional[str] = Field(None, max_length=120)
    desired_at: Optional[datetime] = None
    seats: Optional[int] = Field(None, ge=1, le=8)
    max_price: Optional[int] = Field(None, ge=0, le=1_000_000)
    comment: Optional[str] = Field(None, max_length=2000)
    child_restraint_request: ChildRestraintCount | None = None

    @model_validator(mode="before")
    @classmethod
    def keep_wheelchair_requirement(cls, values):
        if isinstance(values, dict) and values.keys() & {"wheelchair", "wheelchair_type"}:
            raise herr(409, "Чтобы изменить условие по коляске, создай новую заявку.",
                        "Коляска буйынса шартты үҙгәртеү өсөн яңы заявка төҙө.",
                        code="request_wheelchair_type_change_requires_new_request")
        return values


@router.patch("/requests/{request_id}", response_model=RideRequest)
@router.post("/requests/{request_id}/edit", response_model=RideRequest)   # алиас: Android HttpURLConnection не умеет PATCH
def edit_request(request_id: int, body: RequestEditIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """F3: пассажир правит свою заявку (опечатка в маршруте/времени была неисправимой —
    только отмена и пересоздание). Править можно ТОЛЬКО активную (matched уже стала поездкой).
    Смена маршрута перегеокодит концы (карта водителя показывает верную точку)."""
    req = session.get(RideRequest, request_id)
    if not req:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    if req.passenger_id != user.id and user.role != UserRole.admin:
        raise herr(403, "Можно править только свою заявку", "Тик үҙ заявкаңды ғына төҙәтеп була")
    if req.status != "active":
        raise herr(400, "Править можно только активную заявку", "Тик актив заявканы ғына төҙәтеп була")
    guard_rideshare(req.category)
    child_fields = {}
    effective_seats = body.seats if body.seats is not None else req.seats
    if "child_restraint_request" in body.model_fields_set:
        if req.passenger_id != user.id or not req.can_request_child_restraint or not request_child_restraint.enabled():
            raise request_child_restraint.refused("unavailable")
        proposed = request_child_restraint.request_fields(body.child_restraint_request, effective_seats,
                                                          req.can_request_child_restraint)
        child_fields = {name: value for name, value in proposed.items() if getattr(req, name) != value}
    elif (body.seats is not None and req.child_restraint_request
          and sum(req.child_restraint_request.values()) > effective_seats):
        raise herr(422, "Сначала уточни число кресел и бустеров.", "Тәүҙә ултырғыстар һәм бустерҙар һанын билдәлә.",
                   code="child_restraint_request_count")
    # У поездки эта планка стоит давно: с живыми бронями нельзя менять время, число мест
    # и поднимать цену. У заявки её не было вовсе (волна 118) — и выходило вот что: водитель
    # назвал 400 ₽ за «Баймак → Сибай завтра в 8», пассажир тихо переписал заявку на
    # «Магнитогорск через час, 4 места» и нажал «Принять». Водитель оказывался связан сделкой,
    # которой не называл, а отказаться — значит получить удар по «Надёжности» за позднюю отмену.
    живые = session.exec(select(RequestResponse).where(
        RequestResponse.request_id == req.id,
        RequestResponse.status.in_(LIVE_RESPONSE_STATUSES),
    ).limit(1)).first()
    if живые:
        существенное = ("from_city", "to_city", "desired_at", "seats")
        меняют = [f for f in существенное
                  if getattr(body, f) is not None and getattr(body, f) != getattr(req, f)]
        # Цену вверх тоже нельзя: водитель торговался за другую сумму.
        if body.max_price is not None and req.max_price is not None and body.max_price > req.max_price:
            меняют.append("max_price")
        if меняют:
            raise herr(409, "На заявку уже откликнулись — маршрут, время, места и цену менять поздно. "
                            "Отмени заявку и создай новую.",
                       "Заявкаға инде яуап биргәндәр — юлды, ваҡытты, урындарҙы һәм хаҡты үҙгәртергә һуң. "
                       "Заявканы кире алып, яңыһын төҙө.")
    if body.from_city is not None or body.to_city is not None:
        rideshare_pilot_route.require_new_route(
            body.from_city if body.from_city is not None else req.from_city,
            body.to_city if body.to_city is not None else req.to_city,
            req.category,
        )
    changed = False
    body.desired_at = client_dt_to_utc(body.desired_at)   # правка времени — то же соглашение, что и создание
    body.comment = strip_legacy_relative_phone(body.comment)   # телефон близкого от старых клиентов — как при создании
    moderate_open_text(body.comment, req.passenger_id, place="request", ref_id=req.id, session=session)   # правка — тот же путь, что создание
    if child_fields:
        if session.get_bind().dialect.name == "sqlite":
            session.execute(update(RideRequest).where(RideRequest.id == request_id)
                            .values(status=RideRequest.status).execution_options(synchronize_session=False))
        session.exec(select(RideRequest.id).where(RideRequest.id == request_id).with_for_update()).first()
        if session.exec(select(RequestResponse.id).where(RequestResponse.request_id == request_id,
                        RequestResponse.status.in_(LIVE_RESPONSE_STATUSES)).limit(1)).first() is not None:
            raise herr(409, "Водитель уже откликнулся. Уточни кресло в новой заявке.",
                       "Йөрөтөүсе яуап биргән инде. Ултырғыс һанын яңы ғаризала күрһәт.",
                       code="request_child_restraint_offer_changed")
        for name, value in child_fields.items():
            setattr(req, name, value)
        changed = True
    for field in ("from_city", "to_city", "desired_at", "seats", "max_price", "comment"):
        val = getattr(body, field)
        if val is not None and val != getattr(req, field):
            setattr(req, field, val)
            changed = True
    if not changed:
        return req if req.passenger_id == user.id else req.model_copy(update={"for_relative_name": None})
    # Маршрут мог смениться → перегеокодим концы (иначе маркер заявки останется в старом городе).
    if body.from_city is not None:
        frm = geocode_city(req.from_city) or (None, None)
        req.from_lat, req.from_lng = frm
    if body.to_city is not None:
        to = geocode_city(req.to_city) or (None, None)
        req.to_lat, req.to_lng = to
    with session.no_autoflush:
        revised = session.execute(update(RideRequest).where(RideRequest.id == req.id, RideRequest.status == "active",
                                  RideRequest.traveler_revision == req.traveler_revision)
                                  .values(traveler_revision=func.coalesce(RideRequest.traveler_revision, 0) + 1)
                                  .execution_options(synchronize_session=False))
    if revised.rowcount != 1:
        session.rollback()
        raise herr(409, "Заявка уже изменилась. Обнови её.", "Ғариза үҙгәргән инде. Уны яңырт.")
    session.add(req)
    session.commit()
    session.refresh(req)
    notify_map_changed()   # маркер/карточка заявки обновится live
    return req if req.passenger_id == user.id else req.model_copy(update={"for_relative_name": None})


@router.post("/requests/{request_id}/cancel", response_model=RideRequest)
def cancel_request(request_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Пассажир отменяет свою заявку → статус `cancelled`. Отменённая уходит из ленты
    водителей (/requests/feed и /requests/near отдают только active). Только владелец (или админ)."""
    req = session.exec(
        select(RideRequest).where(RideRequest.id == request_id)
        .with_for_update().execution_options(populate_existing=True)
    ).first()
    if not req:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    if req.passenger_id != user.id and user.role != UserRole.admin:
        raise herr(403, "Можно отменить только свою заявку", "Тик үҙ заявкаңды ғына кире алып була")
    if req.status == "cancelled":
        return req if req.passenger_id == user.id else req.model_copy(update={"for_relative_name": None})
    # Отменить можно активную И уже сведённую (matched) заявку. Из matched раньше не вело НИ ОДНОЙ
    # двери: отмена и правка требуют active, ночная чистка тоже смотрит только на active — и если
    # сделка развалилась (бронь отменили, водитель пропал), объявление «ищу машину» висело «в работе»
    # вечно, а чужие отклики на нём навсегда оставались offered (аудит 2026-08-07).
    # Бронь и поездку это не трогает: заявка — объявление, а не сама поездка, их отменяют отдельно.
    if req.status not in ("active", "matched"):
        raise herr(400, "Заявку уже нельзя отменить", "Заявканы инде кире алып булмай")
    req.status = "cancelled"
    session.add(req)
    notifications = close_open_responses(session, req, kept_id=None, reason="cancelled")
    session.commit()
    session.refresh(req)
    for note in notifications:
        send_recorded_notification(session, note)
    notify_map_changed()   # оранжевый маркер заявки уходит с карты live
    return req if req.passenger_id == user.id else req.model_copy(update={"for_relative_name": None})


# ---------------- Заявки ↔ водители: лента, отклики, принятие ----------------

def request_prefs(r) -> list:
    """Активные условия/предпочтения заявки → список ключей (клиент рисует чипы). Порядок стабилен."""
    out = []
    if getattr(r, "women_only", False): out.append("women")
    if getattr(r, "child_seat", False): out.append("child")
    if getattr(r, "pets", False): out.append("pets")
    if getattr(r, "wheelchair", False): out.append("wheelchair")
    if getattr(r, "baggage", False): out.append("baggage")
    if getattr(r, "non_smoking", False): out.append("nosmoke")
    if getattr(r, "air_conditioner", False): out.append("ac")
    return out


class RequestFeedOut(BaseModel):
    id: int
    passenger_name: str
    passenger_avatar: str = ""
    from_city: str
    to_city: str
    desired_at: Optional[datetime]
    seats: int
    comment: str
    responded: bool                          # уже откликался ли текущий водитель
    my_response_id: Optional[int] = None      # id своего отклика (чтобы можно было отозвать); null если не откликался
    prefs: list = []                          # условия заявки (women/child/pets/wheelchair/baggage/nosmoke/ac)
    wheelchair_type: WheelchairType | None = None
    wheelchair_vehicle_unconfirmed: bool = False
    # Насколько заявка уводит водителя с его собственного маршрута, км (округлено).
    # None = посчитать нечем: у водителя нет активных поездок или где-то нет координат.
    # Клиент показывает «+40 км крюк» и убирает явную ерунду наверх списка.
    detour_km: Optional[int] = None
    # Контекст для премиальной карточки водителя. Только уже публичные/агрегированные факты:
    # точных координат, телефона и автора отдельных оценок здесь по-прежнему нет.
    max_price: Optional[int] = None
    distance_km: Optional[float] = None
    category: str = "regular"
    passenger_rating: Optional[float] = None
    passenger_rating_count: int = 0
    passenger_verified: bool = False
    child_seat: bool = False
    child_restraint_request: ChildRestraintCount | None = None
    matched_ride_id: Optional[int] = None
    matched_ride_from_city: Optional[str] = None
    matched_ride_to_city: Optional[str] = None
    matched_ride_depart_at: Optional[datetime] = None
    matched_pickup_stop: Optional[str] = None
    matched_dropoff_stop: Optional[str] = None
    # RS-02 Б: цена участка заявки на своём рейсе в рублях (D7), если рейс подобран.
    matched_segment_price: Optional[int] = None


def _detour_km(req, rides: list) -> Optional[int]:
    """Минимальный крюк по всем активным поездкам водителя, км. None — считать не из чего.

    Зачем: водителю сыпались заявки без всякой связи с его маршрутом, и он читал каждую
    руками. Живая жалоба на 823 голоса (r/luftablassen): человек 15 лет возит попутчиков, а
    его просят выехать на 4 часа позже, из другого города и в пункт, которого рядом с
    маршрутом нет. Такие «предложения» и выжигают водителей — а их у нас на старте мало.

    Крюк = (доехать до пассажира + провезти его + вернуться на свой маршрут) − прямой путь.
    Это грубая оценка по прямой, без дорог: она нужна, чтобы отличить «по пути» от «в другую
    сторону», а не чтобы печатать точный километраж.
    """
    if req.from_lat is None or req.from_lng is None or req.to_lat is None or req.to_lng is None:
        return None
    best: Optional[float] = None
    for ride in rides:
        if ride.from_lat is None or ride.from_lng is None or ride.to_lat is None or ride.to_lng is None:
            continue
        direct = haversine_km(ride.from_lat, ride.from_lng, ride.to_lat, ride.to_lng)
        through = (
            haversine_km(ride.from_lat, ride.from_lng, req.from_lat, req.from_lng)
            + haversine_km(req.from_lat, req.from_lng, req.to_lat, req.to_lng)
            + haversine_km(req.to_lat, req.to_lng, ride.to_lat, ride.to_lng)
        )
        extra = max(0.0, through - direct)
        if best is None or extra < best:
            best = extra
    return None if best is None else int(round(best))


# Потолок строк, которые лента/подбор просматривают за один запрос (10 порций по FEED_MAX). Порции
# вместо одного `limit(FEED_MAX)` нужны, чтобы подходящее не терялось за 200 посторонними, но стоимость
# запроса обязана быть ограничена: сверка маршрута идёт в Python по каждой паре «заявка × рейс»
# (ревью PR190, 23.10.2026). Базе отдаём всё, что она умеет отсеять сама (день, категория, места).
_SCAN_MAX = FEED_MAX * 10


@dataclass
class _ScanState:
    partial: bool = False

    def apply(self, response: Response) -> None:
        if self.partial:
            response.headers["X-Yuldash-Partial"] = "1"


def _ride_chunks(session, query, scan: _ScanState | None = None):
    """Ограниченная память, без OFFSET: следующая порция после (выезд, id); не больше `_SCAN_MAX` строк."""
    after, scanned = None, 0
    while scanned < _SCAN_MAX:
        page = query
        if after is not None:
            depart, rid = after
            page = page.where(or_(Ride.depart_at > depart, and_(Ride.depart_at == depart, Ride.id > rid)))
        rows = session.exec(page.order_by(Ride.depart_at, Ride.id).limit(min(FEED_MAX, _SCAN_MAX - scanned))).all()
        if not rows:
            return
        scanned += len(rows)
        after = (rows[-1].depart_at, rows[-1].id)
        if scan is not None and scanned >= _SCAN_MAX:
            depart, rid = after
            extra = query.where(or_(Ride.depart_at > depart, and_(Ride.depart_at == depart, Ride.id > rid)))
            scan.partial |= session.exec(extra.limit(1)).first() is not None
        yield rows


def _request_chunks(session, query, scan: _ScanState | None = None):
    """Новые заявки первыми, порциями; не больше `_SCAN_MAX` строк за запрос."""
    before, scanned = None, 0
    while scanned < _SCAN_MAX:
        page = query if before is None else query.where(RideRequest.id < before)
        rows = session.exec(page.order_by(RideRequest.id.desc()).limit(min(FEED_MAX, _SCAN_MAX - scanned))).all()
        if not rows:
            return
        scanned += len(rows)
        before = rows[-1].id
        if scan is not None and scanned >= _SCAN_MAX:
            extra = query.where(RideRequest.id < before)
            scan.partial |= session.exec(extra.limit(1)).first() is not None
        yield rows


def _on_route_scope(session, user, scan: _ScanState | None = None):
    """Необходимые условия, при которых заявка вообще может лечь на рейс этого водителя («по пути»).

    `request_segments.segment` отбрасывает рейс, если не совпали категория, день выезда (по местному
    времени) или не хватает мест, — так что заявки вне этих условий в «по пути» не попадут никогда, и
    база может не отдавать их Python-у на сверку маршрута. Результат ленты от этого не меняется.
    None — у водителя нет подходящих рейсов (лента «по пути» пуста)."""
    rows = session.exec(
        select(Ride.category, Ride.depart_at, Ride.seats_left, Ride.seats_free_max)
        .where(Ride.driver_id == user.id, Ride.status == RideStatus.active, Ride.boarding_closed.is_(False),
               Ride.depart_at >= utcnow() - timedelta(hours=2))
        .limit(_SCAN_MAX + 1)
    ).all()
    if len(rows) > _SCAN_MAX:
        if scan is not None:
            scan.partial = True
        rows = rows[:_SCAN_MAX]
    rows = [row for row in rows if row[1] is not None]
    if not rows:
        return None
    days = sorted({local_date(depart) for _cat, depart, _min, _max in rows})
    windows = []                                   # подряд идущие дни склеиваем в одно окно
    for day in days:
        start, end = local_day_bounds_utc(day)
        if windows and windows[-1][1] == start:
            windows[-1] = (windows[-1][0], end)
        else:
            windows.append((start, end))
    # RS-02 А: «хоть на одном участке» — максимум из худшего (весь путь) и лучшего участка.
    return ({cat for cat, _depart, _min, _max in rows}, windows,
            max(max(int(mn or 0), int(mx or 0)) for _cat, _depart, mn, mx in rows))


def _feed_route_choices(session, user, reqs, passengers, entry, memo=None, scan=None):
    """Первая точная поездка по времени/id; крюк остаётся отдельной оценкой по всем рейсам."""
    choices, detours = {}, {}
    query = select(Ride).where(Ride.driver_id == user.id, Ride.status == RideStatus.active,
                               Ride.depart_at >= utcnow() - timedelta(hours=2))
    pilot = rideshare_pilot_route.active_policy(entry)
    for rides in _ride_chunks(session, query, scan):
        if pilot is not None:
            rides = [ride for ride in rides if pilot.allows_route(ride)]
        for req in reqs:
            detour = _detour_km(req, rides)
            if detour is not None:
                detours[req.id] = min(detours.get(req.id, detour), detour)
            if req.id in choices:
                continue
            for ride in rides:
                section = request_segments.segment(ride, req, entry, memo)
                passenger = passengers.get(req.passenger_id)
                if section is None or passenger is None:
                    continue
                if ride.only_trusted and trust_level(session, passenger) < INSIDER_LEVEL:
                    continue
                if ride.women_only and (request_traveler_mode(req) != "self" or gender_of(passenger) != "female"):
                    continue
                choices[req.id] = (ride, section)
                break
    return choices, detours


@router.get("/requests/feed", response_model=List[RequestFeedOut])
def requests_feed(response: Response, on_route: bool = False, user: User = Depends(current_user),
                  session: Session = Depends(get_session)):
    """Активные заявки пассажиров — для водителей (откликнуться). Без своих и заблокированных."""
    scan = _ScanState()
    query = select(RideRequest).where(*live_request_conds(), *_open_category_conds(),
                                      RideRequest.passenger_id != user.id)
    if on_route:
        # «По пути» — только заявки, которые могут лечь на рейс водителя: категория, день, места.
        # Остальные Python-у на сверку маршрута не отдаём (результат ленты тот же, работы меньше).
        scope = _on_route_scope(session, user, scan)
        if scope is None:
            scan.apply(response)
            return []
        categories, windows, max_seats = scope
        query = query.where(
            RideRequest.category.in_(categories), RideRequest.seats <= max_seats,
            or_(RideRequest.desired_at.is_(None),
                *[and_(RideRequest.desired_at >= start, RideRequest.desired_at < end)
                  for start, end in windows]),
        )
    docs_status = None
    if user.verified or user.role == UserRole.driver:
        docs_status = session.exec(select(DriverProfile.docs_status).where(DriverProfile.user_id == user.id)).first()
    verified_driver = user.verified and docs_status == "verified"
    legacy_driver = user.role == UserRole.driver and docs_status is None
    can_see_wheelchair_type = (verified_driver or legacy_driver) and not account_paused(session, user.id, refresh=False)
    hidden = hidden_author_ids(session, user)
    is_insider = trust_level(session, user) >= INSIDER_LEVEL
    entry = snapshot_cached()
    memo = {}   # сверка маршрута (рейс, откуда, куда) — одна на запрос, а не на каждую заявку
    pilot = rideshare_pilot_route.active_policy(entry)
    out = []
    for batch in _request_chunks(session, query, scan):
        reqs = [r for r in batch if r.passenger_id not in hidden
                and (not r.only_trusted or is_insider)
                and (not r.women_only or gender_of(user) == "female")
                and (pilot is None or pilot.allows_route(r))]
        if not reqs:
            continue
        pax = {u.id: u for u in session.exec(select(User).where(
            User.id.in_({r.passenger_id for r in reqs}))).all()}
        choices, detours = _feed_route_choices(session, user, reqs, pax, entry, memo, scan)
        if on_route:
            reqs = [r for r in reqs if r.id in choices]
        if not reqs:
            continue
        ratings = users_rating_agg(session, {r.passenger_id for r in reqs})
        mine = {rr.request_id: rr.id for rr in session.exec(select(RequestResponse).where(
            RequestResponse.driver_id == user.id, RequestResponse.request_id.in_([r.id for r in reqs]),
            RequestResponse.status != "withdrawn")).all()}
        for r in reqs:
            if r.passenger_id in hidden:
                continue
            if getattr(r, "only_trusted", False) and not is_insider:
                continue
            if r.women_only and gender_of(user) != "female":
                continue
            match, section = choices.get(r.id, (None, None))
            if on_route and match is None:
                continue
            p = pax.get(r.passenger_id)
            rating, rating_count = ratings.get(r.passenger_id, (0.0, 0))
            start = ((r.from_lat, r.from_lng)
                     if r.from_lat is not None and r.from_lng is not None
                     else CITY_COORDS.get(r.from_city))
            finish = ((r.to_lat, r.to_lng)
                      if r.to_lat is not None and r.to_lng is not None
                      else CITY_COORDS.get(r.to_city))
            route_km = (round(haversine_km(start[0], start[1], finish[0], finish[1]), 1)
                        if start is not None and finish is not None else None)
            out.append(RequestFeedOut(
                id=r.id, passenger_name=(p.name if p and p.name else "Пассажир"),
                passenger_avatar=(p.avatar_url if p else ""),
                from_city=r.from_city, to_city=r.to_city, desired_at=r.desired_at,
                # Свободный комментарий заявки чистим той же мойкой, что и объявления поездок
                # (волна 138): женщина пишет «жду у дома, ул. Ленина 12, звони +7 999…», и это
                # читали ВСЕ зарегистрированные — двести заявок на экране, адреса и телефоны
                # подряд. Ориентир «жду у дома» остаётся, номер дома и телефон — нет: их водитель
                # получает, когда пассажирка приняла именно его отклик.
                seats=r.seats, comment=scrub_text(r.comment), responded=(r.id in mine),
                my_response_id=mine.get(r.id),
                prefs=request_prefs(r),
                wheelchair_type=r.wheelchair_type if can_see_wheelchair_type else None,
                wheelchair_vehicle_unconfirmed=wheelchair_vehicle_unconfirmed(r),
                child_seat=r.child_seat, child_restraint_request=r.child_restraint_request,
                detour_km=detours.get(r.id),
                max_price=r.max_price,
                distance_km=route_km,
                category=r.category.value if hasattr(r.category, "value") else str(r.category),
                matched_ride_id=match.id if match else None,
                matched_ride_from_city=match.from_city if match else None,
                matched_ride_to_city=match.to_city if match else None,
                matched_ride_depart_at=match.depart_at if match else None,
                matched_pickup_stop=(section[0] or match.from_city) if match else None,
                matched_dropoff_stop=(section[1] or match.to_city) if match else None,
                matched_segment_price=(ride_seats.segment_price(match, section[0], section[1])
                                       if match else None),
                passenger_rating=(round(rating, 1) if rating_count > 0 else None),
                passenger_rating_count=rating_count,
                passenger_verified=bool(p and p.verified),
            ))
            if len(out) >= FEED_MAX:
                scan.apply(response)
                return out
    scan.apply(response)
    return out


class RespondIn(BaseModel):
    price: int = Field(0, ge=0, le=1_000_000)              # цена ≥0, потолок — защита от отрицательной/мусорной суммы в брони
    comment: str = Field("", max_length=500)
    ride_id: Optional[int] = Field(None, gt=0)
    child_restraint_confirmed: bool = False
    child_restraint_offer_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def _guard_request_parties(session, req, driver):
    """Внутри команды с блокировками проверки читают паузу без пересчёта и коммита."""
    if driver is None or req.passenger_id == driver.id:
        raise herr(409, "Это предложение недоступно", "Был тәҡдим мөмкин түгел")
    if not may_ride_together(session, req.passenger_id, driver.id, refresh=False):
        raise herr(409, "Сейчас эту поездку оформить не получится. Заявка активна — дождись другого отклика.",
                   "Хәҙер был сәфәрҙе асып булмай. Заявка актив — башҡа яуапты көт.")
    if req.women_only:
        guard_women_only(driver, msg=MSG_WOMEN_ONLY_RESPOND)
    if req.only_trusted and trust_level(session, driver, refresh=False) < INSIDER_LEVEL:
        raise herr(403, "Заявка только для своих", "Заявка тик үҙ кешеләр өсөн")


def _bound_section(session, req, driver, ride):
    """Все применимые правила обычной брони повторно действуют на предложении своего рейса."""
    _guard_request_parties(session, req, driver)
    if session.exec(select(RideRequest.id).where(RideRequest.id == req.id, *live_request_conds())).first() is None:
        raise herr(409, "Заявка уже закрыта или её время прошло", "Заявка ябылған йәки уның ваҡыты үткән инде")
    if ride.driver_id != driver.id:
        raise herr(403, "Предложить можно только свой рейс", "Тик үҙ рейсыңды ғына тәҡдим итеп була")
    passenger = session.get(User, req.passenger_id)
    if passenger is None:
        raise herr(409, "Это предложение недоступно", "Был тәҡдим мөмкин түгел")
    guard_ride_creation(ride.category)
    rideshare_pilot_route.require_new_route(ride.from_city, ride.to_city, ride.category, ride.waypoints)
    ride_seats.require_open_boarding(ride)
    # Правила «только для своих» и «только женщины» на РЕЙСЕ применяем так же строго, как при обычной
    # брони, но отказ говорим нейтральный и тем же текстом, что «не подходит маршрут» (ревью PR190,
    # 23.10.2026). Отклик шлёт ВОДИТЕЛЬ, а пассажира это про себя не спрашивало: «Эта поездка только для
    # женщин» / «Укажи пол» / «Поездка только для своих» выдавали бы ему пол и уровень доверия незнакомого
    # человека — предложи свой рейс и прочти ответ. Причину знает только сам пассажир, в своей брони.
    if ride.only_trusted and trust_level(session, passenger, refresh=False) < INSIDER_LEVEL:
        raise _ride_no_longer_fits()
    if ride.women_only and (request_traveler_mode(req) != "self" or gender_of(passenger) != GENDER_FEMALE):
        raise _ride_no_longer_fits()
    section = request_segments.segment(ride, req)
    if section is None:
        raise _ride_no_longer_fits()
    return section


def _require_pilot_offer(session: Session, request: RideRequest, ride_id: int | None) -> None:
    pilot = rideshare_pilot_route.active_policy()
    if pilot is None:
        return
    rideshare_pilot_route.require_admitted(pilot.issue(request.from_city, request.to_city, request.category))
    if ride_id is not None:
        ride = session.get(Ride, ride_id)
        if ride is None:
            raise _ride_no_longer_fits()
        rideshare_pilot_route.require_admitted(pilot.issue(ride.from_city, ride.to_city, ride.category, ride.waypoints))


def _ride_no_longer_fits():
    """Один нейтральный отказ на все причины «этот рейс не годится этой заявке»."""
    return herr(409, "Рейс больше не подходит заявке: проверь маршрут, дату и свободные места.",
                "Рейс заявкаға тура килмәй инде: юлды, көндө һәм буш урындарҙы тикшер.")


@router.get("/requests/{request_id}/child-restraint-offer", response_model=request_child_restraint.OfferReview)
def review_child_restraint_offer(request_id: int, response: Response, ride_id: int = Query(gt=0),
                                 price: int = Query(ge=0, le=1_000_000),
                                 user: User = Depends(current_user), session: Session = Depends(get_session)):
    response.headers["Cache-Control"] = "no-store"
    req = session.get(RideRequest, request_id)
    if req is None or req.status != "active":
        raise herr(404, "Заявка не найдена или закрыта", "Заявка табылманы йәки ябылған")
    ensure_active(session, user.id, refresh=False)
    workday_mod.guard_respond_request(session, user.id)
    _guard_request_parties(session, req, user)
    ride = session.exec(select(Ride).where(Ride.id == ride_id, Ride.driver_id == user.id)).first()
    if ride is None:
        raise request_child_restraint.refused("ride_required")
    count = request_child_restraint.require_request(req)
    section = _bound_section(session, req, user, ride)
    require_codriver_consent(session, ride, req.passenger_id, None)
    profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    return request_child_restraint.review(session, req, ride, profile, section, count, price)


@router.post("/requests/{request_id}/respond")
def respond_to_request(request_id: int, body: RespondIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Водитель откликается на заявку. Уведомляет пассажира (push); если у пассажира нет
    устройства (заявка создана админом, без приложения) — уведомляет админа в Telegram."""
    # Заявка → отклик → профиль машины → рейс. Проверки паузы ниже читают срок без коммита.
    if session.get_bind().dialect.name == "sqlite":
        # Начать транзакцию записи до чтения заявки и снимка рейса.
        session.execute(update(RideRequest).where(RideRequest.id == request_id)
                        .values(status=RideRequest.status).execution_options(synchronize_session=False))
    req = session.exec(select(RideRequest).where(RideRequest.id == request_id)
                       .with_for_update().execution_options(populate_existing=True)).first()
    if not req or req.status != "active":
        raise herr(404, "Заявка не найдена или закрыта", "Заявка табылманы йәки ябылған")
    guard_delivery_ride(req.category)
    # И время не должно быть прошедшим: из ленты такая заявка уже ушла, но прямая ссылка
    # (старый пуш, открытый экран) обходила бы фильтр — водитель звонил бы человеку, который
    # уехал месяц назад (аудит 2026-08-06).
    if session.exec(select(RideRequest.id).where(RideRequest.id == request_id,
                                                 *live_request_conds())).first() is None:
        raise herr(404, "Заявка не найдена или закрыта", "Заявка табылманы йәки ябылған")
    if req.passenger_id == user.id:
        raise herr(400, "Нельзя откликнуться на свою заявку", "Үҙ заявкаңа яуап биреп булмай")
    if is_blocked(session, user.id, req.passenger_id):
        raise herr(403, "Недоступно", "Мөмкин түгел")
    # Пассажир на паузе — принять отклик он не сможет (волна 9). Из ленты такие заявки убраны,
    # но прямая ссылка ленту обходит. Про наказание второй стороны не сообщаем.
    if account_paused(session, req.passenger_id, refresh=False):
        raise herr(409, "Эта заявка сейчас недоступна. Посмотри другие — рядом есть ещё.",
                   "Был заявка хәҙер юҡ. Башҡаларын ҡара — яҡында тағы бар.")
    # Заявка «только женщины» — зеркало правила на поездке: пассажирка просит женщину за рулём,
    # значит откликнуться может женщина (решение Александра, 2026-08-08). Без этого отметка на
    # заявке оставалась украшением: чипы её рисовали, а отклик принимал кого угодно.
    if getattr(req, "women_only", False):
        guard_women_only(user, msg=MSG_WOMEN_ONLY_RESPOND)
    # Пауза «Справедливости» (§2): отклик — это предложение человеку сесть в машину. Раньше
    # проверка стояла только на создании заявки, и отстранённый разбором жалобы водитель
    # спокойно откликался на чужие (аудит 2026-08-06).
    ensure_active(session, user.id, refresh=False)
    # Отдых водителя (§8): во время блока такси новые обязательства не берём — домой
    # везёт «один попутчик» из СВОЕЙ публикации (POST /rides), а не отклики на заявки.
    workday_mod.guard_respond_request(session, user.id)
    if req.only_trusted and trust_level(session, user, refresh=False) < INSIDER_LEVEL:
        raise herr(403, "Заявка только для своих", "Заявка тик үҙ кешеләр өсөн")   # IDOR-защита: прямой id не обходит фильтр
    # Отозванный отклик не считается дублем. Прежний точный повтор доступен и после закрытия подбора.
    dup = session.exec(select(RequestResponse).where(
        RequestResponse.request_id == request_id, RequestResponse.driver_id == user.id,
        RequestResponse.status != "withdrawn")
        .with_for_update().execution_options(populate_existing=True)).first()
    if wheelchair_vehicle_unconfirmed(req):
        if (dup is not None and dup.ride_id == body.ride_id and dup.price == body.price
                and dup.comment == body.comment
                and dup.child_restraint_offer_version == body.child_restraint_offer_version):
            return {"ok": True, "id": dup.id}
        raise _wheelchair_refusal()
    child_count = None
    if request_child_restraint.applies(req):
        child_count = request_child_restraint.require_request(req)
        if body.ride_id is None:
            raise request_child_restraint.refused("ride_required")
        if not body.child_restraint_confirmed or not body.child_restraint_offer_version:
            raise request_child_restraint.refused("confirmation_required")
    elif body.child_restraint_confirmed or body.child_restraint_offer_version is not None:
        raise request_child_restraint.refused("offer_changed")
    # Потолок на ТЕМП откликов: каждый будит пассажира пушем, а отзыв позволял начать заново.
    # Отозванные из счёта не исчезают — строка теперь остаётся (волна 51).
    guard_burst(session, RequestResponse.id, RequestResponse.created_at,
                RequestResponse.driver_id == user.id,
                per_minute=settings.flood_create_per_minute,
                ru=TOO_FAST_CREATING[0], ba=TOO_FAST_CREATING[1])
    if dup:
        if dup.ride_id != body.ride_id:
            raise herr(409, "Отклик уже отправлен с другим рейсом. Отзови его перед новым предложением.",
                       "Яуап икенсе рейс менән ебәрелгән инде. Яңы тәҡдимдән алда уны кире ал.")
        if dup.price != body.price or dup.comment != body.comment:
            if child_count is not None:
                raise request_child_restraint.refused("offer_changed")
            guard_rideshare(req.category)
            _require_pilot_offer(session, req, dup.ride_id)
        if child_count is not None and dup.child_restraint_offer_version != body.child_restraint_offer_version:
            raise request_child_restraint.refused("offer_changed")
        if dup.ride_id is None and dup.status in LIVE_RESPONSE_STATUSES:
            rideshare_disruption.require_publication(session, user.id, req.category, lock=True)
        return {"ok": True, "id": dup.id}     # идемпотентно — повторный отклик не плодим
    guard_rideshare(req.category)
    rideshare_pilot_route.require_new_route(req.from_city, req.to_city, req.category)
    bound_ride, section = None, None
    child_offer_version = None
    if body.ride_id is not None:
        profile = rideshare_child_restraint_stock.lock_vehicle_profile(session, user.id) if child_count is not None else None
        bound_ride = session.exec(select(Ride).where(Ride.id == body.ride_id, Ride.driver_id == user.id)
                                  .with_for_update().execution_options(populate_existing=True)).first()
        if bound_ride is None:
            raise herr(403, "Предложить можно только свой рейс", "Тик үҙ рейсыңды ғына тәҡдим итеп була")
        section = _bound_section(session, req, user, bound_ride)
        require_codriver_consent(session, bound_ride, req.passenger_id, None)
        if child_count is not None:
            review = request_child_restraint.review(session, req, bound_ride, profile, section, child_count, body.price)
            if review.version != body.child_restraint_offer_version:
                raise request_child_restraint.refused("offer_changed")
            child_offer_version = review.version
    if rideshare_disruption.is_passenger_category(req.category):
        lock_personal_commitments(session, user.id)
        require_available_for_another_ride(session, user.id)
    if bound_ride is None:
        rideshare_disruption.require_publication(session, user.id, req.category, lock=True)
    # current_price = цена НА СТОЛЕ: пока торга не было, это первое предложение водителя.
    resp = RequestResponse(request_id=request_id, driver_id=user.id, price=body.price,
                           comment=body.comment, current_price=body.price, last_offer_by="driver",
                           ride_id=body.ride_id,
                           pickup_stop=section[0] if section else None,
                           dropoff_stop=section[1] if section else None,
                           child_restraint_offer_version=child_offer_version,
                           route_snapshot=request_segments.snapshot(bound_ride, req) if bound_ride else "")
    session.add(resp)
    session.flush()
    offer_version = _displayed_offer_version(req, resp)
    session.commit()
    # Журнал модерации сам коммитит. К этому моменту отклик уже сохранён под блокировками.
    moderate_open_text(body.comment, user.id, place="response", session=session)
    session.refresh(resp)
    shown_price = accepted_response_price(resp)
    price_s = f", {shown_price}₽" if shown_price else ""
    drv_name = user.name or "Водитель"
    route = f"{req.from_city} → {req.to_city}"
    push_notification(
        session, req.passenger_id, "ride",
        "Отклик на заявку", "Заявкаға яуап",
        f"{drv_name}: {route}{price_s}", f"{drv_name}: {route}{price_s}",
        ref_kind="request", ref_id=req.id,
    )
    has_device = session.exec(select(DeviceToken).where(DeviceToken.user_id == req.passenger_id)).first() is not None
    if not has_device:   # пассажир без приложения (напр. создан админом по звонку) → зовём админа перезвонить
        p = session.get(User, req.passenger_id)
        notify_admin_telegram(
            f"🚗 Отклик на заявку #{req.id}\n"
            f"Пассажир: {(p.name if p else '—')} ({p.phone if p else '—'})\n"
            f"Водитель: {user.name or '—'}\n{req.from_city} → {req.to_city}{price_s}",
            reply_markup={"inline_keyboard": [[   # админ принимает/отклоняет прямо в Telegram, как модерацию водителей/рекламы
                {"text": "✅ Принять", "callback_data": f"resp:ok:{resp.id}:{offer_version}"},
                {"text": "❌ Отклонить", "callback_data": f"resp:no:{resp.id}"},
            ]]},
        )
    return {"ok": True, "id": resp.id}


# ───────────────────────── Торг о цене (второй круг) ─────────────────────────
# Отклик был «бери или уходи»: водитель назвал 500, пассажир хотел 400 — и сделка просто не
# случалась, хотя оба согласились бы на 450. В селе торг — привычка, а не неудобство.
#
# Правила (осознанно жёсткие, чтобы торг не превратился в изматывание):
# - ходят ПО ОЧЕРЕДИ, дважды подряд одна сторона не ходит;
# - принять можно только ЧУЖУЮ цену — свою собственную «принять» нельзя;
# - не больше BARGAIN_MAX_ROUNDS встречных с каждой стороны, дальше только принять или отказаться;
# - каждый ход = пуш другой стороне, иначе торг физически не работает.
BARGAIN_MAX_ROUNDS = 3                       # по три встречных на сторону
_BARGAIN_MAX_TOTAL = BARGAIN_MAX_ROUNDS * 2  # ходы чередуются → всего не больше шести
_PRICE_CAP = 100_000                         # тот же потолок, что кламп при создании поездки


def price_on_table(resp: RequestResponse) -> int:
    """Цена, которая сейчас на столе. У старых откликов (до торга) поля нет → берём исходную."""
    return int(getattr(resp, "current_price", 0) or resp.price or 0)


def accepted_response_price(resp: RequestResponse) -> int:
    return max(0, min(price_on_table(resp), _PRICE_CAP))


_DISPLAYED_REQUEST_FIELDS = request_segments.REQUEST_FIELDS + (
    "passenger_id", "traveler_origin", "traveler_revision", "for_relative_name", "max_price", "comment",
)
_DISPLAYED_RESPONSE_FIELDS = ("request_id", "driver_id", "ride_id", "pickup_stop", "dropoff_stop",
                              "route_snapshot", "comment", "created_at")


def _response_terms(resp):
    return tuple(getattr(resp, field) for field in request_segments.RESPONSE_TERMS)


def _displayed_offer_version(req, resp) -> str:
    data = (
        req.id, resp.id, accepted_response_price(resp), _response_terms(resp),
        tuple(getattr(req, field) for field in _DISPLAYED_REQUEST_FIELDS),
        tuple(getattr(resp, field) for field in _DISPLAYED_RESPONSE_FIELDS),
    )
    if resp.child_restraint_offer_version is not None:
        data += (req.child_restraint_request, resp.child_restraint_offer_version)
    encoded = json.dumps(jsonable_encoder(data), ensure_ascii=False, separators=(",", ":"))
    # Компактная версия помещается вместе с ID в кнопку Telegram.
    return hmac.new(settings.jwt_secret.encode(), f"request-displayed-offer-v1\n{encoded}".encode(), sha256).hexdigest()[:32]


def _mutate_response(session, resp, changes, *checks):
    """CAS: устаревший counter/decline/withdraw/accept не переписывает уже принятую сделку.

    FOR UPDATE сериализует PostgreSQL. Условие ВНУТРИ UPDATE обязательно и для SQLite,
    где SELECT FOR UPDATE не блокирует: проигравший получает 409 и откатывает всю транзакцию.
    Объект не делаем dirty — поздний ORM flush не вправе затереть свежую строку.
    """
    changed = session.execute(update(RequestResponse).where(
        RequestResponse.id == resp.id,
        *checks,
        *(getattr(RequestResponse, key) == value for key, value in zip(request_segments.RESPONSE_TERMS, _response_terms(resp))),
    ).values(**changes).execution_options(synchronize_session=False))
    if changed.rowcount != 1:
        session.rollback()
        raise herr(409, "Предложение уже изменилось. Обнови отклики и проверь условия.",
                   "Тәҡдим үҙгәргән инде. Яуаптарҙы яңырт та шарттарҙы тикшер.", code="response_terms_changed")


def _locked_response(session, response_id):
    """Порядок блокировок всех мутаций один: заявка → отклик → рейс (если нужен)."""
    request_id = session.exec(select(RequestResponse.request_id).where(RequestResponse.id == response_id)).first()
    if request_id is None:
        raise herr(404, "Отклик не найден", "Яуап табылманы")
    req = session.exec(select(RideRequest).where(RideRequest.id == request_id)
                       .with_for_update().execution_options(populate_existing=True)).first()
    if req is None:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    resp = session.exec(select(RequestResponse).where(RequestResponse.id == response_id)
                        .with_for_update().execution_options(populate_existing=True)).first()
    if resp is None:
        raise herr(404, "Отклик не найден", "Яуап табылманы")
    return req, resp


def _bargain_role(resp: RequestResponse, req: RideRequest, user: User) -> Optional[str]:
    """Кто этот человек в торге: driver | passenger | None (посторонний)."""
    if resp.driver_id == user.id:
        return "driver"
    if req.passenger_id == user.id:
        return "passenger"
    return None


def _append_history(resp: RequestResponse, role: str, price: int) -> str:
    """История «d:500,p:400,d:450». Обрезаем слева, чтобы влезть в колонку (200)."""
    prev = (getattr(resp, "bargain_history", "") or "").strip()
    if not prev:
        prev = f"d:{resp.price}"
    item = f"{'d' if role == 'driver' else 'p'}:{price}"
    out = f"{prev},{item}"
    return out[-200:].lstrip(",")


class CounterIn(BaseModel):
    price: int = Field(..., ge=0, le=_PRICE_CAP)
    comment: str = Field("", max_length=500)


class ResponseOut(BaseModel):
    id: int
    request_id: int
    offer_version: str | None = None
    driver_id: int
    driver_name: str
    driver_avatar: str = ""
    driver_rating: Optional[float]
    price: int                       # первая цена водителя (историческая)
    comment: str
    status: str
    accepted_booking_id: int | None = None
    child_seat: bool = False
    child_restraint_request: ChildRestraintCount | None = None
    child_restraint_confirmed: bool = False
    # --- торг (аддитивно: старый клиент читает только price/status) ---
    current_price: int = 0           # что сейчас на столе
    last_offer_by: str = "driver"    # чей ход был последним
    bargain_rounds: int = 0          # сколько встречных сделано
    can_counter: bool = False        # смотрящий может сделать встречное предложение
    can_accept: bool = False         # смотрящий может принять текущую цену
    wheelchair_vehicle_unconfirmed: bool = False
    can_confirm_traveler: bool = False
    traveler_waiting_for_owner: bool = False
    bargain_history: str = ""        # «d:500,p:400,d:450» — для строки «как шёл торг»
    # Доверие и контекст сделки. Все поля публичные и уже доступны в витрине поездок;
    # телефон, госномер и точные координаты сюда намеренно не попадают.
    driver_verified: bool = False
    driver_trips_count: int = 0
    driver_car: str = ""
    request_from_city: str = ""
    request_to_city: str = ""
    request_seats: int = 0
    request_max_price: int = 0
    request_desired_at: Optional[datetime] = None
    ride_id: Optional[int] = None
    ride_from_city: Optional[str] = None
    ride_to_city: Optional[str] = None
    ride_depart_at: Optional[datetime] = None
    pickup_stop: Optional[str] = None
    dropoff_stop: Optional[str] = None


@router.get("/requests/{request_id}/responses", response_model=List[ResponseOut])
def request_responses(request_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Отклики на МОЮ заявку — пассажир выбирает водителя."""
    req = session.get(RideRequest, request_id)
    if not req:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    if req.passenger_id != user.id and user.role != UserRole.admin:   # админ видит любые (помощь по звонку)
        raise herr(403, "Нет доступа", "Рөхсәт юҡ")
    # Отозванные не показываем: для пассажира этого предложения больше нет. Строка остаётся
    # в базе только как след для потолка темпа (волна 51), а не как живая карточка.
    resps = session.exec(
        select(RequestResponse).where(RequestResponse.request_id == request_id,
                                      RequestResponse.status != "withdrawn")
        .order_by(RequestResponse.id.desc())
    ).all()
    restrictions = rideshare_disruption.active_restrictions(
        session, utcnow(), {r.driver_id for r in resps if r.ride_id is None},
    )
    resps = [r for r in resps if not rideshare_disruption.blocks_offer(r, req, restrictions)]
    driver_ids = {r.driver_id for r in resps}
    drivers, profiles, ratings, trips = drivers_bundle(session, driver_ids)
    booking_links, closed_segments = _response_booking_context(session, resps, {req.id: req}, user)
    traveler_rides = _traveler_response_rides(session, resps)
    pilot = rideshare_pilot_route.active_policy()
    out: list = []
    for r in resps:
        d = drivers.get(r.driver_id)
        avg, cnt = ratings.get(r.driver_id, (0.0, 0))
        out.append(_response_out(
            session, r, req, user, d, avg, cnt,
            profile=profiles.get(r.driver_id), trips_count=trips.get(r.driver_id, 0),
            accepted_booking_id=booking_links.get(r.id), hide_segment=r.id in closed_segments,
            traveler_ride=traveler_rides.get(r.ride_id), pilot=pilot,
        ))
    return out


def _traveler_response_rides(session, responses):
    ids = {r.ride_id for r in responses if r.ride_id and r.status == "offered" and (
        settings.rideshare_pilot_only or r.traveler_driver_consent or r.traveler_owner_waiting
    )}
    return {ride.id: ride for ride in session.exec(select(Ride).where(Ride.id.in_(ids))).all()} if ids else {}


def _response_booking_context(session, responses, requests, viewer):
    """Восстановление ссылки и окно доступа к участку используют одну пачку броней."""
    accepted = [r for r in responses if r.status == "accepted" and r.request_id in requests
                and _bargain_role(r, requests[r.request_id], viewer) is not None]
    ids = {r.booking_id for r in accepted if r.booking_id is not None}
    by_id = {}
    if ids:
        rows = session.exec(select(Booking, Ride).join(Ride, Ride.id == Booking.ride_id)
                            .where(Booking.id.in_(ids))).all()
        by_id = {booking.id: (booking, ride) for booking, ride in rows}
    links = {}
    closed_segments = set()
    for r in accepted:
        row = by_id.get(r.booking_id)
        if row:
            booking, ride = row
            if (booking.passenger_id != requests[r.request_id].passenger_id or ride.driver_id != r.driver_id
                    or (r.ride_id is not None and r.ride_id != ride.id)):
                row = None
            else:
                links[r.id] = booking.id
        if viewer.id == r.driver_id and r.ride_id is not None:
            if row is None or not booking_contacts_open(*row):
                closed_segments.add(r.id)
    return links, closed_segments


def _response_out(session: Session, r: RequestResponse, req: RideRequest, viewer: User,
                  d: Optional[User] = None, avg: float = 0.0, cnt: int = 0,
                  profile: Optional[DriverProfile] = None, trips_count: int = 0,
                  accepted_booking_id: int | None = None, hide_segment: bool = False,
                  traveler_ride: Optional[Ride] = None, publication_restricted: bool = False,
                  pilot: rideshare_pilot_route.PilotCorridors | None = None) -> ResponseOut:
    """Карточка отклика глазами КОНКРЕТНОГО смотрящего: can_counter/can_accept зависят от того,
    чей сейчас ход. Без этого обе стороны видели бы активные кнопки одновременно и жали их
    вслепую — «принять» свою же цену для торга бессмысленно."""
    # Вызовы приходят только из двух списков выше/ниже, где все водители, профили,
    # рейтинги и поездки уже загружены батчем. Не возвращаем сюда скрытый N+1.
    car = " ".join(x for x in [profile.car_make, profile.car_model] if x).strip() if profile else ""
    role = _bargain_role(r, req, viewer)
    last = (getattr(r, "last_offer_by", "") or "driver")
    wheelchair_blocked = (req.status == "active" and r.status in LIVE_RESPONSE_STATUSES
                          and wheelchair_vehicle_unconfirmed(req))
    live = (r.status == "offered" and req.status == "active"
            and not publication_restricted and not rideshare_off_for(req.category)
            and not wheelchair_blocked)
    if live and pilot is not None:
        live = pilot.allows_route(req) and (
            r.ride_id is None or (traveler_ride is not None and pilot.allows_route(traveler_ride))
        )
    version = None
    if (role and live and request_traveler_mode(req) != "self" and
            (r.traveler_owner_waiting or r.traveler_driver_consent) and (r.ride_id is None or traveler_ride)):
        version = traveler_offer_version(req, r, traveler_ride)
    driver_consented = version is not None and r.traveler_driver_consent == version
    waiting_for_owner = version is not None and (driver_consented or r.traveler_owner_waiting == version)
    my_turn = bool(role) and live and last != role and not waiting_for_owner
    requires_child_restraint = request_child_restraint.applies(req)
    child_promise = (requires_child_restraint and req.child_restraint_request is not None
                     and r.child_restraint_offer_version is not None and accepted_response_price(r) == r.price
                     and request_child_restraint.enabled())
    # Показываем условия, которые предложены, даже если водитель позднее исправил свой рейс.
    # При принятии snapshot сравнивается с текущими условиями и изменённый отклик отклоняется.
    try:
        offered_ride = json.loads(r.route_snapshot).get("ride", {}) if r.ride_id else {}
    except (ValueError, TypeError, AttributeError):
        offered_ride = {}
    return ResponseOut(
        id=r.id, request_id=r.request_id, driver_id=r.driver_id, driver_name=(d.name if d and d.name else "Водитель"),
        offer_version=_displayed_offer_version(req, r) if live and (role or viewer.role == UserRole.admin) else None,
        driver_avatar=(d.avatar_url if d else ""),
        driver_rating=(round(avg, 1) if cnt > 0 else None), price=r.price, comment=r.comment, status=r.status,
        accepted_booking_id=accepted_booking_id,
        child_seat=requires_child_restraint, child_restraint_request=req.child_restraint_request,
        child_restraint_confirmed=child_promise,
        current_price=accepted_response_price(r), last_offer_by=last,
        bargain_rounds=int(getattr(r, "bargain_rounds", 0) or 0),
        can_counter=my_turn and int(getattr(r, "bargain_rounds", 0) or 0) < _BARGAIN_MAX_TOTAL,
        can_accept=my_turn and (not requires_child_restraint or (role == "passenger" and child_promise)),
        wheelchair_vehicle_unconfirmed=wheelchair_blocked,
        traveler_waiting_for_owner=waiting_for_owner,
        can_confirm_traveler=not requires_child_restraint and role == "passenger" and request_traveler_mode(req) != "self" and (
            (r.status == "accepted" and r.booking_id is not None) or
            (live and (last == "driver" or driver_consented))
        ),
        bargain_history=(getattr(r, "bargain_history", "") or ""),
        driver_verified=bool(d.verified) if d else False,
        driver_trips_count=max(0, int(trips_count or 0)),
        driver_car=car,
        request_from_city=req.from_city,
        request_to_city=req.to_city,
        request_seats=req.seats,
        request_max_price=int(req.max_price or 0),
        request_desired_at=req.desired_at,
        ride_id=r.ride_id,
        ride_from_city=offered_ride.get("from_city"),
        ride_to_city=offered_ride.get("to_city"),
        ride_depart_at=offered_ride.get("depart_at"),
        pickup_stop=None if hide_segment else r.pickup_stop,
        dropoff_stop=None if hide_segment else r.dropoff_stop,
    )


@router.get("/responses/mine", response_model=List[ResponseOut])
def my_responses(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мои отклики (водитель): где я предложил цену и где мне ответили встречной.

    Без этого списка второй круг торга физически не работал бы: пассажир мог сделать встречное
    предложение, а водитель увидел бы его только в пуше — и, пропустив пуш, потерял бы сделку."""
    resps = session.exec(
        select(RequestResponse).where(RequestResponse.driver_id == user.id)
        .order_by(RequestResponse.id.desc()).limit(100)
    ).all()
    if not resps:
        return []
    reqs = {r.id: r for r in session.exec(
        select(RideRequest).where(RideRequest.id.in_({x.request_id for x in resps}))).all()}
    drivers, profiles, ratings, trips = drivers_bundle(session, {user.id})
    booking_links, closed_segments = _response_booking_context(session, resps, reqs, user)
    traveler_rides = _traveler_response_rides(session, resps)
    pilot = rideshare_pilot_route.active_policy()
    restrictions = rideshare_disruption.active_restrictions(session, utcnow(), {user.id})
    out: list = []
    for r in resps:
        req = reqs.get(r.request_id)
        if req:
            avg, cnt = ratings.get(user.id, (0.0, 0))
            out.append(_response_out(
                session, r, req, user, drivers.get(user.id), avg, cnt,
                profile=profiles.get(user.id), trips_count=trips.get(user.id, 0),
                accepted_booking_id=booking_links.get(r.id), hide_segment=r.id in closed_segments,
                traveler_ride=traveler_rides.get(r.ride_id), pilot=pilot,
                publication_restricted=rideshare_disruption.blocks_offer(r, req, restrictions),
            ))
    return out


@router.post("/responses/{response_id}/counter")
def counter_offer(response_id: int, body: CounterIn,
                  user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Встречная цена: «а за 400 поедешь?». Ходят по очереди, обе стороны, лимит — три хода на брата.

    Раньше этого не было вообще: отклик был «бери или уходи». Цена на столе (`current_price`)
    ровно та, по которой создастся поездка при accept — торговаться о числе, которое потом
    не применится, было бы враньём."""
    req, resp = _locked_response(session, response_id)
    role = _bargain_role(resp, req, user)
    if not role:
        raise herr(403, "Это не твой торг", "Был һинең һатыулашыуың түгел")
    guard_rideshare(req.category)
    # Пауза «Справедливости» (§2): торг — часть сделки. Без этой строки отстранённый доводил
    # до конца сделку, начатую до паузы (аудит 2026-08-06).
    ensure_active(session, user.id)
    if resp.status != "offered":
        raise herr(409, "Торг уже закрыт", "Һатыулашыу инде ябылған")
    if req.status != "active":
        raise herr(409, "Заявка уже закрыта", "Заявка инде ябылған")
    if wheelchair_vehicle_unconfirmed(req):
        raise _wheelchair_refusal()
    _require_pilot_offer(session, req, resp.ride_id)
    if resp.ride_id is None:
        rideshare_disruption.require_publication(session, resp.driver_id, req.category, lock=True, disclose=role == "driver")
    if (getattr(resp, "last_offer_by", "") or "driver") == role:
        raise herr(409, "Сейчас ход другой стороны — дождись ответа",
                   "Хәҙер икенсе яҡтың сираты — яуабын көт")
    rounds = int(getattr(resp, "bargain_rounds", 0) or 0)
    if rounds >= _BARGAIN_MAX_TOTAL:
        raise herr(409, f"Торг окончен: не больше {BARGAIN_MAX_ROUNDS} встречных с каждой стороны. "
                        f"Прими цену или откажись.",
                   f"Һатыулашыу тамам: һәр яҡтан {BARGAIN_MAX_ROUNDS} тәҡдимдән артыҡ түгел. "
                   f"Хаҡты ҡабул ит йәки баш тарт.")
    price = max(0, min(int(body.price), _PRICE_CAP))
    changes = dict(bargain_history=_append_history(resp, role, price), current_price=price,
                   last_offer_by=role, bargain_rounds=rounds + 1,
                   traveler_driver_consent=None, traveler_owner_waiting=None)
    if body.comment.strip():
        changes["comment"] = body.comment.strip()[:500]
    _mutate_response(session, resp, changes)
    session.commit()
    session.refresh(resp)
    other_id = req.passenger_id if role == "driver" else resp.driver_id
    route = f"{req.from_city} → {req.to_city}"
    push_notification(
        session, other_id, "ride",
        "Встречная цена", "Ҡаршы хаҡ",
        f"{route} · {price} ₽ — ответь или прими", f"{route} · {price} һ — яуап бир йәки ҡабул ит",
        ref_kind="request", ref_id=req.id,
    )
    return {"ok": True, "current_price": price, "last_offer_by": role,
            "bargain_rounds": resp.bargain_rounds,
            "rounds_left": _BARGAIN_MAX_TOTAL - resp.bargain_rounds}


@router.post("/responses/{response_id}/decline")
def decline_response(response_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Закончить торг без сделки. Может любая из сторон; заявка остаётся активной — другие
    водители продолжают откликаться (в этом смысл заявки, а не одного отклика)."""
    req, resp = _locked_response(session, response_id)
    role = _bargain_role(resp, req, user)
    if not role and user.role != UserRole.admin:
        raise herr(403, "Это не твой торг", "Был һинең һатыулашыуың түгел")
    if not _decline_open_response(session, resp):
        # Отозванный отклик отклонять нечего — иначе водитель получил бы пуш
        # «не договорились по цене» на предложение, которое сам же снял (волна 51).
        return {"ok": True, "already": True}
    other_id = req.passenger_id if role == "driver" else resp.driver_id
    if other_id and other_id != user.id:
        route = f"{req.from_city} → {req.to_city}"
        push_notification(
            session, other_id, "ride",
            "Не договорились по цене", "Хаҡ буйынса килешмәнек",
            route, route, ref_kind="request", ref_id=req.id,
        )
    return {"ok": True}


def _decline_open_response(session, resp) -> bool:
    if resp.status == "accepted":
        raise herr(409, "Отклик уже принят", "Яуап инде ҡабул ителгән")
    if resp.status in ("declined", "withdrawn"):
        return False
    _mutate_response(session, resp, {"status": "declined"})
    session.commit()
    return True


def decline_response_as_admin(session: Session, response_id: int) -> bool:
    _, resp = _locked_response(session, response_id)
    return _decline_open_response(session, resp)


def close_open_responses(session: Session, req: RideRequest, *, kept_id: int | None, reason: str) -> list[Notification]:
    """Закрыть остальные отклики и записать уведомления в транзакции заявки.

    Раньше отклики просто оставались висеть в «offered». Пассажир принял другого или отменил
    заявку — а четверо водителей об этом не узнавали никогда: держали утро свободным, ждали
    ответа и решали, что их игнорируют. В районе, где все друг друга знают, это не мелочь.

    Одна функция на обе двери — принятие и отмену: два таких места разошлись бы текстами
    и правилами, как уже расходились чат и кнопка «застрял».
    """
    rows = session.exec(select(RequestResponse).where(
        RequestResponse.request_id == req.id,
        RequestResponse.status.in_(LIVE_RESPONSE_STATUSES),
    ).order_by(RequestResponse.id).with_for_update()).all()
    route = f"{req.from_city} → {req.to_city}"
    notifications = []
    for r in rows:
        if kept_id is not None and r.id == kept_id:
            continue
        r.status = "closed"
        session.add(r)
        if reason == "accepted":
            ru = ("Пассажир поехал с другим водителем. Спасибо, что откликнулся — "
                  "освободи это время под другие заказы.")
            ba = ("Пассажир башҡа водитель менән китте. Яуап биргәнең өсөн рәхмәт — "
                  "был ваҡытты башҡа заказдарға бушат.")
            title_ru, title_ba = "Заявку закрыли", "Заявка ябылды"
        else:
            ru = "Пассажир отменил заявку. Это время снова свободно."
            ba = "Пассажир заявканы кире алды. Был ваҡыт тағы буш."
            title_ru, title_ba = "Заявку отменили", "Заявка кире алынды"
        notifications.append(stage_notification(
            session, r.driver_id, "ride", title_ru, title_ba,
            f"{route}. {ru}", f"{route}. {ba}",
            ref_kind="request", ref_id=req.id,
        ))
    return notifications


def accept_request_response(session: Session, resp: RequestResponse, *, actor: Optional[User] = None,
                            expected_terms=None, traveler: TravelerConfirmationIn | None = None,
                            traveler_key: str | None = None, displayed_offer_version: str | None = None) -> Booking:
    """Принять отклик водителя: Ride+Booking одной транзакцией, заявка → matched, водителю push.
    Общая логика для приложения (пассажир/админ), автоподбора и Telegram-кнопки ✅ у админа —
    чтобы приём отклика вёл себя одинаково откуда угодно. Заявка должна быть active, иначе 400/404."""
    # with_for_update на заявке: два параллельных accept (приложение + автоподбор/Telegram) не пройдут
    # оба проверку status=="active" (иначе — две Ride+Booking на одну заявку, два водителя за пассажиром).
    # populate_existing обязателен: заявку уже прочитал вызывающий (accept_response берёт её через
    # session.get), а SQLAlchemy при повторной загрузке известного объекта поля НЕ перезаписывает —
    # проверка ниже смотрела на статус, каким он был ДО чужого коммита, и защиты не было вовсе
    # (аудит 2026-08-07).
    expected_terms = _response_terms(resp) if expected_terms is None else expected_terms
    req, resp = _locked_response(session, resp.id)
    if traveler is not None:
        if actor is None or actor.id != req.passenger_id:
            raise herr(403, "Подтвердить пассажира может владелец заявки.", "Юлсыны ғариза хужаһы раҫлай ала.")
        if request_traveler_mode(req) == "self":
            raise herr(409, "У этой заявки обычное принятие отклика.", "Был ғаризаның яуабы ғәҙәти тәртиптә ҡабул ителә.")
    # HTTP приносит нажимающего. Telegram/автоподбор действуют от имени пассажира.
    role = _bargain_role(resp, req, actor) if actor is not None else "passenger"
    if role is None and actor is not None and actor.role == UserRole.admin:
        role = "passenger"
    if role is None:
        raise herr(403, "Нет доступа", "Рөхсәт юҡ")
    driver = session.get(User, resp.driver_id)
    acceptance_hash = traveler_acceptance_hash(resp.id, traveler) if traveler is not None else None
    if resp.status == "accepted" and resp.booking_id is not None:
        if resp.child_restraint_accepted_version is not None and (
            actor is None or actor.id != req.passenger_id or traveler is not None or not displayed_offer_version
            or not displayed_offer_version.isascii()
            or not hmac.compare_digest(resp.child_restraint_accepted_version, displayed_offer_version)
        ):
            raise request_child_restraint.refused("offer_changed")
        if traveler is None:
            _guard_request_parties(session, req, driver)
        if (traveler is not None or resp.traveler_accept_hash is not None) and (
            acceptance_hash != resp.traveler_accept_hash or traveler_key != resp.traveler_accept_key
        ):
            raise herr(409, "Эта бронь уже оформлена. Открой её из своих поездок.",
                       "Был бронь инде асылған. Уны үҙ сәфәрҙәреңдән ас.", code="request_traveler_conflict")
        previous = session.get(Booking, resp.booking_id)
        if previous and (resp.ride_id is None or previous.ride_id == resp.ride_id) and previous.passenger_id == req.passenger_id:
            return previous
        raise herr(409, "Не удалось найти принятую бронь. Обнови список поездок.",
                   "Ҡабул ителгән бронь табылманы. Сәфәрҙәр исемлеген яңырт.")
    if wheelchair_vehicle_unconfirmed(req):
        raise _wheelchair_refusal()
    _guard_request_parties(session, req, driver)
    # Приём отклика сам создаёт поездку категории заявки с подтверждённой бронью — мимо замка
    # в rides.py/bookings.py. Одна общая точка для приложения, админа, автоподбора и Telegram ✅.
    guard_ride_creation(req.category)
    rideshare_pilot_route.require_new_route(req.from_city, req.to_city, req.category)
    # Быстрый понятный отказ; настоящая защита — атомарный захват заявки ниже.
    if req.status != "active":
        raise herr(400, "Заявка уже закрыта", "Заявка инде ябылған")
    if resp.status != "offered":
        raise herr(409, "Это предложение уже закрыто", "Был тәҡдим ябылған инде")
    if request_traveler_mode(req) != "self" and traveler is None:
        raise traveler_confirmation_required()
    if ((traveler is None and (resp.last_offer_by or "driver") == role)
            or _response_terms(resp) != expected_terms):
        raise herr(409, "Предложение уже изменилось. Обнови отклики и проверь условия.",
                   "Тәҡдим үҙгәргән инде. Яуаптарҙы яңырт та шарттарҙы тикшер.")
    # Пауза «Справедливости» и блокировка — здесь, в общей точке, а не только на кнопке в
    # приложении. Дверей три (приложение, авто-подбор «за пожилого», Telegram-кнопка админа),
    # и гейты стояли лишь на первой: авто-подбор сводил пассажира без приложения с отстранённым
    # или заблокированным водителем (аудит 2026-08-12, волна 46). Текст нейтральный — сюда
    # приходят и те, кому не положено знать о чужом разборе.
    #
    # Проверка стоит ДО захвата заявки ниже: иначе негодный отклик закрыл бы заявку и упал,
    # оставив пассажира и без этой поездки, и без права дождаться честного отклика.
    if not may_ride_together(session, req.passenger_id, resp.driver_id, refresh=False):
        raise herr(409, "Сейчас эту поездку оформить не получится. Заявка активна — дождись другого отклика.",
                   "Хәҙер был сәфәрҙе асып булмай. Заявка актив — башҡа яуапты көт.")
    child_count = None
    if request_child_restraint.applies(req):
        child_count = request_child_restraint.require_request(req)
        if resp.ride_id is None:
            raise request_child_restraint.refused("ride_required")
        if (actor is None or actor.id != req.passenger_id or role != "passenger" or traveler is not None
                or resp.last_offer_by != "driver" or not displayed_offer_version or not resp.child_restraint_offer_version):
            raise request_child_restraint.refused("confirmation_required")
    if displayed_offer_version is not None:
        if not displayed_offer_version:
            raise herr(409, "Обнови Юлдаш, чтобы принять новое предложение.",
                       "Яңы тәҡдимде ҡабул итеү өсөн Юлдашты яңырт.", code="request_offer_version_required")
        if not displayed_offer_version.isascii() or not hmac.compare_digest(
            displayed_offer_version, _displayed_offer_version(req, resp),
        ):
            raise herr(409, "Условия изменились. Проверь их и подтверди снова.",
                       "Шарттар үҙгәрҙе. Уларҙы тикшер ҙә яңынан раҫла.", code="response_terms_changed")
    bound_ride, section = None, None
    if resp.ride_id is not None:
        profile = rideshare_child_restraint_stock.lock_vehicle_profile(session, resp.driver_id) if child_count is not None else None
        ride_reschedule.lock_sqlite_ride(session, resp.ride_id)
        bound_ride = session.exec(select(Ride).where(Ride.id == resp.ride_id)
                                  .with_for_update().execution_options(populate_existing=True)).first()
        if bound_ride is None:
            raise herr(409, "Рейс больше недоступен", "Рейс мөмкин түгел инде")
        section = _bound_section(session, req, driver, bound_ride)
        if (resp.route_snapshot != request_segments.snapshot(bound_ride, req)
                or section != (resp.pickup_stop, resp.dropoff_stop)):
            raise herr(409, "Условия рейса или заявки изменились. Нужен новый отклик.",
                       "Рейс йәки заявка шарттары үҙгәргән. Яңы яуап кәрәк.")
        if session.exec(select(Booking.id).where(
            Booking.ride_id == bound_ride.id, Booking.passenger_id == req.passenger_id,
            Booking.status.in_([BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard]),
        )).first() is not None:
            raise herr(409, "У пассажира уже есть бронь в этом рейсе. Сначала разберитесь с ней в чате.",
                       "Юлсының был рейста броне бар инде. Тәүҙә уның тураһында чатта килешегеҙ.")
        require_codriver_consent(session, bound_ride, req.passenger_id, None)
        if child_count is not None:
            review = request_child_restraint.review(
                session, req, bound_ride, profile, section, child_count, accepted_response_price(resp),
            )
            if review.version != resp.child_restraint_offer_version:
                raise request_child_restraint.refused("offer_changed")
    if rideshare_disruption.is_passenger_category(req.category):
        participants = {resp.driver_id}
        if traveler is None or not traveler.for_another:
            participants.add(req.passenger_id)
        for participant in sorted(participants):
            lock_personal_commitments(session, participant)
            require_available_for_another_ride(session, participant)
    if bound_ride is None:
        rideshare_disruption.require_publication(
            session, resp.driver_id, req.category, lock=True, disclose=role == "driver",
        )
    traveler_fields = {}
    if traveler is not None:
        if bound_ride is None and traveler_request_departure(req, resp) <= utcnow():
            raise _ride_no_longer_fits()
        version = traveler_offer_version(req, resp, bound_ride)
        if traveler.version != version:
            raise herr(409, "Условия изменились. Проверь их ещё раз.", "Шарттар үҙгәрҙе. Уларҙы ҡабат тикшер.", code="request_offer_changed")
        if resp.last_offer_by == "passenger" and resp.traveler_driver_consent != version:
            raise herr(409, "Сначала водитель должен принять встречную цену.",
                       "Тәүҙә йөрөтөүсе ҡаршы хаҡты ҡабул итергә тейеш.", code="request_driver_consent_required")
        traveler_fields = traveler_booking_fields(req, bound_ride, traveler)
    # Заявку ЗАКРЫВАЕМ атомарно, ДО создания поездки: условие «она всё ещё активна» живёт
    # внутри UPDATE.
    #
    # Блокировка строки выше закрывает гонку на PostgreSQL, но SQLite её игнорирует — а на
    # нём тесты, локальная разработка и демо-база. Там два одновременных accept (пассажир из
    # приложения и админ из Telegram-кнопки, или автоподбор) проходили проверку оба, и на одну
    # заявку создавались ДВЕ поездки с двумя бронями: за пассажиром выезжали два водителя,
    # каждый по своей договорённости о цене. Отменить лишнюю — значит подвести человека,
    # который уже собрался ехать.
    #
    # И как везде: саму защиту не проверял ни один тест — на SQLite блокировка пустая.
    offer_checks = [
        getattr(RequestResponse, field) == getattr(resp, field) for field in _DISPLAYED_RESPONSE_FIELDS
    ] if displayed_offer_version is not None else []
    response_changes = {"status": "accepted", "traveler_accept_key": traveler_key, "traveler_accept_hash": acceptance_hash}
    if child_count is not None:
        offer_checks.append(RequestResponse.child_restraint_offer_version == resp.child_restraint_offer_version)
        response_changes["child_restraint_accepted_version"] = displayed_offer_version
    _mutate_response(session, resp, response_changes, *offer_checks)
    if displayed_offer_version is not None:
        request_fields = _DISPLAYED_REQUEST_FIELDS
    else:
        request_fields = request_segments.REQUEST_FIELDS + ("traveler_origin", "traveler_revision", "for_relative_name")
        if traveler is not None:
            request_fields += ("max_price", "comment")
    if child_count is not None:
        request_fields += ("child_restraint_request_seats", "child_restraint_request_boosters")
    claimed = session.execute(
        update(RideRequest)
        .where(RideRequest.id == req.id, RideRequest.status == "active",
               *(getattr(RideRequest, key) == getattr(req, key) for key in request_fields))
        .values(status="matched")
    )
    if claimed.rowcount == 0:
        session.rollback()
        raise herr(400, "Заявка уже закрыта", "Заявка инде ябылған")
    # Цена отклика идёт прямо в Ride/Booking мимо клампа create_ride (0..100000) → кламп здесь же,
    # иначе водитель отдаёт цену до 1_000_000 (потолок RespondIn) в обход общего лимита.
    # Берём цену НА СТОЛЕ (после торга), а не первое предложение водителя: иначе поездка
    # создавалась бы по цене, от которой обе стороны уже отошли.
    price = accepted_response_price(resp)
    if bound_ride is not None:
        # CAS по версии условий + прежние условия внутри UPDATE защищают и SQLite, где FOR UPDATE
        # не работает (RS-02 А). Место списывается на участке заявки, а не со всего рейса; захват
        # заявки выше и списание мест откатываем вместе при отказе; цену опубликованного рейса не меняем.
        ride_fields = request_segments.RIDE_FIELDS + (("no_minors",) if traveler is not None else ())
        reserved = ride_seats.take(
            session, bound_ride, ride_seats.span(bound_ride, section[0], section[1]), req.seats,
            extra_where=[Ride.driver_id == resp.driver_id, Ride.status == RideStatus.active,
                         *(getattr(Ride, key) == getattr(bound_ride, key)
                           for key in ride_fields)],
        )
        if not reserved:
            session.rollback()
            raise herr(409, "Места или условия рейса только что изменились. Обнови предложения.",
                       "Рейстың урындары йәки шарттары хәҙер генә үҙгәрҙе. Тәҡдимдәрҙе яңырт.")
        ride = bound_ride
    else:
        depart = traveler_request_departure(req, resp) if traveler is not None else req.desired_at or (utcnow() + timedelta(hours=1))
        ride = Ride(
            driver_id=resp.driver_id, from_city=req.from_city, to_city=req.to_city, depart_at=depart,
            seats_total=req.seats, seats_left=0, price=price, category=req.category, status=RideStatus.active,
        )
        session.add(ride)
        session.flush()   # новая поездка нужна только для старых откликов без ride_id
    booking = Booking(   # бронь на ПАССАЖИРА заявки (а не на того, кто принял — важно при admin-accept)
        ride_id=ride.id, passenger_id=req.passenger_id, seats=req.seats, price=price * req.seats,
        status=BookingStatus.confirmed, confirmed_at=utcnow(), boarding_code=gen_otp(),
        pickup_stop=section[0] if section else None,
        dropoff_stop=section[1] if section else None,
        child_restraint_mode="driver" if child_count is not None else None,
        child_restraint_request_seats=child_count.seats if child_count is not None else 0,
        child_restraint_request_boosters=child_count.boosters if child_count is not None else 0,
        **traveler_fields,
    )
    session.add(booking)
    session.flush()
    resp.status = "accepted"   # req.status уже выставлен атомарным UPDATE выше
    resp.booking_id = booking.id
    session.add(resp)
    pax = session.get(User, req.passenger_id)
    pax_name = pax.name if pax else "Пассажир"
    # Маршрут РЕЙСА, а не заявки, и пометка о посадке на остановке БЕЗ названия села — как в пуше
    # «Новая бронь» (`bookings.py`, P3 PR186; ревью PR190, 23.10.2026). Заявка пассажирки несёт её
    # село посадки/высадки, а пуш лежит на экране блокировки водителя. Само место водитель видит
    # в приложении (бронь, `/driver/bookings`). Старый отклик без `ride_id` создал поездку по
    # заявке, и её города — те же, что в заявке: для него текст не меняется.
    route = f"{ride.from_city} → {ride.to_city}"
    stop_ru = " · посадка по пути" if booking.pickup_stop else ""
    stop_ba = " · юл ыңғайында ултыра" if booking.pickup_stop else ""
    accepted_note = stage_notification(
        session, resp.driver_id, "ride",
        "Заявку приняли", "Заявка ҡабул ителде",
        f"{pax_name}: {route}{stop_ru}", f"{pax_name}: {route}{stop_ba}",
        ref_kind="booking", ref_id=booking.id,
    )
    closed_notes = close_open_responses(session, req, kept_id=resp.id, reason="accepted")
    # После повтора бронь читается из БД. К тому времени отклики и уведомления уже зафиксированы.
    session.commit()
    session.refresh(booking)
    notify_map_changed()
    for note in [accepted_note, *closed_notes]:
        send_recorded_notification(session, note)
    return booking


def _traveler_offer(session: Session, response_id: int, user: User):
    req, resp = _locked_response(session, response_id)
    role = _bargain_role(resp, req, user)
    if role is None:
        raise herr(403, "Нет доступа", "Рөхсәт юҡ")
    if request_traveler_mode(req) == "self":
        raise herr(409, "У этой заявки обычное принятие отклика.", "Был ғаризаның яуабы ғәҙәти тәртиптә ҡабул ителә.")
    if resp.status == "accepted" and role == "passenger" and resp.booking_id is not None:
        return req, resp, role, None, None
    if wheelchair_vehicle_unconfirmed(req):
        raise _wheelchair_refusal()
    if req.status != "active" or resp.status != "offered":
        raise herr(409, "Предложение закрыто.", "Тәҡдим ябылған.")
    rideshare_pilot_route.require_new_route(req.from_city, req.to_city, req.category)
    driver = session.get(User, resp.driver_id)
    _guard_request_parties(session, req, driver)
    ride = None
    if resp.ride_id is not None:
        ride = session.exec(select(Ride).where(Ride.id == resp.ride_id)
                            .with_for_update().execution_options(populate_existing=True)).first()
        if ride is None:
            raise _ride_no_longer_fits()
        _bound_section(session, req, driver, ride)
        if resp.route_snapshot != request_segments.snapshot(ride, req):
            raise _ride_no_longer_fits()
    else:
        rideshare_disruption.require_publication(session, resp.driver_id, req.category, lock=True, disclose=role == "driver")
        if traveler_request_departure(req, resp) <= utcnow():
            raise _ride_no_longer_fits()
    return req, resp, role, ride, traveler_offer_version(req, resp, ride)


def request_traveler_waiting(session: Session, response_id: int) -> bool:
    """Automation can nominate a driver's open offer without accepting a passenger's counter."""
    req, resp = _locked_response(session, response_id)
    if (rideshare_off_for(req.category) or request_traveler_mode(req) == "self" or req.status != "active" or
            resp.status != "offered" or (resp.last_offer_by or "driver") != "driver"):
        return False
    owner = session.get(User, req.passenger_id)
    if owner is None:
        return False
    try:
        req, resp, _, ride, version = _traveler_offer(session, response_id, owner)
    except HTTPException:
        return False
    if version is None:
        return False
    if resp.traveler_owner_waiting == version:
        return True
    try:
        _mutate_response(session, resp, {"traveler_owner_waiting": version}, *_traveler_offer_checks(req, ride))
    except HTTPException:
        return False
    session.commit()
    return True


def _traveler_offer_checks(req, ride):
    checks = [select(RideRequest.id).where(
        RideRequest.id == req.id, RideRequest.status == "active",
        RideRequest.traveler_revision == req.traveler_revision,
        RideRequest.traveler_origin == req.traveler_origin,
    ).exists()]
    if ride is not None:
        checks.append(select(Ride.id).where(
            Ride.id == ride.id, Ride.status == RideStatus.active, Ride.terms_version == ride.terms_version,
            Ride.no_minors == ride.no_minors,
        ).exists())
    return checks


@router.get("/responses/{response_id}/traveler-confirmation")
def get_traveler_confirmation(
    response_id: int, response: Response, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    response.headers["Cache-Control"] = "no-store"
    req, resp, role, ride, version = _traveler_offer(session, response_id, user)
    if version is None:
        return {"state": "accepted", "booking_id": resp.booking_id}
    owner_fields = {"for_another": request_traveler_mode(req) == "other"} if role == "passenger" else {}
    waiting = resp.traveler_owner_waiting == version or resp.traveler_driver_consent == version
    return {"state": "waiting_for_owner" if waiting else "offered", "version": version, **owner_fields,
            "last_offer_by": resp.last_offer_by, "driver_consented": resp.traveler_driver_consent == version,
            "price": accepted_response_price(resp), "seats": req.seats, "ride_id": resp.ride_id,
            "from_city": req.from_city, "to_city": req.to_city, "no_minors": bool(ride and ride.no_minors),
            "depart_at": ride.depart_at if ride else traveler_request_departure(req, resp)}


class DriverTravelerConsentIn(BaseModel):
    version: str = Field(min_length=64, max_length=64)


@router.post("/responses/{response_id}/traveler-driver-consent")
def consent_to_traveler_offer(
    response_id: int, body: DriverTravelerConsentIn,
    user: User = Depends(current_user), session: Session = Depends(get_session),
):
    req, resp, role, ride, version = _traveler_offer(session, response_id, user)
    if role != "driver" or resp.last_offer_by != "passenger" or version != body.version:
        raise herr(409, "Цена изменилась. Проверь предложение.", "Хаҡ үҙгәрҙе. Тәҡдимде тикшер.", code="request_offer_changed")
    if resp.traveler_driver_consent != version:
        guard_rideshare(req.category)
        _mutate_response(session, resp, {"traveler_driver_consent": version}, *_traveler_offer_checks(req, ride))
        session.commit()
    return {"state": "waiting_for_owner"}


@router.post("/responses/{response_id}/traveler-confirmation")
def confirm_request_traveler(
    response_id: int, body: TravelerConfirmationIn, key: IdempotencyKey = None,
    user: User = Depends(current_user), session: Session = Depends(get_session),
):
    if key is None:
        raise herr(422, "Повтори действие из приложения.", "Ғәмәлде ҡушымтанан ҡабатла.", code="idempotency_key_invalid")
    resp = session.get(RequestResponse, response_id)
    if resp is None:
        raise herr(404, "Отклик не найден", "Яуап табылманы")
    booking = accept_request_response(session, resp, actor=user, traveler=body, traveler_key=validate_key(key))
    return {"booking_id": booking.id}


class DisplayedOfferAcceptance(BaseModel):
    offer_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


@router.post("/responses/{response_id}/accept")
def accept_response(response_id: int, body: DisplayedOfferAcceptance | None = None,
                    user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Принять цену, которая сейчас на столе → Ride+Booking. Возвращает booking_id.

    Принимает ТОТ, ЧЕЙ ХОД: пассажир — цену водителя, водитель — встречную цену пассажира.
    Принять собственное предложение нельзя: это не сделка, а просто повтор своих слов.
    Админ по-прежнему принимает ЗА пассажира (заявка по звонку, человек без интернета) —
    но только когда ход действительно пассажирский."""
    resp = session.get(RequestResponse, response_id)
    if not resp:
        raise herr(404, "Отклик не найден", "Яуап табылманы")
    req = session.get(RideRequest, resp.request_id)
    if not req:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    role = _bargain_role(resp, req, user)
    last = (getattr(resp, "last_offer_by", "") or "driver")
    if role is None:
        if user.role != UserRole.admin:
            raise herr(403, "Нет доступа", "Рөхсәт юҡ")
        role = "passenger"        # админ действует от имени пассажира
    # Водитель отозвал предложение — принять его нельзя. Раньше строка удалялась и сюда
    # приходил 404; теперь она остаётся следом для потолка темпа, поэтому статус проверяем явно
    # (волна 51). Иначе отозванный отклик снова стал бы принимаемым.
    if resp.status == "withdrawn":
        raise herr(409, "Водитель отозвал это предложение", "Водитель был тәҡдимен кире алды")
    if resp.status == "declined":
        raise herr(409, "Торг закрыт — по этому отклику не договорились",
                   "Һатыулашыу ябылған — был яуап буйынса килешмәгәндәр")
    if last == role and request_traveler_mode(req) == "self" and resp.status != "accepted":
        raise herr(409, "Сейчас ход другой стороны — свою же цену принять нельзя",
                   "Хәҙер икенсе яҡтың сираты — үҙ хаҡыңды ҡабул итеп булмай")
    # ⬇️ Пауза «Справедливости» (§2) на ОБЕИХ сторонах. Торг — это две двери, а гейт стоял
    # только на одной: отклик и встречная цена отстранённому закрыты, а «принять» — нет.
    # Значит висящий отклик доводился до конца, и отстранённый водитель снова садился за руль
    # с пассажиром (проверено запросом: 200 и booking_id, аудит 2026-08-08, волна 9).
    #
    # Проверяем именно ОБОИХ, а не только нажимающего: иначе отстранённому достаточно
    # дождаться, пока «принять» нажмёт вторая сторона, — и поездка всё равно состоится.
    if user.role != UserRole.admin:
        ensure_active(session, user.id)          # моё действие — про мой аккаунт, свой текст
    other_id = resp.driver_id if role == "passenger" else req.passenger_id
    # Блокировка — инструмент защиты от преследования, и у неё была та же вторая дверь, что у
    # паузы: ОТКЛИК заблокированному закрыт (403 выше), а ПРИНЯТЬ цену он мог. Достаточно было
    # откликнуться до блокировки и дождаться своего хода — и человек, которого заблокировали,
    # оказывался за рулём у того, кто от него закрылся (проверено запросом: 200 и booking_id,
    # аудит 2026-08-08, волна 10). Текст намеренно глухой: он не сообщает о факте блокировки.
    if other_id and other_id != user.id and is_blocked(session, user.id, other_id):
        raise herr(403, "Недоступно", "Мөмкин түгел")
    if other_id and other_id != user.id and account_paused(session, other_id):
        # Второй стороне НЕ говорим, что человека наказали (чужая история разбора), и не
        # обвиняем её саму: текст про невозможность сделки, а не про чей-то аккаунт.
        if role == "passenger":
            raise herr(409, "Этот водитель сейчас не выходит в рейс. Заявка активна — дождись другого отклика.",
                       "Был водитель хәҙер юлға сыҡмай. Заявка актив — башҡа яуапты көт.")
        raise herr(409, "Пассажир сейчас не может оформить поездку. Попробуй другую заявку.",
                   "Пассажир хәҙер сәфәр аса алмай. Башҡа заявканы ҡарап ҡара.")
    booking = accept_request_response(
        session, resp, actor=user, expected_terms=_response_terms(resp),
        displayed_offer_version=(body.offer_version or "") if body else "",
    )
    return {"booking_id": booking.id}


@router.delete("/responses/{response_id}")
def withdraw_response(response_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Автор может отозвать отклик до принятия. Сохраняем строку в состоянии withdrawn."""
    _req, resp = _locked_response(session, response_id)
    if resp.driver_id != user.id:   # только свой отклик (даже админ чужой не трогает — это личное действие водителя)
        raise herr(403, "Можно отозвать только свой отклик", "Тик үҙ яуабыңды ғына кире алып була")
    if resp.status == "accepted":
        raise herr(409, "Отклик уже принят — отозвать нельзя", "Яуап инде ҡабул ителгән — кире алып булмай",
                   code="response_already_accepted")
    # Помечаем, а не удаляем. Раньше строка стиралась — и вместе с ней исчезал единственный след
    # того, что отклик БЫЛ. На этом держался поток уведомлений: откликнулся (пассажиру пуш) →
    # отозвал → откликнулся снова, и так сорок раз подряд (проверено запросом, аудит 2026-08-12,
    # волна 51). Счётчик, который живёт в удаляемой строке, обнуляется вместе с уликой — тот же
    # урок, что с рассылкой SMS в волне 48.
    if resp.status == "withdrawn":
        return {"ok": True}
    _mutate_response(session, resp, {"status": "withdrawn"})
    session.commit()
    return {"ok": True}


@router.get("/match/rides", response_model=List[RideOut])
def match_rides(request_id: int, response: Response, user: User = Depends(current_user),
                session: Session = Depends(get_session)):
    req = session.get(RideRequest, request_id)
    if not req:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    if req.passenger_id != user.id:
        raise herr(403, "Нет доступа к этой заявке", "Был заявкаға рөхсәт юҡ")
    pilot = rideshare_pilot_route.active_policy()
    if rideshare_off_for(req.category) or (pilot is not None and not pilot.allows_route(req)):
        return []
    q = select(Ride).where(
        Ride.status == RideStatus.active,
        ride_seats.any_free_sql(req.seats),   # RS-02 А: предфильтр; точный free_on — в segment()
        Ride.category == req.category,
        Ride.depart_at >= utcnow() - timedelta(hours=2),
    )
    if req.desired_at is not None:
        # Рейс другого дня (по местному времени) `request_segments.segment` отбросит в любом случае —
        # пусть его отсеет база по индексу даты выезда, а не Python по каждой строке.
        day_start, day_end = local_day_bounds_utc(local_date(req.desired_at))
        q = q.where(Ride.depart_at >= day_start, Ride.depart_at < day_end)
    entry = snapshot_cached()
    memo = {}   # рейсы одной линии (одинаковые откуда/куда/остановки) сверяются с заявкой один раз
    # Через public-payload: точная точка сбора (pickup/координаты) раскрывается только участнику
    # подтверждённой брони, а не всем, кто ищет попутку по заявке (приватность до брони).
    #
    # Видимость — общей функцией, как в ленте. Раньше тут стояло только «только для своих»:
    # своя проверка вместо общей означала, что про блокировку и паузу этот подбор не знал —
    # заблокированный водитель приходил к человеку прямо в ответ на его заявку
    # (аудит 2026-08-08, волна 71).
    out, scan = [], _ScanState()
    for batch in _ride_chunks(session, q, scan):
        sections, rides = {}, []
        drivers = {d.id: d for d in session.exec(select(User).where(
            User.id.in_({r.driver_id for r in batch}))).all()}
        for ride in batch:
            if pilot is not None and not pilot.allows_route(ride):
                continue
            driver = drivers.get(ride.driver_id)
            if req.women_only and gender_of(driver) != "female":
                continue
            if req.only_trusted and (driver is None or trust_level(session, driver) < INSIDER_LEVEL):
                continue
            if ride.women_only and (request_traveler_mode(req) != "self" or gender_of(user) != "female"):
                continue
            section = request_segments.segment(ride, req, entry, memo)
            if section is not None:
                sections[ride.id] = section
                rides.append(ride)
        # RS-02 Б: цена участка заявки в рублях (D7) — из ORM-рейса (там stop_prices_json).
        seg_prices = {ride.id: ride_seats.segment_price(ride, sections[ride.id][0], sections[ride.id][1])
                      for ride in rides}
        page = [r.model_copy(update={
            "matched_stop": sections[r.id][0] or None,
            "matched_from_start": sections[r.id][0] == "",
            "matched_dropoff_stop": sections[r.id][1] or None,
            "matched_to_end": sections[r.id][1] == "",
            "segment_price": seg_prices[r.id],   # пассажир видит цену своего участка до брони
        }) for r in rides_out(rides, session)]
        out.extend(visible_rides(public_rides_payload(page), user, session, women_only=req.women_only))
        if len(out) >= FEED_MAX:
            scan.apply(response)
            return out[:FEED_MAX]
    scan.apply(response)
    return out
