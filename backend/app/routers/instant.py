"""«Быстрый заказ» (такси-режим, Фаза 2): presence, оценка цены, заказ + машина состояний.

Отдельный поток от плановых поездок (Ride/Booking) — тот не трогаем.
Приватность: координаты не логируем; телефоны сторон — только после accept.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Response
from pydantic import AwareDatetime, BaseModel, Field, UUID4
from sqlalchemy import case, update
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from ..antifraud import moderate_open_text
from ..config import settings as app_settings
from ..db import get_session
from ..errors import herr
from ..ledger import has_instant_online_attempt
from ..middleware import user_over_limit
from ..models import (DriverProfile, InstantOrder, InstantOrderStatus as S, OfferDecline, PriceComplaint,
                      Rating, Settlement, TaxiApplication, User)
from ..safety_logic import account_paused, ensure_active
from ..security import current_user, require_telegram_admin
from ..timeutil import utcnow
from .referral import reward_driver_referral
from .. import car_class
from .. import taxi_attempts
from .. import taxi_boarding_dispute
from .. import taxi_breakdown, taxi_early_exit
from .. import rating_service
from ..rating_service import guard_rating_window
from .. import debt as debt_mod
from .. import funnel
from .. import geo as geo_mod
from .. import price_freeze, taxi_consent, taxi_preorder
from .. import instant_service as isv
from .. import pretrip as pretrip_mod
from .. import promo_ride
from .. import quality as quality_mod
from .. import taxi as taxi_mod
from .. import workday as workday_mod

router = APIRouter(tags=["instant"])


def _guard_taxi_not_blocked(session: Session, driver_id: int) -> None:
    """Долг по комиссии просрочен / выше порога → водитель НЕ может возить такси.
    ПОПУТКА (плановые Ride/Booking) этим не затрагивается — там своего долга нет."""
    reason = debt_mod.taxi_block_reason(session, driver_id)
    if reason in {"declare_stale", "declare_abuse"}:
        raise herr(
            403,
            "Перевод комиссии не подтверждён. Напиши в поддержку.",
            "Комиссия өсөн күсереү раҫланмаған. Ярҙам хеҙмәтенә яҙ.",
        )
    if reason is not None:
        raise herr(403, debt_mod.TAXI_BLOCKED_MSG, debt_mod.TAXI_BLOCKED_MSG_BA)


def _guard_taxi_available(session: Session, lat: float | None = None, lng: float | None = None) -> None:
    """Гейт (a), волна 2: такси выключено глобально (taxi_enabled=False) или в этом городе
    (список TaxiCity) → 403 «Такси скоро». Применяется к ПАССАЖИРСКИМ ручкам (estimate,
    создание заказа) и к водительским. ПОПУТКА (rides/bookings) не затрагивается."""
    av = taxi_mod.availability(session, lat, lng)
    if not av["enabled"]:
        raise herr(403, av["message"]["ru"], av["message"].get("ba", av["message"]["ru"]))


def _guard_taxi_driver(
    session: Session, driver_id: int, lat: float | None = None, lng: float | None = None,
    *, refresh_standing: bool = True,
) -> None:
    """Водительские ручки такси: (a) флаг/город + (b) одобренная заявка таксиста (580-ФЗ) +
    долг + отдых (волна 2 §8) + пауза качества (§9: жалобы). Всё блокирует ТОЛЬКО такси
    (presence/offer/accept), попутка работает; активный заказ НЕ рубится —
    arrived/onboard/done через этот гейт не ходят."""
    _guard_taxi_available(session, lat, lng)
    guard_driver_ready(session, driver_id, refresh_standing=refresh_standing)


def guard_driver_ready(session: Session, driver_id: int, *, refresh_standing: bool = True) -> None:
    """Готов ли ВОДИТЕЛЬ работать в такси прямо сейчас — всё, кроме доступности такси в точке.

    Вынесено из `_guard_taxi_driver`, чтобы этим же правилом отвечал тумблер «Я на линии»
    (`POST /driver/online`). Раньше тумблер не проверял НИЧЕГО: человек нажимал, получал
    зелёный и 200 OK, а линия была закрыта долгом, отдыхом, документами или паузой — и он
    узнавал об этом только по тому, что заказы не приходят (аудит сценариев 30.08, P0).

    Точку (lat/lng) здесь не спрашиваем намеренно: тумблер нажимают в кабинете, где координат
    нет, а проверка «работает ли такси в этом городе» без координат отвечает «нет» и закрыла
    бы линию всем разом.
    """
    # Пауза «Справедливости» (§2). Стоит первой и намеренно здесь, а не в каждой ручке
    # по отдельности: отстранённый разбором жалобы водитель не выходит на линию и не берёт
    # заказ. Раньше проверки не было — пауза рубила публикацию попутки, но такси продолжало
    # возить (аудит 2026-08-06). Активный заказ не рвётся: arrived/onboard/done сюда не ходят.
    ensure_active(session, driver_id, refresh=refresh_standing)
    if not taxi_mod.is_approved_taxi_driver(session, driver_id):
        # Документы просрочены — это не «ты не прошёл проверку», а «продли и возвращайся».
        # Разный текст важен: первый обвиняет человека, второй объясняет, что делать.
        if taxi_mod.taxi_docs_expired(session, driver_id):
            raise herr(403, taxi_mod.MSG_DOCS_EXPIRED["ru"], taxi_mod.MSG_DOCS_EXPIRED["ba"])
        # Машина из стоп-списка: не про сроки и не про наши очереди, а про то, на чём
        # человек собрался возить людей. Текст сразу говорит, что попутка работает.
        if taxi_mod.car_retired(session, driver_id):
            raise herr(403, taxi_mod.MSG_CAR_RETIRED["ru"], taxi_mod.MSG_CAR_RETIRED["ba"])
        # Реестра ФГИС нет действующего разрешения — тоже не обвинение, а путь: получить
        # его бесплатно за 5–20 дней, а пока возить попуткой, которой разрешение не нужно.
        if taxi_mod.taxi_permit_missing(session, driver_id):
            raise herr(403, taxi_mod.MSG_NO_PERMIT["ru"], taxi_mod.MSG_NO_PERMIT["ba"])
        # Машину давно не показывали — это не про документы и не про реестр, поэтому и
        # текст свой: что снять и сколько это займёт.
        if taxi_mod.taxi_car_photo_blocked(session, driver_id):
            from .. import carphoto as cp_mod
            raise herr(403, cp_mod.MSG_BLOCKED[cp_mod.TAXI]["ru"],
                       cp_mod.MSG_BLOCKED[cp_mod.TAXI]["ba"])
        raise herr(403, taxi_mod.TAXI_NOT_APPROVED_MSG, taxi_mod.TAXI_NOT_APPROVED_MSG_BA)
    _guard_taxi_not_blocked(session, driver_id)
    pretrip_mod.guard_pretrip(session, driver_id)   # 580-ФЗ: подтверждение готовности на сегодня
    workday_mod.guard_taxi_rested(session, driver_id)
    quality_mod.guard_taxi_quality(session, driver_id)


# ------------------------------ схемы ------------------------------
class WaypointIn(BaseModel):
    """Остановка по пути. С координатами, а не названием: по ней строят маршрут и считают цену."""
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    text: str = Field("", max_length=200)


class EstimateIn(BaseModel):
    from_lat: float = Field(..., ge=-90, le=90)
    from_lng: float = Field(..., ge=-180, le=180)
    to_lat: float = Field(..., ge=-90, le=90)
    to_lng: float = Field(..., ge=-180, le=180)
    from_text: str = Field("", max_length=200)
    to_text: str = Field("", max_length=200)
    # Классы: standard = Эконом, comfort = Комфорт, business = Бизнес, minivan = Минивэн
    # (docs/taxi-classes-2026-08.md). Класс машины считается классификатором, а не заявляется.
    category: Literal["standard", "comfort", "business", "minivan"] = "standard"
    # Опции салона (детское кресло по группе, бустер, коляска, собака-проводник, животное,
    # большой багаж). Это НЕ класс: одна машина не может стоять в двух классах, а кресло
    # возить может любая. Фильтр жёсткий — машине без кресла такой заказ не предлагаем.
    options: list[str] = Field(default_factory=list)
    # Круговой рейс: водитель везёт туда, ждёт и везёт обратно, обратная дорога со скидкой.
    # Только межгород — в городе порожняка нет (isv.round_trip_available).
    round_trip: bool = False
    # Время подачи для ПРЕДЗАКАЗА. Пусто = «сейчас».
    #
    # Без него экран показывал цену на «сейчас», а предзаказ оформлялся по цене на время
    # подачи: заказ на пять утра, сделанный днём, показывал дневную цену, а считался по
    # ночной. Человек запоминал увиденное число и утром получал другое (решение Александра,
    # 2026-08-28). Спрос и погоду на завтра всё равно не предскажем — а ночную ставку обязаны.
    scheduled_at: Optional[datetime] = None
    # Сколько водитель ждёт на месте, минут. Ноль = обычная поездка в одну сторону.
    return_wait_min: int = Field(0, ge=0, le=24 * 60)
    # Остановки по пути: A → точки → B. Не больше трёх (решение Александра, 2026-08-23):
    # каждая удлиняет поездку и цену, а на четвёртой водители начинают отказываться — заказ
    # висит до истечения, и виноватым выглядит приложение. Экран даёт столько же.
    waypoints: list[WaypointIn] = Field(default_factory=list, max_length=3)
    # ВНИМАНИЕ: поля цены здесь НЕТ намеренно — сервер считает сам, клиенту не верим.


class OrderIn(EstimateIn):
    # Как найти пассажира (аудит 2026-07-26): в селе адрес «Ленина 12» — пять домов без
    # табличек, а чат открывается только ПОСЛЕ принятия заказа. Комментарий и подъезд уходят
    # водителю вместе с оффером.
    comment: str = Field("", max_length=300)
    entrance: str = Field("", max_length=60)
    # Заказ ДЛЯ ДРУГОГО человека: сын из Уфы вызывает такси маме в Баймаке. Без этих полей
    # водитель звонил заказчику в другой город, а мама стояла у ворот и не знала, приехала ли машина.
    for_name: str = Field("", max_length=120)
    for_phone: str = Field("", max_length=32)
    for_other: bool = False
    # «Только женщина за рулём». В попутках такой выбор был с самого начала, а в такси —
    # нет, хотя ночью в чужую машину садятся именно здесь (аудит 2026-08-06). Фильтр
    # ЖЁСТКИЙ: молча подсунуть мужчину — обмануть в том, ради чего галочку и ставили.
    # Не нашлось никого — заказ честно истекает, и человек сам решает, искать ли шире.
    women_only: bool = False
    # Чем рассчитаются: cash | sbp | negotiate. Пусто → «договоримся на месте».
    # Карты и корпоративный счёт заведены, но выключены — их сервер не примет.
    payment_method: str = Field("", max_length=16)


class WaypointsIn(BaseModel):
    """Новый набор остановок. Проеденные сюда не входят — сервер сохранит их сам.

    Лимит тот же, что при заказе: три ещё не проеденные точки. Проеденные не считаются —
    спорить о том, что уже позади, не о чем.
    """
    waypoints: list[WaypointIn] = Field(default_factory=list, max_length=3)
    max_price_kop: int | None = Field(None, ge=0, strict=True)


class DestinationIn(BaseModel):
    """Новый адрес назначения. Цену считает сервер — из клиента она не принимается."""
    to_lat: float = Field(..., ge=-90, le=90)
    to_lng: float = Field(..., ge=-180, le=180)
    to_text: str = Field("", max_length=200)
    # true = только посчитать и показать, ничего не менять. Пассажир должен увидеть новую
    # цену ДО того, как согласится: «станет 480 ₽ вместо 320 ₽».
    preview: bool = False
    max_price_kop: int | None = Field(None, ge=0, strict=True)


class DeclineDestinationIn(BaseModel):
    """Почему водитель не может ехать по новому адресу.

    Причина нужна не для отчётности, а пассажиру: «просто завершено» посреди поездки звучит
    как произвол, а названная причина превращает отказ в понятную ситуацию. Плюс это данные:
    если половина отказов «далеко от моей зоны» — значит мы плохо спрашиваем зону на линии.
    """
    reason: Literal["shift_end", "out_of_zone", "no_fuel", "other"] = "other"
    # Пустая строка — явное завершение без предложения. Пропуск — старый клиент.
    asked_at: str = Field("", max_length=64)


class PresenceIn(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class CancelIn(BaseModel):
    reason: str = Field("", max_length=200)
    max_cancel_fee_kop: int = Field(0, ge=0, strict=True)


class ZoneIn(BaseModel):
    """База зоны + два согласия. Старые значения (intercity/region) принимаем ради
    приложений, которые ещё не обновились: сервер сам переводит их в базу + тумблеры."""
    work_zone: Literal["city", "district", "intercity", "region"]
    work_city: Optional[str] = Field(None, max_length=100)
    work_district: Optional[str] = Field(None, max_length=100)
    work_intercity: Optional[bool] = None
    work_regions: Optional[bool] = None
    work_direction_id: Optional[int] = None


# ------------------------------ зона работы (волна 2, география) ------------------------------
def _zone_payload(session: Session, dp: Optional[DriverProfile]) -> dict:
    direction = None
    if dp is not None and dp.work_direction_id is not None:
        s = session.get(Settlement, dp.work_direction_id)
        direction = geo_mod.settlement_payload(s) if s else None
    return {
        "work_zone": dp.work_zone if dp else None,
        "work_city": dp.work_city if dp else None,
        "work_district": dp.work_district if dp else None,
        "work_intercity": bool(dp.work_intercity) if dp else False,
        "work_regions": bool(dp.work_regions) if dp else False,
        "work_direction_id": dp.work_direction_id if dp else None,
        "work_direction": direction,
    }


def normalize_zone(body) -> tuple:
    """Вход приложения → (база, город, район, загород, регионы, направление).

    Старое приложение шлёт work_zone=intercity/region — переводим: база остаётся городом,
    включаются тумблеры. Новое шлёт city/district + тумблеры явно."""
    zone = body.work_zone
    intercity = body.work_intercity
    regions = body.work_regions
    if zone in ("intercity", "region"):
        intercity = True if intercity is None else intercity
        regions = (zone == "region") if regions is None else regions
        zone = "city"
    base = "district" if zone == "district" else "city"
    city = (body.work_city or "").strip() or None
    district = (body.work_district or "").strip() or None
    if base == "city":
        district = None
    else:
        city = None
    intercity = bool(intercity)
    regions = bool(regions) and intercity      # «соседние регионы» без выезда загород бессмысленны
    direction_id = body.work_direction_id if intercity else None
    return base, city, district, intercity, regions, direction_id


@router.get("/instant/zone")
def get_zone(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Текущая зона работы таксиста (показ в кабинете рядом с тумблером «на линии»)."""
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    return _zone_payload(session, dp)


@router.post("/instant/zone")
def set_zone(body: ZoneIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Выбор зоны: база (🏙 мой город/село или 🗺 мой район) + тумблеры «выезд загород»
    (опц. с направлением) и «соседние регионы». Как «Мой район» у Яндекс Про, но бесплатно:
    в базовом режиме обе точки заказа внутри зоны, выход за неё — только с тумблером.
    Только водитель с одобренной заявкой таксиста (580-ФЗ). Влияет ТОЛЬКО на такси-matcher,
    попутка (Ride/Booking) не затрагивается."""
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    if not dp:
        raise herr(409, "Сначала стань водителем (профиль водителя не найден)", "Башта йөрөтөүсе бул (йөрөтөүсе профиле табылманы)")
    if not taxi_mod.is_approved_taxi_driver(session, user.id):
        raise herr(403, taxi_mod.TAXI_NOT_APPROVED_MSG, taxi_mod.TAXI_NOT_APPROVED_MSG_BA)
    base, city, district, intercity, regions, direction_id = normalize_zone(body)
    if direction_id is not None and session.get(Settlement, direction_id) is None:
        raise herr(404, "Направление не найдено в справочнике", "Йүнәлеш белешмәлектә табылманы")
    if district and not geo_mod.district_exists(session, district):
        # Опечатка в районе = тишина в офферах, и человек не поймёт почему. Лучше честный отказ.
        raise herr(422, "Такого района нет в справочнике. Выбери район из подсказок.",
                   "Бындай район белешмәлә юҡ. Районды тәҡдимдәрҙән һайла.")
    dp.work_zone = base
    dp.work_city = city
    dp.work_district = district
    dp.work_intercity = intercity
    dp.work_regions = regions
    dp.work_direction_id = direction_id
    session.add(dp)
    session.commit()
    session.refresh(dp)
    return _zone_payload(session, dp)


# ------------------------------ смена / отдых (волна 2, §8) ------------------------------
@router.get("/instant/workday")
def get_workday(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Сводка смены таксиста для кабинета: сколько на линии, сколько осталось, блок отдыха,
    когда разблокировка, использован ли «один попутчик домой» + дашборд (заработок/заказы
    за сегодня, текущая ступень комиссии)."""
    s = workday_mod.summary(session, user.id)
    s.update(debt_mod.driver_dashboard(session, user.id))
    return s


@router.get("/driver/earnings")
def driver_earnings_ep(period: str = "week", user: User = Depends(current_user),
                       session: Session = Depends(get_session)):
    """История заработка водителя за период (week|month|all): суммарно + разбивка по дням.
    Только СВОИ данные (по токену). Считаем SQL-агрегатом, база — цена завершённых
    такси-заказов (как «заработок за сегодня»)."""
    return debt_mod.driver_earnings(session, user.id, period)


@router.get("/instant/demand")
def instant_demand(city: Optional[str] = None, user: User = Depends(current_user),
                   session: Session = Depends(get_session)):
    """Карта спроса для водителя: АНОНИМНЫЕ тепловые зоны «где сейчас ищут такси».
    Только агрегаты (зоны огрублены до ~1 км), без личности/телефонов/конкретных заказов.
    Источник — те же активные поиски, что и surge (переиспользуем, не дублируем сбор).
    Доступ — одобренный таксист (роль водителя). Такси выключено в зоне → зона в ответ
    не попадает; выключенный город → пустой zones + честный updated_at."""
    if not taxi_mod.is_approved_taxi_driver(session, user.id):
        raise herr(403, taxi_mod.TAXI_NOT_APPROVED_MSG, taxi_mod.TAXI_NOT_APPROVED_MSG_BA)
    # Свой id — чтобы сервер подписал зоны расстоянием от живой позиции водителя.
    # Наружу это не «где водитель», а «сколько километров до зоны»: его точка не уходит.
    return isv.demand_zones(session, city, driver_id=user.id)


@router.get("/instant/nearby-drivers")
def nearby_drivers_ep(lat: float, lng: float, user: User = Depends(current_user),
                      session: Session = Depends(get_session)):
    """Свободные машины «на линии» рядом с пассажиром — АНОНИМНЫЕ точки на карте + ≈ETA
    до подачи и класс кузова (для карты в режиме такси). Только реальные presence-данные,
    без личности водителя (ни id, ни телефона). Нет Redis → пустой список (карта без машинок).

    Класс нужен, чтобы метка выглядела как та машина, которая приедет: человек выбрал Бизнес
    и должен видеть на карте бизнес-машины, а не одинаковые точки."""
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        raise herr(400, "Некорректные координаты", "Координаталар дөрөҫ түгел")
    # Наружу отдаём РОВНО точку, ETA и класс машины. `nearby_drivers` знает больше (например,
    # расстояние — оно нужно расчёту дальней подачи), но карта не место, где это раздают:
    # список полей публичной ручки должен расти осознанно, а не сам собой вслед за внутренним.
    return {"drivers": [
        {k: v for k, v in d.items() if k in ("lat", "lng", "eta_min", "category")}
        for d in isv.nearby_drivers(lat, lng, session=session)
    ]}


# ------------------------------ presence ------------------------------
@router.post("/instant/presence")
def presence(body: PresenceIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Heartbeat координат водителя «на линии» → Redis GEO. Только для онлайн-водителя.
    Координаты в БД/логи не пишем — только эфемерно в Redis (TTL сам чистит)."""
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    if not dp or not dp.online:
        raise herr(409, "Сначала включи «Я на линии»", "Башта «Мин линияла»-ны ҡабыҙ")
    _guard_taxi_driver(session, user.id, body.lat, body.lng)   # флаг/город + заявка таксиста + долг + отдых
    ok = isv.presence_heartbeat(user.id, body.lat, body.lng)
    # Учёт смены (§8): +интервал от прошлого пинга (кэп ≤ workday_step_cap_sec),
    # предупреждения ≤60/≤15 мин, на лимите — limit_reached_at (следующий presence → 403).
    wd = workday_mod.record_heartbeat(session, user.id)
    return {
        "ok": ok, "ttl_sec": isv.settings.presence_ttl_sec,
        "shift_seconds_online": wd.seconds_online,
        "shift_remaining_sec": max(0, workday_mod.shift_limit_sec() - wd.seconds_online),
    }


# ------------------------------ оценка цены ------------------------------
def guard_estimate_budget(user_id: int) -> None:
    """Персональный потолок на оценку цены. За каждым вызовом может стоять платный запрос в
    Yandex Routing/Weather, а кэш обходится чуть сдвинутыми координатами. IP-лимит стоит в
    middleware, но IP меняется прокси — аккаунт нет, поэтому потолок и здесь (аудит 2026-08-03)."""
    if user_over_limit("estimate", user_id, app_settings.rate_limit_estimate_per_user_per_min):
        raise herr(429, "Слишком много расчётов подряд. Подожди минуту и попробуй снова.",
                   "Артыҡ күп иҫәпләү. Бер минут көт тә яңынан ҡабатла.")


@router.post("/instant/estimate")
def estimate(body: EstimateIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Оценка цены ДО заказа. Сервер считает сам (haversine × road_k) — цена из клиента игнорируется.

    Скидку по промокоду показываем ЗДЕСЬ, а не после поездки: человек должен видеть выгоду до
    того, как нажал «Заказать», иначе промокод для него не существует."""
    guard_estimate_budget(user.id)
    _guard_taxi_available(session, body.from_lat, body.from_lng)   # пассажиру — только гейт (a)
    # Предзаказ считаем на ВРЕМЯ ПОДАЧИ, обычный заказ — на сейчас (см. EstimateIn.scheduled_at).
    когда = _parse_scheduled_at(body.scheduled_at) if body.scheduled_at else None
    waypoints = [w.model_dump() for w in body.waypoints]
    est = isv.estimate(session, (body.from_lat, body.from_lng), (body.to_lat, body.to_lng),
                       body.category, round_trip=body.round_trip,
                       waypoints=waypoints, when=когда,
                       # Опции салона стоят денег (кресло 150 ₽) — цена обязана их учитывать
                       # ещё ДО заказа, иначе на экране одна сумма, а в заказе другая.
                       options=body.options)
    # Цену, которую человек сейчас увидит, закрепляем на price_freeze_sec: пока он думает,
    # она не вырастет. Упадёт — при заказе возьмём новую, она дешевле (app/price_freeze.py).
    # Предзаказ НЕ замораживаем: его цену сервер всё равно пересчитает в момент подачи,
    # и обещать неизменность значит обещать то, чего мы не держим (решение Александра).
    est["price_locked_sec"] = 0 if когда is not None else price_freeze.remember(
        isv._redis(), user.id, (body.from_lat, body.from_lng), (body.to_lat, body.to_lng),
        body.category, car_class.dump_options(body.options), bool(body.round_trip), est,
        waypoints=waypoints)
    # Потолок доли скидки — от той же базы, что спишет сам заказ (цена МИНУС компенсации
    # водителю: подача издалека, кресло, зимняя дорога), иначе оценка ДО «Заказать» обещает
    # скидку больше, чем потом спишется (аудит leaf-1.3, B-1).
    est.update(promo_ride.preview(session, user.id, est["price"],
                                  discountable_rub=promo_ride.discountable_rub_from_estimate(est)))
    # Воронка «посмотрел цену → заказал»: без неё падение заказов после правки цены выглядит
    # как «людей мало». Внутри — склейка бурста: пока человек двигает пин по тому же маршруту,
    # это один просмотр, а не двадцать. Сбой Redis метрику гасит, но не трогает ответ.
    funnel.note_price_view(isv._redis(), user.id,
                           (body.from_lat, body.from_lng), (body.to_lat, body.to_lng))
    return est


# ------------------------------ заказ ------------------------------
class AttemptKey(BaseModel):
    request_key: UUID4


class AttemptOrderIn(OrderIn):
    request_key: UUID4


@router.post("/instant/orders/result/v1")
def attempt_result(body: AttemptKey, response: Response, user: User = Depends(current_user),
                   session: Session = Depends(get_session)):
    response.headers["Cache-Control"] = "no-store"
    return taxi_attempts.result(session, user.id, str(body.request_key), close=False)


@router.post("/instant/orders/close-attempt/v1")
def close_attempt(body: AttemptKey, response: Response, user: User = Depends(current_user),
                  session: Session = Depends(get_session)):
    """Закрываем только неотправленную попытку, существующий заказ не отменяем."""
    response.headers["Cache-Control"] = "no-store"
    return taxi_attempts.result(session, user.id, str(body.request_key), close=True)


class PricedAttemptIn(AttemptOrderIn):
    max_price_kop: int = Field(ge=0, strict=True)


@router.post("/instant/orders/attempt/v2")
def create_priced_attempt(body: PricedAttemptIn, response: Response, user: User = Depends(current_user),
                          session: Session = Depends(get_session)):
    response.headers["Cache-Control"] = "no-store"
    return _create_now(body, user, session, str(body.request_key))


@router.post("/instant/orders/attempt/v1")
def create_attempt(body: AttemptOrderIn, response: Response, user: User = Depends(current_user),
                   session: Session = Depends(get_session)):
    response.headers["Cache-Control"] = "no-store"
    return _create_now(body, user, session, str(body.request_key))


@router.post("/instant/orders")
def create_order(body: OrderIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    return _create_now(body, user, session)


def _create_now(body: OrderIn, user: User, session: Session, key: str | None = None):
    """Создать быстрый заказ: сервер считает цену → matcher ищет и предлагает ближайшему водителю.
    Нет свободных/нет Redis → заказ сразу expired («рядом никого»), но запрос не падает.
    Сурж фиксируется на заказе (price_estimate уже с ним). Страйки (§5, Модель А):
    ≥3 платные отмены/no-show за 7 дней → такси-заказы на паузе 24 ч (попутка работает)."""
    digest = taxi_attempts.fingerprint(body) if key else None
    if key:
        prior = taxi_attempts.replay(session, user.id, key, digest)
        if prior is not None:
            return isv.order_payload(session, prior, user)
    ensure_active(session, user.id)   # пауза лестницы «Справедливости» (§2) блокирует новый заказ
    _guard_taxi_available(session, body.from_lat, body.from_lng)   # пассажиру — только гейт (a)
    # Страйки §5 + resolved-жалобы no_show/unpaid/damage §9 — общий счётчик (попутка работает).
    if quality_mod.passenger_pause_until(session, user.id) is not None:
        raise herr(403, *isv.strike_pause_message())
    waypoints = [w.model_dump() for w in body.waypoints]
    est = isv.estimate(session, (body.from_lat, body.from_lng), (body.to_lat, body.to_lng),
                       body.category, round_trip=body.round_trip,
                       waypoints=waypoints,
                       # Опции салона стоят денег (кресло 150 ₽) — цена обязана их учитывать
                       # ещё ДО заказа, иначе на экране одна сумма, а в заказе другая.
                       options=body.options)
    # Заморозка: человек видел цену минуту назад — по ней и везём. Подорожало за это время —
    # платит старую, подешевело — новую (app/price_freeze.py).
    est = price_freeze.apply(
        isv._redis(), user.id, (body.from_lat, body.from_lng), (body.to_lat, body.to_lng),
        body.category, car_class.dump_options(body.options), bool(body.round_trip), est,
        waypoints=waypoints)
    taxi_preorder.expire_due(session, utcnow(), passenger_id=user.id)
    # Не даём плодить параллельные активные заказы одному пассажиру (двойной тап/спам).
    # Лочим строку пассажира → два одновременных POST сериализуются: первый создаёт заказ,
    # второй под локом видит existing и возвращает его (без row-lock оба проходили SELECT→INSERT).
    taxi_attempts.lock_passenger(session, user.id)
    attempt = None
    if key:
        if not taxi_attempts.reserve(session, user.id, key, digest):
            prior = taxi_attempts.replay(session, user.id, key, digest)
            return isv.order_payload(session, prior, user)
        attempt = taxi_attempts.read(session, user.id, key)
    if isinstance(body, PricedAttemptIn):
        taxi_consent.check_estimate(session, user.id, est, body.max_price_kop)
    now = utcnow()
    # «Заказать заново» из очереди «подожду машину». Заказ в очереди лежит в статусе `expired`
    # с живым `wait_until` — воркер по нему продолжает искать, но в список активных ниже он
    # не попадает (статус-то терминальный), и анти-дубль его не видел. Человек получал ВТОРОЙ
    # заказ, а матчер отправлял к подъезду ДВУХ разных водителей: одну машину он берёт, вторая
    # уезжает пустой и получает страйк ни за что (аудит 2026-08-07). Нажал «заказать заново» —
    # значит старого больше не ждёт: гасим очередь до создания нового заказа.
    session.execute(
        update(InstantOrder)
        .where(InstantOrder.passenger_id == user.id,
               InstantOrder.status == S.expired,
               taxi_preorder.before_deadline(now),
               InstantOrder.wait_until != None)          # noqa: E711 — SQL IS NOT NULL
        .values(wait_until=None)
    )
    existing = session.exec(
        select(InstantOrder).where(
            InstantOrder.passenger_id == user.id,
            InstantOrder.status.in_(isv.LIVE_ORDER_STATUSES),
            InstantOrder.driver_id.is_not(None) | taxi_preorder.before_deadline(now),
        )
    ).first()
    if existing:
        # Сохраняем очистку очереди, удержав lock до проверки активного заказа.
        if attempt is not None:
            attempt.order_id = existing.id
        session.commit()
        return isv.order_payload(session, existing, user)
    order = InstantOrder(
        passenger_id=user.id,
        from_lat=body.from_lat, from_lng=body.from_lng,
        to_lat=body.to_lat, to_lng=body.to_lng,
        from_text=body.from_text, to_text=body.to_text,
        category=body.category,
        options=car_class.dump_options(body.options),
        # Цена целиком: сама поездка + дорога водителя к пассажиру (см. isv.price_fields).
        **isv.price_fields(est),
        # Круговой рейс фиксируем на заказе: по нему водитель поймёт, что его ждёт обратная
        # дорога, а не просто высадка. Сервер сам решает, доступен ли он (город — нет).
        round_trip=bool(est.get("round_trip")),
        waypoints_json=isv.dump_waypoints(waypoints),
        return_wait_min=(body.return_wait_min if est.get("round_trip") else 0), distance_km=est["distance_km"],
        eta_min=est["eta_min"], tariff_id=est["tariff_id"],
        surge_k=est["surge_k"],
        pricing_k=est.get("pricing_k", est["surge_k"]),
        # Как найти пассажира + «еду не сам» — водителю в оффер (см. OrderIn).
        comment=(body.comment or "").strip()[:300],
        entrance=(body.entrance or "").strip()[:60],
        for_name=(body.for_name or "").strip()[:120],
        for_phone=(body.for_phone or "").strip()[:32],
        for_other=body.for_other,
        payment_method=_pay_method_or_default(body.payment_method),
        women_only=bool(body.women_only),
    )
    session.add(order)
    if attempt is not None:
        session.flush()
        attempt.order_id = order.id
    if isinstance(body, PricedAttemptIn):
        taxi_consent.stage_order(session, order, body.max_price_kop)
    session.commit()
    session.refresh(order)
    # Помечаем контакты в комментарии и адресах ДО отправки оффера, но ПОСЛЕ сохранения заказа:
    # журнал модерации делает commit и иначе снимет lock пассажира между проверкой и INSERT.
    moderate_open_text("\n".join(p for p in (body.comment, body.from_text, body.to_text) if p),
                       user.id, place="order_comment", session=session)
    # Скидка по промокоду ФИКСИРУЕТСЯ в заказе и списывается ровно один раз (row-lock + CAS
    # внутри). Делаем это ДО поиска водителя, чтобы и пассажир, и водитель уже в карточке
    # видели честную сумму «к оплате».
    if not isinstance(body, PricedAttemptIn):
        promo_ride.consume(session, user.id, order)
    session.refresh(order)
    funnel.note_order(isv._redis(), user.id)     # вторая половина воронки (см. app/funnel.py)
    order = isv.start_matching(session, order)   # created → searching → offered|expired
    return isv.order_payload(session, order, user)


# ------------------------------ предзаказ «на время» (MVP) ------------------------------
class ScheduleIn(OrderIn):
    # Время подачи в будущем (iso с таймзоной или naive-UTC). Обязательно для предзаказа.
    scheduled_at: datetime


def _scheduled_utc(dt: datetime) -> datetime:
    """Храним время подачи в UTC без смещения."""
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _parse_scheduled_at(dt: datetime) -> datetime:
    dt = _scheduled_utc(dt)
    now = utcnow()
    if dt <= now:
        raise herr(422, "Время подачи должно быть в будущем",
                   "Килеү ваҡыты киләсәктә булырға тейеш")
    if dt > now + timedelta(days=isv.settings.scheduled_max_days):
        d = isv.settings.scheduled_max_days
        raise herr(422, f"Предзаказ можно оформить максимум на {d} суток вперёд",
                   f"Алдан заказды иң күбендә {d} тәүлеккә алдан бирергә була")
    return dt


class PricedScheduleIn(ScheduleIn):
    max_price_kop: int = Field(ge=0, strict=True)


@router.post("/instant/scheduled/v2")
def create_priced_schedule(body: PricedScheduleIn, user: User = Depends(current_user),
                           session: Session = Depends(get_session)):
    return create_scheduled(body, user, session)


@router.post("/instant/schedule")
def create_scheduled(body: ScheduleIn, user: User = Depends(current_user),
                     session: Session = Depends(get_session)):
    """Оформить предзаказ такси «на время». Заказ создаётся в статусе `scheduled` и НЕ уходит
    в поиск сразу — активируется ко времени подачи (клиент вызывает /activate, либо ленивая
    авто-активация при GET /instant/scheduled). Цену показываем как предварительную оценку
    (сурж фиксируется НЕ сейчас, а на момент активации). Гейт (a): такси доступно в этом городе."""
    _guard_taxi_available(session, body.from_lat, body.from_lng)   # пассажиру — только гейт (a)
    # Предзаказ — та же поездка, оформленная заранее. Без этой строки пауза закрывала обычный
    # заказ, но обходилась предзаказом в два тапа (аудит 2026-08-06).
    ensure_active(session, user.id)
    if quality_mod.passenger_pause_until(session, user.id) is not None:
        raise herr(403, *isv.strike_pause_message())
    scheduled_attempt = None
    if isinstance(body, PricedScheduleIn):
        # Повтор после потери ответа. Отдельное пространство ключей от UUID поездки «сейчас».
        taxi_attempts.lock_passenger(session, user.id)
        exact = body.model_copy(update={"max_price_kop": 0})
        normalized_at = _scheduled_utc(body.scheduled_at).replace(tzinfo=timezone.utc)
        digest = taxi_attempts.fingerprint(exact.model_copy(update={"scheduled_at": normalized_at}))
        key = "sch:" + digest[:32]
        prior = taxi_attempts.replay(session, user.id, key, digest)
        if prior is None:
            # Сохраняем точные повторы заявок, созданных до нормализации часового пояса.
            legacy = taxi_attempts.fingerprint(exact)
            if legacy != digest:
                prior = taxi_attempts.replay(session, user.id, "sch:" + legacy[:32], legacy)
                if prior is not None and prior.status != S.cancelled:
                    if taxi_attempts.reserve(session, user.id, key, digest):
                        taxi_attempts.read(session, user.id, key).order_id = prior.id
                        session.commit()
        if prior is not None and prior.status != S.cancelled:
            prior = taxi_preorder.expire_if_due(session, prior)
            return isv.order_payload(session, prior, user)
    when = _parse_scheduled_at(body.scheduled_at)
    if isinstance(body, PricedScheduleIn):
        if not taxi_attempts.reserve(session, user.id, key, digest):
            prior = taxi_attempts.replay(session, user.id, key, digest)
            if prior.status != S.cancelled:
                prior = taxi_preorder.expire_if_due(session, prior)
                return isv.order_payload(session, prior, user)
        scheduled_attempt = taxi_attempts.read(session, user.id, key)
    # Цену считаем на время ПОДАЧИ, а не нажатия (волна 163): иначе заказ на пять утра,
    # оформленный днём, уходит по дневной ставке и в мороз за ним никто не едет.
    # Круговой рейс и остановки — тоже часть цены, их нельзя терять у предзаказа.
    est = isv.estimate(session, (body.from_lat, body.from_lng), (body.to_lat, body.to_lng),
                       body.category, round_trip=body.round_trip,
                       waypoints=[w.model_dump() for w in body.waypoints], when=when,
                       options=body.options)
    if isinstance(body, PricedScheduleIn):
        taxi_consent.check_estimate(session, user.id, est, body.max_price_kop)
    # Предзаказ — та же открытая тройка «комментарий + два адреса», что и обычный заказ.
    moderate_open_text("\n".join(p for p in (body.comment, body.from_text, body.to_text) if p),
                       user.id, place="order_comment", session=session)
    order = InstantOrder(
        passenger_id=user.id, status=S.scheduled, scheduled_at=when,
        from_lat=body.from_lat, from_lng=body.from_lng,
        to_lat=body.to_lat, to_lng=body.to_lng,
        from_text=body.from_text, to_text=body.to_text,
        category=body.category,
        options=car_class.dump_options(body.options),
        # Цена целиком: сама поездка + дорога водителя к пассажиру (см. isv.price_fields).
        **isv.price_fields(est),
        # Круговой рейс фиксируем на заказе: по нему водитель поймёт, что его ждёт обратная
        # дорога, а не просто высадка. Сервер сам решает, доступен ли он (город — нет).
        round_trip=bool(est.get("round_trip")),
        waypoints_json=isv.dump_waypoints([w.model_dump() for w in body.waypoints]),
        return_wait_min=(body.return_wait_min if est.get("round_trip") else 0), distance_km=est["distance_km"],
        eta_min=est["eta_min"], tariff_id=est["tariff_id"], surge_k=est["surge_k"],
        pricing_k=est.get("pricing_k", est["surge_k"]),
        # Как найти пассажира + «еду не сам» — водителю в оффер (см. OrderIn).
        comment=(body.comment or "").strip()[:300],
        entrance=(body.entrance or "").strip()[:60],
        for_name=(body.for_name or "").strip()[:120],
        for_phone=(body.for_phone or "").strip()[:32],
        for_other=body.for_other,
        payment_method=_pay_method_or_default(body.payment_method),
        women_only=bool(body.women_only),
    )
    session.add(order)
    if isinstance(body, PricedScheduleIn):
        taxi_consent.stage_order(session, order, body.max_price_kop)
        scheduled_attempt.order_id = order.id
        session.add(scheduled_attempt)
    session.commit()
    session.refresh(order)
    # Предзаказ тоже получает скидку сразу (человек видел её в оценке). Цена пересчитывается в
    # момент активации — там же скидка при необходимости ужимается до доли новой цены.
    if not isinstance(body, PricedScheduleIn):
        promo_ride.consume(session, user.id, order)
    session.refresh(order)
    funnel.note_order(isv._redis(), user.id)     # предзаказ — такой же «заказал», как обычный
    return isv.order_payload(session, order, user)


@router.get("/instant/scheduled")
def my_scheduled(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мои будущие предзаказы (только СВОИ). Ленивая авто-активация (ограничение MVP —
    без фонового шедулера): у кого время подачи уже наступило → переводим в обычный поиск
    прямо здесь. Возврат: {scheduled: [ещё ждут], activated: [только что запустились в поиск]}."""
    now = utcnow()
    taxi_preorder.expire_due(session, now, passenger_id=user.id)
    rows = session.exec(
        select(InstantOrder).where(
            InstantOrder.passenger_id == user.id,
            InstantOrder.status == S.scheduled,
        ).order_by(InstantOrder.scheduled_at.asc())
    ).all()
    scheduled, activated = [], []
    for o in rows:
        if o.scheduled_at is not None and o.scheduled_at <= now:
            started = isv.activate_scheduled(session, o)
            # Активация могла не состояться: человек уже едет по другому заказу — тогда предзаказ
            # ждёт своей очереди (волна 76). В «поехали» его класть нельзя, иначе экран отчитается
            # о начале поездки, которой нет.
            if started.status == S.scheduled:
                scheduled.append(isv.order_payload(session, started, user))
            elif not taxi_preorder.is_closed(started):
                activated.append(isv.order_payload(session, started, user))
        else:
            scheduled.append(isv.order_payload(session, o, user))
    closed = session.exec(select(InstantOrder).where(
        InstantOrder.passenger_id == user.id, InstantOrder.status == S.expired,
        InstantOrder.cancel_reason == taxi_preorder.TIMEOUT_REASON,
    ).order_by(InstantOrder.expired_at.desc(), InstantOrder.id.desc()).limit(10)).all()
    return {"scheduled": scheduled, "activated": activated,
            "closed": [isv.order_payload(session, order, user) for order in closed]}


@router.post("/instant/scheduled/{order_id}/activate")
def activate_scheduled_ep(order_id: int, user: User = Depends(current_user),
                          session: Session = Depends(get_session)):
    """Активировать предзаказ ко времени (клиент вызывает, когда время подошло): scheduled →
    поиск водителя. Только СВОЙ предзаказ. Не-scheduled (уже активирован/отменён) → 409."""
    order = session.get(InstantOrder, order_id)
    if not order or order.passenger_id != user.id:
        raise herr(404, "Предзаказ не найден", "Алдан заказ табылманы")
    order = taxi_preorder.expire_if_due(session, order)
    if taxi_preorder.is_closed(order):
        return isv.order_payload(session, order, user)
    if order.status != S.scheduled:
        raise herr(409, "Предзаказ уже активирован или отменён",
                   "Алдан заказ инде әүҙемләштерелгән йәки кире алынған")
    order = isv.activate_scheduled(session, order, manual=True)
    return isv.order_payload(session, order, user)


class FareConsentIn(BaseModel):
    proposal_id: UUID4
    max_price_kop: int = Field(ge=0, strict=True)


@router.post("/instant/orders/{order_id}/price-consent")
def approve_fare(order_id: int, body: FareConsentIn, user: User = Depends(current_user),
                 session: Session = Depends(get_session)):
    # Согласие на предзаказ может сразу начать поиск. Как и в /wait,
    # сначала блокируем пассажира, затем заказ. Для подачи порядок не меняем.
    if session.exec(select(InstantOrder.id).where(
        InstantOrder.id == order_id, InstantOrder.passenger_id == user.id, InstantOrder.status == S.scheduled,
    )).first() is not None:
        isv.lock_search_passenger(session, user.id)
    order = _locked_order(session, order_id)
    if not order or order.passenger_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    ensure_active(session, user.id)
    result = taxi_consent.approve(session, order, str(body.proposal_id), body.max_price_kop)
    return isv.order_payload(session, result, user)


@router.post("/instant/scheduled/{order_id}/cancel")
def cancel_scheduled(order_id: int, user: User = Depends(current_user),
                     session: Session = Depends(get_session)):
    """Отменить предзаказ (пока он ещё `scheduled`). Только СВОЙ. Штрафов нет — до поиска."""
    order = session.get(InstantOrder, order_id)
    if not order or order.passenger_id != user.id:
        raise herr(404, "Предзаказ не найден", "Алдан заказ табылманы")
    order = isv.cancel_order(session, order_id, isv.Actor.passenger, user.id, "scheduled_cancel",
                             scheduled_only=True)
    return isv.order_payload(session, order, user)


def _order_for_view(session: Session, order_id: int, user: User) -> InstantOrder:
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if user.id not in (order.passenger_id, order.driver_id, order.current_offer_driver_id):
        raise herr(403, "Нет доступа к заказу", "Заказға рөхсәт юҡ")
    return order


@router.get("/instant/orders/mine")
def my_orders(limit: int = 20, user: User = Depends(current_user), session: Session = Depends(get_session),
              active_first: bool = False):
    """История по убыванию ID. При восстановлении поездка и очередь идут до предзаказов."""
    taxi_preorder.expire_due(session, utcnow(), passenger_id=user.id)
    query = select(InstantOrder).where(InstantOrder.passenger_id == user.id)
    if active_first:
        # Новые предзаказы не должны вытеснить активную поездку за пределы первой страницы.
        query = query.order_by(case(
            (InstantOrder.status.in_(isv.LIVE_ORDER_STATUSES), 0),
            ((InstantOrder.status == S.expired) & (InstantOrder.wait_until > utcnow()), 1),
            else_=2,
        ))
    rows = session.exec(query.order_by(InstantOrder.id.desc()).limit(max(1, min(limit, 100)))).all()
    return [isv.order_payload(session, o, user) for o in rows]


@router.get("/instant/driver/assignment")
def driver_assignment(response: Response, user: User = Depends(current_user),
                      session: Session = Depends(get_session)) -> dict[str, int | None]:
    """Номер уже принятого заказа для восстановления поездки, в том числе вне линии."""
    response.headers["Cache-Control"] = "no-store"
    order_id = session.exec(
        select(InstantOrder.id).where(
            InstantOrder.driver_id == user.id,
            InstantOrder.status.in_((S.accepted, S.arriving, S.onboard)),
            InstantOrder.id > 0,
        ).order_by(InstantOrder.id.desc()).limit(1)
    ).first()
    return {"order_id": order_id}


def _offer_matches(session: Session, order: InstantOrder, user: User, *, lock: bool = False) -> bool:
    stmt = select(DriverProfile).where(DriverProfile.user_id == user.id)
    if lock:
        stmt = stmt.with_for_update()
    profile = session.exec(stmt.execution_options(populate_existing=True)).first()
    if not profile or not profile.online:
        if lock:
            raise herr(403, "Ты не на линии. Пропусти заказ.",
                       "Һин линияла түгел. Заказды үткәреп ебәр.",
                       code="taxi_offer_driver_offline")
        return False
    return isv.offer_requirements_match(order, user, profile)


@router.get("/instant/driver/offer")
def driver_offer(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Активный оффер для водителя (поллинг-фолбэк к пушу). Протухший — сам двигается дальше.

    Вместе с пустым оффером отдаём ПРИЧИНУ (`blocked`). Раньше все пять веток возвращали
    просто «оффера нет», и экран водителя честно писал «Ждём заказ» — хотя ждать было
    бессмысленно: линия закрыта долгом, отдыхом, паузой или документами. Человек сидел и
    смотрел на надпись, которая обещала то, чего не будет (аудит сценариев 30.08).

    Коды, а не текст: подписи живут в клиенте на двух языках, как везде в проекте.
    """
    if not taxi_mod.is_approved_taxi_driver(session, user.id):
        return {"offer": None, "blocked": "not_approved"}
    if pretrip_mod.blocks_line(session, user.id):
        return {"offer": None, "blocked": "pretrip"}
    if debt_mod.taxi_block_reason(session, user.id) is not None:
        return {"offer": None, "blocked": "debt"}
    if workday_mod.blocking_workday(session, user.id) is not None:
        return {"offer": None, "blocked": "rest"}
    if quality_mod.taxi_pause_until(session, user.id) is not None:
        return {"offer": None, "blocked": "quality_pause"}
    if account_paused(session, user.id):
        return {"offer": None, "blocked": "review_pause"}
    orders = session.exec(
        select(InstantOrder).where(
            InstantOrder.current_offer_driver_id == user.id,
            InstantOrder.status == S.offered,
        ).order_by(InstantOrder.id.desc())
    ).all()
    for order in orders:
        order = isv.reconcile_offer(session, order)
        if order.status != S.offered or order.current_offer_driver_id != user.id:
            continue
        if not _offer_matches(session, order, user):
            continue
        if taxi_mod.availability(session, order.from_lat, order.from_lng)["enabled"]:
            return {"offer": isv.order_payload(session, order, user)}
    return {"offer": None}


@router.get("/instant/orders/{order_id}")
def get_order(order_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Детали заказа. По пути разрешаем протухший оффер (ленивый таймаут без фонового воркера)."""
    order = _order_for_view(session, order_id, user)
    order = isv.reconcile_offer(session, order)
    if (order.status == S.offered and order.current_offer_driver_id == user.id
            and (not taxi_mod.is_approved_taxi_driver(session, user.id) or not _offer_matches(session, order, user))):
        raise herr(403, "Предложение больше недоступно", "Тәҡдим башҡа асыҡ түгел")
    return isv.order_payload(session, order, user)


class AlternativeIn(BaseModel):
    category: Literal["standard", "comfort", "business", "minivan"]


@router.get("/instant/orders/{order_id}/alternatives")
def alternatives(order_id: int, user: User = Depends(current_user),
                 session: Session = Depends(get_session)):
    """Что предложить, если в выбранном классе никого нет (docs/taxi-classes-2026-08.md §5).

    Клиент дёргает через `after_sec` секунд поиска и показывает список с ценами. Решение —
    за пассажиром: молчаливой подмены класса у нас нет. Пустой список = предлагать нечего,
    честно ждём дальше."""
    order = _order_for_view(session, order_id, user)
    if order.passenger_id != user.id:
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    order = taxi_preorder.expire_if_due(session, order)
    return {
        "after_sec": app_settings.class_fallback_after_sec,
        "options": [] if taxi_preorder.is_closed(order) else isv.fallback_options(session, order),
    }


@router.post("/instant/orders/{order_id}/alternatives")
def add_alternative(order_id: int, body: AlternativeIn, user: User = Depends(current_user),
                    session: Session = Depends(get_session)):
    """Пассажир согласился искать и в соседнем классе. Цена сразу пересчитывается вниз и
    фиксируется — он видел её на экране до нажатия и заплатит ровно её."""
    order = _order_for_view(session, order_id, user)
    if order.passenger_id != user.id:
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    if order.status not in (S.created, S.searching, S.offered):
        raise herr(409, "Заказ уже не в поиске", "Заказ инде эҙләүҙә түгел")
    return isv.add_fallback_category(session, order, body.category)


# --------- переходы водителя (accept/decline/arrived/onboard/done) ---------
@router.post("/instant/orders/{order_id}/accept")
def accept(order_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Водитель принимает оффер. Гонка двух accept → второму 409 (row-lock + условный UPDATE)."""
    # Пока ждали заказ, допуск мог быть отозван. Сначала заказ, затем
    # водитель, затем проверка — все блокировки живут до записи назначения.
    existing = session.exec(select(InstantOrder).where(InstantOrder.id == order_id)
                            .with_for_update().execution_options(populate_existing=True)).first()
    if not existing:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    # Гейты водителя: (a) флаг/город по точке подачи + (b) заявка таксиста + долг.
    # Анти-дубль назначения: нельзя взять ВТОРОЙ заказ при активном первом. Matcher мог
    # предложить одного водителя двум заказам, пока оба ещё offered (на малом рынке «между
    # своими» вероятно) → accept обоих дал бы двойное назначение, один пассажир брошен.
    # Лочим ВОДИТЕЛЯ: блокировки разных заказов друг другу не мешают. NO KEY UPDATE
    # сериализует принятия, не мешая внешним ключам ссылаться на пользователя.
    # transition сохраняет назначение до отправки уведомлений и освобождает этот lock.
    driver = session.exec(select(User).where(User.id == user.id).with_for_update(key_share=True)
                          .execution_options(populate_existing=True)).one()
    session.exec(select(TaxiApplication).where(TaxiApplication.user_id == user.id)
                 .with_for_update().execution_options(populate_existing=True)).first()
    # Пересчёт истёкшей паузы делает commit. Внутри назначения достаточно прочитать её срок.
    _guard_taxi_driver(session, user.id, existing.from_lat, existing.from_lng, refresh_standing=False)
    other_active = session.exec(
        select(InstantOrder.id).where(
            InstantOrder.driver_id == user.id,
            InstantOrder.status.in_([S.accepted, S.arriving, S.onboard]),
            InstantOrder.id != order_id,
        )
    ).first()
    if other_active is not None:
        raise herr(409, "У тебя уже есть активная поездка — заверши её сначала", "Һинең актив сәфәрең бар — башта уны тамамла")
    # Пауза за брошенные заказы (разбор №2): офферы такому водителю не шлём, но заказ может
    # прийти и другим путём (ссылка, повторный тап по старому уведомлению) — закрываем и здесь.
    if isv.driver_pause_until(session, user.id) is not None:
        raise herr(403, *isv.driver_pause_message())
    if (existing.status == S.offered and existing.current_offer_driver_id == user.id
            and not _offer_matches(session, existing, driver, lock=True)):
        raise herr(409, "Условия заказа больше не подходят. Дождись следующего предложения.",
                   "Заказ шарттары башҡа тура килмәй. Киләһе тәҡдимде көт.")
    order = isv.transition(session, order_id, isv.Actor.driver, S.accepted, user.id, idempotent=False)
    return isv.order_payload(session, order, user)


class DeclineIn(BaseModel):
    """Версия увиденного предложения. Старый клиент может отказаться без тела."""
    reason: Optional[str] = Field(None, max_length=32)
    offer_expires_at: str | None = Field(default=None, min_length=1, max_length=64)
    track_reason: bool = Field(default=False, strict=True)


class DeclineReasonIn(BaseModel):
    decline_id: int = Field(gt=0, strict=True)
    reason: str = Field(min_length=1, max_length=32)


# Причины отказа от оффера. Закрытый список — свободный текст никто не читает и не агрегирует.
_DECLINE_REASONS = {"far", "cheap", "direction", "busy", "break", "other"}


def _after_release(session: Session, order: InstantOrder, user: User) -> dict:
    """Подтверждение для водителя, который перестал быть участником заказа."""
    if isv.is_order_participant(order, user.id):
        return isv.order_payload(session, order, user)
    # Старые клиенты закрывают карточку по cancelled и ожидают строки адресов.
    return {
        "id": order.id, "role": "driver", "status": "cancelled", "driver_released": True,
        "from_text": "", "to_text": "",
    }


@router.post("/instant/orders/{order_id}/decline")
def decline(order_id: int, body: DeclineIn | None = None,
            user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Водитель отклоняет оффер → matcher предлагает следующему. Идемпотентно.

    Права проверяем ДО отказа: ручка идемпотентна и постороннему ничего не меняла, но
    исправно возвращала витрину чужого заказа — с точкой подачи и телефоном водителя
    (аудит 2026-08-07). После отказа бывший кандидат получает только подтверждение.
    """
    if body and "reason" in body.model_fields_set:
        # Этот запрос старых клиентов не указывает, к какому из отказов относится причина.
        return {"id": order_id, "recorded": False}
    if body and body.track_reason and body.offer_expires_at is None:
        raise herr(422, "Нужна версия предложения", "Тәҡдимдең версияһы кәрәк")
    _order_for_view(session, order_id, user)
    order, event_id = isv.decline_offer(
        session, order_id, user.id, offer_expires_at=body.offer_expires_at if body else None,
        track_reason=body.track_reason if body else False,
    )
    payload = _after_release(session, order, user)
    if event_id is not None:
        payload["decline_event_id"] = event_id
    return payload


@router.post("/instant/orders/{order_id}/decline-reason")
def record_decline_reason(order_id: int, body: DeclineReasonIn,
                          user: User = Depends(current_user), session: Session = Depends(get_session)):
    reason = body.reason.strip().lower()
    event = (OfferDecline.id == body.decline_id, OfferDecline.order_id == order_id, OfferDecline.driver_id == user.id)
    updated = session.execute(update(OfferDecline).where(*event, OfferDecline.reason == "")
                              .values(reason=reason if reason in _DECLINE_REASONS else "other"))
    if not updated.rowcount and session.exec(select(OfferDecline.id).where(*event)).first() is None:
        raise herr(404, "Отказ не найден", "Кире ҡағыу табылманы")
    session.commit()
    return {"recorded": True}


class ArrivedIn(BaseModel):
    """Замер GPS в текущем назначении. Старый клиент может отправить пустой запрос."""
    reassigns: Optional[int] = Field(None, ge=0, strict=True)
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lng: Optional[float] = Field(None, ge=-180, le=180)
    measured_at: Optional[AwareDatetime] = None


_ARRIVED_RADIUS_KM = 0.5
_ARRIVED_POS_FRESH_SEC = 60


def _legacy_arrival_position(order: InstantOrder, now: datetime) -> tuple[float | None, float | None]:
    # Время записи в Redis годится для прежней проверки расстояния, но не подтверждает время GPS-замера.
    from .. import livepos
    try:
        kind = livepos.taxi_family_position_kind(order.driver_id, order.accepted_at, order.reassigns)
        point = livepos.livepos_get(kind, order.id) if kind is not None else None
        if point and point.get("ts"):
            age = (now - datetime.fromisoformat(point["ts"])).total_seconds()
            if 0 <= age <= _ARRIVED_POS_FRESH_SEC:
                return point.get("lat"), point.get("lng")
    except Exception:  # noqa: BLE001 — сбой кэша не останавливает поездку
        pass
    return None, None


def _arrival_confirmed(order: InstantOrder, body: ArrivedIn | None, now: datetime) -> bool:
    """Вызывается после проверки роли под блокировкой текущего назначения."""
    has_assignment = body is not None and body.reassigns is not None
    if has_assignment and body.reassigns != order.reassigns:
        raise herr(409, "Заказ уже изменился", "Заказ үҙгәргән инде")
    if order.waiting_started_at is not None:
        return False

    if has_assignment:
        if body.lat is None or body.lng is None or body.measured_at is None or order.accepted_at is None:
            return False
        measured_at = body.measured_at.astimezone(timezone.utc).replace(tzinfo=None)
        if measured_at < order.accepted_at or not (0 <= (now - measured_at).total_seconds() <= _ARRIVED_POS_FRESH_SEC):
            return False
        if order.boarding_revision and order.arriving_at and measured_at < order.arriving_at:
            return False
        lat, lng = body.lat, body.lng
    elif body is not None and body.lat is not None and body.lng is not None:
        # Старый запрос ещё проверяем на дальность. Его координаты не запускают ожидание.
        lat, lng = body.lat, body.lng
    else:
        lat, lng = _legacy_arrival_position(order, now)

    if lat is None or lng is None or not (order.from_lat or order.from_lng):
        return False
    from ..services import haversine_km
    if haversine_km(lat, lng, order.from_lat, order.from_lng) > _ARRIVED_RADIUS_KM:
        raise herr(409, "Ты ещё не на месте подачи — ожидание начнётся, когда подъедешь",
                   "Һин әле килеп етмәнең — көтөү килеп еткәс башлана")
    return has_assignment


@router.post("/instant/orders/{order_id}/arrived")
def arrived(order_id: int, body: ArrivedIn | None = None,
            user: User = Depends(current_user), session: Session = Depends(get_session),
            boarding_revision: int | None = None):
    """Отметка прибытия доступна без GPS. Ожидание начинается после свежего замера у точки подачи."""
    _order_for_view(session, order_id, user)
    order = isv.transition(
        session, order_id, isv.Actor.driver, S.arriving, user.id,
        verify_arrival=lambda current, now: _arrival_confirmed(current, body, now),
        boarding_revision=boarding_revision,
    )
    return isv.order_payload(session, order, user)


@router.post("/instant/orders/{order_id}/onboard")
def onboard(order_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
            boarding_revision: int | None = None):
    """Пассажир сел: arriving → onboard."""
    order = isv.transition(session, order_id, isv.Actor.driver, S.onboard, user.id,
                           boarding_revision=boarding_revision)
    return isv.order_payload(session, order, user)


class BoardingDisputeIn(BaseModel):
    expected_boarding_revision: int = Field(ge=0, strict=True)
    description: str = Field("", max_length=2000)


@router.post("/instant/orders/{order_id}/boarding-dispute")
def boarding_dispute(order_id: int, body: BoardingDisputeIn, user: User = Depends(current_user),
                     session: Session = Depends(get_session)):
    order = taxi_boarding_dispute.open_dispute(
        session, order_id, user.id, body.expected_boarding_revision, body.description,
    )
    return isv.order_payload(session, order, user)


@router.post("/instant/orders/{order_id}/done")
def done(order_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
         boarding_revision: int | None = None):
    """Поездка завершена: onboard → done (фиксируем price_final).
    Начисляем долг по комиссии (Модель А «на доверии»): 8% с завершённого такси-заказа —
    водитель получил деньги напрямую, комиссию должен платформе. Идемпотентно (на заказ — раз)."""
    order = isv.transition(session, order_id, isv.Actor.driver, S.done, user.id,
                           boarding_revision=boarding_revision)
    if order.status == S.done:
        debt = debt_mod.accrue_for_order(session, order)
        # Крупная комиссия (дальний межгород) гасится сразу — предупреждаем в тот же момент,
        # иначе короткий срок сработает как молчаливая блокировка через пару часов.
        # Не срочная, но долг дорос до предела — предупреждаем ДО блокировки, а не после.
        # Через `or`: срочный пуш уже зовёт платить, второй следом читался бы как шум.
        isv.notify_pay_now_debt(session, debt) or isv.notify_debt_near_block(session, debt)
        # B7b-4: мягкое напоминание про чек «Мой налог» (дедуп 1/сутки внутри).
        isv.maybe_receipt_reminder(session, order.driver_id)
        # B8-4: реферальный бонус пригласившему — только когда водитель реально раскатался
        # (≥3 живых done-поездок с ≥3 разными пассажирами; идемпотентно внутри).
        reward_driver_referral(session, order.driver_id)
    return isv.order_payload(session, order, user)


# --------- взаимная оценка заказа (§9 Качество) ---------
class RateIn(BaseModel):
    stars: int = Field(..., ge=1, le=5)
    # Отзыв и метки принимались схемой и молча выбрасывались: человек писал о водителе такси,
    # а в базе оставались одни звёзды (волна 57). Теперь идут тем же путём, что у попутки.
    text: str = Field("", max_length=500)
    tags: str = Field("", max_length=300)


@router.post("/instant/orders/{order_id}/rate")
def rate_order(order_id: int, body: RateIn, user: User = Depends(current_user),
               session: Session = Depends(get_session)):
    """Оценить вторую сторону ЗАВЕРШЁННОГО быстрого заказа (1..5). Пассажир → водитель,
    водитель → пассажир. Одна оценка на (rater, order) — повтор обновляет. Оценка анонимна:
    наружу идёт только агрегат (кто поставил — не раскрывается). Пересчёт driver.rating
    учитывает и заказы, и попутку (общий агрегат по ratee_id)."""
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if user.id == order.passenger_id and order.driver_id is not None:
        ratee_id = order.driver_id           # пассажир → водитель
    elif order.driver_id is not None and user.id == order.driver_id:
        ratee_id = order.passenger_id        # водитель → пассажир
    else:
        raise herr(403, "Нельзя оценить этот заказ", "Был заказды баһалап булмай")
    if order.status != S.done:
        raise herr(409, "Оценить можно только завершённую поездку", "Тик тамамланған сәфәрҙе генә баһалап була")
    if isv.rating_would_target_guest_buyer(order, user.id):
        raise herr(403, "Эту поездку заказали для другого человека. Заказчика нельзя оценить.",
                   "Был сәфәрҙе икенсе кеше өсөн заказлағандар. Заказсыны баһалап булмай.",
                   code="taxi_cannot_rate_guest_booking")
    if isv.booked_for_guest(order):
        raise herr(403, "Оценку может оставить тот, кто ехал.",
                   "Баһаны сәфәрҙә булған кеше ҡуя ала.",
                   code="taxi_rating_requires_traveller")
    # Тот же срок и та же логика, что у попутки: обе двери зовут одну функцию, иначе они
    # снова разъедутся — здесь молча терялись отзыв и метки (волна 57).
    guard_rating_window(order.done_at or order.created_at)
    avg, cnt = rating_service.apply_rating(
        session, user, ratee_id, stars=body.stars, text=body.text, tags=body.tags,
        order_id=order_id, place="review",
        happened_at=(order.done_at or order.created_at))
    # Анонимность: rater не раскрываем, отдаём только агрегат оценённого.
    return {"ratee_id": ratee_id, "rating": round(avg, 1), "count": cnt}


# --------- очередь «рядом никого» ---------
@router.post("/instant/orders/{order_id}/wait")
def wait_for_driver(order_id: int, user: User = Depends(current_user),
                    session: Session = Depends(get_session)):
    """«Подожду машину» после «рядом никого».

    Раньше отказ был мгновенным и окончательным: свободных водителей нет → заказ сразу expired,
    повтора поиска не было вообще. В райцентре ночью на линии 2-3 водителя и оба заняты — это
    не исключение, а норма: человек получал отказ за 2 секунды и уходил к конкуренту.
    Теперь пассажир ставит заказ в очередь, а фоновый воркер (app/taxi_worker.py) спокойно
    перезапускает поиск до order_wait_max_min минут и пушит, как только машина найдётся."""
    isv.lock_search_passenger(session, user.id)
    order = _locked_order(session, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if order.passenger_id != user.id:                     # анти-IDOR: ждать можно только свой заказ
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    order = taxi_preorder.expire_if_due(session, order)
    now = utcnow()
    if not taxi_preorder.time_left(order, now) and order.driver_id is None:
        raise taxi_preorder.closed_error()
    if order.status not in (isv.S.expired, isv.S.searching):
        raise herr(409, "Ожидание доступно, пока машина не найдена",
                   "Машина табылғанға тиклем генә көтөп була")
    if order.fare_consent and json.loads(order.fare_consent).get("discount_released"):
        raise taxi_consent.changed()
    # Старый /wait может опоздать даже к моменту, когда новый заказ уже
    # остался без машины. Будущая запись в календаре не заменяет текущую.
    newer = select(InstantOrder.id).where(
        InstantOrder.passenger_id == user.id, InstantOrder.id > order.id,
        InstantOrder.scheduled_at.is_(None),
    )
    if order.scheduled_at is not None and order.searching_at is not None:
        # У активированного предзаказа ID старше поездок до начала его поиска.
        newer = newer.where(InstantOrder.created_at >= order.searching_at)
    if session.exec(select(newer.exists() | isv.other_live_order(user.id, order.id, now))).one():
        raise herr(409, "У тебя уже есть другой заказ. Проверь поездку.",
                   "Һинең башҡа заказың бар инде. Сәфәрҙе тикшер.")
    now = utcnow()
    wait_until = now + timedelta(minutes=isv.settings.order_wait_max_min)
    if (deadline := taxi_preorder.deadline(order)) is not None:
        wait_until = min(wait_until, deadline)
    if wait_until <= now:
        taxi_preorder.expire_if_due(session, order, now)
        raise taxi_preorder.closed_error()
    result = session.execute(update(InstantOrder).where(
        InstantOrder.id == order.id, InstantOrder.status == order.status,
        InstantOrder.fare_consent == order.fare_consent, taxi_preorder.before_deadline(now),
        InstantOrder.cancel_reason != taxi_preorder.TIMEOUT_REASON,
    ).values(wait_until=wait_until))
    if not result.rowcount:
        raise taxi_consent.changed()
    if (late := taxi_preorder.rollback_expired_write(session, order)) is not None:
        if taxi_preorder.is_closed(late):
            raise taxi_preorder.closed_error()
        raise taxi_consent.changed()
    session.commit()
    session.refresh(order)
    return {"ok": True, "wait_until": order.wait_until,
            "wait_minutes": (wait_until - now + timedelta(seconds=59)) // timedelta(minutes=1),
            "order": isv.order_payload(session, order, user)}


@router.post("/instant/orders/{order_id}/im-coming")
def im_coming(order_id: int, user: User = Depends(current_user),
              session: Session = Depends(get_session)):
    """«Уже выхожу» — пассажир спускается, водитель это видит.

    До сих пор водитель, приехав, знал ровно одно: тикает бесплатное ожидание. Человек мог
    быть уже в лифте, а мог не выйти вовсе — на экране разницы не было никакой, и водитель
    либо звонил, либо молча копил повод для спора о простое. Одна кнопка снимает и то и другое.

    Ничего не меняет в деньгах: таймер ожидания продолжает идти как шёл. Это сообщение,
    а не сделка, — иначе кнопкой начали бы отматывать платное ожидание.
    """
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if order.passenger_id != user.id:      # анти-IDOR: предупредить можно только о своём заказе
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    # Сказать «выхожу» полезно не только после «Я на месте»: когда машина уже в трёх минутах,
    # водитель заранее понимает, что пассажир спускается, и не тратит время на звонок.
    if order.status not in {isv.S.accepted, isv.S.arriving}:
        raise herr(409, "Водитель ещё не принял заказ", "Водитель заказды әле ҡабул итмәне")
    if order.driver_id:
        from ..services import push_bilingual   # локальный импорт — как в остальном файле
        # Имя не подставляем: водитель и так видит, чей это заказ, а лишнее имя в пуше —
        # лишние персональные данные на заблокированном экране.
        push_bilingual(session, order.driver_id,
                       "Пассажир выходит", "Пассажир сыға",
                       "Уже спускается — подожди пару минут.",
                       "Төшөп килә — бер-ике минут көт.",
                       data={"type": "instant_im_coming", "order_id": str(order.id)})
    return {"ok": True}


# --------- отмена (обе стороны) ---------
def _withdraw_route_offer(session, order):
    # Отзыв и маршрут фиксируются одним commit в apply_destination / apply_waypoints.
    if order.status != S.offered:
        return None
    driver = order.current_offer_driver_id
    changed = session.execute(update(InstantOrder).where(
        InstantOrder.id == order.id, InstantOrder.status == S.offered,
        InstantOrder.current_offer_driver_id == driver, InstantOrder.offered_at == order.offered_at,
        InstantOrder.offer_expires_at == order.offer_expires_at,
        InstantOrder.fare_consent == order.fare_consent,
    ).values(status=S.searching, searching_at=utcnow(), current_offer_driver_id=None,
             offer_expires_at=None, fare_consent="{}" if order.fare_consent is not None else None))
    if not changed.rowcount:
        raise taxi_consent.changed()
    return driver


def _locked_order(session: Session, order_id: int) -> InstantOrder | None:
    return session.exec(select(InstantOrder).where(InstantOrder.id == order_id)
                        .with_for_update().execution_options(populate_existing=True)).first()


def _guard_order_write(session: Session, order: InstantOrder, boarding_revision: int | None,
                       *, require_revision: bool = True) -> None:
    taxi_boarding_dispute.guard_order(order, boarding_revision, require_revision=require_revision)
    if session.get_bind().dialect.name == "sqlite":
        # FOR UPDATE в SQLite не держит строку. Подтверждаем версию под блокировкой записи.
        claim = update(InstantOrder).where(
            InstantOrder.id == order.id, InstantOrder.status == order.status,
            InstantOrder.boarding_revision == order.boarding_revision,
            InstantOrder.boarding_dispute_id.is_(None),
        ).values(boarding_revision=InstantOrder.boarding_revision)
        if session.execute(claim).rowcount != 1:
            raise herr(409, "Заказ уже изменился", "Заказ үҙгәргән инде")


@router.post("/instant/orders/{order_id}/destination")
def change_destination(order_id: int, body: DestinationIn,
                       user: User = Depends(current_user),
                       session: Session = Depends(get_session), boarding_revision: int | None = None):
    """Пассажир меняет адрес назначения.

    Цена = уже проеденное + остаток до нового адреса. Не «новая поездка от текущей точки»:
    крюк, который водитель успел сделать, тогда пропал бы бесплатно.

    Обычно адрес меняется сразу — пассажир хозяин своего маршрута. Но если поездка стала
    междугородной или цена выросла втрое, сначала спрашиваем водителя: пять часов за руль
    и ночёвка в чужом городе — это не «поменял адрес», а другая работа.
    """
    order = _locked_order(session, order_id)
    if not order or order.passenger_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")

    order = taxi_preorder.guard_search_window(session, order)
    _guard_order_write(session, order, boarding_revision, require_revision=not body.preview)
    blocked = isv.can_change_destination(order)
    if blocked == "status":
        raise herr(409, "Сейчас адрес поменять нельзя",
                   "Хәҙер адресты үҙгәртеп булмай")
    if blocked == "too_often":
        raise herr(429, "Слишком часто. Подожди пару секунд",
                   "Бик йыш. Бер-ике секунд көт")
    if blocked == "almost_there":
        raise herr(409, "Уже почти на месте — закажи новую поездку",
                   "Инде барып еттек — яңы сәфәр заказ ит")

    quote = isv.destination_quote(session, order, (body.to_lat, body.to_lng))
    order = taxi_preorder.guard_search_window(session, order)
    if not quote.get("ok"):
        raise herr(503, "Не удалось посчитать цену. Попробуй ещё раз",
                   "Хаҡты иҫәпләп булманы. Ҡабат ҡара")

    # Превью: показать человеку цену до того, как он согласится.
    quote["total_kop"] = taxi_consent.route_total(order, quote["price"])
    if body.preview:
        return {**quote, "applied": False}
    taxi_consent.check_route(order, quote["total_kop"], body.max_price_kop)

    # Крупная смена — сначала слово водителю.
    if quote["needs_driver_ok"] and order.driver_id:
        isv.offer_destination_to_driver(session, order, (body.to_lat, body.to_lng),
                                        body.to_text, quote)
        isv.notify_driver_destination(session, order, quote, pending=True)
        return {**quote, "applied": False, "waiting_driver": True}

    withdrawn = _withdraw_route_offer(session, order)
    isv.apply_destination(session, order, (body.to_lat, body.to_lng), body.to_text, quote)
    if withdrawn is not None:
        order = isv.try_offer_next(session, order, withdrawn_driver=withdrawn)
    if order.driver_id:
        isv.notify_driver_destination(session, order, quote)
    return {**quote, "applied": True, "order": isv.order_payload(session, order, user)}


class DestinationAckIn(BaseModel):
    destination_changes: int | None = Field(default=None, ge=0, strict=True)


@router.post("/instant/orders/{order_id}/destination/ack")
def ack_destination(order_id: int, body: DestinationAckIn | None = None,
                    user: User = Depends(current_user), session: Session = Depends(get_session),
                    boarding_revision: int | None = None):
    """Водитель нажал «Понял» — он видел новый адрес.

    Пока подтверждения нет, пассажиру через минуту покажем «водитель ещё не видел, позвони».
    Заставить человека посмотреть в телефон за рулём мы не можем, но честно сказать
    пассажиру, что происходит, — можем.
    """
    order = _locked_order(session, order_id)
    if not order or order.driver_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    _guard_order_write(session, order, boarding_revision)
    version = body.destination_changes if body is not None else None
    if order.status not in (S.accepted, S.arriving, S.onboard) or (
        version is not None and order.destination_changes != version
    ):
        raise herr(409, "Адрес или статус поездки изменился. Проверь заказ.",
                   "Адрес йәки сәфәрҙең хәле үҙгәрҙе. Заказды тикшер.")
    isv.ack_destination(session, order)
    return {"ok": True, "order": isv.order_payload(session, order, user)}


@router.post("/instant/orders/{order_id}/destination/withdraw")
def withdraw_destination(order_id: int, user: User = Depends(current_user),
                         session: Session = Depends(get_session), boarding_revision: int | None = None):
    """Пассажир передумал менять адрес, пока водитель ещё не ответил.

    Спросить водителя пассажир мог, а отозвать вопрос — нет: шторка закрывалась, и человек
    оставался в тишине, из которой выхода не было (аудит сценариев 30.08). Ждать ответа
    водителя, который, может, вообще смотрит на дорогу, — не выход: едем по старому адресу,
    как и договаривались. Поездка при этом не рвётся.
    """
    order = _locked_order(session, order_id)
    if not order or order.passenger_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    _guard_order_write(session, order, boarding_revision)
    if order.pending_to_lat is None:
        # Водитель мог ответить, пока летел запрос. Не ошибка: цель достигнута — ожидания нет.
        return {"ok": True, "order": isv.order_payload(session, order, user)}
    isv.withdraw_pending_destination(session, order)
    return {"ok": True, "order": isv.order_payload(session, order, user)}


class DestinationVersion(BaseModel):
    asked_at: str = Field(min_length=1, max_length=64)


@router.post("/instant/orders/{order_id}/destination/accept")
def accept_destination(order_id: int, body: DestinationVersion | None = None, user: User = Depends(current_user),
                       session: Session = Depends(get_session), boarding_revision: int | None = None):
    """Водитель согласился на крупную смену (межгород / тройная цена)."""
    order = _locked_order(session, order_id)
    if not order or order.driver_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    _guard_order_write(session, order, boarding_revision)
    if order.status in (S.done, S.cancelled, S.expired):
        raise herr(409, "Поездка уже завершена", "Сәфәр тамамланған")
    if order.pending_to_lat is None or order.pending_to_lng is None:
        raise herr(409, "Нечего подтверждать", "Раҫлар нәмә юҡ")
    if body is not None or order.fare_consent is not None:
        if not body or not order.pending_asked_at or body.asked_at != order.pending_asked_at.isoformat():
            raise herr(409, "Предложение изменилось. Проверь заказ ещё раз.",
                       "Тәҡдим үҙгәрҙе. Заказды тағы тикшер.")
    new_to = (order.pending_to_lat, order.pending_to_lng)
    to_text = order.pending_to_text
    # Пересчитываем заново: пока водитель думал, машина ехала, и старая цифра устарела.
    quote = isv.destination_quote(session, order, new_to)
    if not quote.get("ok"):
        raise herr(503, "Не удалось посчитать цену", "Хаҡты иҫәпләп булманы")
    if order.fare_consent is not None and quote["price"] > (order.pending_price or 0):
        raise taxi_consent.changed()
    isv.apply_destination(session, order, new_to, to_text, quote)
    isv.ack_destination(session, order)     # согласился — значит точно видел
    return {"ok": True, "order": isv.order_payload(session, order, user)}


@router.post("/instant/orders/{order_id}/destination/decline")
def decline_destination(order_id: int, body: DeclineDestinationIn | None = None,
                        user: User = Depends(current_user),
                        session: Session = Depends(get_session), boarding_revision: int | None = None):
    """Водитель не может ехать дальше: поездка ЗАВЕРШАЕТСЯ там, где стоит машина.

    Именно завершается, а не отменяется. Работа сделана: человека везли, километры накрутили,
    деньги за них причитаются. Назвать это отменой — наказать водителя за то, что он честно
    предупредил, вместо того чтобы бросить пассажира на дороге. Заодно это закрывает лазейку
    «поменяй адрес, я откажусь, поездки как будто не было»: комиссию водитель платит.

    Если ждало согласия на крупную смену — адрес просто не меняется, поездка продолжается
    по старому. Отказ от НОВОГО маршрута не должен рвать тот, на который человек соглашался.
    """
    order = _locked_order(session, order_id)
    if not order or order.driver_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    # Пропущенная версия позволяет только отклонить имеющееся предложение.
    # После потери ответа такой же запрос не должен превратиться в завершение.
    has_version = body is not None and "asked_at" in body.model_fields_set
    pending = order.pending_to_lat is not None
    _guard_order_write(session, order, boarding_revision)
    if order.status in (S.done, S.cancelled, S.expired):
        raise herr(409, "Поездка уже завершена", "Сәфәр тамамланған")
    expected = order.pending_asked_at.isoformat() if pending and order.pending_asked_at else None
    if (pending and order.fare_consent is not None and not has_version) or (
        pending and has_version and body.asked_at != expected
    ) or (
        not pending and (not has_version or body.asked_at != "")
    ):
        raise herr(409, "Предложение изменилось. Проверь заказ ещё раз.",
                   "Тәҡдим үҙгәрҙе. Заказды тағы тикшер.")
    reason = body.reason if body else "other"

    # Ждали согласия — просто снимаем предложение, поездка идёт по старому адресу.
    if order.pending_to_lat is not None:
        isv.decline_pending_destination(session, order, reason)
        return {"ok": True, "kept_old_destination": True,
                "order": isv.order_payload(session, order, user)}

    if order.status != S.onboard:
        raise herr(409, "Так можно только в поездке", "Былай тик сәфәр барышында була")
    order = isv.finish_early(session, order, reason)
    debt = debt_mod.accrue_for_order(session, order)
    isv.notify_pay_now_debt(session, debt) or isv.notify_debt_near_block(session, debt)
    return {"ok": True, "finished_early": True,
            "order": isv.order_payload(session, order, user)}


@router.post("/instant/orders/{order_id}/early-exit")
def change_early_exit(order_id: int, body: taxi_early_exit.EarlyExitIn,
                      user: User = Depends(current_user), session: Session = Depends(get_session)):
    order = _locked_order(session, order_id)
    customer_action = body.action in ("request", "withdraw")
    if order is None or user.id != (order.passenger_id if customer_action else order.driver_id):
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    _guard_order_write(session, order, body.boarding_revision)
    if session.get_bind().dialect.name == "sqlite":
        session.refresh(order)
    if (body.reassigns != order.reassigns or body.boarding_revision != order.boarding_revision
            or user.id != (order.passenger_id if customer_action else order.driver_id)):
        raise herr(409, "Заказ уже изменился", "Заказ үҙгәргән инде")
    taxi_early_exit.apply(session, order, body)
    return isv.order_payload(session, order, user)


@router.post("/instant/orders/{order_id}/breakdown")
def finish_breakdown(order_id: int, body: taxi_breakdown.BreakdownIn,
                     user: User = Depends(current_user), session: Session = Depends(get_session)):
    order = _locked_order(session, order_id)
    if order is None or order.driver_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if order.reassigns != body.reassigns:
        raise herr(409, "Заказ уже изменился", "Заказ үҙгәргән инде")
    _guard_order_write(session, order, body.boarding_revision)
    if order.status == S.done and order.early_finish_reason == "breakdown":
        return isv.order_payload(session, order, user)
    if order.status != S.onboard:
        raise herr(409, "Так можно только в поездке", "Былай тик сәфәр барышында була")
    taxi_breakdown.finish(session, order, body.stop)
    return isv.order_payload(session, order, user)


@router.post("/instant/orders/{order_id}/waypoints")
def set_waypoints(order_id: int, body: WaypointsIn,
                  user: User = Depends(current_user),
                  session: Session = Depends(get_session), boarding_revision: int | None = None):
    return _waypoints(session, order_id, user, body, preview=False, boarding_revision=boarding_revision)


@router.post("/instant/orders/{order_id}/waypoints/preview")
def preview_waypoints(order_id: int, body: WaypointsIn, user: User = Depends(current_user),
                      session: Session = Depends(get_session)):
    return _waypoints(session, order_id, user, body, preview=True)


def _waypoints(session, order_id, user, body, *, preview, boarding_revision=None):
    """Пассажир меняет остановки уже в поездке.

    Добавлять можно всегда, убирать — тоже: «мама сама доехала» это живой случай, цена
    при этом падает, водителю проще. А вот ПОРЯДОК менять нельзя: водитель уже едет
    к первой точке, навигатор ведёт туда же, и перестановка на ходу — это путаница ради
    редкого случая. Кому нужен другой порядок, удалит и добавит заново.

    Проеденные остановки не трогаем: их уже проехали, спорить не о чем.
    """
    order = _locked_order(session, order_id)
    if not order or order.passenger_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if not preview:
        _guard_order_write(session, order, boarding_revision)
    order = taxi_preorder.guard_search_window(session, order)
    blocked = isv.can_change_destination(order)
    if blocked == "status":
        raise herr(409, "Сейчас маршрут поменять нельзя", "Хәҙер маршрутты үҙгәртеп булмай")
    if blocked == "too_often":
        raise herr(429, "Слишком часто. Подожди пару секунд", "Бик йыш. Бер-ике секунд көт")

    done = [w for w in isv.parse_waypoints(order.waypoints_json) if w.get("done")]
    fresh = done + [{**w.model_dump(), "done": False} for w in body.waypoints]
    quote = isv.destination_quote(session, order, (order.to_lat, order.to_lng),
                                  waypoints_override=fresh)
    order = taxi_preorder.guard_search_window(session, order)
    if not quote.get("ok"):
        raise herr(503, "Не удалось посчитать цену", "Хаҡты иҫәпләп булманы")
    quote["total_kop"] = taxi_consent.route_total(order, quote["price"])
    if preview:
        return {**quote, "applied": False}
    taxi_consent.check_route(order, quote["total_kop"], body.max_price_kop)
    withdrawn = _withdraw_route_offer(session, order)
    isv.apply_waypoints(session, order, fresh, quote)
    if withdrawn is not None:
        order = isv.try_offer_next(session, order, withdrawn_driver=withdrawn)
    if order.driver_id:
        isv.notify_driver_destination(session, order, quote)
    return {**quote, "applied": True, "order": isv.order_payload(session, order, user)}


class StopIn(BaseModel):
    standing: bool = Field(strict=True)
    expected_stop_revision: int = Field(ge=0, strict=True)


def _locked_driver_stop(session: Session, order_id: int, driver_id: int,
                        boarding_revision: int | None) -> InstantOrder:
    order = _locked_order(session, order_id)
    if not order or order.driver_id != driver_id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    taxi_boarding_dispute.guard_order(order, boarding_revision, require_revision=True)
    if order.status != S.onboard:
        raise herr(409, "Так можно только в поездке", "Былай тик сәфәр барышында була")
    return order


@router.post("/instant/orders/{order_id}/stop")
def toggle_stop(order_id: int, user: User = Depends(current_user),
                session: Session = Depends(get_session), boarding_revision: int | None = None):
    order = isv.toggle_stop(session, _locked_driver_stop(session, order_id, user.id, boarding_revision))
    return {"ok": True, "standing": order.stop_started_at is not None,
            "order": isv.order_payload(session, order, user)}


@router.put("/instant/orders/{order_id}/stop")
def set_stop(order_id: int, body: StopIn, user: User = Depends(current_user),
             session: Session = Depends(get_session), boarding_revision: int | None = None):
    order = _locked_driver_stop(session, order_id, user.id, boarding_revision)
    order = isv.set_stop(session, order, standing=body.standing, expected_revision=body.expected_stop_revision)
    return {"ok": True, "standing": order.stop_started_at is not None,
            "order": isv.order_payload(session, order, user)}


@router.post("/instant/orders/{order_id}/cancel")
def cancel(order_id: int, body: CancelIn | None = None, user: User = Depends(current_user),
           session: Session = Depends(get_session), boarding_revision: int | None = None):
    """Отмена заказа. Пассажир — до посадки; водитель — после accept. Причина опциональна.
    Водитель с reason="no_show" («пассажир не вышел») — только после «Я на месте» +
    бесплатное ожидание + запас; фиксирует no_show и штраф-подачу (Модель А, денег не двигаем)."""
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if user.id == order.passenger_id:
        actor = isv.Actor.passenger
    elif user.id == order.driver_id:
        actor = isv.Actor.driver
    else:
        raise herr(403, "Нет доступа к заказу", "Заказға рөхсәт юҡ")
    reason = body.reason if body else ""
    order = isv.cancel_order(session, order_id, actor, user.id, reason,
                             max_cancel_fee_kop=body.max_cancel_fee_kop if body else 0,
                             boarding_revision=boarding_revision)
    return _after_release(session, order, user)


@router.post("/instant/orders/{order_id}/passenger-done")
def passenger_done(order_id: int, user: User = Depends(current_user),
                   session: Session = Depends(get_session), boarding_revision: int | None = None):
    """«Поездка закончилась» — пассажир закрывает поездку, которую водитель не закрыл.

    Водитель довёз, высадил и уехал, а «Завершил» не нажал: сел телефон, отвлёкся, удалил
    приложение. Пассажир после этого заперт — ни оценить, ни заказать новую машину, — и до
    сих пор ждал ночной уборки (`taxi_stale_hours`, 12 часов). Кнопка появляется только
    после расчётного времени поездки плюс запас, чтобы посреди дороги её нажать было нельзя.

    Деньги считаем ровно так же, как при завершении водителем (тот же переход, та же цена):
    поездка состоялась, водитель получил наличные, комиссия платформе причитается. Но срок
    оплаты НЕ делаем срочным и оставляем след для админа — водитель мог быть без связи, и
    короткий срок сработал бы как молчаливая блокировка за то, чего он не видел.
    """
    order = _locked_order(session, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if order.passenger_id != user.id:
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    taxi_boarding_dispute.guard_order(order, boarding_revision, require_revision=True)
    if order.status == S.done:
        return isv.order_payload(session, order, user)   # двойной тап — не ошибка
    if not isv.passenger_may_close(order):
        raise herr(409, "Поездка ещё идёт — завершит водитель",
                   "Сәфәр әле бара — водитель тамамлар")
    # Переход выполняем от имени водителя: это его шаг, он его просто не сделал. Так вся
    # денежная логика (цена, ожидание, остановки) остаётся одна на оба пути закрытия.
    debt = None

    def accrue(finished: InstantOrder) -> None:
        nonlocal debt
        debt = debt_mod.accrue_for_order(session, finished, pay_now_allowed=False, commit=False)
        if debt is not None and not debt.note:
            debt.note = "Поездку закрыл пассажир (водитель не нажал «Завершил»)"

    order = isv.transition(session, order_id, isv.Actor.driver, S.done, order.driver_id, before_commit=accrue,
                           boarding_revision=boarding_revision)
    # Предупредить о близком блоке — можно и нужно: это не требование заплатить сейчас,
    # а шанс не проснуться отключённым. Срочный пуш «плати немедленно» намеренно НЕ шлём.
    isv.notify_debt_near_block(session, debt)
    # Поездка состоялась, значит и реферальный бонус пригласившему причитается. Считать
    # иначе — наказать постороннего человека за то, что водитель не нажал кнопку.
    reward_driver_referral(session, order.driver_id)
    return isv.order_payload(session, order, user)


@router.get("/instant/orders/{order_id}/receipt")
def order_receipt(order_id: int, user: User = Depends(current_user),
                  session: Session = Depends(get_session)):
    """Квитанция за такси-поездку (по образцу /trips/{id}/receipt у попуток).

    Раньше чека за такси не было вообще: «мне на работе нужен документ о поездке» — дать
    нечего, а в споре «я заплатил / он не заплатил» не было ни одной записи (аудит 2026-07-26).
    Телефоны в квитанцию не кладём — только факт, маршрут, сумма и способ оплаты."""
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if user.id not in (order.passenger_id, order.driver_id):
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    taxi_boarding_dispute.guard_order(order)
    if order.status != S.done:
        raise herr(409, "Квитанция появится после завершения поездки",
                   "Квитанция сәфәр тамамланғандан һуң күренәсәк")
    driver = session.get(User, order.driver_id) if order.driver_id else None
    passenger = session.get(User, order.passenger_id)
    payable = promo_ride.payable_kop(order)   # цена минус скидка по промокоду
    role = "driver" if order.driver_id == user.id else "passenger"
    my_rating = None
    if not isv.booked_for_guest(order):
        my_rating = session.exec(
            select(Rating).where(Rating.order_id == order.id, Rating.rater_id == user.id)
        ).first()

    # Строки счёта. Раньше в чеке была одна сумма и «в том числе ожидание» — на вопрос
    # «куда делись деньги» ответить было нечем. Теперь видно каждую часть.
    ride_price = isv.order_ride_price(order)
    ride_base = int(getattr(order, "ride_base_price", 0) or 0)
    if (order.surge_k or 1.0) <= 1.0 and ride_base != ride_price:
        # Разница может быть обратной дорогой, ночью или другим условием, но не спросом.
        # Нулевая база в DTO просит оба клиента показать полную сумму строки «Поездка».
        ride_base = 0
    surge_rub = max(ride_price - ride_base, 0) if ride_base > 0 else 0

    body = {
        "order_id": order.id,
        "role": role,
        "for_other": isv.booked_for_guest(order),
        "can_rate": isv.can_rate_order(session, order, user),
        "from_text": order.from_text, "to_text": order.to_text,
        "done_at": order.done_at.isoformat() if order.done_at else "",
        "distance_km": order.distance_km,
        "early_finish_reason": order.early_finish_reason or "",
        "breakdown_stop": order.breakdown_stop if role == "passenger" and order.early_finish_reason == "breakdown" else None,
        # В чеке — сумма, которую человек РЕАЛЬНО заплатил (без промокода она равна цене).
        "amount": payable // 100,
        "amount_kop": payable,
        "price_kop": promo_ride.price_kop(order),          # цена поездки до скидки
        "promo_discount_kop": int(order.promo_discount_kop or 0),
        "waiting_fee_kop": order.waiting_fee_kop,
        # --- из чего сложилась сумма (аддитивно: старый клиент этих полей не читает) ---
        "ride_price": ride_price,
        "ride_base_price": ride_base,
        "surge_rub": surge_rub,
        "pickup_fee_kop": int(order.pickup_fee_kop or 0),
        "pickup_km": float(order.pickup_km or 0.0),
        "pickup_enroute": bool(getattr(order, "pickup_enroute", False)),
        "options_fee_kop": int(getattr(order, "options_fee_kop", 0) or 0),
        "options": car_class.parse_options(order.options),
        "weather_fee_kop": int(getattr(order, "weather_fee_kop", 0) or 0),
        "weather_kind": getattr(order, "weather_kind", "") or "",
        "payment_method": order.payment_method or "",
        "paid": bool(order.paid),
        "driver_name": (driver.name if driver and driver.name else "Водитель"),
        "driver_verified": bool(driver.verified) if driver else False,
        "counterparty_id": int(order.passenger_id if role == "driver" else (order.driver_id or 0)),
        "counterparty_name": (
            (passenger.name if passenger and passenger.name else "Пассажир") if role == "driver"
            else (driver.name if driver and driver.name else "Водитель")
        ),
        # Чек может открываться через неделю. Пустые звёзды после уже отправленной оценки
        # выглядели как потеря данных и провоцировали повторный тап. Возвращаем только СВОЮ
        # оценку; чужая остаётся анонимной, как и раньше.
        "my_stars": int(my_rating.stars) if my_rating else 0,
        "my_rating_tags": (my_rating.tags or "") if my_rating else "",
    }

    if role == "passenger" and not order.paid and payable > 0 and driver is not None:
        body["cash_mark_available"] = not has_instant_online_attempt(session, order.id)

    # Комиссию видит ТОЛЬКО водитель — он её реально платит. Пассажиру её показывать нельзя:
    # в Модели А он платит водителю напрямую, наши 15% через него не проходят, и строка
    # «комиссия платформы 45 ₽» была бы неправдой о его собственных деньгах.
    if role == "driver":
        fee_percent = debt_mod.driver_fee_percent(session, user.id, order.created_at or utcnow())
        fee_kop = debt_mod.order_commission_kop(order, fee_percent)
        gross_kop = max(int(order.price_final if order.price_final is not None
                            else order.price_estimate), 0) * 100
        body.update({
            "driver_fee_percent": fee_percent,
            "driver_fee_kop": fee_kop,
            "driver_gross_kop": gross_kop,
            "driver_net_kop": max(gross_kop - fee_kop, 0),
            # С компенсаций комиссия не берётся — водителю важно видеть это отдельной цифрой,
            # иначе процент на экране не сходится с вычетом, и он считает нас лгунами.
            "commission_free_kop": isv.order_compensation_rub(order) * 100,
        })
    return body


@router.get("/driver/priority")
def driver_priority(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мой приоритет водителя: сколько баллов, за что и что их отнимает.

    Открыто и всегда — по той же причине, что у курьера: непрозрачный приоритет человек
    читает как несправедливость, даже когда он справедлив.
    """
    from .. import priority as prio
    return prio.payload(session, user.id, prio.TAXI)


# ------------------------------ «Что-то не так с ценой» ------------------------------
# Клапан для злости. У Яндекса это «Пожаловаться на цену», но слово «жалоба» из другого мира:
# у нас «между своими», и человек не жалуется на соседа — он не понимает наш расчёт.
#
# Принимаем и БЕЗ заказа: чаще всего возмущение рождается ДО него — увидел 450 ₽ и закрыл
# приложение. Именно эти случаи мы иначе не увидим никогда.
PRICE_COMPLAINT_REASONS = ("expensive_for_distance", "was_cheaper", "line_unclear", "other")


class PriceComplaintIn(BaseModel):
    # Заказ необязателен: жалуются чаще на оценку, чем на завершённую поездку.
    order_id: Optional[int] = None
    # На чью цену жалуются: taxi | courier. По умолчанию такси — так ручка работала до того,
    # как «что-то не так с ценой» появилось и у доставки (2026-08-28).
    kind: Literal["taxi", "courier"] = "taxi"
    price: int = Field(0, ge=0, le=1_000_000)
    reason: str = Field("other", max_length=32)
    comment: str = Field("", max_length=500)
    # Строки счёта, как их видел человек. Координат тут нет и быть не должно.
    breakdown: dict = Field(default_factory=dict)


_PRICE_BREAKDOWN_JSON_LIMIT = 2000


def _is_price_breakdown_amount(value: object) -> bool:
    import math
    import re

    if isinstance(value, str):
        if len(value) > _PRICE_BREAKDOWN_JSON_LIMIT:
            return False
        number = value.strip()
        if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", number):
            value = float(number)
        elif re.fullmatch(r"0(?:[xX][0-9a-fA-F]+|[oO][0-7]+|[bB][01]+)", number):
            value = int(number, 0)
        else:
            return False
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _serialize_price_breakdown(breakdown: dict) -> str:
    fields = []
    length = 2  # Открывающая и закрывающая фигурные скобки.
    for key, value in breakdown.items():
        if not isinstance(key, str) or len(key) > 32:
            continue
        if any("\ud800" <= char <= "\udfff" for char in key) or not _is_price_breakdown_amount(value):
            continue
        field = json.dumps({key: value}, ensure_ascii=False, allow_nan=False, separators=(",", ":"))[1:-1]
        extra = len(field) + (1 if fields else 0)
        if length + extra <= _PRICE_BREAKDOWN_JSON_LIMIT:
            fields.append(field)
            length += extra
    return "{" + ",".join(fields) + "}"


def _read_price_breakdown(raw: str) -> str:
    if not isinstance(raw, str):
        return "{}"

    def reject_constant(constant: str) -> None:
        raise ValueError(f"Non-JSON number: {constant}")

    try:
        breakdown = json.loads(raw, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return "{}"
    return _serialize_price_breakdown(breakdown) if isinstance(breakdown, dict) else "{}"


@router.post("/instant/price-complaint")
def price_complaint(body: PriceComplaintIn, user: User = Depends(current_user),
                    session: Session = Depends(get_session)):
    """Человек говорит, что с ценой что-то не так. Сохраняем сумму и расчёт, отвечаем тепло.

    Приватность (§8): в жалобу кладём ТОЛЬКО числа расчёта и причину. Ни адресов, ни
    координат: чтобы разобраться в цене, знать, откуда человек собирался ехать, не нужно.
    """
    if user_over_limit("price_complaint", user.id, 5):
        raise herr(429, "Слишком часто. Подожди немного.",
                   "Артыҡ йыш. Бер аҙ көт.")
    reason = body.reason if body.reason in PRICE_COMPLAINT_REASONS else "other"
    order_id = None
    if body.order_id:
        order = session.get(InstantOrder, body.order_id)
        # Чужой заказ в жалобу не пишем: иначе по номеру можно было бы проверить, что заказ
        # существует. Молча роняем ссылку — сама жалоба всё равно принимается.
        if order is not None and user.id in (order.passenger_id, order.driver_id):
            order_id = order.id
    try:
        session.add(PriceComplaint(
            kind=body.kind,
            user_id=user.id, order_id=order_id, price=int(body.price or 0),
            reason=reason, comment=(body.comment or "").strip()[:500],
            breakdown_json=_serialize_price_breakdown(body.breakdown),
        ))
        session.commit()
    except SQLAlchemyError as exc:
        session.rollback()
        raise herr(503, "Не удалось подтвердить отправку жалобы. Попробуй позже.",
                   "Ялыуҙың ебәрелеүен раҫлап булманы. Һуңыраҡ ҡабатла.") from exc
    return {"ok": True,
            "message": {"ru": "Спасибо. Посмотрим и ответим",
                        "ba": "Рәхмәт. Ҡарап сығып яуап бирербеҙ"}}


@router.get("/admin/price-complaints")
def admin_price_complaints(limit: int = 50, user: User = Depends(require_telegram_admin),
                           session: Session = Depends(get_session)):
    """Жалобы на цену для админа: свежие сверху. Нужны, чтобы менять тариф по фактам,
    а не по ощущениям — и чтобы видеть, на какой сумме люди отваливаются."""
    rows = session.exec(
        select(PriceComplaint).order_by(PriceComplaint.id.desc()).limit(max(1, min(limit, 200)))
    ).all()
    return {"items": [{
        "id": r.id, "order_id": r.order_id, "price": r.price, "reason": r.reason,
        # На чью цену пожаловались: без этого жалобы такси и доставки слиплись бы в кучу.
        "kind": getattr(r, "kind", "taxi") or "taxi",
        "comment": r.comment, "breakdown": _read_price_breakdown(r.breakdown_json),
        "created_at": r.created_at.isoformat() if r.created_at else "",
        "handled": r.handled_at is not None,
    } for r in rows]}


def _pay_method_or_default(method: str) -> str:
    """Способ расчёта из запроса. Незнакомое или выключенное → «договоримся на месте».

    Не ругаемся ошибкой: старый клиент поля не шлёт вовсе, а новый может прислать способ,
    который мы ещё не включили. И в том, и в другом случае честный ответ один — договорятся
    на месте, как это и работает сегодня.
    """
    m = (method or "").strip().lower()
    return m if isv.pay_method_open(m) else isv.PAY_NEGOTIATE


class PaymentMethodIn(BaseModel):
    """Новый способ расчёта."""
    method: str = Field("", max_length=16)


@router.post("/instant/orders/{order_id}/payment")
def set_payment_method(order_id: int, body: PaymentMethodIn,
                       user: User = Depends(current_user),
                       session: Session = Depends(get_session)):
    """Пассажир меняет способ расчёта — до самого конца поездки.

    Почему не только до заказа: про наличные человек вспоминает ровно тогда, когда лезет
    в карман, то есть уже сидя в машине. Запрещать смену значит заставлять его звонить
    водителю и договариваться голосом — то есть мимо приложения.

    Водителю уходит уведомление. Без него смена была бы тихой подменой договорённости:
    он везёт, рассчитывая на наличные, а на высадке узнаёт про перевод.
    """
    order = _locked_order(session, order_id)
    if not order or order.passenger_id != user.id:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    _guard_order_write(session, order, None, require_revision=False)
    if order.status in (S.done, S.cancelled, S.expired):
        raise herr(409, "Поездка уже завершена", "Сәфәр тамамланған")

    method = _pay_method_or_default(body.method)
    if method == (order.payment_method or isv.PAY_NEGOTIATE):
        return {"payment_method": method, "changed": False}
    order.payment_method = method
    # Помечаем смену только у заказа, который уже везут: до принятия водителя нет, и
    # «видел / не видел» не про кого. Иначе первый же выбор способа выглядел бы как
    # непрочитанное сообщение.
    if order.driver_id:
        order.payment_changed_at = utcnow()
        order.payment_ack_at = None
    session.add(order)
    session.commit()

    if order.driver_id:
        from ..services import push_bilingual   # локальный импорт — как в остальном файле
        ru, ba = isv.pay_method_label(method)
        push_bilingual(
            session, order.driver_id,
            "Способ оплаты изменён", "Түләү ысулы үҙгәрҙе",
            f"Пассажир будет платить: {ru.lower()}", f"Пассажир түләй: {ba.lower()}",
            data={"type": "instant_payment", "order_id": str(order.id), "method": method},
        )
    return {"payment_method": method, "changed": True}


@router.post("/instant/orders/{order_id}/payment/ack")
def ack_payment_method(order_id: int, user: User = Depends(current_user),
                       session: Session = Depends(get_session)):
    """Водитель подтверждает, что видел новый способ расчёта.

    Пуш за рулём пропускают, и без этой отметки пассажир не знает, дошло ли до водителя,
    что платить будут переводом. Заставить человека посмотреть в телефон мы не можем —
    можем честно сказать пассажиру, дошло или нет.
    """
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if order.driver_id != user.id:
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    if order.payment_changed_at is not None and order.payment_ack_at is None:
        order.payment_ack_at = utcnow()
        session.add(order)
        session.commit()
    return {"payment_method": order.payment_method or isv.PAY_NEGOTIATE, "acked": True}


@router.post("/instant/orders/{order_id}/cash-received")
def cash_received(order_id: int, user: User = Depends(current_user),
                  session: Session = Depends(get_session)):
    """Водитель подтверждает, что получил НАЛИЧНЫЕ за поездку.

    Раньше отметить оплату мог ТОЛЬКО пассажир: он вышел из машины и закрыл приложение —
    и заказ навсегда оставался «не оплачен», а в отчётах зияла дыра (аудит 2026-07-26).
    Деньги при этом мимо платформы (Модель А) — ledger не двигаем, только фиксируем факт."""
    order = _locked_order(session, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if order.driver_id != user.id:
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    taxi_boarding_dispute.guard_order(order)
    if order.status != S.done:
        raise herr(409, "Отметить оплату можно после завершения поездки",
                   "Түләүҙе сәфәр тамамланғандан һуң билдәләп була")
    if order.paid:
        return {"status": "already_paid", "method": order.payment_method}
    from .. import ledger
    amount_kop = promo_ride.payable_kop(order)   # наличными водитель берёт цену МИНУС скидку
    result = ledger.settle_instant_order(session, order.id, "cash", amount_kop)
    if result == "already":
        return {"status": "already_paid", "method": order.payment_method}
    if result != "settled":
        raise herr(409, "Этот шаг сейчас недоступен", "Был аҙым хәҙер мөмкин түгел")
    return {"status": "paid", "method": "cash", "amount_kop": amount_kop}


@router.post("/instant/orders/{order_id}/lost-item")
def lost_item(order_id: int, user: User = Depends(current_user),
              session: Session = Depends(get_session)):
    """«Я забыл вещь в машине» — открывает чат заказа на запись ещё на 48 часов.

    Раньше связаться было нечем: телефон второй стороны виден только пока заказ активен,
    а чат после завершения — только на чтение. Телефон, забытый на заднем сиденье, терялся
    навсегда (аудит 2026-07-26). Доступно обеим сторонам: водитель тоже находит вещи."""
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if user.id not in (order.passenger_id, order.driver_id):
        raise herr(403, "Это не твой заказ", "Был һинең заказың түгел")
    if order.status != S.done:
        raise herr(409, "Доступно после завершения поездки", "Сәфәр тамамланғандан һуң мөмкин")
    order.lost_item_until = utcnow() + timedelta(hours=48)
    session.add(order)
    session.commit()
    other_id = order.driver_id if user.id == order.passenger_id else order.passenger_id
    if other_id:
        try:
            from ..services import push_notification
            # Запись, а не голый пуш: человек ищет свою вещь и вернётся к этому сообщению
            # позже — пуш к тому времени уже смахнули (аудит 2026-08-12, волна 24).
            push_notification(
                session, other_id, "instant",
                "Забытая вещь", "Онотолған әйбер",
                "Вторая сторона ищет вещь из этой поездки — чат снова открыт на 48 часов.",
                "Сәфәрҙән әйбер эҙләйҙәр — чат 48 сәғәткә асыҡ.",
                ref_kind="instant", ref_id=order.id,
                # «order_chat», а не «chat»: id — заказ такси. Под «chat» приложение
                # открывает бронь попутки с этим номером (аудит 2026-08-08).
                data={"type": "order_chat", "id": order.id},
            )
        except Exception:  # noqa: BLE001 — пуш вторичен
            pass
    return {"ok": True, "chat_open_until": order.lost_item_until.isoformat()}
