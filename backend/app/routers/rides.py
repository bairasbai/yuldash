"""Поездки: публикация (вкл. регулярные серии), поиск, ценовой ориентир,
ближайшие по маршруту+гео, карточка поездки."""
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date as date_type, datetime, timedelta, timezone
from functools import lru_cache
from types import SimpleNamespace
from typing import List, Optional
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlalchemy import and_, case, func, or_, text
from sqlmodel import Session, select, update

from .. import idempotency, ride_booking_expiry, ride_booking_policy, ride_control_call, ride_departure, ride_reschedule, ride_seat_review, ride_series, ride_timetable
from ..antifraud import moderate_open_text, moderate_text, record_open_text_flag
from .. import rideshare_child_restraint_stock as restraint_stock
from ..booking_payment import check_direct_payment_allowed, lock_booking_payment
from ..cancel_reason_text import DETOUR_EMERGENCY_TEXT
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..features import (
    delivery_categories_when_open, guard_delivery_ride, guard_ride_creation, guard_rideshare, rideshare_off_for,
)
from ..flood import TOO_MANY_RIDES, guard_open_items
from ..geo import bare_name, by_exact_names, lookup, name_variants, settlements_snapshot
from ..logs import log
from ..models import (Booking, BookingStatus, DriverProfile, MedicalPartner, Ride, RideCategory,
                      RideStatus, TextFlag, User, UserRole)
from .. import workday as workday_mod
from .. import meeting_points, ride_stop_edit
from .. import (ride_seats, rideshare_detour, rideshare_detour_cases, rideshare_disruption, rideshare_feed_rank,
                rideshare_pilot_route, rideshare_replacement)
from ..ride_stops import MAX_STOPS, parse_stops, split_raw
from ..rideshare_participation import require_available_for_another_ride, require_codriver_schedule_unchanged
from ..rideshare_codriver_views import apply_crew_cards, market_crew_cards, private_crew_cards
from ..route_watch_dispatch import GroupKey, enqueue_route_watch
from ..safety_logic import account_paused, ensure_active, guard_women_only_publish, has_verified_female_driver_profile
from ..schemas import (ChildRestraintCount, DriverRideOut, RideDepartureOut, RideIn, RideOut, RideSeatReviewOut, RideSeriesIn,
                       RideSeriesOut, RideTemplateOut)
from .. import stop_search
from ..security import current_user, current_user_optional
from ..timeutil import RIDE_PAST_GRACE_HOURS, client_dt_to_utc, utcnow
# Планка «завершить можно только начавшуюся поездку» — одна на все три двери
# к этому переходу (bookings.py, family.py и эта ручка).
from .bookings import DONE_EARLY_GRACE, notify_cancelled_in_transit

# Сколько времени до выезда бронь должна провисеть, чтобы «не подтвердил» считалось виной
# водителя. Бронь за пять минут до отправления он мог физически не увидеть; полчаса и больше —
# уже его ответственность: пуш о новой брони приходит сразу (волна 18).
_CONFIRM_GRACE = timedelta(minutes=30)
from ..workday import local_now
from .. import trip_wake
from ..visibility import (FEED_MAX, cancelled_in_transit, hide_blocked, hide_health_hint, hide_suspended,
                          hide_trusted_only, is_ride_insider, may_see_ride_by_id, visible_rides)
from ..services import (
    CITY_COORDS, apply_boost_credit, boost_then_depart_order, cache_get_json, cache_set_json,
    stash_boost_credit,
    geocode_city, haversine_km, notify_map_changed, notify_route_watchers, public_ride_payload,
    public_rides_payload, push_notification, record_pickup_choice, ride_out,
    rides_out, send_recorded_notification,
)

router = APIRouter(tags=["rides"])

# Окно, в котором повторная публикация с тем же содержимым считается тем же самым тапом.
# Столько же, сколько у посылок (routers/parcels.py): одно правило — одно число.
_DUPLICATE_WINDOW_SEC = 60

# Перф (2026-07): дефолтный потолок выдачи /rides и /rides/near. Раньше limit=None
# означал «отдать ВСЁ» — на 30k+ поездок (11k активных) каждый запрос сериализовал
# ~11 000 карточек (~400мс CPU), а 20 параллельных клиентов клали сервер в таймауты.
# Клиенту столько не нужно: выдача отсортирована (Boost → ближайший выезд),
# «показать ещё» ходит с limit/offset. Явный limit по-прежнему капится 200/страница.
DEFAULT_FEED_LIMIT = FEED_MAX   # общий потолок витрин (волна 89): один на ленту, клинику, посылки, курьеров



def _city_match(column, session, city: str, snapshot: Optional[dict] = None):
    """Условие «этот город» с учётом ОБОИХ написаний — русского и башкирского.

    Приложение подставляет название на языке человека: башкироязычный водитель публикует
    «Баймаҡ», русскоязычная пассажирка ищет «Баймак». Сравнение строк как есть их не сводило,
    и половина жителей района не видела поездки другой половины (аудит 2026-08-08, волна 92).
    """
    variants = name_variants(session, city, snapshot)
    if not variants:
        return None
    # autoescape: «%» и «_» в имени — буквы, а не шаблон LIKE (иначе запрос «%» находил всё подряд).
    conds = [column.contains(v, autoescape=True) for v in variants]
    return conds[0] if len(conds) == 1 else or_(*conds)


def _route_condition(fv: list, tv: list, stops_from: bool, stops_to: bool, *, pairs: bool):
    """Широкое SQL-условие «Откуда → Куда» с остановками (18.10.2026).

    Общая лента (`pairs=True`): `(F∧T) ∨ (WF∧T) ∨ (F∧WT) ∨ WW`, где F/T — начало/конец маршрута,
    WF/WT — подстрока в остановках, WW — «откуда…куда» в остановках именно в этом порядке. В
    «Ближайших» (`pairs=False`) — без попарных LIKE: `(F ∨ WF) ∧ (T ∨ WT)`, порядок проверяет
    `route_fit`. Запрос с цифрами по остановкам не ищем. None — фильтра нет."""
    F = stop_search.column_match(Ride.from_city, fv) if fv else None
    T = stop_search.column_match(Ride.to_city, tv) if tv else None
    WF = stop_search.column_match(Ride.waypoints, fv) if fv and stops_from else None
    WT = stop_search.column_match(Ride.waypoints, tv) if tv and stops_to else None
    if fv and tv:
        if pairs:
            parts = [and_(F, T)]
            if WF is not None:
                parts.append(and_(WF, T))
            if WT is not None:
                parts.append(and_(F, WT))
            if WF is not None and WT is not None:
                parts.append(stop_search.pair_match(Ride.waypoints, fv, tv))
            return or_(*parts)
        return and_(or_(*[c for c in (F, WF) if c is not None]), or_(*[c for c in (T, WT) if c is not None]))
    if fv:
        return or_(*[c for c in (F, WF) if c is not None])
    if tv:
        return or_(*[c for c in (T, WT) if c is not None])
    return None


def _guard_route_cities(from_city: str, to_city: str) -> None:
    """Маршрут должен быть похож на маршрут: два РАЗНЫХ места, и у каждого есть название.

    Проверка стояла в расписании водителя и не стояла при публикации поездки, хотя ошибается
    человек одинаково: выбрал один и тот же город в обоих полях или вставил в поле смайлики.
    Первое отправляет пассажира «из Сибая в Сибай», второе засоряет ленту всему району
    (аудит 2026-08-08, волна 108).
    """
    from ..geo import bare_name, fold   # локальный импорт: geo тянет services на верхнем уровне
    frm = bare_name((from_city or "").strip())
    to = bare_name((to_city or "").strip())
    if not re.search(r"[^\W\d_]", frm, re.UNICODE) or not re.search(r"[^\W\d_]", to, re.UNICODE):
        raise herr(400, "Название города — буквами, пожалуйста",
                   "Ҡала исемен хәрефтәр менән яҙ, зинһар")
    if fold(frm) == fold(to):
        raise herr(400, "Откуда и куда — разные места. Проверь маршрут",
                   "Ҡайҙан һәм ҡайҙа — төрлө урын. Юлды ҡара")

def _clean_publish_stops(waypoints: str) -> str:
    """Остановки при публикации (вторая проверка безопасности, P2-3 и P3, 18.10.2026).

    Каждая остановка — название села: буквы (русские, башкирские, латиница), пробел, дефис, точка,
    скобки; до 60 знаков. Номер в имени подтверждает справочник. Номер дома, телефон или адрес так не пройдут — а остановку видит
    весь район и выбирает пассажир. Списка «запретных слов» нет нарочно: «Улу-Теляк», «Кваркено»,
    «Домашкино» — честные сёла. Остановок не больше четырёх, как в приложении и на сайте.
    Возвращает нормализованную строку «А | Б» (пустые части выброшены)."""
    from ..ride_stops import MAX_STOP_LEN, stop_text_ok
    parts = split_raw(waypoints)
    if len(parts) > MAX_STOPS:
        raise HTTPException(400, {
            "ru": f"Остановок по пути — не больше {MAX_STOPS}. Оставь главные села, остальное — в комментарии.",
            "ba": f"Юл ыңғайындағы туҡталыштар {MAX_STOPS}-тән артмаһын. Төп ауылдарҙы ҡалдыр, ҡалғанын — аңлатмаға.",
            "code": "stops_too_many"})
    for p in parts:
        if not stop_text_ok(p):
            raise HTTPException(400, {
                "ru": (f"Выбери название села или города из подсказок (до {MAX_STOP_LEN} знаков). "
                       "Точное место договоритесь в чате."),
                "ba": (f"Ауыл йәки ҡала исемен тәҡдимдәрҙән һайла ({MAX_STOP_LEN} билдәгә тиклем). "
                       "Теүәл урынды чатта килешегеҙ."),
                "code": "stop_invalid"})
    return " | ".join(parts)


def _date_bounds(date: Optional[date_type]):
    """F4: границы суток для фильтра «когда едем» (date=YYYY-MM-DD → [00:00, +1день)).

    Сутки — МЕСТНЫЕ, башкирские. Раньше границы считались в UTC, и получалось смещение
    на пять часов: рейс «15 августа, 4 утра» лежит в базе как 14 августа 23:00 UTC, и по
    запросу «покажи на 15-е» он не находился — зато находился на 14-е (аудит 2026-08-08,
    волна 79).

    Бьёт это ровно по самому частому сельскому рейсу. Из района в Уфу выезжают в четыре-пять
    утра, чтобы успеть к открытию больниц и учреждений. Такие поездки были невидимы для тех,
    кто выбирал в календаре правильный день, а водитель не понимал, почему нет заявок.

    Сдвиг берём из настроек (`local_tz_offset_hours`), как в долгах, сводке и учёте смены.
    """
    if date is None:
        return None
    start = datetime(date.year, date.month, date.day) - timedelta(hours=settings.local_tz_offset_hours)
    return start, start + timedelta(days=1)


def _recent_twin_ride(session: Session, driver_id: int, body: RideIn):
    """Только что опубликованная ПОЛНОСТЬЮ такая же поездка — значит это тот же самый тап.

    Сравниваем ВЕСЬ смысл объявления, а не «маршрут и время»: первая версия гарда сверяла
    подмножество полей и схлопнула две разные поездки — с остановками и без (поймано тестом
    `test_ride_waypoints_flows_through`). Совпасть должно всё: изменил хоть остановку, хоть
    комментарий — это новая поездка, и терять её нельзя.
    """
    fields = body.model_dump(exclude={"pickup_point_id", "stop_prices", "stop_boarding_minutes"})
    recent = session.exec(
        select(Ride).where(
            Ride.driver_id == driver_id,
            Ride.status == RideStatus.active,
            Ride.created_at >= utcnow() - timedelta(seconds=_DUPLICATE_WINDOW_SEC),
        ).order_by(Ride.id.desc()).limit(20)
    ).all()
    for r in recent:
        # RS-02 Б: цены остановок сверяем отдельно (список рублей против JSON-снимка),
        # иначе повтор с теми же ценами был бы «новой» поездкой — дубль.
        if (all(getattr(r, k, None) == v for k, v in fields.items())
                and ride_seats.parse_stop_prices(r) == body.stop_prices
                and ride_timetable.boarding_minutes(r) == body.stop_boarding_minutes):
            return r
    return None


SEATS_MAX = 8   # минивэн; больше в попутку не берут
SEATS_CHANGED = ("места", "урындар")   # пункт «что изменилось» в уведомлении о правке рейса


def seat_cap(back_max_two: bool, front_seat_available: bool) -> int:
    """Сколько пассажирских мест можно предложить при таких опциях.

    «Сзади максимум двое» — обещание пассажирам, что третьего на заднем ряду не будет.
    Тогда мест не больше 3: двое сзади и одно спереди. А если спереди едет свой человек
    (переднее не предлагается) — только 2, иначе обещание нарушится уже при третьей брони.
    Без этой опции потолок обычный — 8 (минивэн)."""
    if not back_max_two:
        return SEATS_MAX
    return 2 + (1 if front_seat_available else 0)


@router.post("/rides/commands/v1", response_model=RideOut,
             dependencies=[Depends(idempotency.require_wire_command)])
@router.post("/rides", response_model=Ride, response_model_exclude={"actual_departed_at", "stop_boarding_minutes_json"})
def create_ride(body: RideIn, user: User = Depends(current_user), session: Session = Depends(get_session),
                keyed_body: idempotency.KeyedBody = None):
    if keyed_body is None:
        return _create_ride(body, user, session)
    command = keyed_body.command(idempotency.Scope.RIDE_CREATE, None, body)
    geo = {}

    def prepare():
        nonlocal geo
        ensure_active(session, user.id, refresh=False)
        guard_ride_creation(body.category)
        if body.women_only:
            guard_women_only_publish(session, user)
        _guard_ride_partner(session, body.partner_id)
        origin, destination = (body.from_city or "").strip(), (body.to_city or "").strip()
        if origin and destination and client_dt_to_utc(body.depart_at) >= utcnow() - timedelta(minutes=30):
            _guard_route_cities(origin, destination)
            stops = _clean_publish_stops(body.waypoints)
            if rideshare_pilot_route.publication_issue(origin, destination, body.category, stops) is None:
                session.rollback()
                geo = _ride_coordinates(origin, destination)

    current = idempotency.execute(
        session, user.id, command, lambda: _create_ride(body, user, session, keyed=True, geo=geo, command_key=command.key),
        prepare=prepare,
    )
    return JSONResponse(current)


@dataclass(frozen=True)
class _PreparedRideSeries:
    group: GroupKey
    geo: dict
    stops: str
    flags: tuple[tuple[str, str], ...]


def _publish_flags(comment: str, pickup: str, stops: str) -> tuple[tuple[str, str], ...]:
    return tuple((place, moderate_text(value, check_contact=False)) for place, value in (
        ("ride_comment", comment), ("pickup", pickup), ("waypoints", stops),
    ))


def _series_refusal(error: HTTPException) -> HTTPException:
    code = error.detail.get("code") if isinstance(error.detail, dict) else None
    if code in ride_series.REFUSALS:
        return error
    if error.status_code == 400:
        return ride_series.refusal("series_details_invalid")
    if error.status_code == 403:
        return ride_series.refusal("series_publishing_forbidden")
    return error


@router.post("/rides/series", response_model=RideSeriesOut)
def create_ride_series(body: RideSeriesIn, user: User = Depends(current_user),
                       session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    command = ride_series.series_command(body, keyed_body)
    group = GroupKey("series", command.base_key)
    owner_id = user.id
    draft = body.ride.model_dump()
    prepared = None
    preparation_error = None

    def prepare_date(publication: Session, date: ride_series.SeriesDate):
        nonlocal prepared, preparation_error
        now = utcnow().replace(tzinfo=timezone.utc, second=0, microsecond=0)
        date_error = ride_series.refusal("time_passed") if date.departure < now else None
        if date_error is None and prepared is None and preparation_error is None:
            try:
                ensure_active(publication, owner_id, refresh=False)
                guard_ride_creation(body.ride.category)
                if body.ride.women_only:
                    driver = publication.get(User, owner_id)
                    if driver is None:
                        raise ride_series.refusal("series_publishing_forbidden")
                    guard_women_only_publish(publication, driver)
                _guard_ride_partner(publication, body.ride.partner_id)
                origin, destination = body.ride.from_city.strip(), body.ride.to_city.strip()
                _guard_route_cities(origin, destination)
                stops = _clean_publish_stops(body.ride.waypoints)
                rideshare_pilot_route.require_admitted(
                    rideshare_pilot_route.publication_issue(origin, destination, body.ride.category, stops)
                )
                flags = _publish_flags(body.ride.comment, body.ride.pickup, stops)
                publication.rollback()
                prepared = _PreparedRideSeries(group, _ride_coordinates(origin, destination), stops, flags)
            except HTTPException as error:
                preparation_error = _series_refusal(error)

        def apply():
            if date_error is not None:
                raise date_error
            if preparation_error is not None:
                raise preparation_error
            try:
                driver = publication.get(User, owner_id)
                if driver is None:
                    raise ride_series.refusal("series_publishing_forbidden")
                ride = RideIn(**draft, depart_at=date.departure)
                return _create_ride(ride, driver, publication, keyed=True, geo=prepared.geo,
                                    command_key=date.command.key, series=prepared)
            except HTTPException as error:
                raise _series_refusal(error) from None

        return apply

    response = ride_series.publish_dates(session, owner_id, command, prepare_date)
    if any(item.outcome == "applied" and not item.already for item in response.items):
        notify_map_changed()
    return response


def _guard_open_rides(session, user_id, *, code: str | None = None):
    guard_open_items(session, Ride.id, Ride.driver_id == user_id, Ride.status == RideStatus.active,
                     limit=settings.flood_active_rides_max,
                     ru=TOO_MANY_RIDES[0], ba=TOO_MANY_RIDES[1], code=code)


def _guard_ride_partner(session: Session, partner_id: int | None) -> None:
    if partner_id is not None:
        partner = session.get(MedicalPartner, partner_id)
        if not partner or not partner.active:
            raise herr(400, "Клиника не найдена", "Клиника табылманы")


def _ride_coordinates(origin: str, destination: str) -> dict:
    frm = geocode_city(origin) or (None, None)
    to = geocode_city(destination) or (None, None)
    return {"from_lat": frm[0], "from_lng": frm[1], "to_lat": to[0], "to_lng": to[1]}


def _create_ride(body: RideIn, user: User, session: Session, *, keyed: bool = False,
                 geo: dict | None = None, command_key: str | None = None, series: _PreparedRideSeries | None = None):
    ensure_active(session, user.id, refresh=not keyed)
    guard_delivery_ride(body.category)
    closed = rideshare_off_for(body.category)
    # Отдых водителя (волна 2, §8): во время блока такси разрешена ОДНА попутка «домой»
    # (первая публикация проходит и помечает return_ride_used, вторая → мягкий 403).
    # ВНЕ блока попутка не ограничена вообще — guard мгновенно пропускает.
    # Анти-флуд: одновременно активных поездок у одного водителя — не больше потолка. Раньше
    # потолка не было вовсе, и один человек забивал ленту небольшого района восемьюдесятью
    # публикациями подряд (аудит 2026-08-06). Закрыл поездку → место освободилось.
    if not keyed:
        workday_mod.guard_publish_ride(session, user.id)
        _guard_open_rides(session, user.id)
    # Потолка на ТЕМП здесь намеренно НЕТ (волна 49). У заявок и посылок он есть, потому что
    # каждая будит Александра сообщением в Telegram, а у поездки такого канала нет: её видит
    # только лента, и там уже стоит потолок выше. А цена ошибки была бы настоящей — «регулярная
    # поездка» создаёт сразу пять рейсов одним нажатием, и водитель, публикующий серию по
    # понедельникам и по пятницам, получил бы отказ на второй.
    # «Только женщины» ставит поездке женщина за рулём. Иначе отметка превращается в приманку:
    # мужчина за рулём зовёт в машину только женщин, и та едет, думая, что проверено
    # (решение Александра, 2026-08-08). Пол — по желанию, поэтому «не указан» получает не
    # отказ, а просьбу заполнить профиль (см. guard_women_only).
    if series is None and body.women_only:
        # Не просто «женщина по профилю», а подтверждённая модератором (волна 168): иначе
        # отметка становится приманкой — мужчина ставит себе «женщина» и зовёт в машину
        # только женщин, а они едут, думая, что кто-то это проверил.
        guard_women_only_publish(session, user)
    # Санити-границы (анти-мусор в ленте): мест 1..8, цена 0..100000 ₽. Клампим, а не падаем.
    body.seats_total = max(1, min(SEATS_MAX, body.seats_total))
    # «Сзади максимум двое»: больше 3 мест (или 2, если переднее занято своим) не бывает.
    # Клампим, как и диапазон выше: форма уже показала это водителю подсказкой.
    body.seats_total = min(body.seats_total, seat_cap(body.back_max_two, body.front_seat_available))
    body.price = max(0, min(100_000, body.price))
    # Города: обрезаем пробелы и требуем непустые. Клампить тут нечего — «поездка из ниоткуда»
    # не чинится подстановкой. Проверка ввода 2026-08-05 показала, что строка из пробелов
    # проходила насквозь и в ленте у всех появлялась поездка с пустой строкой вместо города.
    body.from_city = (body.from_city or "").strip()
    body.to_city = (body.to_city or "").strip()
    if not body.from_city or not body.to_city:
        raise HTTPException(400, {"ru": "Укажи, откуда и куда едешь",
                                  "ba": "Ҡайҙан һәм ҡайҙа барғаныңды күрһәт"})
    # Время выезда → наивный UTC. Без этого уфимские 10:00 ложились в БД как 10:00 UTC и
    # поездка «уезжала» на 5 часов (разбор №2). Старые версии приложения шлют время без пояса —
    # трактуем его как местное, поэтому они чинятся без обновления на телефоне.
    # Преобразуем РОВНО ОДИН раз: второй прогон сдвинул бы время ещё на пояс, то есть на 10 часов.
    body.depart_at = client_dt_to_utc(body.depart_at)
    # Время выезда в прошлом. Такую поездку никто не сможет взять, но висеть в ленте она будет
    # до ночной уборки — и засоряет и поиск, и карту. Небольшой допуск оставлен нарочно:
    # часы на телефоне врут на минуты, а «выезжаю прямо сейчас» — обычный сценарий.
    if body.depart_at < utcnow() - timedelta(minutes=30):
        raise HTTPException(400, {"ru": "Время выезда уже прошло",
                                  "ba": "Сығыу ваҡыты үтеп киткән"})
    # Комментарий к объявлению — открытое поле: его видит весь район, как и комментарий заявки.
    # Заявка пассажира проверялась, объявление водителя — нет (аудит 2026-08-06), хотя это
    # ровно тот же текст с другой стороны. check_contact=False: у попуток обмен номерами —
    # норма и суть «между своими», комиссии тут нет. Ловим мат и фишинг («переведи предоплату»).
    # Города проверяем так же, как в расписании водителя: «Сибай → Сибай» — это опечатка,
    # а название без единой буквы («🚗🚗», «...») превращает ленту в мусор (волна 108).
    if series is None:
        _guard_route_cities(body.from_city, body.to_city)
    # «Где встречаемся» — такое же открытое поле, как комментарий, и его тоже видит весь
    # район. Проверки тут не было вовсе. Правила те же, что у комментария попутки:
    # ловим мат и фишинг, телефон НЕ помечаем — обмен номерами между соседями это норма
    # и суть «между своими», комиссии в попутках нет.
    if not keyed and not closed:
        moderate_open_text(body.comment, user.id, check_contact=False, place="ride_comment", session=session)
        moderate_open_text(body.pickup, user.id, check_contact=False, place="pickup", session=session)
    # Остановки по пути — тоже открытое поле (их видит весь район, по ним выбирают, где садиться):
    # строгая проверка формы и та же модерация, что у «Где встречаемся» (18.10.2026).
    body.waypoints = series.stops if series is not None else _clean_publish_stops(body.waypoints)
    pilot_issue = rideshare_pilot_route.publication_issue(body.from_city, body.to_city, body.category, body.waypoints)
    timetable_json = ride_timetable.encode(body, body.stop_boarding_minutes)
    if keyed:
        flags = series.flags if series is not None else _publish_flags(body.comment, body.pickup, body.waypoints)
    elif not closed:
        moderate_open_text(body.waypoints, user.id, check_contact=False, place="waypoints", session=session)
    # F22: клиника-назначение (опц.). Если указана — проверяем, что она есть и активна
    # (чтобы не осталось битой ссылки). Это ТОЛЬКО точка назначения, без мед.данных.
    _guard_ride_partner(session, body.partner_id)
    # Геокодим концы маршрута (для радиус-поиска: PostGIS на проде / haversine иначе).
    if geo is None and not closed and pilot_issue is None:
        geo = _ride_coordinates(body.from_city, body.to_city)
    # F14: выбрана известная точка сбора из справочника → привязываем её координаты/название к поездке.
    point_id = body.pickup_point_id
    if point_id:
        from ..models import PickupPoint
        pt = session.get(PickupPoint, point_id)
        if pt is not None:
            if not body.pickup:
                body.pickup = pt.title_ru
            if body.pickup_lat is None:
                body.pickup_lat = pt.lat
            if body.pickup_lng is None:
                body.pickup_lng = pt.lng
    # Двойная публикация (аудит 2026-08-06). У посылок такой гард поставили 2026-08-03 с точным
    # доводом: «лаг сети или авто-ретрай запроса — и у человека две одинаковые заявки». У поездок
    # его не поставили, хотя ApiClient повторяет POST при обрыве связи, а ответ сервера может
    # опоздать дольше таймаута. Цена дубля тут выше, чем мусор в ленте: пассажиры бронируют
    # РАЗНЫЕ копии одного рейса, и водитель получает две брони на одну машину.
    # Дедуп по СОДЕРЖИМОМУ в коротком окне: тот же водитель, маршрут, время, цена и места —
    # это тот же самый тап. «Исправил и опубликовал заново» отличается хотя бы одним полем
    # и проходит как новая поездка. Лочим строку водителя: иначе два запроса пройдут SELECT
    # одновременно и оба вставят.
    if session.get_bind().dialect.name == "sqlite":
        rideshare_disruption.lock_driver(session, user.id)
    driver_lock = select(User).where(User.id == user.id).with_for_update()
    if series is not None and body.women_only:
        driver = session.exec(driver_lock.execution_options(populate_existing=True)).first()
        if driver is None or not has_verified_female_driver_profile(session, driver):
            raise ride_series.refusal("series_publishing_forbidden")
    else:
        session.exec(driver_lock).first()
    twin = _recent_twin_ride(session, user.id, body)
    if twin is not None:
        if keyed:
            current = {"id": twin.id, "already": True} if series is not None else idempotency.ride_command_dto(session, twin)
            return idempotency.Applied(twin.id, twin.created_at, current)
        return twin
    guard_rideshare(body.category)
    rideshare_pilot_route.require_admitted(pilot_issue)
    require_available_for_another_ride(session, user.id)
    rideshare_disruption.require_publication(session, user.id, body.category, lock=False)
    if keyed:
        if series is None:
            workday_mod.guard_publish_ride(session, user.id)
            _guard_open_rides(session, user.id)
        else:
            workday_mod.guard_publish_ride(session, user.id, refusal_code="rest_block")
            _guard_open_rides(session, user.id, code="too_many_rides")

    # (время выезда уже приведено к UTC выше, вместе с проверкой «не в прошлом»)
    # RS-02 Б: цены остановок проверяем до записи (по частям waypoints и полной цене);
    # хранение — JSON-список в порядке частей, не по имени остановки.
    stop_prices = ride_seats.validate_stop_prices(
        SimpleNamespace(price=body.price, waypoints=body.waypoints,
                        from_city=body.from_city, to_city=body.to_city),
        body.stop_prices)
    stop_prices_json = json.dumps(stop_prices) if stop_prices else ""
    # pickup_point_id — не колонка Ride (только сигнал привязки), исключаем из дампа.
    dump = body.model_dump(exclude={"pickup_point_id", "stop_prices", "stop_boarding_minutes"})
    ride = Ride(driver_id=user.id, seats_left=body.seats_total, stop_prices_json=stop_prices_json,
                stop_boarding_minutes_json=timetable_json, **dump, **geo)
    session.add(ride)
    siblings = []
    # Регулярная поездка: сразу создаём ближайшие 4 рейса серии (реальные, бронируемые).
    if body.recurrence and body.recurrence != "none":
        step = {"weekly": timedelta(weeks=1)}.get(body.recurrence, timedelta(days=1))
        dt = body.depart_at
        made = 0
        guard = 0
        while made < 4 and guard < 40:
            guard += 1
            dt = dt + step
            # День недели считаем по МЕСТНОМУ времени, а не по UTC. Рейс на 04:00 по Уфе — это
            # 23:00 предыдущих суток по UTC, и наивная проверка ставила бы «по будням» рейс
            # в субботу и теряла понедельник. Утренние рейсы на Уфу — самый частый случай,
            # так что промах был бы не редким исключением, а нормой (регресс перевода на UTC,
            # найден независимой проверкой 2026-08-03).
            if body.recurrence == "weekdays" and local_now(dt).weekday() >= 5:   # пропускаем сб/вс
                continue
            # RS-02 Б: цены остановок в серию — копия списка.
            sibling = Ride(driver_id=user.id, seats_left=body.seats_total,
                           stop_prices_json=stop_prices_json, stop_boarding_minutes_json=timetable_json,
                           **{**dump, "depart_at": dt}, **geo)
            session.add(sibling)
            siblings.append(sibling)
            made += 1
    # Перенесённое с отменённой поездки поднятие достаётся этой — молча и сразу.
    # Остаток читаем под замком строки водителя (тот же мягкий замок, что у «Снять поездку»): иначе
    # отмена другой его поездки в ту же секунду дописывала остаток, а эта публикация затирала его своим
    # устаревшим «0» (проверка плана 24.10.2026). Чужих поездок здесь не запираем — порядок замков цел.
    if user.boost_credit_sec > 0:
        session.exec(select(User).where(User.id == user.id).with_for_update(key_share=True)
                     .execution_options(populate_existing=True)).first()
    if apply_boost_credit(user, ride, utcnow()):
        session.add(user)
        session.add(ride)
    session.flush()
    group = series.group if series is not None else None
    if siblings:
        group = GroupKey("recurrence", command_key or uuid4().hex)
    watch_events = enqueue_route_watch(
        session, ride,
        source_key=command_key or f"ride:{ride.id}:{ride.terms_version}",
        group_key=group,
        siblings=siblings,
    )
    if keyed:
        if series is not None:
            first = not ride_series.has_published_date(session, user.id, series.group.value)
            if first:
                session.add_all([TextFlag(user_id=user.id, kind=flag, place=place, ref_id=ride.id)
                                 for place, flag in flags if flag])

            def after_series_commit():
                if first:
                    for place, flag in flags:
                        record_open_text_flag(flag, user.id, place=place, ref_id=ride.id, session=None)
                    _record_ride_pickup(session, ride, point_id)

            return idempotency.Applied(ride.id, ride.created_at, {"id": ride.id, "already": False}, after_series_commit)
        current = idempotency.ride_command_dto(session, ride)

        def after_commit():
            for place, flag in flags:
                record_open_text_flag(flag, user.id, place=place, ref_id=ride.id, session=session)
            _notify_new_ride(session, ride, point_id, watch_events)

        return idempotency.Applied(ride.id, ride.created_at, current, after_commit)
    session.commit()
    session.refresh(ride)
    _notify_new_ride(session, ride, point_id, watch_events)
    return ride


def _notify_new_ride(session: Session, ride: Ride, point_id: int | None, watch_events: list[int]) -> None:
    _record_ride_pickup(session, ride, point_id)
    session.refresh(ride)   # record_pickup_choice коммитит → объект ride «протух», обновляем перед сериализацией
    notify_map_changed()   # новая поездка → пины на карте у всех обновятся live (не дожидаясь 25с-опроса)
    if watch_events:
        notify_route_watchers(session, watch_events[0])


def _record_ride_pickup(session: Session, ride: Ride, point_id: int | None) -> None:
    record_pickup_choice(
        session, city=ride.from_city, point_id=point_id,
        title_ru=ride.pickup, lat=ride.pickup_lat, lng=ride.pickup_lng,
    )


class RideChildRestraintStockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_terms_version: StrictInt = Field(ge=0)
    stock: ChildRestraintCount


class RideChildRestraintStockOut(BaseModel):
    terms_version: int
    stock: ChildRestraintCount


@router.post("/rides/{ride_id}/child-restraint-stock", response_model=RideChildRestraintStockOut)
def update_child_restraint_stock(ride_id: int, body: RideChildRestraintStockIn,
                                 user: User = Depends(current_user), session: Session = Depends(get_session)):
    profile = restraint_stock.lock_vehicle_profile(session, user.id)
    ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    if ride is None or ride.driver_id != user.id:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    restraint_stock.set_stock(session, ride, profile, body.stock, body.expected_terms_version)
    response = RideChildRestraintStockOut(terms_version=ride.terms_version, stock=body.stock)
    session.commit()
    return response


class RideEditIn(BaseModel):
    """F3: правка своей поездки. Все поля опциональны — меняется только присланное."""
    price: Optional[int] = Field(None, ge=0, le=100_000)
    comment: Optional[str] = Field(None, max_length=2000)
    depart_at: Optional[datetime] = None
    seats_total: Optional[int] = Field(None, ge=1, le=8)
    back_max_two: Optional[bool] = None          # «сзади максимум двое»
    front_seat_available: Optional[bool] = None  # «переднее место свободно»
    # RS-02 Б: цены до остановок в порядке частей waypoints (целые рубли, D7).
    # None — оставить как есть; [] — вернуться к одной цене на весь маршрут.
    stop_prices: Optional[list[int]] = None
    stop_boarding_minutes: list[StrictInt] | None = None
    # RS-02 А/Б: версия условий, которую видел клиент. Новый клиент обязан прислать;
    # несовпадение — 409 ride_terms_changed, ничего не пишется.
    expected_terms_version: Optional[int] = None
    price_new_bookings_only: StrictBool = False
    waypoints: str | None = Field(None, max_length=500)
    drop_offers: StrictBool = False
    open_offers_version: str | None = Field(None, max_length=64)


def _can_price_new_bookings_only(ride: Ride) -> bool:
    return (settings.rideshare_future_booking_price_enabled and ride.status == RideStatus.active
            and ride.actual_departed_at is None and ride.category not in (RideCategory.parcel, RideCategory.cargo))


@router.patch("/rides/{ride_id}", response_model=RideOut)
@router.post("/rides/{ride_id}/edit", response_model=RideOut)   # алиас: Android HttpURLConnection не умеет PATCH
def edit_ride(ride_id: int, body: RideEditIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """F3: водитель правит опубликованную поездку (опечатка в цене/времени была неисправимой).

    Правила честности перед пассажирами:
    - без живых броней — можно всё (цена/комментарий/время/места);
    - живые брони получают снижение по D7, а повышенная цена применяется только к новым броням;
      повышение требует включённой функции и явного согласия редактора на эту политику;
      время/места при бронях менять нельзя (409) — отмени рейс (пассажиры получат push) и создай новый.
    Пассажиров с бронью уведомляем «Поездка обновлена» — пуш и запись в Центре уведомлений, на двух языках."""
    locked_offer_requests = None
    if body.waypoints is not None and settings.rideshare_edit_stops_enabled:
        locked_offer_requests = ride_stop_edit.lock_offer_requests(session, ride_id, user.id)
    ride_reschedule.lock_sqlite_ride(session, ride_id)
    ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    if not ride:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if ride.driver_id != user.id:
        raise herr(403, "Это не твоя поездка", "Был һинең сәфәрең түгел")
    if ride.status != RideStatus.active:
        raise herr(400, "Менять можно только активную поездку", "Тик актив сәфәрҙе генә үҙгәртеп була")
    live_statuses = (BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard)
    live = session.exec(select(Booking).where(
        Booking.ride_id == ride_id,
        Booking.status.in_(live_statuses),
    ).order_by(Booking.id)).all()
    changed: list[tuple[str, str]] = []   # что изменилось: (по-русски, по-башкирски)
    # RS-02 Б: новый клиент правит только по свежей версии условий (под тем же замком).
    if body.expected_terms_version is not None and ride.terms_version != body.expected_terms_version:
        raise herr(409, "Условия поездки изменились — обнови и попробуй ещё раз",
                   "Сәфәр шарттары үҙгәрҙе — яңырт та тағы кабатла", code="ride_terms_changed")
    prior_terms_version = ride.terms_version
    new_waypoints = ride.waypoints
    stops_changed = False
    if body.waypoints is not None:
        if not ride_stop_edit.available(ride):
            raise herr(404, "Редактор остановок пока недоступен.", "Туҡталыштарҙы әлегә үҙгәртеп булмай.",
                       code="ride_stops_unavailable")
        new_waypoints = _clean_publish_stops(body.waypoints)
        stops_changed = new_waypoints != " | ".join(split_raw(ride.waypoints))
    if stops_changed:
        require_codriver_schedule_unchanged(session, ride_id)
        if live:
            raise herr(409, "Пассажиры уже выбрали остановки. Остановки можно менять без действующих броней.",
                       "Юлсылар туҡталыштарҙы һайланы. Актив брондарһыҙ туҡталыштарҙы үҙгәртеп була.",
                       code="ride_stops_booked")
        if ride.actual_departed_at is not None:
            raise herr(409, "После выезда остановки не меняются.", "Юлға сыҡҡас, туҡталыштар үҙгәрмәй.",
                       code="ride_stops_departed")
        rideshare_pilot_route.require_stop_order(ride.model_copy(update={"waypoints": new_waypoints}))
        if ride.stop_prices_json and body.stop_prices is None:
            raise herr(400, "Укажи цены для нового списка остановок или выбери одну цену на весь рейс.",
                       "Яңы туҡталыштарҙың хаҡын күрһәт йәки бөтә рейсҡа бер хаҡ һайла.",
                       code="stop_prices_count")
        if ride.stop_boarding_minutes_json and body.stop_boarding_minutes is None:
            raise herr(400, "Подтверди время для нового списка остановок.",
                       "Яңы туҡталыштарҙың ваҡытын раҫла.", code="stop_boarding_times_required")
    price_for_new_bookings = (body.price_new_bookings_only and body.expected_terms_version is not None
                              and _can_price_new_bookings_only(ride))
    # Классификация не пишет в БД. Журнал вызываем только после commit правки.
    comment_changed = body.comment is not None and body.comment != ride.comment
    comment_flag = moderate_text(body.comment, check_contact=False) if comment_changed else ""
    waypoints_flag = moderate_text(new_waypoints, check_contact=False) if stops_changed else ""
    new_booking_prices: list[tuple[int, int]] = []
    new_stop_prices: Optional[list] = None
    if body.stop_prices is not None:
        probe = SimpleNamespace(price=body.price if body.price is not None else ride.price,
                                waypoints=new_waypoints, from_city=ride.from_city, to_city=ride.to_city)
        new_stop_prices = ride_seats.validate_stop_prices(probe, body.stop_prices)
        if body.waypoints is not None and not stops_changed and new_stop_prices == ride_seats.parse_stop_prices(ride):
            new_stop_prices = None
    if (body.price is not None and body.price != ride.price) or new_stop_prices is not None:
        новая_полная = body.price if body.price is not None else ride.price
        новые_цены = new_stop_prices if new_stop_prices is not None else ride_seats.parse_stop_prices(ride)
        parts = split_raw(ride.waypoints)
        # Старые редакторы сохраняют защиту RS-02 Б. Новый редактор меняет
        # цену будущих броней и применяет D7 к подешевевшим участкам прежних.
        if live and новая_полная > ride.price and not price_for_new_bookings:
            raise herr(409, "С бронями цену можно только снижать — у кого-то из пассажиров она бы выросла",
                       "Актив брондар менән хаҡты кәметергә генә була — кемдеңдер хаҡы ҙураясаҡ",
                       code="price_up_with_bookings")
        for b in live:
            if b.roadway_pin is not None:
                if новая_полная != ride.price or новые_цены != ride_seats.parse_stop_prices(ride):
                    ride_booking_policy.require_unchanged_roadway_pin(b)
                continue
            старая = ride_seats.segment_price(ride, b.pickup_stop, b.dropoff_stop)
            новая = ride_seats._segment_price(parts, новая_полная, новые_цены, b.pickup_stop, b.dropoff_stop)
            if новая > старая and not price_for_new_bookings:
                raise herr(409, "С бронями цену можно только снижать — у кого-то из пассажиров она бы выросла",
                           "Актив брондар менән хаҡты кәметергә генә була — кемдеңдер хаҡы ҙураясаҡ",
                           code="price_up_with_bookings")
            if not price_for_new_bookings or новая < старая:
                new_booking_prices.append((b.id, новая * b.seats))
        if body.price is not None and body.price != ride.price:
            ride.price = body.price
        if new_stop_prices is not None:
            ride.stop_prices_json = json.dumps(new_stop_prices) if new_stop_prices else ""
        changed.append(("цена", "хаҡ"))
    if stops_changed:
        ride.waypoints = new_waypoints
        changed.append(("остановки", "туҡталыштар"))
    if comment_changed:
        ride.comment = body.comment
        changed.append(("комментарий", "аңлатма"))
    if body.depart_at is not None:
        body.depart_at = client_dt_to_utc(body.depart_at)
        # Та же проверка, что и при публикации: правкой нельзя увести поездку в прошлое.
        # Иначе она останется активной в ленте, но взять её уже никто не сможет.
        if body.depart_at < utcnow() - timedelta(minutes=30):
            raise herr(400, "Время выезда уже прошло", "Сығыу ваҡыты үтеп киткән")
    depart_changed = body.depart_at is not None and body.depart_at != ride.depart_at
    if depart_changed:
        require_codriver_schedule_unchanged(session, ride_id)
        if ride.actual_departed_at is not None:
            raise herr(409, "Рейс уже выехал. Время выезда изменить нельзя.",
                       "Рейс юлға сыҡҡан инде. Сығыу ваҡытын үҙгәртеп булмай.", code="ride_departure_closed")
        if live:
            raise herr(409, "С активными бронями время не меняют — отмените рейс и создайте новый", "Актив брондар менән ваҡытты үҙгәртеп булмай — рейсты кире алып, яңыһын төҙө")
        if ride.stop_boarding_minutes_json and body.stop_boarding_minutes is None:
            raise herr(409, "Подтверди время остановок после изменения выезда.",
                       "Сығыу ваҡыты үҙгәргәс, туҡталыштарҙың ваҡытын раҫла.", code="stop_boarding_times_required")
        ride.depart_at = body.depart_at
        changed.append(("время", "ваҡыт"))
    timetable_changed = False
    if body.stop_boarding_minutes is not None:
        timetable_json = ride_timetable.encode(ride, body.stop_boarding_minutes)
        timetable_changed = timetable_json != ride.stop_boarding_minutes_json
        if timetable_changed:
            require_codriver_schedule_unchanged(session, ride_id)
            if ride.actual_departed_at is not None:
                raise herr(409, "Рейс уже выехал. Время остановок изменить нельзя.",
                           "Рейс юлға сыҡҡан инде. Туҡталыш ваҡытын үҙгәртеп булмай.",
                           code="ride_departure_closed")
            if live:
                raise herr(409, "При активных бронях нельзя изменить время остановок.",
                           "Актив брондар булғанда туҡталыштарҙың ваҡытын үҙгәртеп булмай.",
                           code="stop_boarding_times_with_bookings")
            ride.stop_boarding_minutes_json = timetable_json
            changed.append(("время остановок", "туҡталыштар ваҡыты"))
    # Опции мест. Обещание, на которое уже рассчитывают пассажиры, не забираем: переднее,
    # которое кто-то попросил, не закрываем, и «сзади двое» при живых бронях не снимаем.
    # Улучшить условия (открыть переднее, пообещать «сзади двое») можно всегда.
    new_front = ride.front_seat_available if body.front_seat_available is None else body.front_seat_available
    new_back = ride.back_max_two if body.back_max_two is None else body.back_max_two
    if new_front != ride.front_seat_available:
        if not new_front and any(b.front_seat and ride_seats.holds_seat(b) for b in live):
            raise herr(409, "Переднее место уже обещано пассажиру — договорись с ним в чате",
                       "Алғы урын юлсыға вәғәҙә ителгән — уның менән чатта һөйләш")
        ride.front_seat_available = new_front
        changed.append(("переднее место", "алғы урын"))
    if new_back != ride.back_max_two:
        if not new_back and live:
            raise herr(409, "Пассажиры уже рассчитывают, что сзади будет двое — это не отменить",
                       "Юлсылар артта икәү генә булыр тип иҫәпләй — быны кире алып булмай")
        ride.back_max_two = new_back
        changed.append(("места сзади", "арттағы урындар"))
    cap = seat_cap(new_back, new_front)
    # Прислали то же число мест (клиент шлёт форму целиком) — это не правка мест: потолок ниже
    # срежет лишнее сам, и при бронях это не должно давать 409 (ревью Opus 2026-10-14).
    seats_changed = False
    new_total = ride.seats_total
    if (body.seats_total is not None and body.seats_total != ride.seats_total
            and min(body.seats_total, cap) != ride.seats_total):
        if live:
            raise herr(409, "С активными бронями число мест не меняют", "Актив брондар менән урын һанын үҙгәртеп булмай")
        new_total = min(body.seats_total, cap)
        seats_changed = True
    if new_total > cap:
        # Опцию включили, а мест в объявлении больше, чем она позволяет: срезаем до потолка.
        # Уже занятые места не трогаем — если на КАКОМ-ТО участке их больше потолка (RS-02 А9:
        # меряем по худшему участку, а не по сумме рейса), обещание не выполнить.
        if min(ride_seats.occupancy_snapshot(session, ride, proposed_seats_total=cap)) < 0:
            raise herr(409, "Мест уже забронировано больше, чем поместится при этих условиях",
                       "Был шарттарҙа һыйғандан күберәк урын брондалған инде")
        new_total = cap
        seats_changed = True
    if seats_changed:
        ride.seats_total = new_total
        changed.append(SEATS_CHANGED)
    if not changed:
        return _driver_edit_response(ride, session, has_bookings=bool(live))
    # D7: скидка применяется к текущим суммам брони в БД. Водитель мог только что записать
    # меньшую оплату отдельной командой; снимок live не используется для пересчёта суммы.
    discounted_bookings: set[int] = set()
    for booking_id, calculated in new_booking_prices:
        current = lock_booking_payment(session, booking_id)
        if current is None or current.status not in live_statuses:
            continue
        new_price = min(current.price, calculated)
        if current.price == new_price and (current.pay_amount is None or current.pay_amount <= new_price):
            continue
        check_direct_payment_allowed(session, booking_id)
        discounted_bookings.add(booking_id)
        price = case((Booking.price > calculated, calculated), else_=Booking.price)
        session.exec(update(Booking).where(Booking.id == booking_id, Booking.status.in_(live_statuses)).values(
            price=price,
            pay_amount=case((Booking.pay_amount > price, price), else_=Booking.pay_amount),
        ).execution_options(synchronize_session=False))
    # Любая правка цены/мест/опций/времени — рост версии условий (RS-02 А3): бронь по устаревшей
    # версии получит 409 и перечитает. Остатки — чистый пересчёт из живых броней под новое число
    # мест; снимок и версия пишутся одной CAS в том же commit, что остальные поля.
    terms_changed = stops_changed or timetable_changed or seats_changed or any(t[0] in ("цена", "время", "переднее место", "места сзади")
                                         for t in changed)
    if terms_changed:
        legs = ride_seats.occupancy_snapshot(session, ride, proposed_seats_total=ride.seats_total)
        constraints = ()
        if stops_changed:
            live_booking = select(Booking.id).where(
                Booking.ride_id == ride_id, Booking.status.in_(live_statuses),
            ).exists()
            constraints = (Ride.status == RideStatus.active, ~live_booking)
        if not ride_seats.write_terms(session, ride, legs, extra_where=constraints):
            session.rollback()
            raise herr(409, "Условия поездки изменились — обнови и попробуй ещё раз",
                       "Сәфәр шарттары үҙгәрҙе — яңырт та тағы кабатла", code="ride_terms_changed")
    session.add(ride)
    closed_offer_notes = []
    watch_events = []
    if stops_changed:
        closed_offer_notes = ride_stop_edit.close_offers(
            session, ride_id, locked_offer_requests, terms_version=prior_terms_version,
            waypoints=new_waypoints, drop_offers=body.drop_offers, expected_offer_version=body.open_offers_version,
        )
        watch_events = enqueue_route_watch(
            session, ride, source_key=f"ride-edit:{ride_id}:{ride.terms_version}", operation_scope="ride.edit.stops",
        )
    session.commit()
    if comment_flag:
        record_open_text_flag(comment_flag, user.id, place="ride_comment", ref_id=ride_id, session=session)
    if waypoints_flag:
        record_open_text_flag(waypoints_flag, user.id, place="waypoints", ref_id=ride_id, session=session)
    session.refresh(ride)
    notify_map_changed()   # карточка на карте/в ленте обновится live
    for note in closed_offer_notes:
        send_recorded_notification(session, note)
    for event_id in watch_events:
        notify_route_watchers(session, event_id)
    # Уведомления — после commit. Через push_notification, как отмена рейса: пуш уходит на языке
    # человека, а запись остаётся в Центре уведомлений. Раньше был голый пуш только по-русски:
    # пассажирка с башкирским в приложении читала русский текст, а не дошёл пуш (телефон выключен,
    # нет сети) — о новой цене или времени она узнавала только у машины (аудит BlaBlaCar, 17.10.2026).
    route = f"{ride.from_city} → {ride.to_city}"
    for b in live:
        updates = changed
        if price_for_new_bookings and b.id not in discounted_bookings:
            updates = [item for item in changed if item[0] != "цена"]
        if not updates:
            continue
        what_ru = ", ".join(ru for ru, _ba in updates)
        what_ba = ", ".join(ba for _ru, ba in updates)
        push_notification(
            session, b.passenger_id, "booking",
            "Поездка обновлена", "Сәфәр яңыртылды",
            f"{route}: изменено — {what_ru}. Загляни в детали.",
            f"{route}: үҙгәртелде — {what_ba}. Ентекләп ҡара.",
            ref_kind="booking", ref_id=b.id,
        )
    return _driver_edit_response(ride, session, has_bookings=bool(live))


def _driver_edit_response(ride: Ride, session: Session, *, has_bookings: bool) -> RideOut:
    item = ride_out(ride, session).model_copy(update={
        "can_edit_stops": ride_stop_edit.driver_capability(ride, has_bookings),
        "can_price_new_bookings_only": _can_price_new_bookings_only(ride),
        "can_reschedule": ride_reschedule.can_propose(ride),
    })
    return public_ride_payload(item, full=True)


@router.get("/rides", response_model=List[RideOut])
def search_rides(
    response: Response,
    from_city: Optional[str] = Query(None, max_length=stop_search.NAME_MAX),
    to_city: Optional[str] = Query(None, max_length=stop_search.NAME_MAX),
    category: Optional[RideCategory] = None,
    pets_allowed: Optional[bool] = None,
    child_seat: Optional[bool] = None,
    women_only: Optional[bool] = None,
    baggage: Optional[bool] = None,
    date: Optional[date_type] = None,   # F4: «когда едем» — только поездки этого дня (YYYY-MM-DD)
    seats: int = Query(1, ge=1, le=8),
    limit: Optional[int] = None,        # пагинация (опц., обратносовместимо: None = все)
    offset: int = 0,
    user: Optional[User] = Depends(current_user_optional),   # есть токен → прячем заблокированных
    session: Session = Depends(get_session),
):
    response.headers["Cache-Control"] = "private, no-store"
    # Горячий путь: дефолтный вызов без фильтров (его шлют ВСЕ на карте/вкладке поездок).
    # Кешируем в Redis на 20с → снимаем нагрузку с БД при наплыве. Фильтрованные запросы (реже) — мимо кеша.
    # Кеш хранит топ-DEFAULT_FEED_LIMIT (v2; v1 хранил всё и на 11k поездок стоил ~400мс/запрос);
    # фильтр заблокированных — поверх, per-user (кеш не портим).
    no_filter = (
        settings.rideshare_enabled and not settings.rideshare_pilot_only
        and not settings.rideshare_codriver_enabled
        and not any([from_city, to_city, category, pets_allowed, child_seat, women_only, baggage, date])
        and seats == 1 and limit is None and offset == 0
    )
    penalties = rideshare_feed_rank.snapshot(session, utcnow())
    feed_key = rideshare_feed_rank.cache_key("rides:active:v3", *penalties)
    if no_filter:
        cached = cache_get_json(feed_key)
        if cached is not None:
            # The cached feed can predate a driver's explicit closure or be filled by a concurrent older read.
            cached_ids = [item["id"] for item in cached]
            closed = cached_ids and session.exec(
                select(Ride.id).where(Ride.id.in_(cached_ids), Ride.boarding_closed.is_(True)).limit(1)
            ).first()
            if not closed:
                return visible_rides(public_rides_payload(cached), user, session)

    # Не показываем УЖЕ УЕХАВШИЕ поездки (аудит 2026-07-04: у поездки не было отсева по времени →
    # вчерашние висели в ленте). Грейс 2ч: поездка «только что уехала»/бронируют впритык — ещё видна.
    q = select(Ride).where(
        Ride.status == RideStatus.active,
        Ride.depart_at >= utcnow() - timedelta(hours=RIDE_PAST_GRACE_HOURS),
        # Мест не осталось — в ленте показывать нечего (аудит 2026-08-07). Соседняя выдача
        # «Ближайшие» (`/rides/near`, ниже) этот отсев делает с самого начала, а общая лента —
        # нет. Заметнее всего это на поездке, созданной из принятого отклика: она рождается
        # сразу занятой под одного пассажира и всё равно висела в списке. Человек открывает
        # карточку, жмёт «Забронировать» и получает отказ — выглядит как поломка приложения.
        # RS-02 А: «место есть» = на всём пути ИЛИ хотя бы на одном участке.
        ride_seats.any_free_sql(seats),
    )
    crew_cards = market_crew_cards(session, user.id if user is not None else None, women_only=women_only)
    hidden_crew_ids = [ride_id for ride_id, card in crew_cards.items() if card is None]
    if hidden_crew_ids:
        q = q.where(Ride.id.not_in(hidden_crew_ids))
    if not settings.rideshare_enabled:
        q = q.where(Ride.category.in_(delivery_categories_when_open()))
    # «Откуда»/«Куда» — и по остановкам (18.10.2026, `stop_search`): широкое условие в SQL, точная
    # проверка порядка и допустимых остановок — `route_fit` после выборки.
    entry = stop_search.request_snapshot(settlements_snapshot(session))
    fv = stop_search.variants(session, from_city, entry)
    tv = stop_search.variants(session, to_city, entry)
    stops_from = stop_search.stop_searchable(from_city, entry)
    stops_to = stop_search.stop_searchable(to_city, entry)
    route_cond = _route_condition(fv, tv, stops_from, stops_to, pairs=True)
    if route_cond is not None:
        q = q.where(route_cond)
    if category:
        # Анониму фильтр «в больницу» не даём: затирать связку в ответе бесполезно, если
        # выборку можно получить самим запросом — человек и так знает, что просил (волна 22).
        if not (category == RideCategory.hospital and user is None):
            q = q.where(Ride.category == category)
    if pets_allowed:
        q = q.where(Ride.pets_allowed == True)  # noqa: E712
    if child_seat:
        q = q.where(Ride.child_seat == True)  # noqa: E712
    if women_only:
        # F9: фильтр «только женщины» показывает и поездки с флагом women_only,
        # И поездки, где сама водитель — женщина. Здесь сошлись две ветки, и нужны обе
        # половины: пол читаем у ЧЕЛОВЕКА (`User.gender`) — он туда переехал, и профиль
        # водителя больше не пишется; а подтверждение модератором (`gender_verified`)
        # обязательно — без него любой мужчина ставил себе «женщина» и попадал в эту выдачу,
        # а открывают её именно те, кому небезопасно ехать с незнакомым мужчиной.
        # Лучше пустой список, чем непроверенный водитель.
        # Обе половины требуют ПОДТВЕРЖДЕНИЯ модератором (волна 168). Раньше первая половина
        # («у поездки стоит отметка») пропускала без проверки — и мужчина, поставивший себе
        # «женщина» в профиле, попадал в эту самую выдачу вместе с отметкой. Комментарий рядом
        # объяснял, почему подтверждение обязательно, но стояло оно только на второй половине.
        q = (
            q.outerjoin(User, User.id == Ride.driver_id)
            .outerjoin(DriverProfile, DriverProfile.user_id == Ride.driver_id)
            .where(
                (User.gender == "female")
                & (DriverProfile.gender_verified == True)  # noqa: E712
            )
        )
    if baggage:
        q = q.where(Ride.baggage == True)  # noqa: E712
    bounds = _date_bounds(date)
    if bounds:
        q = q.where(Ride.depart_at >= bounds[0], Ride.depart_at < bounds[1])
    q = q.order_by(*rideshare_feed_rank.passenger_order(boost_then_depart_order(), *penalties))
    # Потолок всегда: явный limit капится 200/страница, без limit — DEFAULT_FEED_LIMIT.
    eff_limit = min(max(1, limit), 200) if limit is not None else DEFAULT_FEED_LIMIT
    fits: dict = {}
    pilot = rideshare_pilot_route.active_policy(entry)
    if route_cond is not None or pilot is not None:
        # По лёгким колонкам — как «Ближайшие»: точный `route_fit` до страницы, иначе подстрочные
        # совпадения в остановках съедали бы место на странице, а «Показать ещё» врал бы.
        # P2-2 (приёмка PR #188): без SQL-LIMIT это 12 000 строк на каждый запрос. Читаем по порядку
        # выдачи и останавливаемся, набрав `offset + limit` настоящих совпадений — страница та же, а
        # работа Python — на несколько десятков строк; а `route_fit` считаем один раз на «вид
        # маршрута» (начало, конец, остановки), не на каждую поездку.
        want = max(0, offset) + eff_limit
        page_ids: list = []
        verdicts: dict = {}
        light = session.execute(q.with_only_columns(
            Ride.id, Ride.from_city, Ride.to_city, Ride.waypoints,
            Ride.leg_free, Ride.seats_left, Ride.seats_free_max, Ride.terms_version, Ride.category))
        try:
            for row in light:
                if pilot is not None and not pilot.allows_route(row):
                    continue
                shape = (row.from_city, row.to_city, row.waypoints)
                fit = verdicts.get(shape)
                if fit is None:
                    fit = verdicts[shape] = stop_search.route_fit(
                        row, fv or None, tv or None, entry, from_stops=stops_from, to_stops=stops_to)
                if fit.ok:
                    # RS-02 А: место нужно на участке запроса; участок неоднозначен —
                    # общий отсев «хоть на одном» уже сделан в SQL.
                    sp = stop_search.matched_span(fit)
                    if sp is not None and ride_seats.free_on(row, (sp[0], sp[1]), sp[2]) < seats:
                        continue
                    if route_cond is not None:
                        fits[row.id] = fit
                    page_ids.append(row.id)
                    if len(page_ids) >= want:
                        break
        finally:
            light.close()
        page_ids = page_ids[max(0, offset):max(0, offset) + eff_limit]
        by_id = {r.id: r for r in session.exec(select(Ride).where(Ride.id.in_(page_ids))).all()} if page_ids else {}
        rides = [by_id[i] for i in page_ids if i in by_id]
    else:
        q = q.offset(max(0, offset)).limit(eff_limit)
        rides = session.exec(q).all()
    out = rides_out(rides, session)
    if fits:
        # Тот же договор предвыбора, что в «Ближайших» (`_matched`): координат человека в ленте нет, значит
        # место выбираем, только если «Откуда» названа и подходящее место ровно одно (приёмка PR #188, P3-2).
        # Где выйдет — по «Куда» человека (`_dropoff`).
        marks = {r.id: _matched(fits[r.id], None, by_query=bool(fv)) + _dropoff(fits[r.id], None, by_query=bool(fv))
                 for r in out}
        out = [r.model_copy(update={"matched_stop": marks[r.id][0], "matched_from_start": marks[r.id][1],
                                    "matched_dropoff_stop": marks[r.id][2], "matched_to_end": marks[r.id][3],
                                    # RS-02 А: свободно на участке своего запроса (неоднозначен — null)
                                    "seats_on_segment": _seats_on_segment(
                                        r, (marks[r.id][0], marks[r.id][1]),
                                        (marks[r.id][2], marks[r.id][3]), entry),
                                    # RS-02 Б: цена участка запроса в рублях (из ORM-рейса)
                                    "segment_price": _seg_price_for(
                                        by_id[r.id], (marks[r.id][0], marks[r.id][1]),
                                        (marks[r.id][2], marks[r.id][3]))})
               for r in out]
    public_out = public_rides_payload(out)
    if no_filter:
        cache_set_json(feed_key, [r.model_dump(mode="json") for r in public_out], 20)
    return visible_rides(public_out, user, session, crew_cards=crew_cards)


@lru_cache(maxsize=512)
def _route_distance_km(from_city: Optional[str], to_city: Optional[str]) -> Optional[float]:
    """Расстояние между городами маршрута по прямой (haversine), км. Координаты берём
    из геокодера (известные города БашРТ — бесплатно из справочника, иначе Яндекс). Нет координат
    хотя бы одного конца → None (не завышаем, честно «не знаем»).
    lru_cache: подсказка цены дёргается при вводе (debounce), одинаковый маршрут не геокодим повторно."""
    if not from_city or not to_city:
        return None
    f = geocode_city(from_city)
    t = geocode_city(to_city)
    if not f or not t:
        return None
    return round(haversine_km(f[0], f[1], t[0], t[1]), 1)


@router.get("/rides/price_hint")
def price_hint(
    from_city: Optional[str] = None,
    to_city: Optional[str] = None,
    stops: Optional[str] = Query(None, max_length=500),   # RS-02 Б: остановки через запятую (≤4)
    session: Session = Depends(get_session),
):
    """Ориентир цены по маршруту: средняя цена прошлых поездок (price>0) + честная оценка
    бензина на весь маршрут по километражу. Подсказка водителю, не навязываем.

    Поля distance_km / fuel_estimate_kop = null, если координаты городов неизвестны
    (без краша) — коэффициенты бензина в config, уточнит Александр."""
    q = select(Ride.price).where(Ride.price > 0)
    if from_city:
        cond = _city_match(Ride.from_city, session, from_city)
        if cond is not None:
            q = q.where(cond)
    if to_city:
        cond = _city_match(Ride.to_city, session, to_city)
        if cond is not None:
            q = q.where(cond)
    prices = [p for p in session.exec(q).all() if p and p > 0]

    # Бензин на весь маршрут: км × (расход/100) × цена_литра → ₽ → копейки.
    distance_km = _route_distance_km(from_city, to_city)
    fuel_estimate_kop = None
    if distance_km is not None:
        fuel_rub = distance_km * (settings.fuel_consumption_l_per_100km / 100.0) * settings.fuel_price_rub_per_liter
        fuel_estimate_kop = round(fuel_rub * 100)

    avg = round(sum(prices) / len(prices)) if prices else 0
    out = {
        "avg": avg,
        "count": len(prices),
        "distance_km": distance_km,
        "fuel_estimate_kop": fuel_estimate_kop,
    }
    # RS-02 Б: подсказка по остановкам для «Поделить по расстоянию» — расстояние от предыдущей
    # точки по своему справочнику сёл (не Яндекс — платно) и средняя цена прошлых поездок до неё.
    if stops and from_city:
        entry = settlements_snapshot(session)

        def _coords(name: str):
            rows = lookup(entry, name)
            return (rows[0].lat, rows[0].lng) if rows else None

        stop_legs = []
        prev_coords = _coords(from_city)
        for name in [s.strip() for s in stops.split(",") if s.strip()][:4]:
            coords = _coords(name)
            km = (round(haversine_km(prev_coords[0], prev_coords[1], coords[0], coords[1]), 1)
                  if prev_coords and coords else None)
            q = select(Ride.price).where(Ride.price > 0)
            cond_f = _city_match(Ride.from_city, session, from_city)
            cond_t = _city_match(Ride.to_city, session, name)
            if cond_f is not None:
                q = q.where(cond_f)
            if cond_t is not None:
                q = q.where(cond_t)
            stop_prices = [p for p in session.exec(q).all() if p and p > 0]
            stop_legs.append({
                "stop": name,
                "distance_km": km,
                "avg": round(sum(stop_prices) / len(stop_prices)) if stop_prices else 0,
                "count": len(stop_prices),
            })
            prev_coords = coords or prev_coords
        out["stops"] = stop_legs
    return out


# G7 «Диагностика: почему мало откликов» — мягкие ДОБРЫЕ подсказки водителю по его поездке.
# Не наказание и не «диагноз», а советы уровня доброго соседа. Читаем реальные сигналы
# (нет фото / нет проверки / цена выше средней по маршруту / нет деталей). Read-only.
_TIP_PRICE_MIN_SAMPLE = 3      # меньше поездок по маршруту — про цену молчим (данных мало, шумно)
_TIP_PRICE_OVER_RATIO = 1.15   # цена выше средней в 1.15× → мягко предложить снизить


def _route_avg_price(session: Session, from_city: str, to_city: str) -> dict:
    """Средняя цена поездок по маршруту (price>0) + размер выборки — для совета по цене (G7).
    Только живые/состоявшиеся поездки за 90 дней и не больше 500 свежих: отменённые и древние
    цены не должны тащить «среднюю», а contains-скан всей таблицы всех времён — не расти вечно."""
    q = select(Ride.price).where(
        Ride.price > 0,
        Ride.status.in_([RideStatus.active, RideStatus.done]),
        Ride.created_at > utcnow() - timedelta(days=90),
    )
    if from_city:
        cond = _city_match(Ride.from_city, session, from_city)
        if cond is not None:
            q = q.where(cond)
    if to_city:
        cond = _city_match(Ride.to_city, session, to_city)
        if cond is not None:
            q = q.where(cond)
    prices = [p for p in session.exec(q.order_by(Ride.id.desc()).limit(500)).all() if p and p > 0]
    return {"avg": round(sum(prices) / len(prices)) if prices else 0, "count": len(prices)}


@router.get("/rides/{ride_id}/tips")
def ride_tips(ride_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """G7: мягкая диагностика поездки для ВОДИТЕЛЯ — «как получить больше заявок».
    Только своя поездка (иначе 404 — чужие не раскрываем). Возвращает добрые советы по
    реальным сигналам; пусто (`all_good`) = «всё выглядит хорошо, заявки скоро появятся».
    Read-only (ничего не пишем), двуязычно. BA — черновики (docs/tasks.md на проверку)."""
    ride = session.get(Ride, ride_id)
    if not ride or ride.driver_id != user.id:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")

    tips: List[dict] = []
    if not (user.avatar_url or "").strip():
        tips.append({"code": "add_photo",
                     "ru": "Добавь фото профиля — попутчики охотнее едут с тем, кого видят",
                     "ba": "Профиль фотоһын өҫтә — юлдаштар үҙе күргән кеше менән теләберәк китә"})
    if not user.verified:
        tips.append({"code": "get_verified",
                     "ru": "Пройди проверку — бейдж «Проверен» повышает доверие и число заявок",
                     "ba": "Тикшереүҙе үт — «Тикшерелгән» билдәһе ышанысты һәм заявкаларҙы арттыра"})
    route = _route_avg_price(session, ride.from_city, ride.to_city)
    if (route["count"] >= _TIP_PRICE_MIN_SAMPLE and ride.price
            and route["avg"] and ride.price > route["avg"] * _TIP_PRICE_OVER_RATIO):
        tips.append({"code": "lower_price",
                     "ru": f"Твоя цена выше средней по маршруту (~{route['avg']} ₽). "
                           "Чуть ниже — и заявок станет больше",
                     "ba": f"Хаҡың был юл буйынса уртасанан юғарыраҡ (~{route['avg']} һ). "
                           "Бер аҙ түбәнерәк — заявкалар күберәк булыр"})
    if not (ride.comment or "").strip():
        tips.append({"code": "add_details",
                     "ru": "Добавь пару слов о поездке (где встреча, багаж) — так больше откликов",
                     "ba": "Сәфәр тураһында бер-ике һүҙ өҫтә (ҡайҙа осрашабыҙ, йөк) — шулай отклик күберәк"})

    return {
        "ride_id": ride.id,
        "tips": tips,
        "all_good": not tips,          # пусто → дружелюбная заглушка в UI, не пустой экран
        "route_avg_price": route["avg"],
        "route_sample": route["count"],
    }


# Условия пассажира из ленты «Ближайшие» (ключи — как в приложении) → условие на поездку.
# Незнакомый ключ пропускаем: новая версия приложения не должна ронять ленту старому серверу.
_RIDE_CONDITIONS = {
    "child": lambda: Ride.child_seat.is_(True),
    "pets": lambda: Ride.pets_allowed.is_(True),
    "baggage": lambda: Ride.baggage.is_(True),
    "ac": lambda: Ride.air_conditioner.is_(True),
    "nosmoke": lambda: Ride.smoking.is_(False),   # некурящий = поездки, где курить нельзя
    "quiet": lambda: Ride.quiet.is_(True),
}


_MAX_FILTER_CITIES = 12   # сколько городов в списке шторки «Откуда/Куда» (`/rides/cities`)
_MAX_QUERY_CITIES = 30    # сколько выбранных мест принимает фильтр: топ-12 + найденные поиском деревни


def _city_list(cities: Optional[str]) -> list[str]:
    """Места фильтра через запятую: не больше `_MAX_QUERY_CITIES`, каждое — не длиннее NAME_MAX."""
    return [c.strip()[:stop_search.NAME_MAX] for c in (cities or "").split(",") if c.strip()][:_MAX_QUERY_CITIES]


def _condition_keys(conditions: Optional[str]) -> set[str]:
    return {key.strip() for key in (conditions or "").split(",") if key.strip()}


def _with_passenger_conditions(q, session: Session, conditions: Optional[str]):
    """Сузить выборку ленты по условиям пассажира — теми же правилами, что бейджи на карточке.

    «Только проверенные» здесь нет: их режет `rides_near` последними, чтобы посчитать, сколько
    подходящих поездок он спрятал (`hidden_unverified`)."""
    keys = _condition_keys(conditions)
    for key in keys & _RIDE_CONDITIONS.keys():
        q = q.where(_RIDE_CONDITIONS[key]())
    if "women" in keys:
        # Как основная лента `/rides?women_only=1` (волны 168/219): только подтверждённая модератором
        # женщина за рулём. Сырую отметку «только женщины» не берём: подтверждение могли снять, а
        # отметка в базе осталась — карточка такую поездку уже не помечает (приёмка PR147).
        q = q.where(Ride.driver_id.in_(
            select(User.id).join(DriverProfile, DriverProfile.user_id == User.id)
            .where(User.gender == "female", DriverProfile.gender_verified.is_(True))))
    return q


def _names_variants(session: Session, names: list[str], entry: dict) -> list[str]:
    """Все написания всех выбранных мест (без повторов) — для SQL и `route_fit`."""
    out: list[str] = []
    for n in names:
        for v in stop_search.variants(session, n, entry):
            if v not in out:
                out.append(v)
    return out


def _fit_all(r, routes: list, entry: dict):
    """`route_fit` по каждому заданному фильтру; подходит, если подходит всем. Места посадки —
    общие для всех; «где садится» / «где выйдет» (`matched_*`) — из мест, точно названных запросом."""
    if not routes:
        return stop_search.route_fit(r, None, None, entry)
    fits = [stop_search.route_fit(r, fv or None, tv or None, entry, from_stops=sf, to_stops=st)
            for fv, tv, sf, st in routes]
    if not all(f.ok for f in fits):
        return stop_search.NO_FIT
    common = set(fits[0].pickups)
    for f in fits[1:]:
        common &= set(f.pickups)
    if not common:
        return stop_search.NO_FIT
    # «Где садится» — из ОБЩИХ мест посадки, а не из первого фильтра: у него вариантов могло быть
    # больше, чем осталось после остальных (P2-1, приёмка PR #188). Точным считаем место, которое точно
    # называет КАЖДЫЙ фильтр с «Откуда» («Куда» — так же); выбор и порядок — `make_fit`.
    named = [f for f, (fv, *_rest) in zip(fits, routes) if fv]
    to_named = [f for f, (_fv, tv, *_rest) in zip(fits, routes) if tv]
    froms = set(common).intersection(*(f.exact_pickups for f in named)) if named else set()
    tos = set(to_named[0].exact_drops).intersection(*(f.exact_drops for f in to_named[1:])) if to_named else set()
    return stop_search.make_fit(fits[0].stops, tuple(sorted(common)), tuple(sorted(froms)), tuple(sorted(tos)))


def _postgis_dialect(session: Session) -> bool:
    """База — PostgreSQL (префильтр PostGIS по радиусу). Отдельной функцией — тест подставляет."""
    return session.bind.dialect.name == "postgresql"


def _start_point(r, entry: dict):
    """«Начало» в публичной выдаче — ТОЛЬКО координаты начала маршрута или центр города из
    справочника; пин точки сбора — никогда (P2-4: это часто дом водителя)."""
    if r.from_lat is not None and r.from_lng is not None:
        return (r.from_lat, r.from_lng)
    c = CITY_COORDS.get(r.from_city)
    if c:
        return c
    cands = lookup(entry, r.from_city or "")
    return (cands[0].lat, cands[0].lng) if len(cands) == 1 else None


def _nearest_pickup(r, fit, lat: float, lng: float, entry: dict):
    """Расстояние от человека до ближайшего места посадки этой поездки и само место (-1 — начало,
    i — остановка): из позиций, где по его запросу можно сесть (`fit.pickups`), у которых есть
    координаты (начало — `_start_point`, остановка — справочник сёл).

    `distance_km` — честное: до ближайшего из тех, чьи координаты известны. А вот МЕСТО называем, только
    если координаты есть у ВСЕХ вариантов посадки (или вариант один): иначе «ближайшее» — лишь ближайшее
    из известных, а неизвестное могло быть ближе (приёмка PR #188, P3-3: «Сибай, Поворот на Юлук» без
    координат у остановки предвыбирал начало, потому что до остановки не посчитать)."""
    from ..ride_stops import stop_point
    best, best_pos, unknown = None, None, False
    for pos in fit.pickups:
        pt = _start_point(r, entry) if pos == -1 else stop_point(r, fit.stops[pos], entry)
        if pt is None:
            unknown = True
            continue
        lat2, lng2 = (pt[0], pt[1]) if pos == -1 else (pt.lat, pt.lng)
        d = haversine_km(lat, lng, lat2, lng2)
        if best is None or d < best:
            best, best_pos = d, pos
    return (round(best, 1) if best is not None else None), (None if unknown else best_pos)


def _matched(fit, pickup, *, by_query: bool):
    """`matched_stop` / `matched_from_start` для карточки — ТО место посадки, до которого посчитано
    расстояние (P2-1, приёмка PR #188). Расстояние до остановки при предвыбранном начале маршрута
    отправляло человека из Ургазы в Сибай (41 км) и считалось бы неявкой по правилам «начала».

    Один договор для `/rides` и `/rides/near`:
    * расстояние посчитано до ВСЕХ вариантов посадки (`pickup`) — то место, до которого оно меньше;
    * координат нет (или не у всех): выбираем, только если человек назвал «Откуда» и подходящее место
      ровно одно;
    * иначе — ничего не выбираем (null / false), человек сам скажет, где сядет."""
    if pickup is not None:
        return (fit.stops[pickup], False) if pickup >= 0 else (None, True)
    if by_query and len(fit.pickups) == 1:
        return fit.matched_stop, fit.matched_from_start
    return None, False


def _dropoff(fit, pickup, *, by_query: bool):
    """`matched_dropoff_stop` / `matched_to_end` — где человек выйдет по своему «Куда»: место, которое запрос
    называет точно (`fit.exact_drops`), ровно одно и строго после места посадки, КОТОРОЕ ВИДИТ ЧЕЛОВЕК
    (`_matched`: по расстоянию или по запросу); посадка не показана — после самой ранней. Иначе выход
    сверялся бы с посадкой, которой на карточке нет (приёмка сведения с Codex, 23.10.2026)."""
    shown = pickup
    if shown is None and by_query and len(fit.pickups) == 1 and (fit.matched_stop is not None or fit.matched_from_start):
        shown = fit.pickups[0]
    after = shown if shown is not None else min(fit.pickups)
    later = [p for p in fit.exact_drops if p > after]
    if len(later) != 1:
        return None, False
    return (None, True) if later[0] == len(fit.stops) else (fit.stops[later[0]], False)


def _marks_span(row, matched, dropoff, entry) -> Optional[tuple]:
    """То же по паре отметок `_matched`/`_dropoff` ((stop|None, flag)) строки выдачи."""
    stops = parse_stops(row, entry) if (_f_waypoints(row) or "") else []
    mstop, mstart = matched
    dstop, dend = dropoff
    if mstart:
        a = 0
    elif mstop is not None and mstop in stops:
        a = stops.index(mstop) + 1
    else:
        return None
    if dend:
        b = len(stops) + 1
    elif dstop is not None and dstop in stops:
        b = stops.index(dstop) + 1
    else:
        return None
    return a, max(a, b), len(stops) + 1


def _f_waypoints(obj):
    return getattr(obj, "waypoints", None) if not isinstance(obj, dict) else obj.get("waypoints")


def _seats_on_segment(item, matched, dropoff, entry) -> Optional[int]:
    """Свободно на участке СВОЕГО запроса для выдачи (RS-02 А): участок однозначен — min по его
    звеньям из показанного списка `seats_by_leg`; неоднозначен — null, клиент смотрит список."""
    sp = _marks_span(item, matched, dropoff, entry)
    if sp is None:
        return None
    a, b, n = sp
    if a >= b:
        return None
    legs = getattr(item, "seats_by_leg", None) or ride_seats.legs_free(item, n)
    return min(legs[a:b])


def _seg_price_for(orm_ride, matched, dropoff) -> int:
    """Цена участка запроса в рублях (RS-02 Б) из ORM-рейса (в нём stop_prices_json);
    конец не определён — считается как начало/конец маршрута, т.е. максимум честно."""
    mstop, mstart = matched
    dstop, dend = dropoff
    return ride_seats.segment_price(orm_ride, "" if mstart else mstop, "" if dend else dstop)


# Колонки, которые определяют маршрут поездки в «Ближайших»: по ним ответ (подходит ли, расстояние,
# место посадки) считается один раз на «вид маршрута». Идут в запросе сразу после id/driver_id/only_trusted.
_NEAR_SHAPE = (Ride.from_lat, Ride.from_lng, Ride.from_city, Ride.to_lat, Ride.to_lng, Ride.to_city,
               Ride.waypoints)
_NEAR_SHAPE_AT = 3


@router.get("/rides/near")
def rides_near(
    response: Response,
    from_city: Optional[str] = Query(None, max_length=stop_search.NAME_MAX),
    to_city: Optional[str] = Query(None, max_length=stop_search.NAME_MAX),
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    radius_km: Optional[float] = None,
    date: Optional[date_type] = None,   # F4: «когда едем» — только поездки этого дня (YYYY-MM-DD)
    seats: int = Query(1, ge=1, le=8),
    limit: Optional[int] = None,        # пагинация «показать ещё» (опц., None = все)
    offset: int = 0,
    conditions: Optional[str] = None,   # условия пассажира через запятую: child,pets,baggage,ac,nosmoke,quiet,women
    from_cities: Optional[str] = None,  # фильтр «Откуда»: несколько городов через запятую (любой из них)
    to_cities: Optional[str] = None,    # фильтр «Куда»: так же
    verified_only: bool = False,        # только проверенные водители
    user: Optional[User] = Depends(current_user_optional),   # есть токен → прячем заблокированных
    session: Session = Depends(get_session),
):
    """Ближайшие поездки по маршруту клиента, отсортированы по времени выезда (ранняя — первой).
    Если переданы координаты клиента (lat/lng) — добавляем дистанцию до точки выезда и (опц.) фильтр по радиусу.
    Сценарий: водитель отменил/сломался → клиент видит ближайшую по времени машину на своём маршруте и уезжает."""
    response.headers["Cache-Control"] = "private, no-store"
    # Уже уехавшие (выезд раньше чем RIDE_PAST_GRACE_HOURS назад) — как в общей ленте `/rides`: ночная
    # уборка закрывает их не сразу, а бронь на них всё равно получит «поездка уже уехала» (сквозной
    # проход волны 1, 16.10.2026).
    q = select(Ride).where(Ride.status == RideStatus.active, ride_seats.any_free_sql(),
                           Ride.depart_at >= utcnow() - timedelta(hours=RIDE_PAST_GRACE_HOURS))
    if not settings.rideshare_enabled:
        q = q.where(Ride.category.in_(delivery_categories_when_open()))
    # «Откуда»/«Куда» — место из поиска (`from_city`/`to_city`) и места из шторок (`from_cities`/
    # `to_cities`, «любое из»); заданы оба — поездка должна подойти обоим, как раньше. И по остановкам
    # (18.10.2026): в SQL широкое условие «столбец ИЛИ остановки» (без попарных LIKE), точный порядок
    # и допустимые остановки — `route_fit` ниже, до счёта `count` и разбивки на порции.
    entry = stop_search.request_snapshot(settlements_snapshot(session))
    routes = []   # [(fv, tv, stops_from, stops_to)] — каждое должно подойти
    for froms, tos in ((_city_list(from_city), _city_list(to_city)),
                       (_city_list(from_cities), _city_list(to_cities))):
        if not froms and not tos:
            continue
        fv, tv = _names_variants(session, froms, entry), _names_variants(session, tos, entry)
        st_f = bool(froms) and all(stop_search.stop_searchable(n, entry) for n in froms)
        st_t = bool(tos) and all(stop_search.stop_searchable(n, entry) for n in tos)
        cond = _route_condition(fv, tv, st_f, st_t, pairs=False)
        if cond is not None:
            q = q.where(cond)
            routes.append((fv, tv, st_f, st_t))
    bounds = _date_bounds(date)
    if bounds:
        q = q.where(Ride.depart_at >= bounds[0], Ride.depart_at < bounds[1])
    # Условия пассажира — ДО счёта `count` и разбивки на порции (DESIGN023, приёмка волны 1):
    # раньше их применял телефон к уже полученной порции, и подходящая поездка двенадцатой
    # в списке превращалась в «поездок нет», а «Показать ещё» при условии пряталась.
    q = _with_passenger_conditions(q, session, conditions)
    # PostGIS-префильтр по радиусу (только postgres + есть координаты): индекс GiST → быстро на больших
    # объёмах. Фолбэк (sqlite/без PostGIS/ошибка) — Python-haversine ниже даёт тот же результат.
    if lat is not None and lng is not None and radius_km is not None and _postgis_dialect(session):
        try:
            # NULL-координатные поездки НЕ выкидываем (старые/негеокоженные) — их
            # отфильтрует Python-haversine по CITY_COORDS ниже. ST_DWithin (с GiST-индексом)
            # отсекает далёкие среди геокоженных.
            # Поездки с остановками не выкидываем: ближе может оказаться остановка (18.10.2026) —
            # расстояние до неё посчитает Python ниже.
            ids = [row[0] for row in session.execute(text(
                "SELECT id FROM ride WHERE status = 'active' AND (from_lat IS NULL OR waypoints <> '' OR "
                "ST_DWithin(ST_MakePoint(from_lng, from_lat)::geography, "
                "ST_MakePoint(:lng, :lat)::geography, :r))"
            ), {"lng": lng, "lat": lat, "r": radius_km * 1000.0}).all()]
            q = q.where(Ride.id.in_(ids)) if ids else q.where(Ride.id.is_(None))
        except Exception as e:  # noqa: BLE001 — нет PostGIS/ошибка → Python-фолбэк
            session.rollback()  # снять aborted-транзакцию, иначе следующий запрос упадёт InFailedSqlTransaction
            # Только вид ошибки: в её тексте — SQL с координатами человека (`:lat`, `:lng`), а логи
            # координат не держат (§8).
            log.warning(f"[GEO] PostGIS prefilter skipped: {type(e).__name__}")
    # Перф (2026-07): фазу «дистанция + фильтры + счёт total» гоним по ЛЁГКИМ колонкам
    # (id/driver_id/only_trusted/координаты), а не по полным ORM-объектам: без from_city
    # запрос матчит ВСЕ активные (12k+), и гидрация полных моделей стоила ~350мс/запрос.
    # Полные строки и тяжёлая сериализация (drivers_bundle + RideOut) — только для страницы.
    # session.execute (не .exec): sqlmodel-select(Ride) — SelectOfScalar, его exec()
    # схлопнул бы Row до первой колонки; execute отдаёт полные Row с атрибутами.
    # `driver_ok` — проверен ли водитель: тем же подзапросом, каким раньше резал WHERE, но колонкой,
    # чтобы спрятанные поездки можно было посчитать без второго запроса.
    penalties = rideshare_feed_rank.snapshot(session, utcnow())
    light_rows = session.execute(
        q.with_only_columns(Ride.id, Ride.driver_id, Ride.only_trusted, *_NEAR_SHAPE,
                            Ride.driver_id.in_(select(User.id).where(User.verified.is_(True))).label("driver_ok"),
                            # RS-02 А: снимок мест — фильтр по участку ниже (хвост, индексы формы не сдвигаем)
                            Ride.leg_free, Ride.seats_left, Ride.seats_free_max, Ride.terms_version, Ride.category)
        .order_by(*rideshare_feed_rank.passenger_order(boost_then_depart_order(), *penalties))
    ).all()
    kept: list = []
    dist_by_id: dict = {}
    matched_by_id: dict = {}
    dropoff_by_id: dict = {}
    free_by_id: dict[int, int] = {}
    by_query = any(fv for fv, *_ in routes)
    # Ответ по поездке зависит только от её маршрута (запрос и точка человека на весь вызов одни):
    # считаем один раз на «вид маршрута», а не на каждую из 12 000 строк (P2-2, приёмка PR #188 —
    # без этого `route_fit` с разбором остановок давал ~6× к времени «Ближайших»).
    shape_memo: dict = {}
    pilot = rideshare_pilot_route.active_policy(entry)
    crew_cards = market_crew_cards(
        session, user.id if user is not None else None, women_only="women" in _condition_keys(conditions),
    )
    for r in light_rows:
        if r.id in crew_cards and crew_cards[r.id] is None:
            continue
        if pilot is not None and not pilot.allows_route(r):
            continue
        shape = r[_NEAR_SHAPE_AT:_NEAR_SHAPE_AT + len(_NEAR_SHAPE)]   # срез строки, не 7 обращений по имени
        verdict = shape_memo.get(shape)
        if verdict is None:
            fit = _fit_all(r, routes, entry)
            if not fit.ok:
                verdict = (False, None, None, None)   # совпало подстрокой, а маршрут не тот (порядок, недопустимая остановка)
            else:
                dist, pickup = None, None
                if lat is not None and lng is not None:
                    dist, pickup = _nearest_pickup(r, fit, lat, lng, entry)
                verdict = (True, dist, _matched(fit, pickup, by_query=by_query), _dropoff(fit, pickup, by_query=by_query))
            shape_memo[shape] = verdict
        ok, dist, matched, dropoff = verdict
        if not ok:
            continue
        # RS-02 А: место нужно на участке запроса; участок неоднозначен — «хоть на одном» уже в SQL.
        sp = _marks_span(r, matched, dropoff, entry)
        free = ride_seats.free_on(r, (sp[0], sp[1]), sp[2]) if sp is not None else None
        if free is not None and free < 1:
            continue
        if radius_km is not None and dist is not None and dist > radius_km:
            continue
        dist_by_id[r[0]] = dist
        matched_by_id[r[0]] = matched
        dropoff_by_id[r[0]] = dropoff
        if seats > 1:
            free_by_id[r.id] = free if free is not None else ride_seats.max_free(r)
        kept.append(r)
    # Прячем до подсчёта total/пагинации: заблокированных, водителей на паузе (бронь им всё
    # равно не подтвердить) и «только для своих» (видит лишь L3). Связку с клиникой снимаем
    # ниже, после сборки dict-ов — поэтому тут отдельные фильтры, а не visible_rides целиком.
    kept = hide_trusted_only(hide_suspended(hide_blocked(kept, user, session), user, session), user, session)
    # «Только проверенные» (17.10.2026 у пассажира включены по умолчанию) — последними, после всех
    # остальных фильтров: тогда `hidden_unverified` — ровно те поездки ЭТОГО поиска, которые спрятал
    # только этот фильтр. Пустая лента скажет «Есть N поездок непроверенных водителей — показать?»,
    # а не голое «поездок нет». Старое приложение лишнее поле просто не читает.
    hidden_unverified: Optional[int] = None
    if verified_only:
        hidden_unverified = sum(
            not r.driver_ok and (seats == 1 or free_by_id[r.id] >= seats) for r in kept
        )
        kept = [r for r in kept if r.driver_ok]
    seat_summary: dict = {}
    if seats > 1:
        short = [free_by_id[r.id] for r in kept if 0 < free_by_id[r.id] < seats]
        most = max(short, default=None)
        seat_summary = {
            "hidden_by_seats": len(short),
            "max_free_seats": most,
            "count_at_max_free": short.count(most) if most is not None else 0,
        }
        kept = [r for r in kept if free_by_id[r.id] >= seats]
    total = len(kept)
    eff_limit = min(max(1, limit), 200) if limit is not None else DEFAULT_FEED_LIMIT
    page_ids = [r.id for r in kept[max(0, offset):max(0, offset) + eff_limit]]
    by_id = (
        {r.id: r for r in session.exec(select(Ride).where(Ride.id.in_(page_ids))).all()}
        if page_ids else {}
    )
    page = [by_id[i] for i in page_ids if i in by_id]   # порядок страницы сохраняем
    items = []
    for r, item in zip(page, rides_out(page, session)):
        out = public_ride_payload(item.model_copy(update=crew_cards.get(r.id) or {})).model_dump()
        out["distance_km"] = dist_by_id.get(r.id)
        out["matched_stop"], out["matched_from_start"] = matched_by_id.get(r.id, (None, False))
        out["matched_dropoff_stop"], out["matched_to_end"] = dropoff_by_id.get(r.id, (None, False))
        # RS-02 А: свободно на участке СВОЕГО запроса (неоднозначен — null, смотри seats_by_leg)
        out["seats_on_segment"] = _seats_on_segment(
            r, matched_by_id.get(r.id, (None, False)), dropoff_by_id.get(r.id, (None, False)), entry)
        # RS-02 Б: цена участка запроса в рублях (из ORM-рейса)
        out["segment_price"] = _seg_price_for(
            r, matched_by_id.get(r.id, (None, False)), dropoff_by_id.get(r.id, (None, False)))
        items.append(out)
    # Связку с клиникой прячем ЗДЕСЬ, а не выше вместе с соседними фильтрами: там в руках
    # ORM-объекты `Ride`, страница потом перечитывается из базы заново — правка на них
    # бесследно терялась. Поймано пробой: лента уже молчала, а «рядом» всё ещё отдавало
    # `partner_id` анониму (аудит 2026-08-08, волна 22).
    items = hide_health_hint(items, user)
    out: dict = {"count": total, "items": items, **seat_summary}   # count = всего (есть ли «ещё»)
    if hidden_unverified is not None:
        out["hidden_unverified"] = hidden_unverified   # только при verified_only: без фильтра прятать нечего
    return out


@router.get("/driver/rides", response_model=List[DriverRideOut])
def my_driver_rides(
    response: Response,
    status: Optional[str] = None,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Поездки водителя. По умолчанию — активные (для Boost, поведение как раньше).
    `status`: active (по умолч.) / done / cancelled / all — для раздела «Архив» в кабинете.
    Архив (done/cancelled/all) сортируем по времени выезда ↓ (свежие сверху); активные —
    как раньше (сначала поднятые, потом по времени выезда)."""
    response.headers["Cache-Control"] = "no-store"
    status = (status or "").strip().lower()
    q = select(Ride).where(Ride.driver_id == user.id)
    if status == "all":
        q = q.order_by(Ride.depart_at.desc())
    elif status == "done":
        q = q.where(Ride.status == RideStatus.done).order_by(Ride.depart_at.desc())
    elif status == "cancelled":
        q = q.where(Ride.status == RideStatus.cancelled).order_by(Ride.depart_at.desc())
    else:   # "" | "active" — прежнее поведение (не ломаем существующий вызов Boost)
        q = q.where(Ride.status == RideStatus.active).order_by(*boost_then_depart_order())
    rides = list(session.exec(q))
    now = utcnow()
    groups = ride_series.published_groups(session, user.id, [
        ride.id for ride in rides
        if ride.status == RideStatus.active and ride.actual_departed_at is None and ride.depart_at > now
    ])
    return _driver_rides_out(session, user.id, rides, set(groups), now)


@router.get("/driver/rides/{ride_id}/series", response_model=list[DriverRideOut])
def my_driver_series_dates(
    ride_id: int,
    response: Response,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Действующие будущие рейсы той же серии, доступные только владельцу."""
    response.headers["Cache-Control"] = "no-store"
    ride = session.exec(select(Ride.id).where(Ride.id == ride_id, Ride.driver_id == user.id)).first()
    if ride is None:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    group = ride_series.published_groups(session, user.id, [ride_id]).get(ride_id)
    if group is None:
        return []
    now = utcnow()
    rides = ride_series.future_rides(session, user.id, group, now)
    return _driver_rides_out(session, user.id, rides, {ride.id for ride in rides}, now)


def _driver_rides_out(
    session: Session, user_id: int, rides: list[Ride], series_ids: set[int], now: datetime,
) -> list[DriverRideOut]:
    if not rides:
        return []
    crews = private_crew_cards(session, [ride.id for ride in rides])
    out = apply_crew_cards(rides_out(rides, session), crews)
    # Ручная заявка блокирует правку времени, хотя сама не занимает места.
    booked_rows = session.exec(
        select(Booking.ride_id, func.sum(case((ride_seats.held_seat_condition(), Booking.seats), else_=0)))
        .where(
            Booking.ride_id.in_([r.id for r in rides]),
            Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard)),
        )
        .group_by(Booking.ride_id)
    ).all()
    booked = {ride_id: int(total or 0) for ride_id, total in booked_rows}
    can_close = {ride.id for ride in rides if ride.detour_requests_closed_at is None
                 and rideshare_detour.close_requests_refusal(ride) is None}
    if can_close and account_paused(session, user_id, refresh=False):
        can_close.clear()
    return [
        DriverRideOut.model_validate(r.model_dump() | {
            "series_managed": r.id in series_ids,
            "has_bookings": r.id in booked,
            "seats_booked": booked.get(r.id, 0),
            "can_edit_stop_timetable": r.status == RideStatus.active and not r.has_departed and r.id not in booked,
            "can_edit_stops": ride_stop_edit.driver_capability(ride, r.id in booked),
            "can_price_new_bookings_only": _can_price_new_bookings_only(ride),
            "can_reschedule": r.id not in crews and ride_reschedule.can_propose(ride),
            "seat_review": ride_seat_review.for_driver(ride, now),
            "can_close_detour_requests": r.id in can_close,
            "detour_requests_closed_at": (ride.detour_requests_closed_at.replace(tzinfo=timezone.utc)
                                          if ride.detour_requests_closed_at is not None else None),
        })
        for ride, r in zip(rides, out, strict=True)
    ]


def _ride_owned(session: Session, ride_id: int, user: User) -> Ride:
    """Поездка под row-lock + проверка владения (или админ — помощь по звонку, как везде)."""
    ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update()).first()
    if not ride:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if ride.driver_id != user.id and user.role != UserRole.admin:
        raise herr(403, "Это не твоя поездка", "Был һинең сәфәрең түгел")
    return ride


def _live_bookings(session: Session, ride_id: int) -> list:
    """Живые брони поездки (не отменённые и не завершённые)."""
    return session.exec(select(Booking).where(
        Booking.ride_id == ride_id,
        Booking.status.notin_((BookingStatus.cancelled, BookingStatus.done)),  # type: ignore[attr-defined]
    ).with_for_update().execution_options(populate_existing=True)).all()


class RideSeatReviewIn(BaseModel):
    terms_version: int = Field(ge=0)


@router.post("/rides/{ride_id}/seat-review", response_model=RideSeatReviewOut)
def confirm_ride_seat_review(
    ride_id: int, body: RideSeatReviewIn, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    ride = _ride_owned(session, ride_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Подтвердить места может только водитель рейса.",
                   "Урындарҙы ошо рейстың йөрөтөүсеһе генә раҫлай ала.")
    return ride_seat_review.confirm(session, ride, body.terms_version)


@router.post("/rides/{ride_id}/close-boarding", response_model=RideOut)
def close_ride_boarding(
    ride_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    ride = _ride_owned(session, ride_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Закрыть посадку может только водитель рейса.",
                   "Ултыртыуҙы ошо рейстың йөрөтөүсеһе генә яба ала.")
    if not ride.boarding_closed:
        if ride.category == RideCategory.parcel:
            raise herr(409, "Действие доступно для пассажирских рейсов.",
                       "Был ғәмәл юлсылар рейсы өсөн мөмкин.")
        changed = session.execute(
            update(Ride).where(Ride.id == ride_id, Ride.status == RideStatus.active,
                                  Ride.actual_departed_at.is_(None), Ride.boarding_closed.is_(False))
            .values(boarding_closed=True)
            .execution_options(synchronize_session=False)
        ).rowcount
        session.refresh(ride)
        if not ride.boarding_closed:
            raise herr(409, "Рейс уже закрыт.", "Рейс ябылған инде.")
        if changed:
            session.commit()
            notify_map_changed()
    return ride_out(ride, session)


class DetourRequestsClosedOut(BaseModel):
    id: int
    detour_requests_closed_at: datetime


@router.post("/rides/{ride_id}/close-detour-requests", response_model=DetourRequestsClosedOut)
def close_detour_requests(
    ride_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    """The owner permanently closes new detour requests for this ride."""
    ensure_active(session, user.id)
    ride_reschedule.lock_sqlite_ride(session, ride_id)
    ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    if ride is None:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if ride.driver_id != user.id:
        raise herr(403, "Это не твоя поездка", "Был һинең сәфәрең түгел")
    closed_at = ride.detour_requests_closed_at
    if closed_at is None:
        refusal = rideshare_detour.close_requests_refusal(ride)
        if refusal is not None:
            status, ru, ba, code = refusal
            raise herr(status, ru, ba, code=code)
        closed_at = ride.detour_requests_closed_at = utcnow()
        session.add(ride)
        session.commit()
    return DetourRequestsClosedOut(id=ride_id, detour_requests_closed_at=closed_at.replace(tzinfo=timezone.utc))


@router.post("/rides/{ride_id}/depart", response_model=RideDepartureOut)
def record_ride_departure(
    ride_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
):
    """Фактический выезд всего рейса отмечает водитель. Повтор возвращает исходное время."""
    ensure_active(session, user.id)
    ride_reschedule.lock_sqlite_ride(session, ride_id)
    ride = session.exec(select(Ride).where(Ride.id == ride_id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    if ride is None:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if ride.driver_id != user.id:
        raise herr(403, "Отметить выезд может только водитель рейса.",
                   "Юлға сығыуҙы ошо рейстың водителе генә билдәләй ала.")
    if ride.actual_departed_at is None:
        if not ride_booking_policy.uses_v52_policy(ride):
            raise herr(409, "Отметка выезда пока недоступна.", "Юлға сығыуҙы билдәләү әлегә мөмкин түгел.",
                       code="ride_departure_unavailable")
        departed_at, pending = ride_departure.prepare_departure_under_ride_lock(
            session, ride, clock=utcnow, config=settings,
        )
        changed = session.execute(
            update(Ride).where(
                Ride.id == ride_id, Ride.status == RideStatus.active, Ride.actual_departed_at.is_(None),
            ).values(actual_departed_at=departed_at).execution_options(synchronize_session=False)
        ).rowcount
        session.refresh(ride)
        if ride.actual_departed_at is None:
            raise herr(409, "Поездка уже закрыта.", "Сәфәр ябылған инде.", code="ride_departure_closed")
        if changed:
            notices = ride_booking_expiry.close_pending_at_departure(session, ride, ride.actual_departed_at, pending)
            session.commit()
            notify_map_changed()
            for note in notices:
                send_recorded_notification(session, note)
    return RideDepartureOut(id=ride_id, actual_departed_at=ride.actual_departed_at)


@router.post("/rides/{ride_id}/commands/v1/cancel", response_model=RideOut,
             dependencies=[Depends(idempotency.require_wire_command_without_body)])
@router.post("/rides/{ride_id}/cancel", response_model=RideOut)
def cancel_ride(ride_id: int, background: BackgroundTasks, user: User = Depends(current_user),
                 session: Session = Depends(get_session), idempotency_key: idempotency.IdempotencyKey = None):
    if idempotency_key is None:
        return _cancel_ride(ride_id, background, user, session)
    command = idempotency.Command.from_body(idempotency_key, idempotency.Scope.RIDE_CANCEL, ride_id)
    return idempotency.execute(session, user.id, command, lambda: _cancel_ride(
        ride_id, background, user, session, keyed=True,
    ))


class EmergencyRideCancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cause: rideshare_detour.EmergencyCause


@router.post("/rides/{ride_id}/commands/v1/emergency-cancel", response_model=RideOut)
def emergency_cancel_ride(
    ride_id: int, background: BackgroundTasks, body: EmergencyRideCancelIn,
    keyed: idempotency.CommandInput = Depends(idempotency.require_wire_command),
    user: User = Depends(current_user), session: Session = Depends(get_session),
):
    command = keyed.command(idempotency.Scope.RIDE_CANCEL, ride_id, body)
    return idempotency.execute(session, user.id, command, lambda: _cancel_ride(
        ride_id, background, user, session, keyed=True, emergency=body.cause,
    ))


def _ride_terminal_result(session: Session, ride: Ride, keyed: bool):
    if keyed:
        return idempotency.Applied(ride.id, ride.created_at, idempotency.ride_command_dto(session, ride))
    return public_ride_payload(ride_out(ride, session), full=True)


def _cancel_ride(ride_id: int, background: BackgroundTasks, user: User, session: Session, *,
                 keyed: bool = False, emergency: rideshare_detour.EmergencyCause | None = None):
    """Водитель снимает поездку (сломался/передумал). Каскад: все живые брони → cancelled,
    каждому пассажиру push «Поездка отменена» (он увидит альтернативы в /rides/near).
    Идемпотентно: повторная отмена — no-op. Завершённую отменить нельзя."""
    ride_reschedule.lock_sqlite_ride(session, ride_id)
    ride = _ride_owned(session, ride_id, user)
    is_driver = ride.driver_id == user.id
    if emergency is not None:
        rideshare_detour.require_emergency_driver(is_driver)
    if ride.status == RideStatus.cancelled:
        return _ride_terminal_result(session, ride, keyed)
    if ride.status == RideStatus.done:
        raise herr(400, "Поездка уже завершена", "Сәфәр инде тамамланған",
                   code="ride_already_completed" if keyed else None)
    # Замки Ride → Booking (порядок V4, как у отмены брони): поездку уже держит `_ride_owned` (и
    # читает её первой в этой сессии — поля свежие), брони берём под замок и перечитываем. Без
    # этого «Сел» водителя в ту же секунду расходился с отменой: бронь в памяти «подтверждена», а в
    # базе уже «в пути» — и пассажиру, близким и странице слежения ушли бы разные правды
    # (проверка безопасности 23.10.2026).
    affected = _live_bookings(session, ride_id)
    for booking in affected:
        ride_control_call.require_no_review(booking)
    protected = is_driver and any(rideshare_detour.protected_after_departure(booking, ride) for booking in affected)
    emergency_reason = rideshare_detour.cancellation_reason(protected, emergency)
    ride.status = RideStatus.cancelled
    session.add(ride)
    now = utcnow()
    replace_on_series_day = (
        settings.rideshare_replacement_enabled and ride.actual_departed_at is None
        and any(booking.status == BookingStatus.confirmed for booking in affected)
        and bool(ride_series.published_groups(session, ride.driver_id, [ride.id]))
    )
    # Оплаченное поднятие не сгорает вместе с поездкой: остаток переезжает водителю
    # и сам ляжет на его следующую поездку.
    #
    # Именно ВОДИТЕЛЮ поездки, а не тому, кто снимает (решение Александра 24.10.2026, «да» на деньги):
    # дежурный снимает поездку по звонку — раньше остаток уезжал на счёт дежурного (`user`).
    # Строку водителя берём под замок и перечитываем — порядок Ride → Booking → User; мягкий замок
    # (FOR NO KEY UPDATE), как у денег водителя (`debt.py`): не спорит со вставками строк, которые ссылаются
    # на этого человека. Берём, только если переносить есть что: без поднятия строку водителя не трогаем.
    if ride.boosted_until and ride.boosted_until > now:
        ride_driver = session.exec(select(User).where(User.id == ride.driver_id).with_for_update(key_share=True)
                                   .execution_options(populate_existing=True)).first()
        if ride_driver is not None and stash_boost_credit(ride_driver, ride, now):
            session.add(ride_driver)
    disruption_notice = None
    for b in affected:
        if disruption_notice is None and is_driver and emergency_reason is None:
            disruption_notice = rideshare_disruption.record(session, b, ride, now)
        b.replacement_snapshot_json = rideshare_replacement.capture(b, ride, now, same_day_only=replace_on_series_day)
        for field, value in meeting_points.clear_proposal_on_transition(b).items():
            setattr(b, field, value)
        b.status = BookingStatus.cancelled
        # КТО отменил — обязательно. Без этой пометки «Надёжность» водителя не знала о его
        # сорванных рейсах вовсе: формула считает поздние отмены по `cancelled_by`, а здесь
        # поле оставалось пустым. Проверено запросом: водитель трижды снял поездку за 20 минут
        # до выезда — Надёжность 100, а пассажирка за одну позднюю отмену получила 0
        # (аудит 2026-08-08, волна 17). Человек, оставшийся на дороге, страдал дважды.
        #
        # Ранняя отмена по-прежнему без последствий: `is_late_cancel` смотрит на срок до выезда,
        # так что отмена за сутки Надёжность не тронет — наказывается не отказ, а внезапность.
        b.cancelled_at = now
        b.cancelled_by = user.id
        b.cancel_reason = emergency_reason or "not_going"
        session.add(b)
    def notify():
        if disruption_notice is not None:
            send_recorded_notification(session, disruption_notice)
        _notify_ride_cancelled(session, ride, affected, background)

    if keyed:
        session.flush()
        return idempotency.Applied(ride.id, ride.created_at, idempotency.ride_command_dto(session, ride), notify)
    session.commit()
    notify()
    return _ride_terminal_result(session, ride, keyed)


def _notify_ride_cancelled(session: Session, ride: Ride, affected: list[Booking], background: BackgroundTasks) -> None:
    for b in affected:
        trip_wake.poke(b.id)             # каналы координат этих броней закрываются сразу
    session.refresh(ride)
    notify_map_changed()                 # пин уходит с карты live
    # Уведомления — ПОСЛЕ commit (сбой FCM не откатит отмену).
    #
    # Через push_notification, а не send_push: кроме пуша это оставляет запись в Центре
    # уведомлений. Пуш до человека может не дойти — телефон выключен, нет сети, уведомления
    # отключены, дешёвый телефон прибил приложение ради батареи. Тогда без записи он узнаёт
    # об отмене, только выйдя к дороге. Бронь и подтверждение след оставляли, а отмена —
    # самое важное сообщение в приложении — нет (аудит 2026-08-06).
    #
    # И на двух языках: раньше текст был только русский.
    route = f"{ride.from_city} → {ride.to_city}"
    for b in affected:
        # Пассажир уже в машине (решение 23.10.2026): не «посмотри другие поездки», а путь к помощи;
        # близким, с кем он поделился поездкой, — SMS «отменили в пути».
        if cancelled_in_transit(b):
            notify_cancelled_in_transit(session, b, ride, background)
            continue
        ru = f"{route}: водитель отменил. Посмотри другие поездки рядом."
        ba = f"{route}: водитель кире алды. Яҡындағы башҡа сәфәрҙәрҙе ҡара."
        if b.replacement_snapshot_json:
            ru = f"{route}: поездка отменена. Открой бронь, чтобы посмотреть варианты и связаться с поддержкой."
            ba = f"{route}: сәфәр кире алынды. Варианттарҙы ҡарарға һәм ярҙам хеҙмәтенә яҙырға бронде ас."
        elif b.cancel_reason in DETOUR_EMERGENCY_TEXT and b.confirmed_at is not None:
            reason_ru, reason_ba = DETOUR_EMERGENCY_TEXT[b.cancel_reason]
            ru = f"{route}. {reason_ru} Если нужна помощь, открой бронь."
            ba = f"{route}. {reason_ba} Ярҙәм кәрәк булһа, бронде ас."
        push_notification(
            session, b.passenger_id, "booking",
            "Поездка отменена", "Сәфәр кире алынды",
            ru, ba,
            ref_kind="booking", ref_id=b.id,
        )


@router.post("/rides/{ride_id}/commands/v1/complete", response_model=RideOut,
             dependencies=[Depends(idempotency.require_wire_command_without_body)])
@router.post("/rides/{ride_id}/complete", response_model=RideOut)
def complete_ride(ride_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
                  idempotency_key: idempotency.IdempotencyKey = None):
    if idempotency_key is None:
        return _complete_ride(ride_id, user, session)
    command = idempotency.Command.from_body(idempotency_key, idempotency.Scope.RIDE_COMPLETE, ride_id)
    return idempotency.execute(session, user.id, command, lambda: _complete_ride(ride_id, user, session, keyed=True))


def _complete_ride(ride_id: int, user: User, session: Session, *, keyed: bool = False):
    """Водитель завершает рейс целиком: поездка → done, подтверждённые/в-пути брони → done,
    ожидающие (pending) → cancelled (рейс кончился — «висящих» заявок не оставляем).
    Идемпотентно: повторное завершение — no-op."""
    ride_reschedule.lock_sqlite_ride(session, ride_id)
    ride = _ride_owned(session, ride_id, user)
    if ride.status == RideStatus.done:
        return _ride_terminal_result(session, ride, keyed)
    if ride.status == RideStatus.cancelled:
        raise herr(400, "Поездка отменена — завершать нечего", "Сәфәр кире алынған — тамамлар нәмә юҡ",
                   code="ride_cancelled" if keyed else None)
    # Третья дверь к «поездка состоялась» (независимая проверка аудита 2026-08-07). Планку
    # «завершить можно только начавшуюся» поставили на брони — водительскую (`bookings.py`)
    # и пассажирскую из семейного контроля (`family.py`), — а вот эта ручка закрывает СРАЗУ
    # ВСЕ брони рейса и на время не смотрела вовсе. Цикл «опубликовал на 2030 год →
    # забронировал вторым аккаунтом → подтвердил → завершил рейс» из пяти запросов рисовал
    # поездку в публичной карточке водителя и открывал оценку. Карточку отдают без входа:
    # человек видит «5 поездок, рейтинг 5.0» у того, кто не проехал ни метра.
    if ride.depart_at and utcnow() < ride.depart_at - DONE_EARLY_GRACE:
        raise herr(409, "Поездка ещё не началась — завершить можно после времени выезда",
                   "Сәфәр әле башланмаған — сығыу ваҡытынан һуң тамамлап була",
                   code="trip_not_started" if keyed else None)
    all_live = _live_bookings(session, ride_id)
    # Продолжение подтверждено отдельно. Спор остаётся у поддержки, без завершения и уведомления о поездке.
    affected = [b for b in all_live if not (
        b.control_call_review_pending and (b.control_call_review_continued or b.status == BookingStatus.onboard)
    )]
    if user.id == ride.driver_id:
        for booking in affected:
            if not rideshare_detour_cases.can_review_at_completion(booking, ride):
                rideshare_detour.require_completion(booking)
    now = utcnow()
    schedule_notices = ride_reschedule.expire_bookings(session, ride, affected, now)
    for booking in affected:
        ride_reschedule.require_answer(booking)
        ride_control_call.require_resolved(booking)
    ride.status = RideStatus.done
    session.add(ride)
    completed: list[Booking] = []
    dropped: list[Booking] = []      # брони, которые водитель так и не подтвердил
    case_notices = []
    for b in affected:
        if b.status == BookingStatus.cancelled:
            continue
        for field, value in meeting_points.clear_proposal_on_transition(b).items():
            setattr(b, field, value)
        if b.status == BookingStatus.pending:
            # Человек забронировал, ждал ответа — а рейс уехал без него. Раньше такая бронь
            # гасилась МОЛЧА: ни причины, ни времени, ни уведомления. Пассажир продолжал ждать
            # подтверждения, которого уже не будет (аудит 2026-08-08, волна 18).
            b.status = BookingStatus.cancelled
            b.cancelled_at = now
            b.cancel_reason = "driver_no_response"
            # Авторство ставим, только если у водителя реально было время заметить бронь.
            # Бронь за пять минут до выезда — не его вина; бронь, висевшая полчаса и дольше,
            # уже его ответственность, и Надёжность обязана это видеть (см. reliability_for).
            if b.created_at and ride.depart_at and b.created_at <= ride.depart_at - _CONFIRM_GRACE:
                b.cancelled_by = ride.driver_id
            dropped.append(b)
        else:
            b.status = BookingStatus.done
            b.boarding_vehicle = None
            b.done_at = now   # от неё — окно «Сообщить о проблеме» пассажира (bookings.problem_report_left)
            completed.append(b)
            case_notices.extend(rideshare_detour_cases.stage_completion_cases(session, b, ride, now))
        session.add(b)
    if keyed:
        session.flush()
        return idempotency.Applied(
            ride.id, ride.created_at, idempotency.ride_command_dto(session, ride),
            lambda: _notify_ride_completed(session, ride, all_live, completed, dropped, schedule_notices, case_notices),
        )
    session.commit()
    _notify_ride_completed(session, ride, all_live, completed, dropped, schedule_notices, case_notices)
    return _ride_terminal_result(session, ride, keyed)


def _notify_ride_completed(session: Session, ride: Ride, affected: list[Booking],
                           completed: list[Booking], dropped: list[Booking], schedule_notices: list,
                           case_notices: list) -> None:
    for notice in case_notices:
        send_recorded_notification(session, notice)
    ride_reschedule.deliver(session, schedule_notices)
    for b in affected:
        trip_wake.poke(b.id)             # каналы координат этих броней закрываются сразу
    session.refresh(ride)
    # Бонус пригласившему — четвёртая дверь к «поездка состоялась» (волна 127). Три другие
    # (бронь у водителя, семейный контроль, такси) начисляли его давно, а эта кнопка —
    # самая частая у водителя — нет. Сосед позвал человека в Юлдаш, тот раскатался,
    # а бонус не приходил никогда: просто потому, что рейсы он закрывал не той кнопкой.
    if completed:
        from .referral import reward_driver_referral
        reward_driver_referral(session, ride.driver_id)
    notify_map_changed()
    # Как и отмена (см. cancel_ride): запись в Центре уведомлений + два языка. Здесь это ещё
    # и приглашение оценить поездку — без следа оно живёт ровно до пропущенного пуша.
    route = f"{ride.from_city} → {ride.to_city}"
    for b in dropped:
        push_notification(
            session, b.passenger_id, "booking",
            "Бронь не подтвердили", "Бронь раҫланманы",
            f"{route}: рейс уехал, а бронь так и осталась без ответа. Посмотри другие поездки рядом.",
            f"{route}: рейс китте, ә бронь яуапһыҙ ҡалды. Яҡындағы башҡа сәфәрҙәрҙе ҡара.",
            ref_kind="booking", ref_id=b.id,
        )
    for b in completed:
        push_notification(
            session, b.passenger_id, "ride",
            "Поездка завершена", "Сәфәр тамамланды",
            f"{route}: спасибо, что ехали вместе! Оцени поездку.",
            f"{route}: бергә барғаныңа рәхмәт! Сәфәрҙе баһала.",
            ref_kind="booking_done", ref_id=b.id,
        )


@router.get("/rides/cities")
def ride_cities(user: Optional[User] = Depends(current_user_optional),   # есть токен → прячем заблокированных
                session: Session = Depends(get_session)):
    """Города, откуда и куда сейчас есть поездки, — для шторок «Откуда» и «Куда» в ленте.

    Каждый город — на двух языках («Баймак» / «Баймаҡ»): приложение подставляет имя на языке
    человека, а ищет по любому написанию (`_city_match`). Чисел не отдаём — сколько у кого
    поездок, витрине знать незачем; порядок — от самых частых. Объявлен ДО `/rides/{ride_id}`,
    иначе «cities» читался бы как номер поездки.

    Прячем то же, что лента `/rides/near`: заблокированных, водителей на паузе и «только для своих».
    Иначе в шторке висел бы город, выбор которого даёт «поездок нет», а посторонний узнавал бы,
    что оттуда кто-то едет «для своих». Считаем по ближайшим FEED_MAX×10 поездкам — один запрос
    не тянет всю базу, а города дальних поездок всё равно уходят из топа.
    """
    query = (
        select(Ride.id, Ride.driver_id, Ride.only_trusted, Ride.from_city, Ride.to_city, Ride.waypoints,
               Ride.from_lat, Ride.from_lng, Ride.to_lat, Ride.to_lng, Ride.category)
        .where(Ride.status == RideStatus.active, ride_seats.any_free_sql(),
               Ride.depart_at >= utcnow() - timedelta(hours=RIDE_PAST_GRACE_HOURS))   # уехавшие — как в ленте
        .where(True if settings.rideshare_enabled else Ride.category.in_(delivery_categories_when_open()))
        .order_by(Ride.depart_at)
    )
    rows = rideshare_pilot_route.market_page(session.execute, query, FEED_MAX * 10)
    rows = hide_trusted_only(hide_suspended(hide_blocked(rows, user, session), user, session), user, session)
    rows = apply_crew_cards(rows, market_crew_cards(session, user.id if user else None, [row.id for row in rows]))

    # Остановки (18.10.2026) — тоже места, откуда и куда едут: «из Ургазы» находит поездку «Сибай →
    # Акъяр через Ургазу». В чипы — только остановки, которые узнал справочник сёл (свободный текст
    # «поворот на Юлук» — нет), и только из видимых этому человеку поездок (строки уже отфильтрованы).
    # Справочник — ОДНИМ снимком на весь ответ (и для остановок, и для городов ниже): список
    # открывается с картой у каждого (приёмка PR147, `test_no_query_per_item`).
    from ..ride_stops import parse_stops
    snap = settlements_snapshot(session)
    stops_of = [parse_stops(r, snap) if (r.waypoints or "").strip() else [] for r in rows]
    known_stops = by_exact_names(session, {s for stops in stops_of for s in stops}, snap)
    stop_names = [s for stops in stops_of for s in stops if known_stops.get(s) is not None]

    def _top(names) -> list[dict]:
        # Сначала считаем имена, потом ищем их в справочнике ОДНИМ снимком (by_exact_names): поиск
        # по одному имени сверяет снимок запросом в базу, и по разу на поездку или даже на разное
        # имя это сотни запросов на каждое открытие карты (приёмка PR147, два прохода).
        # Имя с запятой не берём: фильтр передаёт города через запятую и разрезал бы его на два.
        имена = Counter(n for n in (bare_name((raw or "").strip()) for raw in names) if n and "," not in n)
        найдено = by_exact_names(session, имена, snap)
        счёт: dict[tuple, int] = {}
        for name, n in имена.items():
            row = найдено[name]
            key = ((row.name_ru or name), (row.name_ba or row.name_ru or name)) if row else (name, name)
            счёт[key] = счёт.get(key, 0) + n
        лучшие = sorted(счёт.items(), key=lambda kv: (-kv[1], kv[0][0]))[:_MAX_FILTER_CITIES]
        return [{"ru": ru, "ba": ba} for (ru, ba), _ in лучшие]

    return {"from": _top([r.from_city for r in rows] + stop_names),
            "to": _top([r.to_city for r in rows] + stop_names)}


@router.get("/rides/{ride_id}/return-template", response_model=RideTemplateOut)
def get_return_template(ride_id: int, user: User = Depends(current_user),
                        session: Session = Depends(get_session)):
    ride = session.get(Ride, ride_id)
    if ride is None:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if ride.driver_id != user.id:
        if not may_see_ride_by_id(ride, user, session) or not visible_rides([ride], user, session):
            raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
        raise herr(403, "Это не твоя поездка", "Был һинең сәфәрең түгел", code="not_owner")

    stops = parse_stops(ride)[::-1][:MAX_STOPS]
    waypoints = " | ".join(stops)
    dropped = ["depart_at"]
    if ride.stop_boarding_minutes_json:
        dropped.append("stop_boarding_minutes")
    if ride.pickup or ride.pickup_lat is not None or ride.pickup_lng is not None:
        dropped.append("pickup")
    if ride.comment:
        dropped.append("comment")
    if ride.recurrence != "none":
        dropped.append("recurrence")
    if ride.partner_id is not None:
        dropped.append("partner_id")
    if ride.receiver_name or ride.parcel_size:
        dropped.append("parcel_details")
    if len(stops) != len(split_raw(ride.waypoints)):
        dropped.append("waypoints")

    category = ride.category
    if category in (RideCategory.hospital, RideCategory.parcel, RideCategory.cargo):
        category = RideCategory.regular
        dropped.append("category")
    prices = ride_seats.decode_stop_prices(ride.stop_prices_json)
    stop_prices = []
    if prices is None or (prices and "waypoints" in dropped):
        dropped.append("stop_prices")
    elif prices:
        reversed_route = SimpleNamespace(
            from_city=ride.to_city, to_city=ride.from_city, waypoints=waypoints, price=ride.price,
        )
        try:
            ride_seats.validate_stop_prices(ride, prices)
            stop_prices = ride_seats.validate_stop_prices(reversed_route, [ride.price - p for p in reversed(prices)])
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
            dropped.append("stop_prices")

    return RideTemplateOut(
        from_city=ride.to_city, to_city=ride.from_city, waypoints=waypoints, seats_total=ride.seats_total,
        price=ride.price, stop_prices=stop_prices, category=category, pets_allowed=ride.pets_allowed,
        child_seat=ride.child_seat, women_only=ride.women_only, smoking=ride.smoking, baggage=ride.baggage,
        air_conditioner=ride.air_conditioner, only_trusted=ride.only_trusted, quiet=ride.quiet,
        no_minors=ride.no_minors, back_max_two=ride.back_max_two, front_seat_available=ride.front_seat_available,
        dropped=dropped,
    )


@router.get("/rides/{ride_id}", response_model=RideOut)
def get_ride(ride_id: int, response: Response, user: Optional[User] = Depends(current_user_optional),
             session: Session = Depends(get_session)):
    response.headers["Cache-Control"] = "private, no-store"
    ride = session.get(Ride, ride_id)
    if not ride:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    # История (отменённые и завершённые) — только участникам. Номера идут подряд, и без этого
    # посторонний собирал перебором архив передвижений человека за месяцы (волна 119).
    if not may_see_ride_by_id(ride, user, session):
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    # Комментарий с ориентиром у дома и телефоном — только своим: водителю и тому, у кого есть
    # живая бронь. Постороннему и гостю он приходит с замазанным личным (волна 138).
    insider = is_ride_insider(ride, user, session)
    out = public_ride_payload(ride_out(ride, session), full=insider)
    # V5: те же фильтры, что в ленте — «только для своих» скрыта от не-L3, поездка в связке
    # блокировки не отдаётся по прямому id (иначе обход only_trusted/blocked + анонимный скрейпинг).
    crew_cards = private_crew_cards(session, [ride.id]) if insider else None
    visible = visible_rides([out], user, session, crew_cards=crew_cards)
    if not visible:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")   # не раскрываем существование закрытой поездки
    public = visible[0]
    if user is not None and user.id == ride.driver_id:
        return public.model_copy(update={"seat_review": ride_seat_review.for_driver(ride, utcnow())})
    if public.boarding_closed:
        return public.model_copy(update={
            "seats_left": 0,
            "seats_by_leg": [0] * len(public.seats_by_leg),
            "front_seat_available": False,
        })
    return public
