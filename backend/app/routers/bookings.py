"""Брони: бронирование (с защитой от овербукинга и блокировок), подтверждение,
отмена, список своих, список броней водителя для оценки пассажиров."""
import math
import secrets
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .. import baggage_fare, idempotency
from .. import livepos            # модулем, а не функцией: так подмена в тестах цепляет вызов
from .. import meeting_points     # RS-03: точка встречи/высадки, единый DTO ответа брони
from .. import ride_booking_policy, ride_control_call, ride_reschedule, ride_seats, ride_timetable, rideshare_overbooking
from .. import rideshare_child_restraint, rideshare_child_restraint_stock
from .. import rideshare_detour, rideshare_detour_cases, rideshare_disruption
from .. import rideshare_pilot_route, rideshare_replacement
from .. import rideshare_detour_seasonal as detour_seasonal
from .. import boarding_vehicle, trip_wake
from ..antifraud import moderate_text, record_open_text_flag
from ..booking_payment import booking_has_bank_obligation, check_direct_payment_allowed, lock_booking_payment
from ..config import settings
from ..flood import TOO_FAST_CREATING, guard_burst
from ..db import get_session
from ..driver_pay_settings import methods_for_driver, passenger_ride, require_driver_method
from ..errors import herr
from ..features import guard_delivery_ride, guard_rideshare
from ..models import (
    Block, Booking, BookingChildRestraintMode, BookingStatus, DriverProfile, Message, PayMethod, Payment,
    Rating, Ride, RideStatus, User,
)
from ..cancel_reason_text import (
    CHILD_RESTRAINT_CANCEL_REASON, DETOUR_DRIVER_REFUSAL_CANCEL_REASON, DETOUR_EMERGENCY_TEXT, DETOUR_SHORTFALL_CANCEL_REASON, cancel_reason_text,
)
from ..rideshare_detour_shortfall_cancel import (
    SHORTFALL_FINAL_REFUSALS, read_terms_under_locks, replay_shortfall_refusal, shortfall_cancel_refusal,
)
from ..geo import snapshot_cached
from ..ride_stops import VILLAGE_KINDS, canonical_stop, is_end, is_start, parse_stops, pickup_of, ride_has_stops_raw
from ..rideshare_participation import (
    lock_personal_commitments, require_available_for_another_ride, require_codriver_consent,
    require_existing_codriver_clearance,
)
from ..rideshare_codriver_views import private_crew_cards
from ..rideshare_detour_fare import saved_receipt as saved_detour_fare_receipt
from ..rideshare_roadway_catalog import NamedAnchor, NonnegativeInt, RoadwayKey
from ..rideshare_roadway_pin import RoadwayAnchor, RoadwayStop
from ..rideshare_roadway_preview import RoadwayPreviewQuote, verify_roadway_quote
from ..safety_logic import (CANCEL_REASONS, MSG_WOMEN_ONLY_RIDE, account_paused, ensure_active,
                            guard_women_only, is_late_cancel)
from ..schemas import ChildRestraintCount, CodriverPublicOut
from ..security import bearer, current_user, gen_otp, lock_authenticated_user, normalize_guardian_phone
from ..logs import log
from ..visibility import (LIVE_GEO_LEAD_HOURS, PROBLEM_REPORT_WINDOW, booking_contacts_open, cancelled_in_transit,
                          completed_booking_contacts_deadline, transit_cancel_car_deadline)
from ..services import (booking_and_ride_for_user, geocode_city, haversine_km, is_blocked,
                        lock_booking_and_ride_for_user, notify_map_changed, push_notification,
                        send_recorded_notification, stage_notification, user_rating)
from ..rating_service import booking_rating_open, rating_allowed_now
from ..request_traveler import normalize_traveler_name, require_minor_accompaniment
from .. import timeutil
from ..timeutil import utcnow
from ..trust_service import INSIDER_LEVEL, trust_level

router = APIRouter(tags=["bookings"])


def _ensure_route_coords(session: Session, ride: Ride) -> None:
    """Lazy-backfill для старых поездок: детали брони не должны показывать пустую карту.

    Новые поездки геокодятся при публикации, но на проде есть брони из старых версий.
    При первом открытии деталей добиваем координаты концов маршрута и сохраняем.
    """
    changed = False
    if ride.from_lat is None or ride.from_lng is None:
        frm = geocode_city(ride.from_city)
        if frm:
            ride.from_lat, ride.from_lng = frm
            changed = True
    if ride.to_lat is None or ride.to_lng is None:
        to = geocode_city(ride.to_city)
        if to:
            ride.to_lat, ride.to_lng = to
            changed = True
    if changed:
        session.add(ride)
        session.commit()
        session.refresh(ride)


MAX_PAY_AMOUNT = 100_000   # ₽ — здравый потолок для суммы договорённости (защита от опечатки/мусора)

# Сколько часов после времени выезда поездку ещё можно забронировать: столько же, сколько она
# остаётся в выдаче (`rides.RIDE_PAST_GRACE_HOURS`). Держим одно число на оба правила — иначе
# человек увидит карточку в ленте и не сможет её забронировать (волна 151).
RIDE_PAST_GRACE_HOURS = 2

# «Забыл вещь» открывает чат заново. Сколько это можно делать (волна 151):
#   • не позже месяца после поездки — дальше это уже не поиск вещи, а способ написать человеку;
#   • не больше трёх раз — иначе даже в пределах месяца получается бесконечный стук.
# Кому по-настоящему не вернули вещь, поможет поддержка: там разбирает человек.
LOST_ITEM_WINDOW = timedelta(days=30)
LOST_ITEM_MAX_CALLS = 3

# На сколько раньше времени выезда разрешено сказать «поездка завершена». Допуск тот же, что у
# публикации («время выезда уже прошло» прощает 30 минут): часы на телефоне врут на минуты,
# и выехать пораньше — обычное дело. Всё, что раньше этого, — не поездка, а нажатая кнопка.
DONE_EARLY_GRACE = timedelta(minutes=30)

# Посадку отмечает ВОДИТЕЛЬ (решение Александра 17.10.2026). Раньше пассажир сам жал «Я сел» —
# и мог нажать из дома, чтобы водитель уже не отметил «Не пришёл», или нажать по ошибке без
# возврата. Окно то же, что было у «Я сел»: за DONE_EARLY_GRACE до выезда и позже. Свою отметку
# водитель просит исправить в первые BOARDING_UNDO_WINDOW; посадку снимает согласие пассажира.
BOARDING_UNDO_WINDOW = timedelta(minutes=5)

# «Не пришёл» (решение Александра 18.10.2026, по образцу BlaBlaCar): водитель отмечает неявку не
# раньше чем через NO_SHOW_WAIT после времени выезда. Раньше — в любой момент, хоть за неделю до
# поездки, одним касанием вплотную к «Сел» и без возврата: промахнулся — бронь человека, который
# стоит у дороги, снята, место ушло в продажу. Срок знает ТОЛЬКО сервер: клиентам он приходит
# моментом `no_show_at` (`driver_bookings`, отказ `no_show_too_early`), своего срока они не держат.
# Последнее решение Александра 18.10.2026: пять минут; правила места посадки остаются общими.
NO_SHOW_WAIT = timedelta(minutes=5)

# Пассажиры на промежуточных остановках (решение Александра 18.10.2026). Человека на остановке
# сажают позже выезда — иногда на час, — и 15 минут от выезда из начальной точки его не защищали:
# водитель доезжал до остановки, а «Не пришёл» уже горела. Поэтому срок считается от позднего из
# «выезд» и первого «Подъезжаю» по этой брони (`Booking.arriving_at`) — одно правило для всех
# поездок, — а на поездке с остановками без «Подъезжаю» неявки нет вовсе: пассажир должен получить
# «Водитель подъезжает» и успеть выйти. Отказ — 409 `no_show_needs_arriving`.


# Место посадки (решение Александра 18.10.2026): пассажир выбирает, где садится, — в начале маршрута
# (`Booking.pickup_stop = ""`) или на остановке по пути («Акъяр»); NULL — неизвестно (старая бронь,
# старое приложение). Правила по месту (`ride_stops.pickup_of`):
#   • начало и любая поездка без остановок — «Подъезжаю» с DONE_EARLY_GRACE до выезда, GPS к пину
#     800 м; «Не пришёл» — `max(выезд, «Подъезжаю») + NO_SHOW_WAIT`, «Подъезжаю» не требуется;
#   • остановка — «Подъезжаю» не раньше, чем машина могла доехать (`stop_fast_kmh` по прямой), GPS к
#     ЕЁ координатам (село/райцентр: отказ дальше `stop_refuse_km`, «подтверждено» ближе
#     `stop_verified_km`); «Не пришёл» — только после «Подъезжаю» и не раньше расчётного приезда
#     (`stop_expected_kmh`); живая точка — по окну остановки (`stop_live_window`);
#   • неизвестно — правила PR184: «Не пришёл» только после «Подъезжаю», без GPS-отказа.
# Остановку справочник не знает — без раннего предела и GPS-отказа, срок неявки — по оценке пути.
# Все сроки — нижняя граница (прямая короче дороги): пассажира они защищают, водителя не держат
# дольше нужного больше, чем на запас прямой.

# Сколько после срока «Не пришёл» пассажирке на остановке, которая так и не села, ещё видна машина
# (вторая проверка безопасности, P2-А): дальше точка до посадки не идёт.
LIVE_AFTER_NO_SHOW = timedelta(minutes=15)


def arriving_opens_at(ride: Ride, booking: Optional[Booking] = None, entry=None):
    """С какого момента водитель может нажать «Подъезжаю»: за DONE_EARLY_GRACE до выезда — та же
    планка, что у «Сел» (приёмка PR184). Раньше «Подъезжаю» принималось хоть за неделю: пассажиру
    срочно, мимо тихих часов, уходило «Водитель подъезжает», а на поездке с остановками ещё и
    запускался срок «Не пришёл». None — у поездки нет выезда, проверять нечем.

    Бронь на известной справочнику остановке — позже на время пути до неё по прямой на
    `stop_fast_kmh` (18.10.2026): у дома в начале маршрута «Подъезжаю» к селу за 40 км — вранье."""
    agreed_pickup_at = ride_timetable.roadway_pickup_at(booking)
    if agreed_pickup_at is not None:
        return agreed_pickup_at - DONE_EARLY_GRACE
    if not ride.depart_at:
        return None
    base = ride.depart_at - DONE_EARLY_GRACE
    if booking is None:
        return base
    p = pickup_of(ride, booking, entry)
    if p.kind == "stop" and p.point is not None and p.km:
        return base + timedelta(hours=p.km / settings.stop_fast_kmh)
    return base


def arriving_wait_left(ride: Ride, now=None, booking: Optional[Booking] = None, entry=None) -> int:
    """Сколько секунд ещё нельзя нажать «Подъезжаю»; 0 — уже можно. Вверх до целой секунды."""
    at = arriving_opens_at(ride, booking, entry)
    if at is None:
        return 0
    return max(0, math.ceil((at - (now or utcnow())).total_seconds()))


def departed_opens_at(ride: Ride):
    """С какого момента принимаем «Выехал» (вторая проверка безопасности, P2-Г): за
    LIVE_GEO_LEAD_HOURS до выезда — с этого же момента живая точка и так открывается по времени.
    Раньше «Выехал» принималось хоть за неделю и сразу открывало обеим сторонам живую точку —
    водитель и пассажирка видели друг друга от дома. None — у поездки нет выезда."""
    return ride.depart_at - timedelta(hours=LIVE_GEO_LEAD_HOURS) if ride.depart_at else None


def departed_wait_left(ride: Ride, now=None) -> int:
    at = departed_opens_at(ride)
    if at is None:
        return 0
    return max(0, math.ceil((at - (now or utcnow())).total_seconds()))


def no_show_needs_arriving(ride: Ride, booking: Optional[Booking], entry=None) -> bool:
    """«Не пришёл» доступна только после «Подъезжаю» по этой брони — у пассажира на остановке и у
    брони без места на поездке с остановками (PR184). Пассажиру начала маршрута «Подъезжаю» не нужно."""
    if booking is None or booking.arriving_at is not None:
        return False
    return ride_timetable.roadway_has_pin(booking, "pickup") or pickup_of(ride, booking, entry).kind != "start"


def _legacy_no_show_available_at(ride: Ride, booking: Optional[Booking] = None, entry=None):
    """Момент (наивный UTC, как всё время в базе), с которого водитель может отметить неявку:
    поздний из «выезд», первого «Подъезжаю» по брони и — у брони на остановке — расчётного приезда
    на неё (`stop_expected_kmh` по прямой или по оценке для неизвестной), + NO_SHOW_WAIT.

    None — считать не от чего: у поездки нет выезда и «Подъезжаю» не было, ИЛИ бронь ждёт
    «Подъезжаю» ([no_show_needs_arriving] — тогда неявки нет, а не «можно»)."""
    if no_show_needs_arriving(ride, booking, entry):
        return None
    agreed_pickup_at = ride_timetable.roadway_pickup_at(booking)
    marks = [t for t in (agreed_pickup_at or ride.depart_at, booking.arriving_at if booking else None) if t]
    if agreed_pickup_at is None and booking is not None and ride.depart_at:
        p = pickup_of(ride, booking, entry)
        if p.kind == "stop" and p.travel_km:
            marks.append(ride.depart_at + timedelta(hours=p.travel_km / settings.stop_expected_kmh))
    return max(marks) + NO_SHOW_WAIT if marks else None


def no_show_available_at(ride: Ride, booking: Optional[Booking] = None, entry=None):
    if ride_control_call.applies(ride, booking):
        return ride_control_call.deadline(booking)
    return _legacy_no_show_available_at(ride, booking, entry)


def no_show_wait_left(ride: Ride, now=None, booking: Optional[Booking] = None, entry=None) -> int:
    """Сколько секунд водителю ещё ждать «Не пришёл»; 0 — срок вышел (или его нечем считать).
    Бронь, которая ждёт «Подъезжаю», проверяет [no_show_needs_arriving], не эта функция.

    Вверх до целой секунды: «0» значит ровно «можно», а не «меньше секунды осталось»."""
    at = no_show_available_at(ride, booking, entry)
    if at is None:
        return 0
    return max(0, math.ceil((at - (now or utcnow())).total_seconds()))


def stop_live_window(ride: Ride, booking: Optional[Booking], entry=None):
    """Окно живой точки для брони на ОСТАНОВКЕ: (открывается, закрывается|None) или None — бронь
    не на остановке (тогда обычное `visibility.trip_is_live`).

    Открывается в `depart − LIVE_GEO_LEAD_HOURS + путь/stop_fast_kmh` (раньше машина до остановки
    не доедет — водитель и пассажирка не видят друг друга от дома за часы до посадки) или по
    «Подъезжаю» этой брони — что раньше; «Выехал» его НЕ открывает (P2-Г). Закрывается до посадки
    через LIVE_AFTER_NO_SHOW после срока «Не пришёл» (P2-А); посадка открывает снова.

    Водитель не нажал «Подъезжаю» (у остановки срока «Не пришёл» тогда нет) — окно всё равно
    закрывается: через NO_SHOW_WAIT + LIVE_AFTER_NO_SHOW после расчётного приезда на остановку
    (`stop_expected_kmh`; у неизвестной справочнику — по оценке пути). Иначе проехал мимо, ничего не
    нажав, — и пассажирка часами видит машину, а водитель её точку (приёмка PR186, S1). Позднее
    «Подъезжаю» сдвигает срок неявки, а с ним и закрытие — окно открывается снова."""
    if ride is None or booking is None or ride.depart_at is None:
        return None
    agreed_pickup_at = ride_timetable.roadway_pickup_at(booking)
    if agreed_pickup_at is not None and (booking.pickup_stop or ride_timetable.roadway_has_pin(booking, "pickup")):
        opens = agreed_pickup_at - timedelta(hours=LIVE_GEO_LEAD_HOURS)
        deadline = _legacy_no_show_available_at(ride, booking, entry) or agreed_pickup_at + NO_SHOW_WAIT
        return opens, deadline + LIVE_AFTER_NO_SHOW
    if not getattr(booking, "pickup_stop", None):
        return None
    p = pickup_of(ride, booking, entry)
    if p.kind != "stop":
        return None
    km = p.travel_km or 0.0
    opens = ride.depart_at - timedelta(hours=LIVE_GEO_LEAD_HOURS) + timedelta(hours=km / settings.stop_fast_kmh)
    deadline = _legacy_no_show_available_at(ride, booking, entry)
    if deadline is None:   # ждёт «Подъезжаю»: срок — от расчётного приезда, как у неявки
        deadline = max(ride.depart_at, ride.depart_at + timedelta(hours=km / settings.stop_expected_kmh)) \
            + NO_SHOW_WAIT
    return opens, deadline + LIVE_AFTER_NO_SHOW


def boarding_undo_left(booking: Booking, now=None) -> int:
    """Сколько секунд ещё можно согласовать исправление отметки «Сел»; 0 — уже нельзя.

    Секунды, а не время отметки: часы телефона врут на минуты, а обратный отсчёт от сервера —
    нет. Посадка без `onboard_at` поставлена старым «Я сел» пассажира — её водитель не отменяет."""
    if booking.status != BookingStatus.onboard or booking.onboard_at is None or booking.control_call_boarding_final:
        return 0
    left = (booking.onboard_at + BOARDING_UNDO_WINDOW - (now or utcnow())).total_seconds()
    return max(0, int(left))


def _boarding_undo_fields(booking: Booking) -> dict:
    """Живой запрос — в исходном окне посадки; квитанция ответа — только до новой посадки.

    После завершения/отмены ни запрос, ни квитанцию наружу не выдаём.
    """
    left = boarding_undo_left(booking)
    pending = bool(left > 0 and booking.boarding_undo_request_id
                   and booking.boarding_undo_requested_at and booking.boarding_undo_answer is None)
    confirmed = bool(booking.status == BookingStatus.confirmed and booking.boarding_undo_answer is True
                     and booking.boarding_undo_request_id)
    source_mark = booking.boarding_undo_request_id.split("~", 1)[0] if confirmed else None
    return {
        "boarding_undo_pending": pending,
        "boarding_undo_request_id": booking.boarding_undo_request_id if pending else None,
        "boarding_undo_wait_sec": left if pending else 0,
        # Квитанция относится к исходной посадке: поздний ответ не должен снять следующую.
        "boarding_undo_confirmed_id": booking.boarding_undo_request_id if confirmed else None,
        "boarding_undo_onboard_at": source_mark,
    }


def _boarding_undo_request_left(booking: Booking) -> int:
    return boarding_undo_left(booking) if booking.boarding_undo_request_id is None else 0


# «Сообщить о проблеме» у пассажира на экране завершённой поездки (приёмка PR174). Спор этот —
# про посадку: «водитель отметил „Сел“, а я не садился» или «водитель не приехал и закрыл
# поездку». Случается он в момент выезда, и пуш «Водитель отметил посадку» приходит тогда же.
# Шесть часов от позднего из «время выезда», «отметка „Сел“» и «поездку закрыли» (`done_at`)
# покрывают остаток дня поездки: упустил машину, искал другую, добрался домой и только тогда
# открыл приложение. Ранний «Завершить» водителя окно не сокращает, а долгая поездка, закрытая
# через восемь часов после посадки, его всё ещё оставляет (повторная приёмка PR174). Позже —
# «Нужна помощь?» (поддержка); сам сервер разбор по брони принимает и после окна.
# Само окно (`PROBLEM_REPORT_WINDOW`, 6 ч) — в `visibility.py`: им же держится удаление аккаунта
# водителя после отмены в пути (решение 24.10.2026).


def problem_report_left(booking: Booking, ride: Ride, now=None) -> int:
    """Сколько секунд пассажиру ещё показывать «Сообщить о проблеме» на завершённой поездке.

    И на поездке, которую отменили, когда пассажир был в машине (23.10.2026): поспорить с такой
    отменой — его право; окно считаем от отмены."""
    emergency_before_pickup = (booking.status == BookingStatus.cancelled and booking.confirmed_at is not None
                               and booking.cancel_reason in DETOUR_EMERGENCY_TEXT)
    if (cancelled_in_transit(booking) or emergency_before_pickup) and booking.cancelled_at is not None:
        return max(0, int((booking.cancelled_at + PROBLEM_REPORT_WINDOW - (now or utcnow())).total_seconds()))
    if booking.status != BookingStatus.done:
        return 0
    anchor = max((t for t in (ride.depart_at, booking.onboard_at, booking.done_at) if t is not None), default=None)
    if anchor is None:
        return 0
    return max(0, int((anchor + PROBLEM_REPORT_WINDOW - (now or utcnow())).total_seconds()))


def _clean_pay_amount(amount: Optional[int]) -> Optional[int]:
    """Проверка суммы договорённости. None → None (не фиксировали). Мусор → 400."""
    if amount is None:
        return None
    if amount < 0 or amount > MAX_PAY_AMOUNT:
        # Сухое «некорректная сумма» человеку ничего не объясняет: он видел свою цифру
        # и не понимает, чем она плоха. Называем границу — тогда понятно, что исправить
        # (аудит 2026-08-08, волна 106).
        raise herr(400, f"Сумма должна быть от 0 до {MAX_PAY_AMOUNT} ₽ — проверь, сколько договорились",
                   f"Сумма 0-{MAX_PAY_AMOUNT} һум араһында булырға тейеш — күпмегә килешкәнде ҡара")
    return amount


class BookIn(BaseModel):
    ride_id: int
    seats: int = 1
    traveler_count: StrictInt | None = Field(default=None, ge=1)
    baggage_seats: StrictInt | None = Field(default=None, ge=0)
    large_baggage: bool = False
    route_detour: bool = False
    # Договорённость об оплате (НЕ платёж): как решили платить + сумма (опц.).
    # Способ по умолчанию — «договоримся»; сумма по умолчанию — из цены поездки.
    pay_method: Optional[PayMethod] = None
    pay_amount: Optional[int] = None
    # Контакт взрослого и подтверждение, что он едет вместе с подростком, заполняются отдельно.
    minor_passenger: bool = False
    minor_accompanied: StrictBool = False
    minor_guardian_name: str = Field("", max_length=120)
    minor_guardian_phone: str = Field("", max_length=32)
    # «Хочу переднее место». Одна живая такая бронь на поездку — держит индекс в базе.
    front_seat: bool = False
    # Где садится (18.10.2026): точное название начала маршрута (`from_city`) или остановки из
    # `ride.waypoints`. Не прислали или пусто — «неизвестно» (NULL, правила PR184). Своё название
    # вписать нельзя: незнакомое — 400. Потолок — как у остановки при публикации.
    pickup_stop: Optional[str] = Field(None, max_length=60)
    dropoff_stop: Optional[str] = Field(None, max_length=120)
    # RS-02 А: версия условий рейса, которую клиент видел перед бронью. Несовпадение с текущей —
    # 409 ride_terms_changed без резерва мест. Старый клиент без версии — прежние проверки
    # по свежему объекту под замком (это не согласие с незнакомыми новыми условиями).
    expected_terms_version: Optional[int] = None
    # RS-02 Б: цена ЗА МЕСТО на своём участке, которую клиент видел. Не сошлась с текущей —
    # 409 price_changed. Старый клиент без неё — бронь по актуальной цене участка под замком.
    expected_price: Optional[int] = None
    expected_booking_mode: Optional[Literal["instant", "manual"]] = None
    expected_codriver_version: StrictInt | None = Field(default=None, ge=0)
    # RS-03 А: точное место встречи/высадки по желанию (точка на карте, ориентир, пояснение).
    # Не прислали — как раньше (место = остановка/начало/конец). Проверка — до списания мест.
    meeting: Optional[meeting_points.MeetingIn] = None
    alighting: Optional[meeting_points.MeetingIn] = None
    traveler_name: Optional[str] = Field(None, max_length=120)

    @model_validator(mode="before")
    @classmethod
    def reject_roadway_pin_on_ordinary_booking(cls, values):
        if (isinstance(values, dict) and "catalog_version" not in cls.model_fields
                and values.keys() & {"roadway_pin", "catalog_version", "ride_terms_version", "pickup_id",
                                     "dropoff_id", "expected_price_rub"}):
            raise herr(422, "Для безопасной точки нужна отдельная команда брони.",
                       "Хәүефһеҙ нөктә өсөн айырым бронлау әмере кәрәк.", code="roadway_pin_command_required")
        return values

    @model_validator(mode="before")
    @classmethod
    def reject_surcharge_on_ordinary_booking(cls, values):
        if (isinstance(values, dict) and ("baggage_surcharge_rubles" in values or "baggage_fare_accepted" in values)
                and "baggage_surcharge_rubles" not in cls.model_fields):
            raise ValueError("Для договорной доплаты нужна отдельная команда брони")
        return values

    @model_validator(mode="before")
    @classmethod
    def require_child_restraint_command(cls, value):
        if isinstance(value, dict) and any(
            key.startswith("child_restraint_") and key not in cls.model_fields for key in value
        ):
            raise herr(422, "Для выбора кресла нужен новый запрос бронирования.",
                       "Ултырғыс һайлау өсөн яңы бронь һорауы кәрәк.", code="child_restraint_command_required")
        return value

    @model_validator(mode="after")
    def validate_party(self) -> "BookIn":
        if self.traveler_count is None and self.baggage_seats is None:
            return self
        baggage = self.baggage_seats or 0
        if self.traveler_count is None or self.traveler_count + baggage != self.seats:
            raise ValueError("Число людей и багажных мест должно совпадать с числом мест")
        if baggage and not self.large_baggage:
            raise ValueError("Для отдельного места нужно указать крупный багаж")
        return self

    @field_validator("traveler_name")
    @classmethod
    def normalize_traveler_name(cls, value: str | None) -> str | None:
        return None if value is None else normalize_traveler_name(value)


class AssistedBookIn(BookIn):
    boarding_assistance: Literal[True]


class BookingWithTravelerCountIn(BookIn):
    traveler_count: StrictInt = Field(ge=1)
    traveler_name: None = None
    boarding_assistance: None = None


class AssistedBookingWithTravelerCountIn(BookingWithTravelerCountIn, AssistedBookIn):
    boarding_assistance: Literal[True]


class BookingWithChildRestraintIn(BookIn):
    model_config = ConfigDict(extra="forbid")

    child_restraint_mode: BookingChildRestraintMode
    child_restraint_request: ChildRestraintCount | None = None
    expected_terms_version: StrictInt = Field(ge=0)
    boarding_assistance: Literal[True] | None = None

    @model_validator(mode="after")
    def keep_traveler_count_separate(self) -> "BookingWithChildRestraintIn":
        if self.child_restraint_mode == "own" and self.child_restraint_request is not None:
            raise herr(422, "Своё кресло и кресло водителя пока нельзя объединить в одной брони.",
                       "Үҙ ултырғысыңды һәм йөрөтөүсе ултырғысын бер брондә күрһәтеп булмай.",
                       code="child_restraint_request_not_allowed")
        if self.child_restraint_mode != "driver" and "child_restraint_request" in self.model_fields_set:
            raise herr(422, "Количество кресел и бустеров можно указать только в запросе водителю.",
                       "Ултырғыстар һәм бустерҙар һанын тик йөрөтөүсенән һорағанда күрһәтеп була.",
                       code="child_restraint_request_not_allowed")
        if self.traveler_count is not None and self.traveler_name is not None:
            raise herr(422, "В брони за близкого пока нельзя указать число пассажиров.",
                       "Яҡын кеше өсөн брондә юлсылар һанын әлегә күрһәтеп булмай.",
                       code="booking_traveler_count_for_another_unsupported")
        return self


def _boarding_assistance_requested(body: BookIn) -> bool:
    return isinstance(body, (AssistedBookIn, BookingWithChildRestraintIn)) and body.boarding_assistance is True


class RoadwayPinBookIn(BookIn):
    model_config = ConfigDict(extra="forbid")
    catalog_version: RoadwayKey
    ride_terms_version: NonnegativeInt
    pickup_id: RoadwayKey
    dropoff_id: RoadwayKey
    expected_price_rub: NonnegativeInt
    pickup_stop: None = None
    dropoff_stop: None = None
    expected_terms_version: None = None
    expected_price: None = None
    meeting: None = None
    alighting: None = None
    route_detour: Literal[False] = False
    pay_amount: None = None


# Отказ, когда переднее уже обещано другому пассажиру. Один текст на проверку и на барьер базы.
FRONT_SEAT_TAKEN = ("Переднее место уже занято", "Алғы урын инде алынған")


def _pickup_refusal(status: int, code: str, ru: str, ba: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"ru": ru, "ba": ba, "code": code, **extra})


def _resolve_pickup_stop(ride: Ride, raw: Optional[str], entry) -> Optional[str]:
    """Что записать в `Booking.pickup_stop` (решения 18.10.2026, P2-5 и P2-В — умолчания в пользу
    защиты пассажира):

    • поездка без остановок — "" (начало), что бы ни прислали;
    • остановки в тексте есть, а допустимых нет (старая поездка с «ул. Ленина 5») — NULL;
    • не прислали или пусто — NULL: невнимательный пассажир остановки не попадает в правила начала;
    • начало маршрута — только его названием (любое написание: «Баймак»/«Баймаҡ») → "";
    • остановка из поездки → её написание из поездки;
    • конец маршрута — 400 `pickup_stop_is_end`; другое — 400 `pickup_stop_unknown`."""
    if not ride_has_stops_raw(ride, entry):
        if raw and raw.strip() and not is_start(ride, raw.strip(), entry):
            raise _pickup_refusal(400, "pickup_stop_unknown",
                "В этой поездке можно сесть только в начале маршрута.",
                "Был сәфәрҙә юлдың башында ғына ултырып була.")
        return ""
    if not parse_stops(ride, entry):
        return None
    asked = (raw or "").strip()
    if not asked:
        return None
    if is_start(ride, asked, entry):
        return ""
    stop = canonical_stop(ride, asked, entry)
    if stop is not None:
        return stop
    if is_end(ride, asked, entry):
        raise _pickup_refusal(
            400, "pickup_stop_is_end",
            "Здесь поездка заканчивается — выбери, где садишься: начало маршрута или остановку по пути.",
            "Сәфәр бында тамамлана — ҡайҙа ултырғаныңды һайла: юлдың башы йәки юл ыңғайындағы туҡталыш.")
    raise _pickup_refusal(
        400, "pickup_stop_unknown",
        "Такой остановки нет в этой поездке — выбери из списка: начало маршрута или остановку по пути.",
        "Был сәфәрҙә бындай туҡталыш юҡ — исемлектән һайла: юлдың башы йәки юл ыңғайындағы туҡталыш.")


def _resolve_dropoff_stop(ride: Ride, raw: Optional[str], pickup: Optional[str], entry) -> Optional[str]:
    """Высадка старого клиента остаётся неизвестной. Явный выбор проверяем до списания мест."""
    if raw is None:
        return None
    asked = raw.strip()
    if not asked or is_end(ride, asked, entry):
        return ""
    stop = canonical_stop(ride, asked, entry)
    if stop is None:
        raise _pickup_refusal(400, "dropoff_stop_unknown",
            "Такого места высадки нет в этой поездке. Выбери остановку или конец маршрута.",
            "Был сәфәрҙә бындай төшөү урыны юҡ. Туҡталышты йәки юлдың аҙағын һайла.")
    stops = parse_stops(ride, entry)
    if pickup is None or (pickup and (pickup not in stops or stops.index(pickup) >= stops.index(stop))):
        raise _pickup_refusal(400, "dropoff_stop_order",
            "Высадка должна быть после посадки. Сначала выбери, где сядешь.",
            "Төшөү ултырыуҙан һуң булырға тейеш. Тәүҙә ҡайҙа ултырғаныңды һайла.")
    return stop


def _front_seat_is_taken(session: Session, ride_id: int) -> bool:
    return session.exec(select(Booking.id).where(
        Booking.ride_id == ride_id,
        Booking.front_seat == True,  # noqa: E712
        ride_seats.held_seat_condition(),
    )).first() is not None


class BookingDetailsOut(BaseModel):
    booking_id: int
    codriver: CodriverPublicOut | None = None
    codriver_crew_version: int | None = None
    traveler_count: int | None = None
    baggage_seats: int | None = None
    ride_id: int
    role: str
    status: str
    manual_request_expires_at: Optional[datetime] = None
    large_baggage: bool = False
    baggage_surcharge_requested: bool = False
    route_detour: bool = False
    boarding_assistance: bool = False
    child_restraint_mode: BookingChildRestraintMode | None = None
    child_restraint_request: ChildRestraintCount | None = None
    child_restraint_confirmed: bool | None = None
    child_restraint_terms_version: int | None = None
    contact_unlocked: bool
    completed_contact_remaining_ms: Optional[int] = None
    from_city: str
    to_city: str
    depart_at: str
    seats: int
    price: int
    # Договорённость об оплате (запись, не платёж) — видна обеим сторонам.
    pay_method: str = "negotiate"
    driver_pay_methods: list[str] = Field(default_factory=list)
    card_payment: Literal[False] = False
    pay_amount: Optional[int] = None
    driver_name: str
    # Кого везёт водитель (приёмка 18.10, п.14). Имя и так есть в /driver/bookings.
    passenger_name: str = ""
    traveler_name: Optional[str] = None
    traveler_name_remaining_ms: Optional[int] = None
    # Телефон пассажира — только водителю и только пока связь открыта (решение Александра 23.10.2026:
    # «после подтверждения можно открыть номер»), по тому же окну, что телефон водителя пассажиру.
    passenger_phone: str = ""
    declined: bool = False   # водитель отклонил неподтверждённую бронь (приёмка 18.10, п.6)
    driver_verified: bool
    driver_phone: str = ""
    driver_car: str = ""
    # Госномер и цвет — чтобы у подъезда было чем сверить машину с объявлением. Пусто до
    # подтверждения брони (ПДн). Дефолты держат старый клиент: он поля просто не читает.
    driver_plate: str = ""
    driver_car_color: str = ""
    cancelled_car_remaining_ms: Optional[int] = None
    # Несовершеннолетний пассажир. Флаг видят ОБЕ стороны (пассажир — что отметил, водитель —
    # кого везёт). Контакты взрослого — только водителю этой брони: это чужие ПДн.
    minor_passenger: bool = False
    minor_guardian_name: str = ""
    minor_guardian_phone: str = ""
    front_seat: bool = False          # пассажир просил переднее место — видят обе стороны
    # Отменена, когда пассажир был в машине (23.10.2026): экран не закрывается сам, а ведёт к SOS.
    cancelled_in_transit: bool = False
    cancelled_in_transit_at: Optional[datetime] = None
    overbooking_report_driver_id: Optional[int] = None
    detour_report_available: bool = False
    schedule_offer: Optional[ride_reschedule.OfferOut] = None
    boarding_undo_pending: bool = False
    boarding_undo_request_id: Optional[str] = None
    boarding_undo_wait_sec: int = 0
    onboard_at: Optional[datetime] = None
    boarding_undo_confirmed_id: Optional[str] = None
    boarding_undo_onboard_at: Optional[str] = None
    # Оценка второй стороны (решение 24.10.2026): `can_rate` — та же проверка, что у /rate (кто, срок 60 дн.,
    # пауза); у отменённой в пути — только пассажиру. `my_stars` — только СВОЯ оценка (0 — не ставил).
    can_rate: bool = False
    my_stars: int = 0
    # Где садится пассажир (18.10.2026): "" — начало маршрута, «Акъяр» — остановка, null —
    # неизвестно (или водителю уже не видно: бронь отменена / поездка давно закрыта).
    pickup_stop: Optional[str] = None
    dropoff_stop: Optional[str] = None
    ride_has_stops: bool = False      # у поездки есть остановки (null выше = «уточни в чате»)
    pickup: str = ""
    pickup_lat: Optional[float] = Field(None, ge=-90, le=90)
    pickup_lng: Optional[float] = Field(None, ge=-180, le=180)
    from_lat: Optional[float] = Field(None, ge=-90, le=90)
    from_lng: Optional[float] = Field(None, ge=-180, le=180)
    to_lat: Optional[float] = Field(None, ge=-90, le=90)
    to_lng: Optional[float] = Field(None, ge=-180, le=180)
    # RS-03 А: точное место встречи/высадки брони. Пассажир — своё всегда (до зачистки);
    # водитель — только при confirmed/onboard (не по окну связи); после done/cancelled пусто.
    # Имена с meet_/alight_: pickup_* выше — пин сбора РЕЙСА, не пассажира.
    meet_lat: Optional[float] = None
    meet_lng: Optional[float] = None
    meet_note: str = ""
    meet_landmark_id: Optional[int] = None
    meet_landmark_ru: str = ""
    meet_landmark_ba: str = ""
    alight_lat: Optional[float] = None
    alight_lng: Optional[float] = None
    alight_note: str = ""
    alight_landmark_id: Optional[int] = None
    alight_landmark_ru: str = ""
    alight_landmark_ba: str = ""
    meeting_version: int = 0
    meeting_proposal: Optional[dict] = None
    paused_points: list[str] = Field(default_factory=list)
    roadway_pin: meeting_points.RoadwayBookingOut | None = None


def _roadway_booking_conflict(existing: Booking) -> HTTPException:
    return herr(409, "У тебя уже есть действующая бронь на эту поездку. Открой её, чтобы проверить условия.",
                "Һинең был сәфәргә ғәмәлдәге бронең бар инде. Шарттарҙы тикшереү өсөн уны ас.",
                code="roadway_pin_booking_conflict", booking_id=existing.id)


def _booking_retry(existing, body, pickup_stop, dropoff_stop, meet=None, alight=None, *, surcharge_rubles=None):
    if isinstance(body, RoadwayPinBookIn) or existing.roadway_pin is not None:
        raise _roadway_booking_conflict(existing)
    if (existing.baggage_surcharge_rubles != surcharge_rubles
            or (surcharge_rubles is not None and (body.expected_price is None
                or body.expected_price * body.seats != existing.price or body.route_detour != existing.route_detour))):
        raise baggage_fare.changed()
    if existing.traveler_name != body.traveler_name or (
        existing.traveler_name is not None and (
            existing.minor_passenger != body.minor_passenger or (
                body.minor_passenger and (
                    existing.minor_guardian_name != body.minor_guardian_name.strip() or
                    normalize_guardian_phone(existing.minor_guardian_phone) != normalize_guardian_phone(body.minor_guardian_phone)
                )
            )
        )
    ):
        raise idempotency.BookingTravelerConflict(existing)
    if isinstance(body, BookingWithChildRestraintIn) and (
        existing.child_restraint_mode != body.child_restraint_mode
        or (body.child_restraint_mode == "driver"
            and rideshare_child_restraint_stock.request_count(existing) != body.child_restraint_request)
    ):
        raise _pickup_refusal(
            409, "child_restraint_choice_conflict",
            "У тебя уже есть бронь с другими условиями по креслу. Открой её, чтобы связаться с водителем.",
            "Һинең ултырғыс буйынса башҡа шарттар менән бронең бар. Йөрөтөүсе менән бәйләнешкә сығыр өсөн уны ас.",
            booking_id=existing.id,
        )
    if ((body.traveler_count is not None and body.traveler_count != existing.traveler_count) or
        (body.large_baggage and not existing.large_baggage) or
        (body.route_detour and not existing.route_detour) or
        (_boarding_assistance_requested(body) and not existing.boarding_assistance)):
        raise _pickup_refusal(
            409, "booking_manual_options_conflict",
            "У тебя уже есть бронь с другими условиями. Открой её, чтобы связаться с водителем.",
            "Һинең башҡа шарттар менән бронең бар инде. Йөрөтөүсе менән бәйләнешкә сығыр өсөн уны ас.",
            booking_id=existing.id,
        )
    # Сохраняем прежние конфликты переднего места и обеих точек маршрута. В отказе — номер своей
    # брони (`booking_id`): приложение и сайт открывают её, а не оставляют человека с отказом.
    if body.front_seat and not existing.front_seat:
        raise _pickup_refusal(409, "front_seat_conflict",
            "У тебя уже есть бронь без переднего места. Отмени её и забронируй заново с передним",
            "Һинең алғы урынһыҙ бронең бар инде. Уны кире ал да алғы урын менән яңынан бронла", booking_id=existing.id)
    if body.pickup_stop is not None and existing.pickup_stop != pickup_stop:
        raise _pickup_refusal(409, "pickup_stop_conflict",
            "У тебя уже есть бронь с другим местом посадки. Отмени её и забронируй заново — или договорись с водителем в чате.",
            "Һинең икенсе ултырыу урыны менән бронең бар инде. Уны кире ал да яңынан бронла — йәки водитель менән чатта килеш.", booking_id=existing.id)
    if body.dropoff_stop is not None and existing.dropoff_stop != dropoff_stop:
        raise _pickup_refusal(409, "dropoff_stop_conflict",
            "У тебя уже есть бронь с другим местом высадки. Отмени её и забронируй заново или договорись в чате.",
            "Һинең икенсе төшөү урыны менән бронең бар инде. Уны кире ал да яңынан бронла йәки чатта килеш.", booking_id=existing.id)
    if body.minor_passenger and not existing.minor_passenger:
        # Молча вернуть старую бронь — водитель не узнает, что едет ребёнок (приёмка #189).
        raise _pickup_refusal(409, "booking_minor_conflict",
            "У тебя уже есть бронь без отметки «едет подросток». Отмени её и забронируй заново — водитель должен знать о ребёнке.",
            "Һинең «үҫмер бара» билдәһеҙ бронең бар инде. Уны кире ал да яңынан бронла — водитель бала тураһында белергә тейеш.", booking_id=existing.id)
    # RS-03 А: повтор с ДРУГОЙ точкой встречи/высадки — явный конфликт (та же точка — та же броня).
    if body.meeting is not None and not meeting_points.same_point(
            (existing.meet_lat, existing.meet_lng, existing.meet_note, existing.meet_landmark_id), meet):
        raise _pickup_refusal(409, "meeting_point_conflict",
            "У тебя уже есть бронь с другим местом встречи. Отмени её и забронируй заново — или предложи новое место в ней.",
            "Һинең икенсе осрашыу урыны менән бронең бар инде. Уны кире ал да яңынан бронла — йәки шунда яңы урын тәҡдим ит.", booking_id=existing.id)
    if body.alighting is not None and not meeting_points.same_point(
            (existing.alight_lat, existing.alight_lng, existing.alight_note, existing.alight_landmark_id), alight):
        raise _pickup_refusal(409, "meeting_point_conflict",
            "У тебя уже есть бронь с другим местом высадки. Отмени её и забронируй заново — или предложи новое место в ней.",
            "Һинең икенсе төшөү урыны менән бронең бар инде. Уны кире ал да яңынан бронла — йәки шунда яңы урын тәҡдим ит.", booking_id=existing.id)
    # Способ и сумму оплаты сверять не нужно: это запись «на доверии» (§8), сумма — цена × места, а места сверены ниже.
    if existing.seats != body.seats:
        raise _pickup_refusal(409, "booking_seats_conflict",
            "У тебя уже есть бронь с другим количеством мест. Отмени её и забронируй заново.",
            "Һинең икенсе һандағы урындар менән бронең бар инде. Уны кире ал да яңынан бронла.", booking_id=existing.id)
    return existing


def _active_booking(session, ride_id, passenger_id):
    return session.exec(select(Booking).where(
        Booking.ride_id == ride_id, Booking.passenger_id == passenger_id,
        Booking.status.in_([BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard]),
    )).first()


def _retry_after_booking_race(session, ride, user, body, pickup_stop, entry, meet=None, alight=None, *,
                              surcharge_rubles=None):
    existing = _active_booking(session, body.ride_id, user.id)
    if existing:
        if body.traveler_name is not None:
            ride = session.exec(select(Ride).where(Ride.id == body.ride_id).with_for_update()
                                .execution_options(populate_existing=True)).first()
            if ride is None or ride.status != RideStatus.active:
                raise herr(409, "Поездка не активна", "Сәфәр актив түгел", code="trip_inactive")
            _guard_other_traveler(ride, body)
        effective_pickup = existing.pickup_stop if body.pickup_stop is None else pickup_stop
        dropoff_stop = _resolve_dropoff_stop(ride, body.dropoff_stop, effective_pickup, entry)
        return _booking_retry(existing, body, pickup_stop, dropoff_stop, meet, alight, surcharge_rubles=surcharge_rubles)
    return None


def _checked_roadway_quote(session: Session, user: User, ride: Ride | None, body: RoadwayPinBookIn, *,
                           version: int) -> RoadwayPreviewQuote:
    result = verify_roadway_quote(session, user, ride, catalog_version=body.catalog_version,
                                 ride_terms_version=version, pickup_id=body.pickup_id, dropoff_id=body.dropoff_id)
    price = result.quote.price_rub
    if price != body.expected_price_rub:
        raise herr(409, f"Цена за место изменилась: теперь {price} ₽. Проверь условия и забронируй ещё раз.",
                   f"Урын хаҡы үҙгәрҙе: хәҙер {price} ₽. Шарттарҙы тикшер ҙә яңынан бронла.",
                   code="roadway_pin_price_changed", price=price)
    return result


def _roadway_point(quote_point: RoadwayStop | NamedAnchor, when: datetime | None) -> meeting_points.RoadwayBookingPointOut:
    is_catalog_stop = isinstance(quote_point, RoadwayStop)
    return meeting_points.RoadwayBookingPointOut(
        id=quote_point.id, kind="roadway_stop" if is_catalog_stop else "anchor",
        name_ru=quote_point.name_ru, name_ba=quote_point.name_ba,
        scheduled_at=when.replace(tzinfo=timezone.utc) if when is not None else None,
        time_source=("roadway_catalog" if is_catalog_stop else "driver_schedule") if when is not None else None,
    )


def _roadway_snapshot(result: RoadwayPreviewQuote) -> dict:
    quote = result.quote
    pickup = quote.pickup if isinstance(quote.pickup, RoadwayStop) else result.capacity_from
    dropoff = quote.dropoff if isinstance(quote.dropoff, RoadwayStop) else result.capacity_to
    return meeting_points.RoadwayBookingOut(
        catalog_version=quote.axis_version, ride_terms_version=result.ride_terms_version,
        pickup=_roadway_point(pickup, result.pickup_at), dropoff=_roadway_point(dropoff, result.dropoff_at),
        price_rub=quote.price_rub, surcharge_rub=quote.surcharge_rub, extra_m=quote.extra_m,
    ).model_dump(mode="json")


def _roadway_meeting_values(point: RoadwayStop | RoadwayAnchor) -> tuple[float, float, str, None] | None:
    return (point.latitude, point.longitude, "", None) if isinstance(point, RoadwayStop) else None


def _require_same_roadway_quote(original: RoadwayPreviewQuote, fresh: RoadwayPreviewQuote) -> None:
    # Seat CAS increments the ride version without changing the agreed point, timetable or price.
    if replace(fresh, ride_terms_version=original.ride_terms_version) != original:
        raise herr(409, "Условия безопасной точки изменились. Проверь их и забронируй ещё раз.",
                   "Хәүефһеҙ нөктә шарттары үҙгәрҙе. Уларҙы тикшер ҙә яңынан бронла.",
                   code="roadway_pin_terms_changed")


@router.get("/bookings/capabilities")
def booking_capabilities(response: Response):
    response.headers["Cache-Control"] = "no-store"
    capabilities = {"traveler_name": True}
    if ride_booking_policy.traveler_count_enabled():
        capabilities["traveler_count"] = True
    if ride_booking_policy.boarding_assistance_enabled():
        capabilities["boarding_assistance"] = True
    if baggage_fare.enabled() and ride_booking_policy.traveler_count_enabled() and settings.rideshare_booking_policy_v52:
        capabilities["baggage_surcharge"] = True
    if rideshare_child_restraint.choice_enabled():
        capabilities["child_restraint"] = True
    if rideshare_child_restraint_stock.driver_choice_enabled():
        capabilities["driver_child_restraint"] = True
    return capabilities


@router.post("/bookings/with-child-restraint/commands/v1", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
def book_with_child_restraint(body: BookingWithChildRestraintIn, user: User = Depends(current_user),
                             session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    return book(body, user, session, keyed_body)


# A counted command uses a separate endpoint so an older backend cannot ignore
# the composition fields and silently book the same seats as ordinary places.
@router.post("/bookings/with-traveler-count/commands/v1", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
def book_with_traveler_count(body: BookingWithTravelerCountIn, user: User = Depends(current_user),
                             session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    return book(body, user, session, keyed_body)


@router.post("/bookings/with-boarding-assistance-and-traveler-count/commands/v1",
             response_model=meeting_points.BookingPublicOut, dependencies=[Depends(idempotency.require_wire_command)])
def book_assisted_with_traveler_count(body: AssistedBookingWithTravelerCountIn, user: User = Depends(current_user),
                                      session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    return book(body, user, session, keyed_body)


@router.post("/bookings/with-boarding-assistance/commands/v1", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
def book_with_boarding_assistance(body: AssistedBookIn, user: User = Depends(current_user),
                                  session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    # A client must never fall back to the ordinary URL if a server does not support this request.
    return book(body, user, session, keyed_body)


# Новый клиент отправляет «Еду не я» только на этот адрес. Старый сервер ответит
# 404 и не создаст обычную бронь, даже если запрос попал на него при обновлении.
@router.post("/bookings/for-another/commands/v1", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
def book_for_another(body: BookIn, user: User = Depends(current_user), session: Session = Depends(get_session),
                     keyed_body: idempotency.KeyedBody = None):
    if body.traveler_name is None:
        raise herr(422, "Укажи имя пассажира.", "Юлсының исемен күрһәт.", code="booking_traveler_required")
    return book(body, user, session, keyed_body)


@router.post("/bookings/with-roadway-pin/commands/v1", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
def book_with_roadway_pin(body: RoadwayPinBookIn, response: Response, user: User = Depends(current_user),
                         session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    response.headers["Cache-Control"] = "private, no-store"
    return book(body, user, session, keyed_body)


@router.post("/bookings/commands/v1", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
@router.post("/bookings", response_model=meeting_points.BookingPublicOut)
def book(body: BookIn, user: User = Depends(current_user), session: Session = Depends(get_session),
         keyed_body: idempotency.KeyedBody = None):
    if keyed_body is None:
        return _book(body, user, session)
    command = keyed_body.command(idempotency.Scope.BOOKING_CREATE, body.ride_id, body)
    return idempotency.execute(session, user.id, command, lambda: _book(body, user, session, keyed=True))


def _needs_review(body: BookIn) -> bool:
    return bool(body.large_baggage or body.route_detour or body.minor_passenger or
                body.traveler_name is not None or _boarding_assistance_requested(body))


def _booking_result(session, booking, ride, user_id, keyed):
    if keyed:
        return idempotency.booking_applied(session, booking, ride, user_id)
    return meeting_points.booking_public_dto(session, booking, ride, user_id)


def _require_current_booking_terms(ride: Ride, expected_version: int | None) -> None:
    if expected_version is not None and ride.terms_version != expected_version:
        raise herr(409, "Условия поездки изменились — посмотри новые и забронируй ещё раз",
                   "Сәфәр шарттары үҙгәрҙе — яңыларын ҡара ла тағы бронла", code="ride_terms_changed")


def _guard_other_traveler(ride: Ride, body: BookIn) -> None:
    if body.traveler_name is None:
        return
    if ride.women_only:
        raise herr(*idempotency.TRAVELER_WOMEN_ONLY, code="booking_traveler_women_only")
    if body.minor_passenger and ride.no_minors:
        raise herr(*idempotency.TRAVELER_NO_MINORS, code="booking_traveler_no_minors")


def _book(body: BookIn, user: User, session: Session, *, keyed: bool = False, surcharge_rubles: int | None = None):
    if surcharge_rubles is not None and body.route_detour:
        baggage_fare.require_detour_supported(session)
    ensure_active(session, user.id, refresh=not keyed)
    # Потолок на ТЕМП бронирования. Каждая бронь будит водителя пушем, и отмена будит второй
    # раз: цикл «забронировал → отменил» давал 80 уведомлений за минуту одному человеку —
    # травля кнопкой, ровно как 300 сообщений в чате (проверено запросом, аудит 2026-08-12,
    # волна 51). Отменённые брони из счёта не исчезают: строка остаётся со статусом cancelled.
    guard_burst(session, Booking.id, Booking.created_at, Booking.passenger_id == user.id,
                per_minute=settings.flood_create_per_minute,
                ru=TOO_FAST_CREATING[0], ba=TOO_FAST_CREATING[1])
    if body.seats < 1:
        raise herr(400, "Количество мест должно быть больше 0", "Урын һаны 0-дан күберәк булырға тейеш")
    # FOR UPDATE: блокируем строку поездки на время транзакции → нет овербукинга при гонке.
    roadway_request = body if isinstance(body, RoadwayPinBookIn) else None
    lock_sqlite = (roadway_request is not None or settings.rideshare_codriver_enabled
                   or bool(settings.rideshare_detour_seasonal_branches))
    if lock_sqlite:
        ride_reschedule.lock_sqlite_ride(session, body.ride_id)
    ride = session.exec(select(Ride).where(Ride.id == body.ride_id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    roadway = None
    if roadway_request is not None:
        roadway = _checked_roadway_quote(session, user, ride, roadway_request, version=roadway_request.ride_terms_version)
    if not ride or ride.status != RideStatus.active:
        # Тут скрывать нечего (в отличие от отказа по блокировке — см. test_block_stays_a_secret):
        # поездку отменили или она уже уехала. Человек смотрит на карточку, которую открыл
        # десять минут назад, и сухое «недоступна» оставляет его гадать (волна 107).
        raise herr(400, "Поездку уже отменили или она уехала — посмотри другие в ленте",
                   "Сәфәр кире алынған йәки киткән — таҫмала башҡаларын ҡара")
    # Поездка, которая уехала давно, бронироваться не должна (аудит 2026-08-08, волна 151).
    #
    # Публикация в прошлое честно отбивается словами «Время выезда уже прошло», а бронь — нет:
    # проверялся только статус. Проверено пробой: забронировал рейс, уехавший 30 дней назад,
    # и получил 200. Человек открывает вчерашнюю карточку, старый пуш или ссылку из чата,
    # видит «ждём подтверждения» — и ждёт ответа, которого не будет: ночная уборка тихо погасит
    # бронь, а места в этой поездке всё это время числятся занятыми. Водителю при этом приходит
    # «Новая бронь» по рейсу месячной давности.
    #
    # Окно `RIDE_PAST_GRACE_HOURS` оставляем: поездка остаётся в выдаче ещё пару часов после
    # времени выезда, потому что уехать могли впритык и человек садится «на ходу».
    if ride.depart_at is not None:
        поздно = utcnow() - ride.depart_at > timedelta(hours=RIDE_PAST_GRACE_HOURS)
        if поздно:
            raise herr(400, "Эта поездка уже уехала — посмотри другие в ленте",
                       "Был сәфәр китте инде — таҫмала башҡаларын ҡара")
    if ride.driver_id == user.id:
        raise herr(400, "Нельзя бронировать собственную поездку", "Үҙ сәфәреңде бронларға ярамай")
    if is_blocked(session, user.id, ride.driver_id):
        raise herr(403, "Бронь недоступна", "Бронь мөмкин түгел")
    # Водитель на паузе за нарушения — бронь бессмысленна: подтвердить её ему закрыто (волна 9),
    # и человек просто ждал бы ответа, которого не будет. Из ленты такие поездки убраны, но
    # прямая ссылка (старый пуш, открытый экран, «поделился в чате») ленту обходит.
    # Пассажиру НЕ сообщаем, что водителя наказали, — это чужая история разбора.
    # Проверки под замком рейса не должны коммитить пересчёт профиля.
    if account_paused(session, ride.driver_id, refresh=False):
        raise herr(409, "Этот водитель сейчас не выходит в рейс. Посмотри другие поездки — рядом есть ещё.",
                   "Был водитель хәҙер юлға сыҡмай. Башҡа сәфәрҙәрҙе ҡара — яҡында тағы бар.")
    # «Только для своих» (L3) закрывает поездку ЦЕЛИКОМ, а не только ленту. Фильтр стоял на всех
    # выдачах и на отклике по заявке (requests.py: «прямой id не обходит фильтр»), а бронь его не
    # знала: лента прячет, GET /rides/{id} даёт 404 — и тут же POST /bookings проходит с 200.
    # Чужой становился полноправным участником закрытой поездки (чат, детали, телефон водителя),
    # а id взять есть откуда: они последовательные, плюс пуш «карауль маршрут» (аудит 2026-08-07).
    if getattr(ride, "only_trusted", False) and trust_level(session, user, refresh=False) < INSIDER_LEVEL:
        raise herr(403, "Поездка только для своих", "Сәфәр тик үҙ кешеләр өсөн")
    # «Только женщины» — теперь правило, а не пожелание (решение Александра, 2026-08-08).
    # Стоит РЯДОМ с «только для своих» намеренно: обе отметки закрывают поездку целиком, и
    # обе должны стоять на самой броне, а не на выдаче. Лента может спрятать, но id
    # последовательные — фильтр в списке ничего не гарантирует.
    _guard_other_traveler(ride, body)
    if getattr(ride, "women_only", False):
        guard_women_only(user, msg=MSG_WOMEN_ONLY_RIDE)
    # A new keyed request for an old route must leave a final refusal, even when
    # its former stops cannot be resolved against the current route.
    existing = _active_booking(session, ride.id, user.id)
    if existing is not None and (roadway_request is not None or existing.roadway_pin is not None):
        raise _roadway_booking_conflict(existing)
    if existing is None:
        guard_rideshare(ride.category)
        rideshare_pilot_route.require_new_route(ride.from_city, ride.to_city, ride.category, ride.waypoints)
        ride_seats.require_open_boarding(ride)
        if body.route_detour:
            rideshare_detour.require_new_passenger_detour(body.traveler_name)
    if keyed and existing is None:
        guard_delivery_ride(ride.category)
    if existing is None:
        _require_current_booking_terms(ride, body.expected_terms_version)
    child_restraint_mode = None
    if isinstance(body, BookingWithChildRestraintIn):
        child_restraint_mode = body.child_restraint_mode
        rideshare_child_restraint.require_booking_choice(ride)
    checked_waypoints = ride.waypoints
    # Где садится — разбираем ДО списания мест и до повтора (18.10.2026): незнакомое место — 400,
    # мест не тронули.
    entry = snapshot_cached()
    if roadway is not None:
        # The surrounding named stops are the seat ledger boundaries; only the catalog supplies the exact point.
        pickup_stop = _resolve_pickup_stop(ride, roadway.capacity_from.ride_name, entry)
        dropoff_stop = _resolve_dropoff_stop(ride, roadway.capacity_to.ride_name, pickup_stop, entry)
        meet = _roadway_meeting_values(roadway.quote.pickup)
        alight = _roadway_meeting_values(roadway.quote.dropoff)
    else:
        pickup_stop = _resolve_pickup_stop(ride, body.pickup_stop, entry)
        # Защита от дубля: возвращаем существующую активную бронь без повторного списания мест.
        effective_pickup = existing.pickup_stop if existing and body.pickup_stop is None else pickup_stop
        dropoff_stop = _resolve_dropoff_stop(ride, body.dropoff_stop, effective_pickup, entry)
        # Модерация пояснения может снять FOR UPDATE: после неё проверим свежий рейс под замком.
        meet = meeting_points.validate_meeting(session, ride, "pickup", body.meeting,
                                               stop_name=effective_pickup or "", user_id=user.id, entry=entry,
                                               skip_moderation=keyed)
        alight = meeting_points.validate_meeting(session, ride, "dropoff", body.alighting,
                                                 stop_name=dropoff_stop or "", user_id=user.id, entry=entry,
                                                 skip_moderation=keyed)
    if not keyed and (body.meeting is not None or body.alighting is not None):
        if lock_sqlite:
            ride_reschedule.lock_sqlite_ride(session, body.ride_id)
        ride = session.exec(select(Ride).where(Ride.id == body.ride_id)
                            .with_for_update().execution_options(populate_existing=True)).first()
        if not ride or ride.status != RideStatus.active:
            raise herr(400, "Поездку уже отменили или она уехала — посмотри другие в ленте",
                       "Сәфәр кире алынған йәки киткән — таҫмала башҡаларын ҡара")
        _guard_other_traveler(ride, body)
        _require_current_booking_terms(ride, body.expected_terms_version)
        if ride.waypoints != checked_waypoints:
            raise herr(409, "Остановки в этой поездке только что изменились — выбери заново",
                       "Туҡталыштар хәҙер генә үҙгәрҙе — яңынан һайла", code="ride_terms_changed")
        if body.traveler_name is not None or body.route_detour or body.traveler_count is not None:
            existing = _active_booking(session, ride.id, user.id)
        # Остановки той же правки рейса — точки и цены ниже считаются уже по свежей строке.
        entry = snapshot_cached()
        pickup_stop = _resolve_pickup_stop(ride, body.pickup_stop, entry)
        effective_pickup = existing.pickup_stop if existing and body.pickup_stop is None else pickup_stop
        dropoff_stop = _resolve_dropoff_stop(ride, body.dropoff_stop, effective_pickup, entry)
        # Радиус/ориентир перепроверяем по СВЕЖЕМУ рейсу (после перезахвата): модерацию не гоняем
        # дважды за одну попытку (skip_moderation) — текст тот же.
        meet = meeting_points.validate_meeting(session, ride, "pickup", body.meeting,
                                               stop_name=effective_pickup or "", user_id=user.id,
                                               entry=entry, skip_moderation=True)
        alight = meeting_points.validate_meeting(session, ride, "dropoff", body.alighting,
                                                 stop_name=dropoff_stop or "", user_id=user.id,
                                                 entry=entry, skip_moderation=True)
    if existing:
        repeat = _booking_retry(existing, body, pickup_stop, dropoff_stop, meet, alight, surcharge_rubles=surcharge_rubles)
        return _booking_result(session, repeat, ride, user.id, keyed)
    if body.minor_passenger:
        if ride.no_minors:
            raise herr(*idempotency.TRAVELER_NO_MINORS, code="booking_traveler_no_minors")
        passenger_count = body.traveler_count
        if passenger_count is None:
            passenger_count = 0 if body.large_baggage else body.seats
        if isinstance(body, BookingWithChildRestraintIn) and body.child_restraint_request is not None:
            count = body.child_restraint_request
            if count.seats + count.boosters >= passenger_count:
                passenger_count = 0
        require_minor_accompaniment(body.minor_accompanied, passenger_count)
    if body.route_detour:
        # В старом запросе модерация могла освободить замок и изменить найденную бронь.
        rideshare_detour.require_new_passenger_detour(body.traveler_name)
        rideshare_detour.require_requests_open(ride)
    guard_rideshare(ride.category)
    ride_seats.require_open_boarding(ride)
    require_codriver_consent(session, ride, user.id, body.expected_codriver_version)
    if not keyed:
        guard_delivery_ride(ride.category)
        _require_current_booking_terms(ride, body.expected_terms_version)
    policy_enabled = ride_booking_policy.uses_v52_policy(ride)
    if body.traveler_count is not None and not (policy_enabled and ride_booking_policy.traveler_count_enabled()):
        raise herr(409, "Указать число людей в этой брони пока нельзя.",
                   "Был брондә кешеләр һанын әлегә күрһәтеп булмай.", code="booking_traveler_count_unavailable")
    boarding_assistance = _boarding_assistance_requested(body)
    if boarding_assistance and (not policy_enabled or not ride_booking_policy.boarding_assistance_enabled()):
        raise herr(409, "Просьба о помощи при посадке пока недоступна.",
                   "Ултырыуҙа ярҙам һорау әлегә мөмкин түгел.", code="booking_boarding_assistance_unavailable")
    span_here = ride_seats.span(ride, pickup_stop, dropoff_stop)
    child_restraint_request = None
    if isinstance(body, BookingWithChildRestraintIn) and child_restraint_mode == "driver":
        max_travelers = body.traveler_count if body.traveler_name is None else None
        child_restraint_request = rideshare_child_restraint_stock.require_driver_request(
            session, ride, body.child_restraint_request, span_here, max_travelers or 1,
        )
    booking_time = utcnow()
    passenger_needs_review = _needs_review(body) or child_restraint_request is not None
    if (body.expected_booking_mode is not None and
            body.expected_booking_mode != ride_booking_policy.booking_mode(
                ride, booking_time, passenger_needs_review=passenger_needs_review)):
        raise ride_booking_policy.mode_changed(ride, booking_time, passenger_needs_review=passenger_needs_review)
    requires_manual = policy_enabled and ride_booking_policy.needs_manual_confirmation(
        ride, booking_time, passenger_needs_review=passenger_needs_review,
    )
    agreed_pickup_at = roadway.pickup_at if roadway is not None else None
    manual_until = ride_booking_policy.manual_request_deadline(
        ride, pickup_stop, booking_time, entry, agreed_pickup_at=agreed_pickup_at,
    ) if requires_manual else None
    if surcharge_rubles is not None and manual_until is None:
        raise baggage_fare.changed()
    personal_reservation = manual_until is None and body.traveler_name is None
    if personal_reservation:
        lock_personal_commitments(session, user.id)
        require_available_for_another_ride(session, user.id)
    instant = policy_enabled and not requires_manual
    # RS-02 Б: цена за место на СВОЁМ участке, которую человек видел перед бронью, — сверяем
    # с актуальной под тем же замком, до любого списания мест.
    seg_price = roadway.quote.price_rub if roadway is not None else ride_seats.segment_price(ride, pickup_stop, dropoff_stop)
    if body.expected_price is not None and body.expected_price != seg_price:
        raise herr(409,
                   f"Водитель изменил цену: теперь {seg_price} ₽ за место. Проверь и забронируй ещё раз",
                   f"Йөрөтөүсе хаҡты үҙгәртте: хәҙер бер урын {seg_price} ₽. Тикшер ҙә тағы бронла",
                   code="price_changed", price=seg_price)
    # Быстрая понятная проверка «мест нет» — на СВОЁМ участке (RS-02 А): место занято только
    # между посадкой и высадкой. Настоящая защита ниже: между этой строкой и списанием мест
    # может вклиниться чужая бронь.
    free_here = ride_seats.free_on(ride, span_here)
    if free_here < body.seats:
        raise herr(400, f"На твоём участке свободно мест: {max(0, free_here)}",
                   f"Һинең участкаңда буш урын: {max(0, free_here)}",
                   code="seats_not_enough", free=max(0, free_here))
    # Переднее место: водитель его предлагает и оно не обещано другому. Это быстрая понятная
    # проверка; настоящий барьер — уникальный индекс броней ниже, при сохранении.
    if body.front_seat:
        if not ride.front_seat_available:
            raise herr(409, "Водитель не предлагает переднее место — забронируй без него",
                       "Йөрөтөүсе алғы урынды тәҡдим итмәй — уныһыҙ бронла")
        if _front_seat_is_taken(session, ride.id):
            # Между existing-read и этой проверкой SQLite мог записать нашу же
            # бронь. Собственный повтор не превращаем в отказ «переднее занято».
            retry = _retry_after_booking_race(session, ride, user, body, pickup_stop, entry, meet, alight)
            if retry is not None:
                return _booking_result(session, retry, ride, user.id, keyed)
            raise herr(409, *FRONT_SEAT_TAKEN, code="front_seat_taken" if keyed else None)
    # Водителю нужен контакт сопровождающего. Проверяем до записи брони.
    guardian_name = (body.minor_guardian_name or "").strip()
    guardian_phone = (body.minor_guardian_phone or "").strip()
    if body.minor_passenger:
        if not guardian_name or not guardian_phone:
            raise herr(
                400,
                "Для поездки пассажира младше 18 укажи взрослого: имя и телефон. Он отвечает за поездку, и водителю есть кому позвонить.",
                "18-ҙән кесе юлсы өсөн оло кешене күрһәт: исеме һәм телефоны. Ул сәфәр өсөн яуаплы, водителгә шылтыратырға кем булыр.",
            )
        normalized_phone = normalize_guardian_phone(guardian_phone)
        if normalized_phone is None:
            raise herr(*idempotency.GUARDIAN_PHONE_INVALID, code="guardian_phone_invalid")
        guardian_phone = normalized_phone
    else:
        guardian_name = guardian_phone = ""   # не подросток — лишних ПДн не храним
    # RS-02 Б: сумма брони — цена СВОЕГО участка × места (цены остановок нет → полная, как раньше).
    total_price = seg_price * body.seats
    # Договорённость об оплате: способ по умолчанию — «договоримся»; сумма — из цены поездки, если не задана.
    pay_method = body.pay_method or PayMethod.negotiate
    pay_amount = _clean_pay_amount(body.pay_amount)
    if pay_amount is not None and pay_amount < total_price:
        # Сумму ниже цены объявления пассажир в одиночку не ставит (ревью 2026-10-13): водитель
        # в карточке «Подтвердить» и в пуше о брони её не видит и подтвердил бы вслепую — карта
        # списала бы «1 ₽». Торг идёт через заявку и отклик, там цену называет водитель сам.
        raise herr(403, "Сумма не может быть меньше цены поездки. Хочешь дешевле — договорись с водителем в чате",
                   "Сумма сәфәр хаҡынан кәм була алмай. Арзаныраҡ кәрәк булһа — йөрөтөүсе менән чатта килеш")
    if pay_amount is None:
        pay_amount = total_price if total_price > 0 else None
    booking = Booking(
        ride_id=ride.id, passenger_id=user.id, seats=body.seats, traveler_count=body.traveler_count,
        child_restraint_mode=child_restraint_mode,
        child_restraint_request_seats=child_restraint_request.seats if child_restraint_request else 0,
        child_restraint_request_boosters=child_restraint_request.boosters if child_restraint_request else 0,
        price=total_price, boarding_code=gen_otp(),
        status=BookingStatus.confirmed if instant else BookingStatus.pending,
        confirmed_at=booking_time if instant else None,
        manual_request_expires_at=manual_until,
        large_baggage=body.large_baggage, route_detour=body.route_detour, boarding_assistance=boarding_assistance,
        baggage_surcharge_rubles=surcharge_rubles,
        pay_method=pay_method, pay_amount=pay_amount,
        minor_passenger=bool(body.minor_passenger),
        minor_guardian_name=guardian_name, minor_guardian_phone=guardian_phone,
        traveler_name=body.traveler_name,
        front_seat=bool(body.front_seat),
        pickup_stop=pickup_stop,
        dropoff_stop=dropoff_stop,
        roadway_pin=_roadway_snapshot(roadway) if roadway is not None else None,
        # RS-03 А: точки встречи/высадки уже проверены (радиус от опоры, ориентир курируемый).
        meet_lat=meet[0] if meet else None, meet_lng=meet[1] if meet else None,
        meet_note=meet[2] if meet else "", meet_landmark_id=meet[3] if meet else None,
        alight_lat=alight[0] if alight else None, alight_lng=alight[1] if alight else None,
        alight_note=alight[2] if alight else "", alight_landmark_id=alight[3] if alight else None,
        meet_version=1 if (meet or alight) else 0,
    )
    # Место занимаем АТОМАРНО на СВОЁМ участке (RS-02 А): «мест хватает» и вычитание — одним
    # CAS-запросом по проверенной версии условий и прежнему снимку мест.
    #
    # Овербукинг и раньше был закрыт — блокировкой строки поездки в начале функции (см. выше
    # `with_for_update`). Но только на PostgreSQL: SQLite такую блокировку ИГНОРИРУЕТ, а на
    # ней работают тесты, локальная разработка и демо-база эмулятора. Там вычитание
    # оставалось обычной парой «прочитал — записал», между которой помещается чужая бронь.
    #
    # Условие внутри `UPDATE` (версия + прежний снимок + «нет живой брони этого пассажира»)
    # работает на ОБЕИХ базах: вторую бронь отсекает сама база, ноль изменённых строк →
    # мест уже нет. Блокировку строки оставляем — она сериализует остальную проверку.
    attempts_left = 3   # RS-02 А3: повтор — только с начала, с полным чтением и перепроверкой
    booking_constraints = []
    checked_version = ride.terms_version
    if body.route_detour:
        booking_constraints.append(Ride.detour_requests_closed_at.is_(None))
    if body.traveler_name is not None:
        booking_constraints.append(Ride.women_only.is_(False))
        if body.minor_passenger:
            booking_constraints.append(Ride.no_minors.is_(False))
    while True:
        if body.expected_booking_mode is not None:
            mode_checked_at = utcnow()
            if body.expected_booking_mode != ride_booking_policy.booking_mode(
                ride, mode_checked_at, passenger_needs_review=passenger_needs_review,
            ):
                raise ride_booking_policy.mode_changed(ride, mode_checked_at, passenger_needs_review=passenger_needs_review)
        require_driver_method(session, ride, pay_method)
        detour_seasonal.require_available(session, ride, detour_seasonal.stored_choices(booking),
                                          config=settings, now=utcnow())
        no_other_booking = ~select(Booking.id).where(
            Booking.ride_id == body.ride_id, Booking.passenger_id == user.id,
            Booking.status.in_([BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard]),
        ).exists()
        conditions = (Ride.status == RideStatus.active, no_other_booking, *booking_constraints)
        if requires_manual:
            reserved = ride_seats.check_manual_request(session, ride, extra_where=conditions)
        else:
            reserved = ride_seats.take(session, ride, span_here, body.seats, extra_where=conditions)
        if reserved:
            break
        if not keyed:
            session.rollback()
            if lock_sqlite:
                ride_reschedule.lock_sqlite_ride(session, body.ride_id)
        # SQLite не держит FOR UPDATE: другой запрос того же пассажира мог уже
        # записать бронь между чтением existing и UPDATE. Проверяем после отката,
        # не создавая вторую бронь и уведомление. Условие UPDATE проверяется под
        # блокировкой записи самой БД, вместе с проверкой оставшихся мест.
        retry = _retry_after_booking_race(
            session, ride, user, body, pickup_stop, entry, meet, alight, surcharge_rubles=surcharge_rubles,
        )
        if retry is not None:
            return _booking_result(session, retry, ride, user.id, keyed)
        attempts_left -= 1
        # Гонка ВЕРСИЙ, а не мест (соседняя бронь успела первой, места ещё есть): перечитываем
        # рейс и перепроверяем условия ЭТОЙ попытки — статус, цену участка и остаток.
        # Устаревшая версия клиента ловится на входе в book(), до любой попытки.
        ride = session.exec(select(Ride).where(Ride.id == body.ride_id).with_for_update()
                            .execution_options(populate_existing=True)).first()
        if ride is None or ride.status != RideStatus.active:
            raise herr(409, "Места только что разобрали", "Урындар хәҙер генә алынды")
        if body.route_detour:
            rideshare_detour.require_requests_open(ride)
        if attempts_left <= 0:
            raise herr(409, "Места только что разобрали", "Урындар хәҙер генә алынды")
        ride_seats.require_open_boarding(ride)
        if ride.waypoints != checked_waypoints:
            raise herr(409, "Остановки в этой поездке только что изменились — выбери заново",
                       "Туҡталыштар хәҙер генә үҙгәрҙе — яңынан һайла", code="ride_terms_changed")
        if requires_manual and ride.actual_departed_at is not None:
            raise herr(*ride_booking_policy.RIDE_ALREADY_DEPARTED, code="manual_booking_ride_departed")
        _guard_other_traveler(ride, body)
        require_codriver_consent(session, ride, user.id, body.expected_codriver_version)
        if personal_reservation:
            lock_personal_commitments(session, user.id)
            require_available_for_another_ride(session, user.id)
        if body.expected_terms_version is not None or body.traveler_name is not None:
            # The client approved this contract. The prepared booking belongs to the same version.
            _require_current_booking_terms(ride, checked_version)
        if roadway is not None:
            fresh_roadway = _checked_roadway_quote(session, user, ride, roadway_request, version=checked_version)
            _require_same_roadway_quote(roadway, fresh_roadway)
            fresh_seg = fresh_roadway.quote.price_rub
        else:
            fresh_seg = ride_seats.segment_price(ride, pickup_stop, dropoff_stop)
        if fresh_seg != seg_price:
            raise herr(409,
                       f"Водитель изменил цену: теперь {fresh_seg} ₽ за место. Проверь и забронируй ещё раз",
                       f"Йөрөтөүсе хаҡты үҙгәртте: хәҙер бер урын {fresh_seg} ₽. Тикшер ҙә тағы бронла",
                       code="price_changed", price=fresh_seg)
        # Маршрут успели поменять (остановка исчезла) — участок заново не выдумываем.
        свежие = parse_stops(ride, entry)
        if (pickup_stop and pickup_stop not in свежие) or (dropoff_stop and dropoff_stop not in свежие):
            raise herr(409, "Остановки в этой поездке только что изменились — выбери заново",
                       "Туҡталыштар хәҙер генә үҙгәрҙе — яңынан һайла", code="ride_terms_changed")
        if policy_enabled:
            fresh_manual = ride_booking_policy.needs_manual_confirmation(
                ride, booking_time, passenger_needs_review=passenger_needs_review,
            )
            fresh_deadline = ride_booking_policy.manual_request_deadline(
                ride, pickup_stop, booking_time, entry, agreed_pickup_at=agreed_pickup_at,
            ) if fresh_manual else None
            if fresh_manual != requires_manual or fresh_deadline != manual_until:
                raise herr(409, "Условия поездки изменились — обнови и попробуй ещё раз",
                           "Сәфәр шарттары үҙгәрҙе — яңырт та тағы ҡабатла", code="ride_terms_changed")
        if ride_seats.free_on(ride, span_here) < body.seats:
            raise herr(409, "Места только что разобрали", "Урындар хәҙер генә алынды")
    if roadway is not None:
        session.refresh(ride)
        fresh_roadway = _checked_roadway_quote(session, user, ride, roadway_request,
                                               version=checked_version + int(not requires_manual))
        _require_same_roadway_quote(roadway, fresh_roadway)
    if manual_until is not None and utcnow() >= manual_until:
        raise herr(*ride_booking_policy.WINDOW_CLOSED, code="manual_booking_window_closed")
    session.add(booking)
    try:
        if keyed:
            session.flush()
        else:
            session.commit()
    except IntegrityError:
        # Две заявки на переднее в одно мгновение: проверку выше обе прошли, а вторую
        # отсекла база (uq_booking_front_seat_live). Откат возвращает и списанные места.
        if not keyed:
            session.rollback()
        if body.front_seat:
            raise herr(409, *FRONT_SEAT_TAKEN, code="front_seat_taken" if keyed else None)
        raise
    session.refresh(booking)
    session.refresh(ride)   # объект в памяти помнит прежнее число мест — перечитываем
    if keyed:
        if surcharge_rubles is not None:
            breakdown = baggage_fare.current_breakdown(session, booking, ride)
            if breakdown is None:
                raise baggage_fare.changed()
            baggage_fare.record_acceptance(session, booking, ride, user.id, breakdown)
        flags = tuple(moderate_text((point.note or "").strip()[:120], check_contact=False)
                      for point in (body.meeting, body.alighting) if point is not None)
        def after_commit():
            for flag in flags:
                record_open_text_flag(flag, user.id, place="meeting_note", ref_id=booking.id, session=session)
            _notify_new_booking(session, booking, ride, user, bool(meet or alight))

        return idempotency.booking_applied(session, booking, ride, user.id, after_commit=after_commit)
    _notify_new_booking(session, booking, ride, user, bool(meet or alight))
    return meeting_points.booking_public_dto(session, booking, ride, user.id)


def _notify_new_booking(session: Session, booking: Booking, ride: Ride, user: User, meeting_set: bool) -> None:
    if ride_seats.holds_seat(booking):
        notify_map_changed()
    # Уведомление + push водителю о новой брони.
    #
    # У поездки «только женщины» напоминаем водителю, что решение за ним. Сервер эту отметку
    # проверить НЕ МОЖЕТ: пола пассажира у нас нет вообще — ни поля, ни вопроса при регистрации
    # (аудит 2026-08-08). Значит настоящий гейт здесь один — подтверждение брони водителем,
    # и он должен знать, что именно подтверждает. Строчка в пуше стоит дёшево, а женщина,
    # выбравшая такую поездку, рассчитывает именно на эту проверку.
    owner_name = user.name or "Пассажир"
    pax_ru = f"{owner_name} бронирует за другого" if booking.traveler_name is not None else owner_name
    pax_ba = f"{owner_name} башҡа кеше өсөн бронлай" if booking.traveler_name is not None else owner_name
    route = f"{ride.from_city} → {ride.to_city}"
    # Обе пометки нужны, и обе — про одно: решение «беру или нет» водитель принимает ЗАРАНЕЕ,
    # а не у машины, когда отказать уже некрасиво. Подросток — из волны про несовершеннолетних,
    # «только женщины» — из аудита безопасности; при слиянии веток 2026-08-12 сведены вместе.
    minor_ru = " · младше 18, со взрослым на связи" if booking.minor_passenger else ""
    minor_ba = " · 18-ҙән кесе, оло кеше бәйләнештә" if booking.minor_passenger else ""
    women_hint_ru = " · поездка «только женщины» — подтверди, если подходит" if ride.women_only else ""
    women_hint_ba = " · «тик ҡатын-ҡыҙ» сәфәре — тура килһә, раҫла" if ride.women_only else ""
    front_ru = " · просит переднее место" if booking.front_seat else ""
    front_ba = " · алғы урынды һорай" if booking.front_seat else ""
    baggage_ru = " · крупный багаж" if booking.large_baggage else ""
    baggage_ba = " · ҙур багаж" if booking.large_baggage else ""
    detour_ru = " · нужен заезд" if booking.route_detour else ""
    detour_ba = " · юлдан ситкә инеү кәрәк" if booking.route_detour else ""
    # Садится на остановке — пометка БЕЗ названия села (P3): пуш «Новая бронь» не прячется на
    # экране блокировки, а название села пассажирки — не для чужих глаз у телефона водителя.
    # Само место водитель видит в приложении (`/driver/bookings`, детали брони).
    stop_ru = " · посадка по пути" if booking.pickup_stop else ""
    stop_ba = " · юл ыңғайында ултыра" if booking.pickup_stop else ""
    # RS-03 А: точное место указано — знак водителю без координат и без текста пояснения
    # (пуш виден на экране блокировки; само место откроется после подтверждения).
    meet_ru = " · место встречи указано" if meeting_set else ""
    meet_ba = " · осрашыу урыны күрһәтелгән" if meeting_set else ""
    push_notification(
        session, ride.driver_id, "booking",
        "Новая бронь", "Яңы бронь",
        f"{pax_ru}: {route}, мест {booking.seats}{stop_ru}{front_ru}{minor_ru}{women_hint_ru}{meet_ru}{baggage_ru}{detour_ru}",
        f"{pax_ba}: {route}, {booking.seats} урын{stop_ba}{front_ba}{minor_ba}{women_hint_ba}{meet_ba}{baggage_ba}{detour_ba}",
        ref_kind="booking", ref_id=booking.id,
    )


def _traveler_details(booking: Booking, ride: Ride, visible: bool) -> dict:
    name = booking.traveler_name if visible else None
    # Короткий срок ответа ограничивает видимость уже показанного имени при потере сети.
    remaining = 30_000 if name is not None else None
    if name is not None and booking.status == BookingStatus.done:
        deadline = completed_booking_contacts_deadline(booking, ride)
        if deadline is not None:
            remaining = max(0, min(remaining, int((deadline - utcnow()).total_seconds() * 1000)))
        if remaining == 0:
            name = None
    return {"traveler_name": name, "traveler_name_remaining_ms": remaining}


@router.get("/bookings/{booking_id}/completed-traveler")
def completed_traveler(booking_id: int, response: Response, user: User = Depends(current_user),
                       session: Session = Depends(get_session)):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    response.headers["Cache-Control"] = "no-store"
    role = "driver" if ride.driver_id == user.id else "passenger"
    visible = booking.status == BookingStatus.done and booking_contacts_open(booking, ride)
    return {"booking_id": booking.id, "role": role, **_traveler_details(booking, ride, visible)}


def _completed_contact_remaining_ms(booking: Booking, ride: Ride, now: datetime) -> Optional[int]:
    if booking.status != BookingStatus.done:
        return None
    deadline = completed_booking_contacts_deadline(booking, ride)
    return max(0, int((deadline - now).total_seconds() * 1000)) if deadline is not None else None


def _completed_phone_value(peer: User | None) -> str | None:
    return normalize_guardian_phone(peer.phone or "") if peer else None


@router.get("/bookings/{booking_id}/completed-contact")
def completed_contact(
    booking_id: int,
    response: Response,
    include_phone: bool = False,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Read only the completed trip's contact window and the explicitly requested phone."""
    response.headers["Cache-Control"] = "no-store"
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if booking.status != BookingStatus.done:
        raise herr(409, "Доступно после завершения поездки", "Сәфәр тамамланғандан һуң мөмкин")

    is_driver = ride.driver_id == user.id
    peer_id = booking.passenger_id if is_driver else ride.driver_id
    now = timeutil.utcnow()
    deadline = completed_booking_contacts_deadline(booking, ride)
    unblocked = not is_blocked(session, user.id, peer_id)
    window_open = deadline is not None and now <= deadline and unblocked
    phone = None
    if include_phone and window_open and booking_contacts_open(booking, ride, now):
        if not (is_driver and booking.minor_passenger):
            peer = session.get(User, peer_id)
            phone = _completed_phone_value(peer)
    return {
        "booking_id": booking.id,
        "role": "driver" if is_driver else "passenger",
        "can_send_message": window_open,
        "completed_contact_remaining_ms": (
            max(0, int((deadline - now).total_seconds() * 1000)) if window_open else None
        ),
        "phone": phone,
    }


@router.get("/bookings/{booking_id}/replacement-rides", response_model=rideshare_replacement.ReplacementOut,
            response_model_exclude_unset=True)
def booking_replacement_rides(booking_id: int, response: Response, user: User = Depends(current_user),
                              session: Session = Depends(get_session)):
    response.headers["Cache-Control"] = "no-store"
    return rideshare_replacement.search(session, booking_id, user, utcnow())


@router.post("/bookings/{booking_id}/replacement-support", response_model=rideshare_replacement.ReplacementSupportOut)
def booking_replacement_support(booking_id: int, response: Response,
                                cred: HTTPAuthorizationCredentials = Depends(bearer),
                                session: Session = Depends(get_session)):
    user, _ = lock_authenticated_user(cred, session, no_key_update=True)
    response.headers["Cache-Control"] = "no-store"
    return rideshare_replacement.ReplacementSupportOut(
        ticket_id=rideshare_replacement.create_support_ticket(session, booking_id, user, utcnow()),
    )


@router.get("/bookings/{booking_id}/details", response_model=BookingDetailsOut)
def booking_details(booking_id: int, response: Response, user: User = Depends(current_user),
                    session: Session = Depends(get_session)):
    """Приватные детали брони для экрана «Детали поездки».

    Публичная карточка поездки не должна раскрывать телефон и точную точку встречи.
    Здесь эти данные доступны только участникам брони и только после подтверждения
    водителем (confirmed/onboard/done).
    """
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    response.headers["Cache-Control"] = "no-store"
    _ensure_route_coords(session, ride)
    driver = session.get(User, ride.driver_id)
    passenger = session.get(User, booking.passenger_id)
    profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == ride.driver_id)).first()
    driver_car = f"{profile.car_make} {profile.car_model}".strip() if profile else ""
    now = timeutil.utcnow()
    unlocked = booking_contacts_open(booking, ride, now)
    is_driver = ride.driver_id == user.id
    in_transit = cancelled_in_transit(booking)
    # После отмены до посадки путь к разбору остаётся в приватных деталях брони.
    can_report_overbooking = (
        not is_driver and not in_transit and booking.status == BookingStatus.cancelled
        and rideshare_overbooking.reportable_booking(booking, ride)
        and booking.cancelled_at is not None and booking.cancelled_at + PROBLEM_REPORT_WINDOW > now
    )
    # Машина и госномер остаются у пассажира, которого высадили в пути (23.10.2026): по ним родные
    # и полиция ищут машину — в окне связи после поездки, не навсегда. Телефон водителя — нет:
    # связь после отмены — через SOS и разбор.
    car_deadline = transit_cancel_car_deadline(booking)
    transit_car_open = car_deadline is not None and now <= car_deadline
    passenger_in_transit = in_transit and not is_driver
    if passenger_in_transit:
        recorded_vehicle = boarding_vehicle.after_cancellation(booking, now)
        driver_car = f"{recorded_vehicle.get('make', '')} {recorded_vehicle.get('model', '')}".strip()
        driver_plate = recorded_vehicle.get("plate", "")
        driver_car_color = recorded_vehicle.get("color", "")
    else:
        driver_plate = (profile.car_plate or "") if unlocked and profile else ""
        driver_car_color = (profile.car_color or "") if unlocked and profile else ""
    cancelled_car_remaining_ms = (
        (car_deadline - now) // timedelta(milliseconds=1)
        if passenger_in_transit and car_deadline is not None and transit_car_open else None
    )
    # Контакты взрослого за подростка — водителю, пока бронь ЖИВАЯ. Отменённая ничего не
    # открывает: см. комментарий у полей ниже.
    # Завершённая поездка тоже перестаёт открывать контакты взрослого (волна 160). Отменённую
    # закрыли раньше, а `done` — это статус навсегда: спустя год водитель открывал старую бронь
    # и видел телефон мамы. Она в приложении не зарегистрирована, согласия не давала и удалить
    # свой номер не может никак. После поездки держим то же окно, что и для телефона самого
    # пассажира: пока идёт разбор и связь ещё нужна — открыто, дальше закрыто.
    traveler_visible = (
        booking.status != BookingStatus.cancelled
        and (booking.status != BookingStatus.done or unlocked)
        and not (is_driver and ride_control_call.review_hides_trip(booking, ride))
    )
    driver_traveler_visible = is_driver and traveler_visible
    # Место посадки: пассажиру — своё всегда; водителю — по правилу контактов взрослого (живая бронь
    # и недавно завершённая), как в `/driver/bookings` (P3).
    entry = snapshot_cached()
    has_stops = ride_has_stops_raw(ride, entry)
    pickup_stop = booking.pickup_stop if has_stops else ""
    dropoff_stop = booking.dropoff_stop
    if is_driver and not driver_traveler_visible:
        pickup_stop = None
        dropoff_stop = None
    # Бронь на остановке: место встречи — сама остановка, пин начала маршрута ей не отдаём (он про
    # другую точку, часто у дома водителя).
    on_stop = has_stops and bool(booking.pickup_stop)
    roadway_pickup = ride_timetable.roadway_has_pin(booking, "pickup")
    # Оценка (решение 24.10.2026): у отменённой в пути пассажир оценивает водителя прямо на экране
    # «Поездку отменили в пути» — квитанции у отменённой нет. Та же проверка, что у /rate (кто, срок,
    # пауза). Живую бронь не считаем вовсе — её детали опрашивают по ходу поездки, лишние запросы ни к чему.
    rateable = booking_rating_open(booking, ride, user.id)
    my_rating = _my_rating_of(session, booking.id, user.id) if rateable else None
    show_crew = booking.status != BookingStatus.cancelled or transit_car_open
    crew_fields = private_crew_cards(session, [ride.id]).get(ride.id, {}) if show_crew else {}
    phone_unlocked = unlocked
    driver_phone = driver.phone if driver else ""
    passenger_phone = passenger.phone if passenger else ""
    if booking.status == BookingStatus.done:
        peer_id = booking.passenger_id if is_driver else ride.driver_id
        phone_unlocked = unlocked and not is_blocked(session, user.id, peer_id)
        driver_phone = _completed_phone_value(driver) or ""
        passenger_phone = _completed_phone_value(passenger) or ""
    guardian_contact_visible = driver_traveler_visible
    if booking.status == BookingStatus.done:
        guardian_contact_visible = guardian_contact_visible and phone_unlocked
    elif guardian_contact_visible and (booking.minor_guardian_name or booking.minor_guardian_phone):
        guardian_contact_visible = not is_blocked(session, user.id, booking.passenger_id)
    return {
        "booking_id": booking.id,
        "codriver": crew_fields.get("codriver"),
        "codriver_crew_version": crew_fields.get("codriver_crew_version"),
        "ride_id": ride.id,
        "role": "driver" if ride.driver_id == user.id else "passenger",
        "status": booking.status.value if hasattr(booking.status, "value") else booking.status,
        "manual_request_expires_at": booking.manual_request_expires_at,
        "large_baggage": booking.large_baggage,
        "baggage_surcharge_requested": booking.baggage_surcharge_rubles is not None,
        "route_detour": booking.route_detour,
        "boarding_assistance": ride_booking_policy.boarding_assistance_visible(booking),
        "contact_unlocked": unlocked,
        "completed_contact_remaining_ms": _completed_contact_remaining_ms(booking, ride, now) if unlocked else None,
        "from_city": ride.from_city,
        "to_city": ride.to_city,
        "depart_at": ride.depart_at.isoformat() if ride.depart_at else "",
        "seats": booking.seats,
        **meeting_points.booking_party_fields(
            booking, child_restraint_terms_version=ride.terms_version if is_driver else None,
        ),
        "price": booking.price,
        "pay_method": booking.pay_method.value if hasattr(booking.pay_method, "value") else booking.pay_method,
        "pay_amount": booking.pay_amount,
        "driver_pay_methods": methods_for_driver(session, ride.driver_id) if passenger_ride(ride) else [],
        "driver_name": (driver.name if driver and driver.name else "Водитель"),
        "passenger_name": (passenger.name if passenger and passenger.name else "Пассажир"),
        **_traveler_details(booking, ride, traveler_visible),
        # Подросток — нет: у водителя прямая связь со взрослым (minor_guardian_phone), а не с ребёнком
        # (правило Q14, decisions.md; ревью Opus 23.10, P1-2).
        "passenger_phone": passenger_phone if phone_unlocked and is_driver and not booking.minor_passenger else "",
        "declined": booking.cancel_reason == "driver_declined",
        "driver_verified": bool(driver.verified) if driver else False,
        "driver_phone": driver_phone if phone_unlocked else "",
        "driver_car": driver_car,
        # Госномер — как в такси (instant_service), где это уже закрыто: «белая Гранта» у подъезда
        # ничего не доказывает. В попутке риск выше: у такси машину назначает сервер, а тут
        # пассажир идёт к машине, которую выбрал сам по объявлению. Разбор конкурентов
        # 2026-08-07: у BlaBlaCar приезжала ДРУГАЯ машина с другим человеком за рулём, и сверить
        # было нечем. Отдаём только участникам и только после подтверждения брони (ПДн).
        "driver_plate": driver_plate,
        "driver_car_color": driver_car_color,
        "cancelled_car_remaining_ms": cancelled_car_remaining_ms,
        # Пометку видят оба; контакты взрослого — только водителю (и сразу, ещё до подтверждения:
        # именно на этих данных он и решает, берёт ли ответственность).
        #
        # Но ОТМЕНЁННАЯ бронь их больше не открывает (аудит 2026-08-12, волна 53). Решать уже
        # нечего, поездки не будет — а это телефон человека, который в приложении не
        # зарегистрирован, согласия не давал и убрать свои данные не может. Правило «сделки нет —
        # контактов нет» действовало для телефона самого пассажира (`unlocked`), а тут его
        # забыли: пассажир отменял бронь через минуту, и номер мамы оставался у водителя.
        "minor_passenger": bool(booking.minor_passenger),
        "minor_guardian_name": booking.minor_guardian_name if guardian_contact_visible else "",
        "minor_guardian_phone": booking.minor_guardian_phone if guardian_contact_visible else "",
        "front_seat": bool(booking.front_seat),
        "cancelled_in_transit": in_transit,
        "overbooking_report_driver_id": ride.driver_id if can_report_overbooking else None,
        "detour_report_available": (
            not is_driver and booking.status == BookingStatus.cancelled
            and bool(rideshare_detour_cases.report_options(booking, ride, now))
        ),
        "schedule_offer": None if is_driver else ride_reschedule.offer_payload(booking),
        "cancelled_in_transit_at": booking.cancelled_at if in_transit and not is_driver else None,
        **_boarding_undo_fields(booking),
        "onboard_at": booking.onboard_at,
        "can_rate": rateable and rating_allowed_now(session, user.id, ride.depart_at),
        "my_stars": int(my_rating.stars) if my_rating else 0,   # только СВОЯ оценка, чужую не отдаём
        "pickup_stop": pickup_stop,
        "dropoff_stop": dropoff_stop,
        "ride_has_stops": has_stops,
        "pickup": ((booking.pickup_stop if on_stop else ride.pickup) if unlocked and not roadway_pickup else ""),
        "pickup_lat": ride.pickup_lat if unlocked and not on_stop and not roadway_pickup else None,
        "pickup_lng": ride.pickup_lng if unlocked and not on_stop and not roadway_pickup else None,
        # Координаты концов маршрута не раскрывают точную встречу: это город/маршрут,
        # нужен Android-клиенту для настоящей карты вместо мок-превью.
        "from_lat": ride.from_lat,
        "from_lng": ride.from_lng,
        "to_lat": ride.to_lat,
        "to_lng": ride.to_lng,
        # RS-03 А: точки встречи/высадки — по политике зрителя (водитель — только confirmed/onboard).
        **meeting_points.details_meeting_fields(session, booking, ride, user.id),
    }


class PayAgreementIn(BaseModel):
    pay_method: Optional[PayMethod] = None   # None = не менять способ
    pay_amount: Optional[int] = None         # None = не менять сумму


@router.post("/bookings/{booking_id}/pay-agreement")
def set_pay_agreement(booking_id: int, body: PayAgreementIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Записать договорённость обеих сторон; этот запрос не проводит платёж.

    Сумма меняется до выставления счёта/оплаты. Повтор той же суммы и запись способа
    допустимы после них; уже созданный счёт и квитанцию нельзя менять задним числом.
    """
    # Сериализуем правку с созданием счёта. Payment здесь только читаем:
    # применение оплаты блокирует Payment → Booking, обратный порядок опасен.
    booking = lock_booking_payment(session, booking_id)
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    amount = _clean_pay_amount(body.pay_amount) if body.pay_amount is not None else None
    if booking.baggage_surcharge_rubles is not None and amount is not None and amount != booking.price:
        raise herr(409, "В этой брони доплата за багаж согласуется отдельно.",
                   "Был брондә багаж өсөн өҫтәмә хаҡ айырым килешелә.", code="booking_baggage_fare_separate")
    current_amount = booking.pay_amount if booking.pay_amount is not None else booking.price
    if ((amount is not None and amount != current_amount) or
            (body.pay_method is not None and body.pay_method != booking.pay_method)):
        check_direct_payment_allowed(session, booking_id)
    if amount is not None and amount != current_amount:
        issued = session.exec(select(Payment.id).where(
            Payment.booking_id == booking.id, Payment.purpose == "booking",
            Payment.status.in_(["pending", "succeeded"]),
        )).first()
        if booking.paid or issued is not None:
            raise herr(409, "Счёт уже выставлен. Сумму изменить нельзя.",
                       "Иҫәп инде сығарылған. Сумманы үҙгәртеп булмай.")
        # Ниже цены поездки сумму опускает только водитель. Раньше любая сторона писала любую
        # цифру: пассажир после поездки ставил «договорились на 1 ₽», карта списывала 1 ₽ вместо
        # цены, бронь считалась оплаченной, водителю зачислялся 1 ₽ — и он нигде на это не
        # соглашался (ревью 2026-10-12, P2, спит до ЮKassa). Скидку даёт водитель — он её и
        # записывает. Поднять может любой: пассажир — чаевые, водитель — доплату за багаж (сумму
        # к списанию пассажир видит и подтверждает в банке). Свою надбавку пассажир может
        # откатить — но не ниже цены поездки и не ниже скидки, которую дал водитель.
        floor = min(booking.price or 0, current_amount or 0)
        if amount < floor and ride.driver_id != user.id:
            raise herr(403, "Снизить сумму может только водитель — попроси его поменять",
                       "Сумманы тик йөрөтөүсе генә кәметә ала — унан үҙгәртеүен һора")
    if body.pay_method is not None:
        if ride.driver_id != user.id:
            require_driver_method(session, ride, body.pay_method)
        booking.pay_method = body.pay_method
    if amount is not None:
        booking.pay_amount = amount
    session.add(booking)
    session.commit()
    session.refresh(booking)
    return {
        "ok": True,
        "pay_method": booking.pay_method.value if hasattr(booking.pay_method, "value") else booking.pay_method,
        "pay_amount": booking.pay_amount,
    }


@router.get("/bookings/{booking_id}/boarding-code")
def boarding_code(booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Код посадки брони — виден ТОЛЬКО участникам (пассажир/водитель). Пассажир называет код,
    водитель сверяет → подтверждение «та самая машина/человек» (доверие «между своими»)."""
    booking, _ride = booking_and_ride_for_user(session, booking_id, user)
    return {"code": booking.boarding_code or ""}


def _rating_allowed(session: Session, user_id: int, happened_at) -> bool:
    """Те же проверки, что у /rate: срок 60 дней и пауза аккаунта (`rating_service.rating_allowed_now`)."""
    return rating_allowed_now(session, user_id, happened_at)


def _my_rating_of(session: Session, booking_id: int, user_id: int) -> Optional[Rating]:
    """Только СВОЯ оценка по брони: чужая остаётся анонимной и влияет лишь на агрегат."""
    return session.exec(select(Rating).where(Rating.booking_id == booking_id, Rating.rater_id == user_id)).first()


@router.get("/trips/{booking_id}/receipt")
def trip_receipt(booking_id: int, response: Response, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Квитанция завершённой поездки (по брони): маршрут, дата/время, сумма и способ оплаты,
    имя водителя. Только участник брони (пассажир/водитель) — анти-IDOR. Незавершённая → 409.

    Без лишних ПДн: телефон водителя тут НЕ отдаём (квитанция — это про поездку и деньги,
    контакт есть в деталях брони). Сумма — договорённость об оплате (pay_amount) либо цена брони."""
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if booking.status != BookingStatus.done:
        raise herr(409, "Квитанция появится после завершения поездки",
                   "Квитанция сәфәр тамамланғандан һуң күренәсәк")
    driver = session.get(User, ride.driver_id)
    passenger = session.get(User, booking.passenger_id)
    role = "driver" if ride.driver_id == user.id else "passenger"
    counterparty = passenger if role == "driver" else driver
    # Возвращаем только СВОЮ оценку. Чужая остаётся анонимной и влияет лишь на агрегат.
    # Это позволяет экрану после поездки честно восстановить уже отправленные звёзды.
    my_rating = _my_rating_of(session, booking.id, user.id)
    amount = booking.pay_amount if booking.pay_amount is not None else booking.price
    # Исторический выбор не восстанавливаем из нынешнего маршрута/справочника: NULL и "" различаются.
    # Пассажир видит свои места; водителю — то же окно связи, что в деталях и списке броней.
    response.headers["Cache-Control"] = "no-store"
    now = timeutil.utcnow()
    segment_visible = role != "driver" or booking_contacts_open(booking, ride, now)
    detour_fare = saved_detour_fare_receipt(session, booking, ride)
    baggage_receipt = baggage_fare.saved_receipt(session, booking, ride)
    return {
        "booking_id": booking.id,
        "ride_id": ride.id,
        "role": role,
        "completed_contact_remaining_ms": _completed_contact_remaining_ms(booking, ride, now) if role == "driver" and segment_visible else None,
        "from_city": ride.from_city,
        "to_city": ride.to_city,
        "pickup_stop": booking.pickup_stop if segment_visible else None,
        "dropoff_stop": booking.dropoff_stop if segment_visible else None,
        "depart_at": ride.depart_at.isoformat() if ride.depart_at else "",
        "seats": booking.seats,
        "card_payment": False,
        "amount": amount,                       # ₽; договорённость (pay_amount) или цена брони
        "pay_method": booking.pay_method.value if hasattr(booking.pay_method, "value") else booking.pay_method,
        "paid": bool(booking.paid),
        **({"detour_fare_agreement": detour_fare} if detour_fare is not None else {}),
        **({"baggage_fare_agreement": baggage_receipt} if baggage_receipt is not None else {}),
        "card_payment_obligation": booking_has_bank_obligation(session, booking.id),
        "driver_name": (driver.name if driver and driver.name else "Водитель"),
        "driver_verified": bool(driver.verified) if driver else False,
        "counterparty_name": (counterparty.name if counterparty and counterparty.name else
                              ("Пассажир" if role == "driver" else "Водитель")),
        "my_stars": int(my_rating.stars) if my_rating else 0,
        "my_rating_tags": (my_rating.tags or "") if my_rating else "",
        # Срок оценки ещё открыт (как проверяет /rate): квитанция предлагает «Оценить водителя»
        # тому, кто пропустил экран «Поездка завершена» (приёмка 18.10, п.7).
        "can_rate": _rating_allowed(session, user.id, ride.depart_at),
        # Вторая сторона — для «Сообщить о проблеме» пассажира (разбор по брони, POST /incidents).
        "counterparty_id": counterparty.id if counterparty else 0,
        "problem_report_sec": problem_report_left(booking, ride) if role == "passenger" else 0,
    }


def _alone_with_driver(session: Session, booking: Booking, ride: Ride, user: User) -> bool:
    """Пассажир ехал не один, а теперь остался в машине один на один с водителем.

    Отдельная история на 849 голосов (r/india): девушка ехала с водителем и второй пассажиркой;
    как только ту высадили, водитель начал приставать. Она доплатила сверху и промолчала — лишь
    бы доехать без конфликта. Момент, когда салон пустеет, и есть точка, где человек становится
    уязвим, а SOS в этот момент как раз не нажимают: боятся «поднимать шум из-за слов».

    Считаем: у поездки БЫЛИ другие попутчики (не отменённые брони, кроме моей), а сейчас
    активных, кроме меня, нет. Тогда клиент тихо, БЕЗ пуша и звука, предложит поделиться
    поездкой с близким. Водителю это не видно и обвинением не является.

    Только для пассажира в активной броне: водителю флаг бессмыслен, в завершённой — поздно.
    """
    if ride.driver_id == user.id:
        return False
    if booking.status not in (BookingStatus.confirmed, BookingStatus.onboard):
        return False
    others = session.exec(
        select(Booking).where(
            Booking.ride_id == ride.id,
            Booking.id != booking.id,
            Booking.status != BookingStatus.cancelled,
        )
    ).all()
    if not others:
        return False       # изначально ехал(а) один(на) — это не перемена, напоминать не о чем
    return not any(o.status in (BookingStatus.confirmed, BookingStatus.onboard) for o in others)


def _child_restraint_refusal_fields(session: Session, booking: Booking, ride: Ride, *, is_driver: bool) -> dict:
    if (not booking.control_call_review_pending
            and rideshare_child_restraint.enabled_for(booking, ride, is_driver=is_driver)
            and rideshare_child_restraint.at_boarding(booking, ride)
            and not booking_has_bank_obligation(session, booking.id)):
        field = "child_restraint_refusal_available" if is_driver else "promised_child_restraint_refusal_available"
        return {field: True, "meeting_version": booking.meet_version}
    return {}


@router.get("/bookings/{booking_id}/role")
def booking_role(booking_id: int, response: Response, user: User = Depends(current_user),
                 session: Session = Depends(get_session)):
    """Роль текущего юзера в брони — водитель/пассажир. Экран активной поездки показывает
    нужные кнопки статуса (водитель: «выехал/подъезжаю/сел/завершить»; пассажир — после отметки
    водителя «доехал/завершить», до неё — «Водитель отметит посадку»)."""
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    # + статус и подфаза → экран активной поездки опрашивает это и показывает пассажиру live-баннер
    # «водитель выехал/подъезжает» (раньше это приходило только пушем, в UI не обновлялось).
    is_driver = ride.driver_id == user.id
    in_transit = cancelled_in_transit(booking)
    response.headers["Cache-Control"] = "no-store"
    now = utcnow()
    detour_options = [] if is_driver else rideshare_detour_cases.report_options(booking, ride, now)
    pickup_paused = booking.status == BookingStatus.confirmed and "pickup" in detour_seasonal.paused_sides(
        session, ride, {"pickup": detour_seasonal.stored_choices(booking)["pickup"]}, config=settings, now=now,
    )
    return {
        "alone_with_driver": _alone_with_driver(session, booking, ride, user),
        "role": "driver" if is_driver else "passenger",
        "status": booking.status,
        "driver_phase": "" if pickup_paused and booking.driver_phase == "arriving" else booking.driver_phase,
        # true = сервер сам сверил «подъезжаю» с GPS водителя. Пассажир видит «подтверждено по GPS»
        # и знает, что машина правда рядом, а не «уже почти» на словах.
        "arrival_verified": bool(booking.arrival_verified) and not pickup_paused,
        # Вторая сторона брони: пассажиру — водитель, водителю — пассажир. Пассажир, который ждёт
        # отметки «Сел», открывает по ней «Сообщить о проблеме» (разбор POST /incidents).
        "peer_id": booking.passenger_id if is_driver else ride.driver_id,
        **({"detour_report_options": detour_options} if detour_options else {}),
        **_child_restraint_refusal_fields(session, booking, ride, is_driver=is_driver),
        # Сколько секунд водитель ещё может отменить свою отметку «Сел» (пассажиру всегда 0).
        "boarding_undo_sec": _boarding_undo_request_left(booking) if is_driver else 0,
        **_boarding_undo_fields(booking),
        "onboard_at": booking.onboard_at,
        # Сколько ещё пассажиру показывать «Сообщить о проблеме» после завершения (водителю 0).
        "problem_report_sec": 0 if is_driver else problem_report_left(booking, ride),
        **(_no_show_fields(ride, booking) if is_driver and (booking.control_call_review_pending or (
            booking.status == BookingStatus.confirmed and not pickup_paused and ride_control_call.applies(ride, booking)
        )) else {}),
        # Отменена, когда пассажир был в машине (23.10.2026): экран остаётся и ведёт к SOS.
        "cancelled_in_transit": in_transit,
        "cancelled_in_transit_at": booking.cancelled_at if in_transit and not is_driver else None,
    }


class DriverStatusIn(BaseModel):
    status: str  # departed | arriving | boarded | done
    meeting_version: int | None = Field(default=None, ge=0, strict=True)


_ARRIVAL_STALE_CODE = "meeting_point_stale"
_ARRIVAL_STALE = (409, "Место только что изменилось — проверь снова", "Урын хәҙер генә үҙгәрҙе — тағы ҡара")


def _pickup_point(ride: Ride) -> Optional[tuple]:
    """Куда водитель должен подъехать — ТОЛЬКО точный пин точки сбора.

    Центр города сюда намеренно НЕ подставляем: Уфа больше 20 км в поперечнике, и водитель,
    честно забирающий пассажира в Черниковке, оказался бы «в 12 км от центра» и получил отказ.
    Нет пина — нет проверки; лучше пропустить обман, чем остановить честного.
    """
    if ride.pickup_lat is not None and ride.pickup_lng is not None:
        return (ride.pickup_lat, ride.pickup_lng)
    return None


def _verify_arrival(session: Session, booking: Booking, ride: Ride,
                    target_override: Optional[tuple] = None) -> Optional[float]:
    """Сверить «подъезжаю» с живым GPS водителя. Возвращает расстояние в метрах или None.

    None = проверить нечем (выключено рубильником, нет пина подачи, Redis молчит или водитель
    ещё не прислал ни одного кадра). Тогда пропускаем как раньше — доверяем слову. Блокируем
    только когда ТОЧНО знаем, что водитель далеко: ложный отказ дороже пропущенного обмана.

    Цель — `target_override` (RS-03 В: точная точка встречи брони), иначе пин подачи.

    Точки — все свежие точки водителя по ЛЮБОЙ подтверждённой брони этого рейса
    (`livepos.driver_points_for_ride`, 18.10.2026), а не только по этой: водитель открыл поездку
    брони A, а «Подъезжаю» жмёт по брони B — кэш B пуст, и раньше проверка молча пропускала.
    Сверяем БЛИЖАЙШУЮ к пину: второе устройство водителя дома (планшет с открытой бронью) не
    должно давать ложный отказ тому, кто правда у подъезда (приёмка PR0, P2). Плюс точка по рейсу
    (`with_ride_point`, приёмка PR186, A1): водитель открыл бронь, чьё окно ещё закрыто, — в кэш
    брони точка не легла, а проверить его слово всё равно есть чем. (С 24.10.2026 ту же точку по
    рейсу читает и `location.driver_point_for_booking` — последним запасом, по правилам брони.)
    """
    if not settings.arrival_verify_enabled:
        return None
    target = target_override or _pickup_point(ride)
    if target is None:
        return None
    return _nearest_m(livepos.driver_points_for_ride(session, ride, with_ride_point=True), target)


def _nearest_m(points: list, target: tuple) -> Optional[float]:
    """Расстояние в метрах от ближайшей из точек до цели; None — годных точек нет.

    Негодные точки пропускаем (приёмка PR0, P2): кадр `{"lat": NaN}` проходит проверку типа и
    анти-телепорт (сравнения с NaN ложны) и ложится в кэш, а «NaN > радиуса» — тоже ложь: без этой
    защиты такая точка давала «подтверждено по GPS». Пропуск, а не отказ: с одной негодной точкой
    проверить нечем (без галочки), а рядом с ней нормальная дальняя точка по-прежнему даёт отказ."""
    dists = []
    for p in points:
        try:
            lat, lng = float(p["lat"]), float(p["lng"])
        except (TypeError, ValueError, KeyError):
            continue
        if not (math.isfinite(lat) and math.isfinite(lng) and -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
            continue
        dists.append(haversine_km(lat, lng, target[0], target[1]) * 1000.0)
    return min(dists) if dists else None


def _distance_to_stop_km(session: Session, ride: Ride, place) -> Optional[float]:
    """«Подъезжаю» к остановке пассажира: сколько км от машины до неё. None — проверить нечем или
    нельзя: выключено своим рубильником (`arrival_verify_stops_enabled`), справочник остановку не
    знает или она — город (центр не подставляем, P2-1), водитель не прислал свежей точки.

    Точки машины — все свежие по подтверждённым броням рейса (`livepos.driver_points_for_ride`, PR0):
    водитель открыл поездку пассажира начала, а «Подъезжаю» жмёт для пассажирки остановки. Сверяем
    БЛИЖАЙШУЮ к остановке — второе устройство водителя дома не даёт ложного отказа (приёмка PR0)."""
    if not settings.arrival_verify_stops_enabled:
        return None
    point = place.point
    if point is None or point.kind not in VILLAGE_KINDS:
        return None
    meters = _nearest_m(livepos.driver_points_for_ride(session, ride, with_ride_point=True), (point.lat, point.lng))
    return meters / 1000.0 if meters is not None else None


@router.post("/bookings/{booking_id}/commands/v1/driver-status",
             dependencies=[Depends(idempotency.require_wire_command)])
@router.post("/bookings/{booking_id}/driver-status")
def driver_status(booking_id: int, body: DriverStatusIn, user: User = Depends(current_user),
                  session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    if keyed_body is None:
        return _driver_status(booking_id, body, user, session)
    command = keyed_body.command(idempotency.Scope.BOOKING_DRIVER_STATUS, booking_id, body)
    current = idempotency.execute(
        session, user.id, command, lambda: _driver_status(booking_id, body, user, session, keyed=True),
        final_refusals={_ARRIVAL_STALE_CODE: _ARRIVAL_STALE},
        rejected_response=lambda code: herr(*_ARRIVAL_STALE, code=code) if code == _ARRIVAL_STALE_CODE else None,
    )
    return {"ok": True, **current}


def _driver_status(booking_id: int, body: DriverStatusIn, user: User, session: Session, *, keyed: bool = False):
    """Водитель отмечает «выехал/подъезжаю» → push пассажиру (закрывает тревогу ожидания).
    «boarded» — водитель отмечает, что пассажир сел (решение 17.10.2026, см. `_mark_boarded`).
    «done» — водитель завершает поездку: закрываем бронь (раньше закрыть мог ТОЛЬКО пассажир →
    если он забывал нажать «Завершить», бронь висела активной, а места поездки не освобождались)."""
    get_booking = lock_booking_and_ride_for_user if keyed else booking_and_ride_for_user
    booking, ride = get_booking(session, booking_id, user)
    if body.status in ("arriving", "departed") and not keyed and ride.driver_id == user.id:
        # Fallback and shortfall cancellation may change the pickup or close the booking.
        # Read the current booking under the same locks before advancing the phase.
        ride_reschedule.lock_sqlite_ride(session, ride.id)
        booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Только водитель", "Тик йөрөтөүсе")
    if body.status not in {"departed", "arriving", "boarded", "done"}:
        raise herr(400, "Недопустимый статус", "Ярамаған хәл", code="driver_status_invalid" if keyed else None)
    if body.status in ("arriving", "departed"):
        ride_control_call.require_no_review(booking)
    if body.status == "boarded":
        return _mark_boarded(session, booking, ride, keyed=keyed)
    if body.status == "done":
        if not keyed:
            ride_reschedule.lock_sqlite_ride(session, ride.id)
            booking, ride = _lock_meeting_transition(session, booking, ride)
        ride_reschedule.require_answer(booking)
        ride_control_call.require_resolved(booking)
        # Потерянный ответ можно повторить, но повтор не создаёт новое уведомление.
        # Старая pending уже занимала место. Новая ручная заявка сначала требует подтверждения.
        if booking.status == BookingStatus.done:
            if keyed:
                return idempotency.booking_applied(session, booking, ride, user.id)
            return {"ok": True, "status": "done"}
        if booking.status == BookingStatus.cancelled:
            raise herr(409, "Поездка не активна", "Сәфәр актив түгел", code="trip_inactive" if keyed else None)
        if booking.status == BookingStatus.pending and not ride_seats.holds_seat(booking):
            raise herr(409, "Сначала подтверди заявку.", "Тәүҙә заявканы раҫла.",
                       code="manual_booking_not_confirmed")
        review_unanswered = rideshare_detour_cases.can_review_at_completion(booking, ride)
        if not review_unanswered:
            rideshare_detour.require_completion(booking)
        # Только начавшаяся поездка, иначе поддельное завершение рисовало бы бейдж доверия.
        if pickup_window_not_open(ride, booking):
            raise herr(409, "Поездка ещё не началась — завершить можно после времени выезда",
                       "Сәфәр әле башланмаған — сығыу ваҡытынан һуң тамамлап була",
                       code="trip_not_started" if keyed else None)
        # Решение принимает БД, а не прочитанный выше ORM-объект: другой запрос уже мог
        # завершить или отменить бронь. Побочные действия выполняет только выигравший переход.
        now = utcnow()
        moved = session.execute(update(Booking).where(
            Booking.id == booking.id,
            Booking.status.notin_((BookingStatus.done, BookingStatus.cancelled)),
            Booking.schedule_offer_state.is_distinct_from("pending"),
        ).values(status=BookingStatus.done, done_at=now, driver_phase="", boarding_vehicle=None,
                 **meeting_points.clear_proposal_on_transition(booking))).rowcount
        case_notices = []
        if moved and review_unanswered:
            session.refresh(booking)
            case_notices = rideshare_detour_cases.stage_completion_cases(session, booking, ride, now)
        if not keyed:
            session.commit()
        session.refresh(booking)
        if not moved:
            if booking.status == BookingStatus.done:
                if keyed:
                    return idempotency.booking_applied(session, booking, ride, user.id)
                return {"ok": True, "status": "done"}
            raise herr(409, "Поездка не активна", "Сәфәр актив түгел", code="trip_inactive" if keyed else None)
        def after_commit():
            for notice in case_notices:
                send_recorded_notification(session, notice)
            _notify_driver_done(session, booking, ride)

        if keyed:
            return idempotency.booking_applied(session, booking, ride, user.id, after_commit=after_commit)
        after_commit()
        return {"ok": True, "status": "done"}
    # «выехал/подъезжает» бессмысленны на мёртвой броне — иначе push «Водитель выехал» по отменённой/завершённой.
    if booking.status in (BookingStatus.cancelled, BookingStatus.done):
        raise herr(409, "Поездка не активна", "Сәфәр актив түгел", code="trip_inactive" if keyed else None)
    # «Выехал» — не раньше чем за LIVE_GEO_LEAD_HOURS до выезда (P2-Г): за сутки это не правда, а
    # кнопка, которая будит пассажира пушем «Водитель выехал». Отказ раньше любых записей.
    if body.status == "departed" and departed_wait_left(ride) > 0:
        raise _departed_too_early_refusal(ride)
    # Честное «подъезжаю»: слово водителя сверяем с его же GPS. Пассажир, увидев «подъезжает»,
    # выходит из дома — на морозе цена вранья высокая. Ловим только доказанный случай (см. _verify_arrival).
    #
    # Где сверять — по месту посадки этой брони (18.10.2026, `ride_stops.pickup_of`): пассажир начала
    # (и любая поездка без остановок) — с пином подачи; пассажир остановки — с координатами ЕГО
    # остановки из справочника сёл. Неизвестная справочнику остановка, город и бронь без места
    # (PR184) — без отказа и без «подтверждено по GPS».
    if body.status == "arriving":
        if body.meeting_version is not None and body.meeting_version != booking.meet_version:
            raise herr(*_ARRIVAL_STALE, code=_ARRIVAL_STALE_CODE)
        pickup = detour_seasonal.stored_choices(booking)["pickup"]
        if detour_seasonal.paused_sides(session, ride, {"pickup": pickup}, config=settings, now=utcnow(), lock=True):
            # An existing key was already resolved before entering this handler.
            if keyed or body.meeting_version is not None or booking.driver_phase != "arriving" or booking.arriving_at is None:
                raise detour_seasonal.paused_error()
            return {"ok": True, "already": True, "driver_phase": ""}
        entry = snapshot_cached()
        # Раньше срока «Подъезжаю» не принимаем (приёмка PR184; у остановки — позже на путь до неё):
        # ни фазы, ни `arriving_at`, ни пуша — отказ раньше любых записей.
        if arriving_wait_left(ride, booking=booking, entry=entry) > 0:
            raise _arriving_too_early_refusal(ride, booking=booking, entry=entry)
        place = pickup_of(ride, booking, entry)
        verified = False
        roadway_pickup = ride_timetable.roadway_has_pin(booking, "pickup")
        # RS-03 В: у брони есть ТОЧНАЯ точка встречи — сверяем машину с ней (булавка на глаз —
        # ложный отказ дороже: отказ только дальше stop_refuse_km, «подтверждено» ближе 800 м).
        meet_target = meeting_points.gps_target(ride, booking, entry)
        if meet_target is not None:
            meters = _verify_arrival(session, booking, ride, target_override=meet_target)
            if meters is not None and meters > settings.stop_refuse_km * 1000:
                if roadway_pickup:
                    raise herr(409, "Ты ещё далеко от согласованной безопасной точки.",
                               "Һин килешелгән хәүефһеҙ нөктәнән әле алыҫһың.", code="arriving_too_far")
                raise _arriving_too_far_refusal(place.stop or ride.from_city, meters / 1000.0)
            verified = meters is not None and meters <= settings.arrival_verify_radius_m
        elif not roadway_pickup and place.kind == "start":
            meters = _verify_arrival(session, booking, ride)
            if meters is not None and meters > settings.arrival_verify_radius_m:
                km = meters / 1000.0
                raise herr(
                    409,
                    f"Ты ещё далеко от места подачи (≈{km:.1f} км). "
                    "Нажми «Подъезжаю», когда будешь рядом — пассажир выйдет ровно к твоему приезду.",
                    f"Һин алыу урынынан алыҫ әле (≈{km:.1f} км). "
                    "«Яҡынлашам»ды яҡын килгәс баҫ — юлсы тап һин килгәнгә сыға.",
                    code="arriving_too_far" if keyed else None,
                )
            verified = meters is not None
        elif not roadway_pickup and place.kind == "stop":
            km = _distance_to_stop_km(session, ride, place)
            if km is not None and km > settings.stop_refuse_km:
                raise _arriving_too_far_refusal(place.stop, km)
            verified = km is not None and km <= settings.stop_verified_km
        booking.arrival_verified = verified
        # Первое «Подъезжаю» по брони — от него считается «Не пришёл» (`no_show_available_at`).
        # Условный UPDATE: повтор, второй телефон или двойной тап в ту же секунду время не сдвигают.
        session.execute(update(Booking).where(
            Booking.id == booking.id, Booking.arriving_at.is_(None),
        ).values(arriving_at=utcnow()))
    else:
        booking.arrival_verified = False     # «выехал» — до места ещё ехать, подтверждать нечего
    # Уведомляем, только если фаза РЕАЛЬНО сменилась. Раньше пуш уходил на каждое нажатие:
    # тридцать раз «Водитель выехал» одному пассажиру, и всё это молча, кнопкой (проверено
    # запросом, аудит 2026-08-12, волна 52). У SMS близким такое правило уже стояло
    # («шлём только тем, у кого статус реально сменился»), а у пуша пассажиру — нет.
    phase_changed = booking.driver_phase != body.status
    booking.driver_phase = body.status       # сохраняем «выехал/подъезжает» → пассажир увидит live, не только пушем
    session.add(booking)
    if keyed:
        created_at = booking.created_at

        def after_commit():
            _notify_driver_phase(session, booking, ride, body.status, True,
                                 record_if=_booking_notice_guard(booking_id, created_at, phase=body.status))
        return idempotency.booking_applied(session, booking, ride, user.id,
                                          after_commit=after_commit if phase_changed else None)
    session.commit()
    _notify_driver_phase(session, booking, ride, body.status, phase_changed)
    # Срок «Не пришёл» после отметки нужен карточке без нового запроса.
    return {"ok": True, "driver_phase": body.status, **_no_show_fields(ride, booking)}


def _notify_driver_done(session: Session, booking: Booking, ride: Ride) -> None:
    trip_wake.poke(booking.id)
    from .referral import reward_driver_referral
    reward_driver_referral(session, ride.driver_id)
    route = f"{ride.from_city} → {ride.to_city}"
    push_notification(
        session, booking.passenger_id, "ride",
        "Поездка завершена", "Сәфәр тамамланды",
        route, route, ref_kind="booking", ref_id=booking.id,
    )


def _notify_driver_phase(session: Session, booking: Booking, ride: Ride, phase: str, phase_changed: bool, *,
                         record_if=None) -> None:
    # Живой канал координат помнит «ещё не поехали» до 30 с (`location._Пора`). «Выехал» — ровно тот
    # момент, когда точка обязана пойти сразу, поэтому толкаем канал: его следующий кадр идёт в базу.
    trip_wake.poke(booking.id)
    if phase_changed:
        title_ru = {"departed": "Водитель выехал", "arriving": "Водитель подъезжает"}[phase]
        title_ba = {"departed": "Водитель юлға сыҡты", "arriving": "Водитель яҡынлаша"}[phase]
        route = f"{ride.from_city} → {ride.to_city}"
        # urgent: ранний рейс в 5 утра — обычное дело, а тихие часы глушили именно то уведомление,
        # ради которого пассажир выходит к машине (приёмка волны 1, 16.10.2026).
        push_notification(
            session, booking.passenger_id, "ride",
            title_ru, title_ba,
            route, route,
            ref_kind="booking", ref_id=booking.id,
            urgent=True,
            **({"record_if": record_if} if record_if is not None else {}),
        )


def _no_show_fields(ride: Ride, booking: Booking, now=None) -> dict:
    """Сроки «Не пришёл» и «Подъезжаю» для клиента — одинаково в строке `/driver/bookings` и в ответе
    «Подъезжаю».

    `no_show_at` — момент (наивный UTC, как `depart_at`), с которого кнопка доступна; null — считать
    не от чего или ждём «Подъезжаю». `no_show_wait_sec` — сколько секунд до него от этого ответа
    (как в отказе `no_show_too_early`): по нему клиент ждёт, даже если часы телефона спешат.
    `no_show_needs_arriving` — поездка с остановками, а «Подъезжаю» по этой брони ещё не было:
    вместо кнопки клиент пишет «Сначала нажми «Подъезжаю»». `arriving_opens_at` / `arriving_wait_sec` —
    то же для самой «Подъезжаю» (за DONE_EARLY_GRACE до выезда): до этого кнопка на карточке неактивна."""
    now = now or utcnow()
    entry = snapshot_cached()
    at = no_show_available_at(ride, booking, entry)
    arriving_at = arriving_opens_at(ride, booking, entry)
    needs_arriving = no_show_needs_arriving(ride, booking, entry)
    terms = {
        "no_show_at": at.isoformat() if at else None,
        "no_show_wait_sec": no_show_wait_left(ride, now, booking, entry),
        "no_show_needs_arriving": needs_arriving and booking.control_call_at is None,
        "arriving_opens_at": arriving_at.isoformat() if arriving_at else None,
        "arriving_wait_sec": arriving_wait_left(ride, now, booking, entry),
    }
    if booking.roadway_pin is not None and (booking.status not in (BookingStatus.confirmed, BookingStatus.onboard)
                                            or ride_control_call.review_hides_trip(booking, ride)):
        terms.update(no_show_at=None, no_show_wait_sec=0, no_show_needs_arriving=False,
                     arriving_opens_at=None, arriving_wait_sec=0)
    if not ride_control_call.applies(ride, booking):
        return terms
    needs_call = (not booking.control_call_review_pending and booking.status == BookingStatus.confirmed
                  and ride.status == RideStatus.active
                  and booking.control_call_at is None)
    pickup_at = ride_control_call.planned_pickup(ride, booking, entry) if needs_call else None
    terms.update({
        "control_call_required": needs_call,
        "control_call_epoch": booking.control_call_epoch,
        "control_call_review_pending": booking.control_call_review_pending,
        "control_call_review_continued": booking.control_call_review_continued,
        "control_call_opens_at": pickup_at.isoformat() if pickup_at else None,
        "control_call_wait_sec": max(0, math.ceil((pickup_at - now).total_seconds())) if pickup_at else None,
        "control_call_started": ride_control_call.unresolved(booking),
    })
    return terms


def _local_hhmm(moment) -> str:
    """Наивный UTC → «ЧЧ:ММ» по местному времени (Уфа): человек сверяет со своими часами."""
    return (moment + timedelta(hours=settings.local_tz_offset_hours)).strftime("%H:%M")


def _arriving_too_early_refusal(ride: Ride, now=None, booking: Optional[Booking] = None, entry=None) -> HTTPException:
    """Отказ «Подъезжаю» раньше срока (приёмка PR184; для остановки — 18.10.2026).

    Пассажир по «Водитель подъезжает» выходит к дороге — за неделю или за день до поездки это
    вранье, и срочное (мимо тихих часов). `code` — машинная причина, `arriving_opens_at` — момент,
    с которого можно, `arriving_wait_sec` — сколько секунд осталось (часы телефона врут на минуты).

    Бронь на остановке, до которой ещё ехать: текст называет остановку и время по местным часам и
    подсказывает, что делать сейчас (P3): позвонить или написать; «Сел» отметить можно. Только когда
    «Сел» и правда уже можно — с `depart − DONE_EARLY_GRACE` (A-P3-3); раньше — общий текст про
    30 минут до выезда (`arriving_opens_at` в ответе — всё равно срок остановки)."""
    minutes = int(DONE_EARLY_GRACE.total_seconds() // 60)
    at = arriving_opens_at(ride, booking, entry)
    base = arriving_opens_at(ride)
    place = pickup_of(ride, booking, entry) if booking is not None else None
    if ride_timetable.roadway_has_pin(booking, "pickup"):
        hhmm = _local_hhmm(at)
        ru = f"Для согласованной безопасной точки «Подъезжаю» можно нажать с {hhmm}."
        ba = f"Килешелгән хәүефһеҙ нөктә өсөн «Яҡынлашам»ға {hhmm} үткәс баҫып була."
    elif place is not None and place.kind == "stop" and at is not None and base is not None and at > base \
            and (now or utcnow()) >= base:
        hhmm = _local_hhmm(at)
        ru = (f"Рано: до остановки «{place.stop}» ещё ехать. «Подъезжаю» можно с {hhmm}. "
              "Позвони или напиши пассажиру; «Сел» отметить можно.")
        ba = (f"Иртә: «{place.stop}» туҡталышына барып етергә әле бар. «Яҡынлашам»ға {hhmm} үткәс баҫып була. "
              "Юлсыға шылтырат йәки яҙ; «Ултырҙы»ны билдәләп була.")
    else:
        ru = f"Рано: «Подъезжаю» можно нажать за {minutes} минут до выезда — пассажир выйдет к машине вовремя."
        ba = f"Иртә: «Яҡынлашам»ға сығыуға {minutes} минут ҡалғас ҡына баҫып була — юлсы машинаға ваҡытында сығыр."
    return HTTPException(status_code=409, detail={
        "ru": ru,
        "ba": ba,
        "code": "arriving_too_early",
        "arriving_opens_at": at.isoformat() if at else None,
        "arriving_wait_sec": arriving_wait_left(ride, now, booking, entry),
    })


def _arriving_too_far_refusal(stop: str, km: float) -> HTTPException:
    """«Подъезжаю» дальше `stop_refuse_km` от остановки пассажира (18.10.2026). Расстояние видит только
    водитель — это расстояние от него самого. Без записей: ни фазы, ни `arriving_at`, ни пуша."""
    return HTTPException(status_code=409, detail={
        "ru": (f"Ты ещё далеко от остановки «{stop}» (≈{km:.1f} км). "
               "Нажми «Подъезжаю», когда будешь рядом — пассажир выйдет ровно к твоему приезду."),
        "ba": (f"Һин «{stop}» туҡталышынан алыҫ әле (≈{km:.1f} км). "
               "«Яҡынлашам»ды яҡын килгәс баҫ — юлсы тап һин килгәнгә сыға."),
        "code": "arriving_too_far",
        "distance_km": round(km, 1),
    })


def _departed_too_early_refusal(ride: Ride, now=None) -> HTTPException:
    """«Выехал» раньше чем за LIVE_GEO_LEAD_HOURS до выезда (P2-Г, 18.10.2026)."""
    at = departed_opens_at(ride)
    return HTTPException(status_code=409, detail={
        "ru": "Рано: «Я выехал» можно нажать за час до выезда — иначе пассажир получит «Водитель выехал» раньше времени.",
        "ba": "Иртә: «Сыҡтым»ға сығыуға бер сәғәт ҡалғас ҡына баҫып була — юҡһа юлсы «Водитель юлға сыҡты» хәбәрен ваҡытынан алда алыр.",
        "code": "departed_too_early",
        "departed_opens_at": at.isoformat() if at else None,
        "departed_wait_sec": departed_wait_left(ride, now),
    })


def _driver_blocked_passenger_refusal() -> HTTPException:
    """«Сел» по карточке пассажира, которого водитель САМ заблокировал (решение лида по PR170, P2-2).

    Иначе блокировка до посадки оживала бы: водитель заблокировал, потом отметил «Сел» (промахнулся
    карточкой или нарочно), она блокирует его в ответ — самая свежая блокировка пары уже после
    посадки, канал водителя пишет точку для ссылки (`location._пишем_без_пересылки`), и она видит
    его машину по своей ссылке, не садясь. Свою блокировку водитель знает — отказ ничего не
    раскрывает. Блокировку со стороны пассажира здесь НЕ проверяем: отказ выдал бы её; её случай
    закрывает правило времени (блок до посадки — канал закрыт).
    `code` — машинная причина для клиента."""
    return HTTPException(status_code=409, detail={
        "ru": "Этот попутчик у тебя в блоке — посадку не отметить. Если всё же едет с тобой, сначала разблокируй.",
        "ba": "Был юлдаш һинең блокта — ултырыуҙы билдәләп булмай. Барыбер һинең менән барһа, башта блоктан сығар.",
        "code": "driver_blocked_passenger",
    })


def _boarding_out(booking: Booking) -> dict:
    """Ответ на посадку/исправление: статус, действующий запрос или квитанция согласия."""
    status = booking.status.value if hasattr(booking.status, "value") else booking.status
    return {"ok": True, "status": status, "onboard_at": booking.onboard_at,
            "boarding_undo_sec": _boarding_undo_request_left(booking), **_boarding_undo_fields(booking)}


def pickup_window_not_open(ride: Ride, booking: Booking) -> bool:
    pickup_at = ride_timetable.roadway_pickup_at(booking) or ride.depart_at
    return pickup_at is not None and utcnow() < pickup_at - DONE_EARLY_GRACE


def _lock_meeting_transition(session: Session, booking: Booking, ride: Ride) -> tuple[Booking, Ride]:
    """Свежие строки до снятия предложения; общий порядок замков Ride → Booking."""
    ride = session.exec(select(Ride).where(Ride.id == ride.id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    booking = session.exec(select(Booking).where(Booking.id == booking.id).with_for_update()
                           .execution_options(populate_existing=True)).first()
    return booking, ride


def _mark_boarded(session: Session, booking: Booking, ride: Ride, *, keyed: bool = False):
    """Водитель отметил «Сел»: подтверждённая бронь → «в пути» (onboard).

    Решение Александра 17.10.2026: посадку отмечает водитель, а не пассажир. Всё, что раньше
    запускал пассажирский «Я сел» (`family.py`, trip-status «sat»), теперь запускает эта отметка:
    бронь «в пути» (а с ней — запрет отмены пассажиром `onboard_no_cancel` и отказ неявки
    `passenger_onboard`), толчок живому каналу координат, уведомление пассажиру и SMS близким,
    с которыми он поделился поездкой. Ссылка близкого и SOS читают статус брони — и видят «в пути».

    Правила: только водитель этой поездки (проверено выше), только подтверждённая бронь, не раньше
    DONE_EARLY_GRACE до выезда — та же планка, что была у «Я сел». Повтор — тот же ответ без побочек.
    """
    if not keyed:
        ride_reschedule.lock_sqlite_ride(session, ride.id)
        booking, ride = _lock_meeting_transition(session, booking, ride)
    if booking.status == BookingStatus.onboard:
        if keyed:
            return idempotency.booking_applied(session, booking, ride, ride.driver_id)
        return _boarding_out(booking)              # повторный тап / повтор после потерянного ответа
    if booking.status != BookingStatus.confirmed:
        raise herr(409, "Посадку можно отметить только у подтверждённого пассажира",
                   "Ултырыуҙы тик раҫланған пассажирға ғына билдәләп була",
                   code="boarding_requires_confirmed" if keyed else None)
    detour_seasonal.require_stored_side(session, ride, booking, "pickup", config=settings, now=utcnow())
    ride_reschedule.require_answer(booking)
    if session.exec(select(Block.id).where(
            Block.user_id == ride.driver_id, Block.blocked_user_id == booking.passenger_id)).first() is not None:
        raise _driver_blocked_passenger_refusal()   # только СВОЙ блок водителя — её блок не выдаём
    if pickup_window_not_open(ride, booking):
        if ride_timetable.roadway_has_pin(booking, "pickup"):
            hhmm = _local_hhmm(arriving_opens_at(ride, booking))
            raise herr(409, f"На безопасной точке посадку можно отметить с {hhmm}.",
                       f"Хәүефһеҙ нөктәлә ултырыуҙы {hhmm} үткәс билдәләп була.", code="boarding_too_early")
        minutes = int(DONE_EARLY_GRACE.total_seconds() // 60)
        raise herr(409, f"Посадку можно отметить за {minutes} минут до выезда — не раньше",
                   f"Ултырыуҙы сығыуға {minutes} минут ҡалғас ҡына билдәләп була",
                   code="boarding_too_early" if keyed else None)
    if booking.control_call_review_pending:
        if ride.status != RideStatus.active:
            ride_control_call.require_no_review(booking)
        ride_control_call.record_boarding(session, booking, utcnow())
    # Условный UPDATE: параллельная отмена или неявка не превратится обратно в «в пути».
    moved = session.execute(update(Booking).where(
        Booking.id == booking.id, Booking.status == BookingStatus.confirmed,
        Booking.schedule_offer_state.is_distinct_from("pending"),
    ).values(status=BookingStatus.onboard, onboard_at=utcnow(), boarding_undo_request_id=None,
             boarding_vehicle=boarding_vehicle.capture(session, ride.driver_id),
             boarding_undo_requested_at=None, boarding_undo_answer=None,
             # Пока дело открыто, повтор события должен находить тот же ключ. Срок сбрасываем сразу.
             control_call_at=None,
             control_call_epoch=Booking.control_call_epoch + (0 if booking.control_call_review_pending else 1),
             # RS-03 Б: посадка снимает предложение ПОСАДКИ (высадку сохраняет).
             **meeting_points.clear_proposal_on_transition(booking, only_kind="pickup"))).rowcount
    if not keyed:
        session.commit()
    session.refresh(booking)
    if not moved:
        if booking.status == BookingStatus.onboard:
            if keyed:
                return idempotency.booking_applied(session, booking, ride, ride.driver_id)
            return _boarding_out(booking)
        raise herr(409, "Бронь уже изменилась — обнови экран",
                   "Бронь үҙгәргән инде — экранды яңырт")
    if keyed:
        return idempotency.booking_applied(
            session, booking, ride, ride.driver_id, after_commit=lambda: _notify_boarded(session, booking, ride),
        )
    _notify_boarded(session, booking, ride)
    return _boarding_out(booking)


def _notify_boarded(session: Session, booking: Booking, ride: Ride) -> None:
    # Пока поездка не началась, канал координат перепроверяет базу раз в 30 с (`trip_wake`):
    # «в пути» — ровно тот момент, когда точка обязана пойти сразу.
    trip_wake.poke(booking.id)
    # Отмена в ту же секунду (водитель снял поездку, админ) уже сказала пассажиру и близким
    # «отменили в пути» — запоздавшее «Водитель отметил посадку» после неё было бы неправдой
    # (приёмка PR205). Близким порядок держит замок строк шаринга (`family.notify_family_trip_status`).
    session.refresh(booking)
    if booking.status != BookingStatus.onboard:
        return
    route = f"{ride.from_city} → {ride.to_city}"
    if booking.traveler_name is not None:
        note_ru = "Если пассажир ещё не сел, открой поездку и сообщи о проблеме."
        note_ba = "Юлсы әле ултырмаһа, сәфәрҙе ас та проблема тураһында хәбәр ит."
    else:
        note_ru = "Хорошей дороги! Ещё не сел — открой поездку и сообщи о проблеме."
        note_ba = "Хәйерле юл! Әле ултырмаһаң — сәфәрҙе ас та проблема тураһында хәбәр ит."
    # Пассажиру — сразу: если водитель промахнулся карточкой, человек у подъезда узнает об этом
    # из уведомления, а не когда машина уедет без него. urgent — как «Выехал / Подъезжаю»: ранний
    # рейс в 5 утра попадает в тихие часы, а это ровно то уведомление, после которого действуют.
    push_notification(
        session, booking.passenger_id, "ride",
        "Водитель отметил посадку", "Йөрөтөүсе ултырыуҙы билдәләне",
        f"{route}. {note_ru}",
        f"{route}. {note_ba}",
        ref_kind="booking", ref_id=booking.id,
        urgent=True,
    )
    # Близким — то же «сел в машину», что раньше уходило по «Я сел» (SMS только при смене статуса).
    from .family import notify_family_trip_status
    passenger = session.get(User, booking.passenger_id)
    if passenger is not None:
        notify_family_trip_status(session, booking.id, passenger, "sat")
        session.refresh(booking)


@router.post("/bookings/{booking_id}/boarded/undo")
def undo_boarded(booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Водитель просит исправить отметку. Без согласия пассажира посадка и защита сохраняются.

    Один запрос на одну посадку, только в исходные пять минут. Ни повтор, ни отказ пассажира
    не позволяют слать новый push; повторная настоящая посадка создаёт новое окно.
    """
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Запросить исправление посадки может только водитель поездки",
                   "Ултырыуҙы төҙәтеүҙе тик сәфәр йөрөтөүсеһе генә һорай ала")
    if booking.status == BookingStatus.confirmed:
        return _boarding_out(booking)              # уже исправлено пассажиром — безопасный повтор
    if booking.status != BookingStatus.onboard:
        raise herr(409, "Поездка уже не в пути — запросить исправление посадки нельзя",
                   "Сәфәр юлда түгел инде — ултырыуҙы төҙәтеүҙе һорап булмай")
    if boarding_undo_left(booking) <= 0:
        minutes = int(BOARDING_UNDO_WINDOW.total_seconds() // 60)
        raise herr(409, f"Исправление посадки можно запросить в первые {minutes} минут — его подтвердит пассажир. "
                   "Если ошибся позже — сообщи о проблеме, разберёмся.",
                   f"Ултырыуҙы төҙәтеүҙе тәүге {minutes} минутта ғына һорап була — пассажир раҫлаясаҡ. "
                   "Һуңыраҡ яңылышһаң — проблема тураһында хәбәр ит, тикшерербеҙ.")
    if booking.boarding_undo_request_id is not None:
        return _boarding_out(booking)              # в том числе после явного отказа: без нового push
    now = utcnow()
    request_id = booking.onboard_at.isoformat(timespec="microseconds") + "~" + secrets.token_urlsafe(24)
    # Исходная отметка и окно проверены также в записи: параллельные отмена/завершение/ответ
    # не воскреснут, две просьбы не разошлют два push. Статус и onboard_at НЕ меняются.
    moved = session.execute(update(Booking).where(
        Booking.id == booking.id, Booking.status == BookingStatus.onboard,
        Booking.onboard_at == booking.onboard_at, Booking.onboard_at > now - BOARDING_UNDO_WINDOW,
        Booking.boarding_undo_request_id.is_(None), Booking.control_call_boarding_final.is_(False),
    ).values(boarding_undo_request_id=request_id, boarding_undo_requested_at=now,
             boarding_undo_answer=None).execution_options(synchronize_session=False)).rowcount
    session.commit()
    session.refresh(booking)
    if not moved:
        if booking.status == BookingStatus.onboard and booking.boarding_undo_request_id is not None:
            return _boarding_out(booking)
        raise herr(409, "Поездка уже изменилась — обнови экран",
                   "Сәфәр үҙгәргән инде — экранды яңырт")
    trip_wake.poke(booking.id)
    if _boarding_undo_fields(booking)["boarding_undo_pending"]:
        push_notification(
            session, booking.passenger_id, "ride",
            "Водитель просит исправить посадку", "Йөрөтөүсе ултырыуҙы төҙәтеүҙе һорай",
            "Подтверди только если ты ещё не в машине. До твоего ответа защита поездки сохраняется.",
            "Әле машинала булмаһаң ғына раҫла. Яуабыңа тиклем сәфәрҙе яҡлау һаҡлана.",
            ref_kind="booking", ref_id=booking.id, urgent=True,
        )
    session.refresh(booking)
    return _boarding_out(booking)


class BoardingUndoAnswerIn(BaseModel):
    request_id: str = Field(..., min_length=1, max_length=100)
    confirm: bool


@router.post("/bookings/{booking_id}/boarded/undo/respond")
def respond_boarding_undo(booking_id: int, body: BoardingUndoAnswerIn,
                         user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Только пассажир этой брони отвечает именно на эту просьбу об исправлении посадки.

    False — человек в машине, всё остаётся. True — не садился: только теперь onboard→confirmed.
    Сохраняем receipt ответа для безопасного повтора; новая посадка очищает nonce и receipt.
    """
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if booking.passenger_id != user.id:
        raise herr(403, "Исправление посадки подтверждает только пассажир этой брони",
                   "Ултырыуҙы төҙәтеүҙе тик ошо брондың пассажиры ғына раҫлай")
    same_request = booking.boarding_undo_request_id == body.request_id
    answered_status = BookingStatus.confirmed if body.confirm else BookingStatus.onboard
    if same_request and booking.boarding_undo_answer is body.confirm and booking.status == answered_status:
        return _boarding_out(booking)              # потерянный ответ: без повторных SMS/push
    if not same_request or not _boarding_undo_fields(booking)["boarding_undo_pending"]:
        raise herr(409, "Запрос уже недействителен — обнови поездку. Защита посадки не снята этим ответом.",
                   "Һорау көсөн юғалтҡан — сәфәрҙе яңырт. Был яуап ултырыуҙы яҡлауҙы алмай.")
    now = utcnow()
    values = {"boarding_undo_answer": body.confirm}
    if body.confirm:
        values.update(status=BookingStatus.confirmed, onboard_at=None, boarding_vehicle=None)
    moved = session.execute(update(Booking).where(
        Booking.id == booking.id, Booking.passenger_id == user.id, Booking.status == BookingStatus.onboard,
        Booking.onboard_at == booking.onboard_at, Booking.onboard_at > now - BOARDING_UNDO_WINDOW,
        Booking.boarding_undo_request_id == body.request_id, Booking.boarding_undo_answer.is_(None),
        Booking.control_call_boarding_final.is_(False),
    ).values(**values).execution_options(synchronize_session=False)).rowcount
    if moved and body.confirm and booking.control_call_review_pending:
        ride_control_call.record_boarding(session, booking, now, corrected=True)
    session.commit()
    session.refresh(booking)
    if not moved:
        if (booking.boarding_undo_request_id == body.request_id and booking.boarding_undo_answer is body.confirm
                and booking.status == answered_status):
            return _boarding_out(booking)
        raise herr(409, "Поездка уже изменилась — обнови экран",
                   "Сәфәр үҙгәргән инде — экранды яңырт")
    trip_wake.poke(booking.id)
    if not body.confirm or booking.status != BookingStatus.confirmed:
        return _boarding_out(booking)
    # Только после согласия пассажира близкие узнают, что он ещё не в машине.
    route = f"{ride.from_city} → {ride.to_city}"
    if booking.traveler_name is not None:
        note_ru = "Ты подтвердил, что пассажир ещё не сел. Водитель отметит посадку, когда пассажир сядет."
        note_ba = "Юлсының әле ултырмауын раҫланың. Юлсы ултырғас, йөрөтөүсе ултырыуҙы билдәләр."
    else:
        note_ru = "Ты подтвердил, что ещё не сел. Водитель отметит посадку, когда сядешь."
        note_ba = "Һин әле ултырмауыңды раҫланың. Ултырғас, йөрөтөүсе ултырыуҙы билдәләр."
    push_notification(
        session, booking.passenger_id, "ride",
        "Отметку посадки отменили", "Ултырыу билдәһе кире алынды",
        f"{route}. {note_ru}",
        f"{route}. {note_ba}",
        ref_kind="booking", ref_id=booking.id,
        urgent=True,
    )
    # Близким, которым ушло «сел в машину», — «отметку посадки отменили» (не чаще раза на бронь,
    # `family.notify_family_trip_status`, статус «unsat»).
    from .family import notify_family_trip_status
    passenger = session.get(User, booking.passenger_id)
    if passenger is not None:
        notify_family_trip_status(session, booking.id, passenger, "unsat")
    session.refresh(booking)
    return _boarding_out(booking)


def _booking_out(session: Session, booking: Booking, ride: Ride, viewer_id: int) -> dict:
    """Бронь в ответ на действие (подтвердить / отменить / неявка). Единая политика полей —
    `meeting_points.booking_public_dto` (RS-03 А): контакты взрослого и место пассажирки у
    закрытой сделки гаснут там же, где точки встречи; новые поля Booking сюда сами не попадают
    (прежний вариант читал Booking.model_fields и утёк бы координатами)."""
    return meeting_points.booking_public_dto(session, booking, ride, viewer_id)


class AssistedConfirmIn(BaseModel):
    boarding_assistance_seen: Literal[True]


@router.post("/bookings/{booking_id}/commands/v1/confirm-boarding-assistance", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
def confirm_booking_with_boarding_assistance(booking_id: int, body: AssistedConfirmIn, user: User = Depends(current_user),
                                             session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    command = keyed_body.command(idempotency.Scope.BOOKING_CONFIRM, booking_id, body)
    return idempotency.execute(session, user.id, command, lambda: _confirm_booking(
        booking_id, user, session, keyed=True, boarding_assistance_seen=body.boarding_assistance_seen,
    ))


class ChildRestraintConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    child_restraint_confirmed: Literal[True]
    expected_terms_version: StrictInt = Field(ge=0)
    boarding_assistance_seen: Literal[True] | None = None

    @field_validator("child_restraint_confirmed", "boarding_assistance_seen", mode="before")
    @classmethod
    def require_explicit_acknowledgement(cls, value):
        if value is not True:
            raise herr(422, "Подтверждение должно быть явным.", "Раҫлау асыҡ булырға тейеш.",
                       code="child_restraint_ack_invalid")
        return value


@router.post("/bookings/{booking_id}/commands/v1/confirm-child-restraint", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
def confirm_booking_with_child_restraint(booking_id: int, body: ChildRestraintConfirmIn, user: User = Depends(current_user),
                                        session: Session = Depends(get_session), keyed_body: idempotency.KeyedBody = None):
    command = keyed_body.command(idempotency.Scope.BOOKING_CONFIRM, booking_id, body)

    def apply():
        profile = rideshare_child_restraint_stock.lock_vehicle_profile(session, user.id)
        return _confirm_booking(
            booking_id, user, session, keyed=True, boarding_assistance_seen=body.boarding_assistance_seen is True,
            child_restraint_confirmation=body, vehicle_profile=profile,
        )

    return idempotency.execute(session, user.id, command, apply)


@router.post("/bookings/{booking_id}/commands/v1/confirm", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command_without_body)])
@router.post("/bookings/{booking_id}/confirm", response_model=meeting_points.BookingPublicOut)
def confirm_booking(booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
                    idempotency_key: idempotency.IdempotencyKey = None):
    if idempotency_key is None:
        return _confirm_booking(booking_id, user, session)
    command = idempotency.Command.from_body(idempotency_key, idempotency.Scope.BOOKING_CONFIRM, booking_id)
    return idempotency.execute(session, user.id, command, lambda: _confirm_booking(booking_id, user, session, keyed=True))


def _confirm_booking(
    booking_id: int, user: User, session: Session, *, keyed: bool = False, boarding_assistance_seen: bool = False,
    baggage_version: str | None = None, child_restraint_confirmation: ChildRestraintConfirmIn | None = None,
    vehicle_profile: DriverProfile | None = None,
):
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Подтвердить бронь может только водитель", "Броньды тик водитель генә раҫлай ала")
    if keyed and is_blocked(session, user.id, booking.passenger_id):
        raise herr(403, "Недоступно", "Мөмкин түгел")
    if child_restraint_confirmation is not None:
        if booking.child_restraint_mode != "driver":
            raise herr(409, "В этой брони нет запроса кресла у водителя. Обнови экран.",
                       "Был брондә йөрөтөүсенән ултырғыс һорауы юҡ. Экранды яңырт.",
                       code="booking_child_restraint_changed")
        _require_current_booking_terms(ride, child_restraint_confirmation.expected_terms_version)
    elif booking.status == BookingStatus.pending and booking.child_restraint_mode == "driver":
        raise herr(409, "Подтверди, что нужные кресла и бустеры есть в машине.",
                   "Кәрәкле ултырғыстар һәм бустерҙар машинала барлығын раҫла.",
                   code="booking_child_restraint_ack_required")
    if boarding_assistance_seen and not booking.boarding_assistance:
        raise herr(409, "В этой брони нет просьбы о помощи при посадке. Обнови экран.",
                   "Был брондә ултырыуҙа ярҙам һорауы юҡ. Экранды яңырт.", code="booking_boarding_assistance_changed")
    if baggage_version is not None and booking.baggage_surcharge_rubles is None:
        raise baggage_fare.changed()
    if booking.status == BookingStatus.confirmed:
        if baggage_version is not None:
            breakdown = baggage_fare.current_breakdown(session, booking, ride)
            if breakdown is None or breakdown.version != baggage_version:
                raise baggage_fare.changed()
            agreement = baggage_fare.exact_agreement(session, booking, ride, baggage_version)
            if agreement is None or agreement.driver_accepted_at is None or agreement.passenger_accepted_at is None:
                raise baggage_fare.changed()
        return _booking_result(session, booking, ride, user.id, keyed)
    if booking.status == BookingStatus.cancelled and booking.cancel_reason in (
        "manual_booking_ride_departed", "manual_booking_window_closed",
    ):
        raise herr(*ride_booking_policy.FINAL_REFUSALS[booking.cancel_reason], code=booking.cancel_reason)
    # Подтверждать можно ТОЛЬКО ожидающую бронь: нельзя откатить onboard→confirmed или воскресить cancelled/done.
    if booking.status != BookingStatus.pending:
        raise herr(400, "Эту бронь уже нельзя подтвердить", "Был бронде инде раҫлап булмай",
                   code="booking_cannot_confirm" if keyed else None)
    if booking.boarding_assistance and not boarding_assistance_seen:
        raise herr(409, "Чтобы подтвердить просьбу о помощи, обнови приложение или открой бронь на сайте.",
                   "Ярҙәм һорауын раҫлау өсөн ҡушымтаны яңырт йәки бронде сайтта ас.", code="booking_boarding_assistance_ack_required")
    if booking.baggage_surcharge_rubles is not None and baggage_version is None:
        raise herr(409, "Подтверди вместимость и сумму доплаты за багаж.",
                   "Багаждың һыйыуын һәм өҫтәмә хаҡты раҫла.", code="booking_baggage_surcharge_ack_required")
    guard_rideshare(ride.category)
    rideshare_pilot_route.require_new_route(ride.from_city, ride.to_city, ride.category, ride.waypoints)
    ride_reschedule.require_answer(booking)
    # ⬇️ Пауза «Справедливости» (§2). Подтверждение — это ВСТУПЛЕНИЕ в сделку, а не «начатая
    # поездка»: публикация была до паузы, а обязательство везти человека возникает вот здесь.
    # Гейт стоял на публикации и на брони, а на подтверждении — нет, и отстранённый водитель
    # спокойно доводил дело до рейса (проверено запросом: 200, аудит 2026-08-08, волна 9).
    # Отмена брони отстранённому ОСТАЁТСЯ открытой — иначе пассажир висит в ожидании.
    # Пересчёт профиля может закоммитить сессию и снять замки Ride → Booking.
    ensure_active(session, user.id, refresh=False)
    # Та же вторая дверь для блокировки: бронировать заблокированного нельзя (см. create_booking),
    # а ПОДТВЕРДИТЬ бронь, поставленную до блокировки, было можно — и водитель ехал к человеку,
    # который от него закрылся (аудит 2026-08-08, волна 10). Текст глухой — про факт блокировки
    # второй стороне не сообщаем.
    if not keyed and is_blocked(session, user.id, booking.passenger_id):
        raise herr(403, "Недоступно", "Мөмкин түгел")
    if ride.actual_departed_at is not None:
        raise herr(*ride_booking_policy.RIDE_ALREADY_DEPARTED, code="manual_booking_ride_departed")
    require_existing_codriver_clearance(session, ride, booking.passenger_id)
    now = utcnow()
    manual_until = booking.manual_request_expires_at
    predicates = [
        Booking.id == booking.id,
        Booking.status == BookingStatus.pending,
        Booking.schedule_offer_state.is_distinct_from("pending"),
        select(Ride.id).where(Ride.id == ride.id, Ride.actual_departed_at.is_(None)).exists(),
    ]
    baggage_breakdown = None
    if child_restraint_confirmation is not None and manual_until is None:
        raise herr(409, "Для этой просьбы не сохранился срок подтверждения.",
                   "Был һорауҙы раҫлау ваҡыты һаҡланмаған.", code="manual_booking_window_closed")
    if manual_until is not None:
        if now >= manual_until or ride.status != RideStatus.active:
            raise herr(*ride_booking_policy.WINDOW_CLOSED, code="manual_booking_window_closed")
        if booking.traveler_name is None:
            lock_personal_commitments(session, booking.passenger_id)
            require_available_for_another_ride(session, booking.passenger_id)
            now = utcnow()
            if now >= manual_until:
                raise herr(*ride_booking_policy.WINDOW_CLOSED, code="manual_booking_window_closed")
        if child_restraint_confirmation is not None:
            rideshare_child_restraint_stock.require_acknowledgement(session, ride, booking, vehicle_profile)
        if baggage_version is not None:
            baggage_breakdown = baggage_fare.current_breakdown(session, booking, ride)
            if baggage_breakdown is None or baggage_breakdown.version != baggage_version:
                raise baggage_fare.changed()
            agreement = baggage_fare.exact_agreement(session, booking, ride, baggage_version)
            if agreement is None or agreement.passenger_accepted_at is None:
                raise baggage_fare.changed()
        if booking.front_seat and (not ride.front_seat_available or _front_seat_is_taken(session, ride.id)):
            raise herr(409, *FRONT_SEAT_TAKEN, code="front_seat_taken")
        if not ride_seats.take(
            session, ride, ride_seats.span(ride, booking.pickup_stop, booking.dropoff_stop), booking.seats,
            extra_where=(Ride.status == RideStatus.active, Ride.actual_departed_at.is_(None)),
        ):
            raise herr(*ride_booking_policy.SEATS_TAKEN, code="manual_booking_seats_taken")
    elif baggage_version is not None:
        raise baggage_fare.changed()
    detour_seasonal.require_available(session, ride, detour_seasonal.stored_choices(booking),
                                      config=settings, now=utcnow())
    now = utcnow()
    if manual_until is not None:
        if now >= manual_until:
            raise herr(*ride_booking_policy.WINDOW_CLOSED, code="manual_booking_window_closed")
        predicates.append(Booking.manual_request_expires_at > now)
    # Условный UPDATE (приёмка #189): статус читался без замка, и отмена пассажира в ту же секунду
    # «воскресала» подтверждением — бронь confirmed, а её места уже вернулись в продажу.
    moved = session.execute(update(Booking).where(*predicates)
        .values(status=BookingStatus.confirmed, confirmed_at=now)   # confirmed_at — доказательство встречи (волна 158)
        .execution_options(synchronize_session=False)).rowcount
    if not keyed:
        if manual_until is not None and not moved:
            session.rollback()
        else:
            session.commit()
    elif manual_until is not None and not moved:
        raise herr(409, "Бронь уже изменилась — обнови экран", "Бронь үҙгәргән инде — экранды яңырт")
    session.refresh(booking)
    if not moved:
        if booking.status == BookingStatus.confirmed:
            return _booking_result(session, booking, ride, user.id, keyed)
        raise herr(409, "Бронь уже изменилась — обнови экран", "Бронь үҙгәргән инде — экранды яңырт")
    if keyed:
        if baggage_breakdown is not None:
            baggage_fare.record_acceptance(session, booking, ride, user.id, baggage_breakdown)
        created_at = booking.created_at

        def after_commit():
            if manual_until is not None:
                notify_map_changed()
            _notify_booking_confirmed(
                session, booking, ride,
                record_if=_booking_notice_guard(booking_id, created_at, status=BookingStatus.confirmed),
            )

        return idempotency.booking_applied(
            session, booking, ride, user.id, after_commit=after_commit,
        )
    _notify_booking_confirmed(session, booking, ride)
    if manual_until is not None:
        notify_map_changed()
    return _booking_out(session, booking, ride, user.id)


def _booking_notice_guard(booking_id: int, created_at: datetime, *,
                          status: BookingStatus | None = None, phase: str | None = None):
    """Свежая стадия под тем же замком, что и запись уведомления."""
    def check(session: Session) -> bool:
        if session.get_bind().dialect.name == "sqlite":
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        row = session.exec(select(Booking.status, Booking.driver_phase).where(
            Booking.id == booking_id, Booking.created_at == created_at,
        ).with_for_update()).first()
        if row is None or row.status in (BookingStatus.done, BookingStatus.cancelled):
            return False
        return (status is None or row.status == status) and (phase is None or row.driver_phase == phase)
    return check


def _notify_booking_confirmed(session: Session, booking: Booking, ride: Ride, *, record_if=None) -> None:
    # Уведомление пассажиру: бронь подтверждена водителем (F2: подтверждение открывает
    # телефон/точку сбора/live-гео — говорим об этом сразу).
    route = f"{ride.from_city} → {ride.to_city}"
    push_notification(
        session, booking.passenger_id, "booking",
        "Бронь подтверждена", "Бронь раҫланды",
        f"{route}: водитель подтвердил. Открыты телефон и точка сбора.",
        f"{route}: водитель раҫланы. Телефон һәм йыйылыу урыны асыҡ.",
        ref_kind="booking", ref_id=booking.id,
        **({"record_if": record_if} if record_if is not None else {}),
    )


class CancelIn(BaseModel):
    # Код причины из пресетов UI (changed_mind/found_other/…); пусто = не указана.
    # Потолок — на случай, когда вместо кода приходит сочинение (волна 96).
    reason: str = Field("", max_length=200)
    detour_emergency: rideshare_detour.EmergencyCause | None = None
    expected_terms_key: Optional[str] = Field(None, max_length=64)
    expected_meet_version: StrictInt | None = Field(None, ge=0)


def _cancel_preview(booking: Booking, ride: Ride, user_id: int, when: datetime) -> dict:
    passenger = user_id == booking.passenger_id
    late_from = (ride.depart_at - timedelta(minutes=settings.safety_late_cancel_before_depart_min)
                 if ride.depart_at else None)
    if booking.status in (BookingStatus.cancelled, BookingStatus.done):
        consequence = "terminal"
    elif passenger and booking.status == BookingStatus.onboard:
        consequence = "onboard_no_cancel"
    elif passenger and ride_reschedule.pending(booking):
        consequence = "early"
        late_from = None
    elif booking.driver_phase in ("departed", "arriving"):
        consequence = "driver_departed"
    else:
        consequence = "late" if is_late_cancel(booking, ride, when) else "early"
    terms = dict(consequence=consequence, late_cancel_from=late_from,
                 driver_phase=booking.driver_phase, booking_status=booking.status)
    if user_id == ride.driver_id and rideshare_detour.protected_after_departure(booking, ride):
        terms["detour_emergency_required"] = True
    terms_key = idempotency.fingerprint(
        idempotency.Scope.BOOKING_CANCEL, booking.id, {**terms, "passenger": passenger, "departure": ride.depart_at},
    )
    return {**terms, "terms_key": terms_key, "server_now": when}


def _cancel_terms_changed(preview: dict) -> HTTPException:
    return herr(409, "Условия отмены изменились.", "Кире алыу шарттары үҙгәрҙе.",
                code="cancel_terms_changed", preview=jsonable_encoder(preview))


@router.get("/bookings/{booking_id}/cancel-preview")
def preview_booking_cancel(booking_id: int, response: Response, user: User = Depends(current_user),
                           session: Session = Depends(get_session)):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    response.headers["Cache-Control"] = "no-store"
    preview = _cancel_preview(booking, ride, user.id, utcnow())
    refusal = _child_restraint_refusal_fields(session, booking, ride, is_driver=user.id == ride.driver_id)
    if refusal and _at_verified_pickup(session, booking, ride):
        preview.update(refusal)
    return preview


class DetourShortfallCancelIn(BaseModel):
    terms_key: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


@router.get("/bookings/{booking_id}/detour/shortfall/cancel-preview")
def preview_detour_shortfall_cancel(
    booking_id: int, response: Response, user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    terms_key = read_terms_under_locks(session, ride, booking, user.id)
    response.headers["Cache-Control"] = "no-store"
    return {"terms_key": terms_key, "consequence": "no_penalty"}


@router.post("/bookings/{booking_id}/commands/v1/cancel-detour-shortfall",
             response_model=meeting_points.BookingPublicOut, dependencies=[Depends(idempotency.require_wire_command)])
def cancel_detour_shortfall(
    booking_id: int, body: DetourShortfallCancelIn, background: BackgroundTasks, response: Response,
    user: User = Depends(current_user), session: Session = Depends(get_session),
    keyed_body: idempotency.KeyedBody = None,
):
    command = keyed_body.command(idempotency.Scope.BOOKING_DETOUR_SHORTFALL_CANCEL, booking_id, body)
    response.headers["Cache-Control"] = "no-store"
    return idempotency.execute(
        session, user.id, command,
        lambda: _cancel_booking(
            booking_id, None, user, session, attempts=3, background=background, keyed=True,
            detour_shortfall_key=body.terms_key,
        ),
        final_refusals=SHORTFALL_FINAL_REFUSALS, rejected_response=replay_shortfall_refusal,
    )


@router.post("/bookings/{booking_id}/commands/v1/cancel", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command)])
@router.post("/bookings/{booking_id}/cancel", response_model=meeting_points.BookingPublicOut)
def cancel_booking(booking_id: int, background: BackgroundTasks, request: Request, body: Optional[CancelIn] = None,
                   user: User = Depends(current_user), session: Session = Depends(get_session),
                   keyed_body: idempotency.KeyedBody = None):
    if (body is not None and body.reason.strip() == CHILD_RESTRAINT_CANCEL_REASON
            and not request.url.path.endswith("/commands/v1/cancel")):
        raise herr(409, "Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел",
                   code="child_restraint_wire_required")
    if keyed_body is None:
        return _cancel_booking(booking_id, body, user, session, attempts=3, background=background)
    command = keyed_body.command(idempotency.Scope.BOOKING_CANCEL, booking_id, body)

    def rejected_response(code):
        if code == "cancel_terms_changed":
            booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
            return _cancel_terms_changed(_cancel_preview(booking, ride, user.id, utcnow()))
        return None

    return idempotency.execute(
        session, user.id, command,
        lambda: _cancel_booking(booking_id, body, user, session, attempts=3, background=background, keyed=True),
        rejected_response=rejected_response,
    )


def _at_verified_pickup(session: Session, booking: Booking, ride: Ride) -> bool:
    entry = snapshot_cached()
    target = meeting_points.gps_target(ride, booking, entry)
    place = pickup_of(ride, booking, entry)
    if target is not None or place.kind == "start":
        meters = _verify_arrival(session, booking, ride, target_override=target)
        return meters is not None and meters <= settings.arrival_verify_radius_m
    if place.kind == "stop":
        kilometers = _distance_to_stop_km(session, ride, place)
        return kilometers is not None and kilometers <= settings.stop_verified_km
    return False


def _cancel_booking(booking_id: int, body: Optional[CancelIn], user: User, session: Session, *, attempts: int,
                    background: Optional[BackgroundTasks] = None, keyed: bool = False,
                    detour_shortfall_key: str | None = None, detour_driver_refusal: bool = False):
    """Отмена поездки пассажиром или водителем. Места возвращаются в поездку.
    B8-8 («увод мимо приложения»): отмена ПОСЛЕ открытия контакта (бронь подтверждена —
    телефон виден — или в чате уже переписывались) помечается contact_then_cancel —
    только сигнал в админ-пульс, честных не наказываем."""
    get_booking = lock_booking_and_ride_for_user if keyed else booking_and_ride_for_user
    booking, ride = get_booking(session, booking_id, user)
    if detour_shortfall_key is not None and detour_shortfall_key != read_terms_under_locks(session, ride, booking, user.id):
        raise shortfall_cancel_refusal(409, "detour_shortfall_cancel_changed")
    raw_reason = (body.reason.strip()[:80] or None) if body is not None else None
    driver = user.id == ride.driver_id
    child_restraint_refusal = raw_reason == CHILD_RESTRAINT_CANCEL_REASON
    if child_restraint_refusal and not rideshare_child_restraint.can_report(booking, is_driver=driver):
        raise rideshare_child_restraint.refusal_unavailable(409 if driver else 403)
    emergency = body.detour_emergency if body is not None else None
    if emergency is not None:
        rideshare_detour.require_emergency_driver(user.id == ride.driver_id)
        if body.reason.strip():
            raise herr(422, "Выбери одну причину отмены.", "Кире алыуҙың бер сәбәбен һайла.",
                       code="detour_emergency_reason_conflict")
    expected_terms = body.expected_terms_key if body is not None else None
    if child_restraint_refusal and booking.status in (BookingStatus.cancelled, BookingStatus.done):
        if booking.cancel_reason != CHILD_RESTRAINT_CANCEL_REASON or booking.cancelled_by != user.id:
            raise rideshare_child_restraint.refusal_unavailable()
        return _booking_result(session, booking, ride, user.id, keyed)
    if expected_terms is not None or booking.status not in (BookingStatus.cancelled, BookingStatus.done):
        # Блокируем строки поездки и брони → две одновременные отмены не вернут места ДВАЖДЫ.
        # V4: порядок локов Ride → Booking — ЕДИНЫЙ с cancel_ride (иначе обратный порядок
        # cancel_ride(Ride→Booking) vs cancel_booking(Booking→Ride) даёт deadlock под нагрузкой).
        # populate_existing: БЕЗ него лок сторожит пустоту. Обе строки уже загружены выше
        # (booking_and_ride_for_user), а SQLAlchemy при повторной загрузке известного объекта
        # НЕ перезаписывает поля — под локом читались старые значения. На Postgres это хуже,
        # чем на SQLite: ожидание на локе гарантирует, что данные прочитаны до чужого коммита.
        # Итог был такой: места возвращались из устаревшего seats_left → в поездке «освобождалось»
        # больше мест, чем есть в машине (аудит 2026-08-07).
        if not keyed:
            ride_reschedule.lock_sqlite_ride(session, ride.id)
            ride = session.exec(select(Ride).where(Ride.id == booking.ride_id)
                                .with_for_update().execution_options(populate_existing=True)).first()
            # Первая отмена уже могла отработать.
            booking = session.exec(select(Booking).where(Booking.id == booking_id)
                                   .with_for_update().execution_options(populate_existing=True)).first()
        when = utcnow()
        if expected_terms is not None:
            preview = _cancel_preview(booking, ride, user.id, when)
            if expected_terms != preview["terms_key"]:
                raise _cancel_terms_changed(preview)
        if booking.status in (BookingStatus.cancelled, BookingStatus.done):
            return _booking_result(session, booking, ride, user.id, keyed)
        ride_control_call.require_no_review(booking)
        if child_restraint_refusal:
            rideshare_child_restraint.require_refusal(session, booking, ride, body.expected_meet_version, is_driver=driver)
            if not _at_verified_pickup(session, booking, ride):
                raise rideshare_child_restraint.arrival_required()
        # Та же неявка другой дверью: водитель отменяет бронь «в пути» с причиной «не пришёл».
        # Правило одно (решения 14.10 и 17.10.2026): посадка отмечена — спор решает разбор.
        if (booking.status == BookingStatus.onboard and user.id == ride.driver_id
                and body is not None and (body.reason or "").strip() == "no_show"):
            raise _no_show_onboard_refusal(booking)
        # Пассажир уже в машине (водитель отметил «Сел») — отмены нет (как в приложении и на сайте:
        # кнопки «в пути» нет).
        # Иначе прямой запрос возвращал место в продажу, пока человек сидит в машине, а у брони
        # пропадали чат, «поделиться с близким» и SOS по ней (приёмка PR155, 17.10.2026).
        if booking.status == BookingStatus.onboard and user.id == booking.passenger_id:
            raise _onboard_cancel_refusal()
        # Водитель снимает бронь, которую ещё не подтверждал, — это отказ, а не отмена поездки
        # (приёмка 18.10, п.6: пассажиру приходило «Бронь отменена», будто сорвалось что-то общее).
        declined = booking.status == BookingStatus.pending and user.id == ride.driver_id
        contact_opened = booking.status in (BookingStatus.confirmed, BookingStatus.onboard) or (
            session.exec(select(Message.id).where(Message.booking_id == booking_id).limit(1)).first()
            is not None
        )
        # Белый список кодов (порт из pr88): произвольная строка в БД не попадает, неизвестный
        # код (старый/будущий клиент) не теряем — сводим к "other".
        protected = driver and rideshare_detour.protected_after_departure(booking, ride)
        if raw_reason == "no_show" and driver:
            if (protected or ride_control_call.applies(ride, booking)
                    or (rideshare_disruption.enabled() and rideshare_disruption.is_passenger_category(ride.category))):
                return _mark_no_show(booking_id, user, session, keyed=keyed)
            detour_seasonal.require_stored_side(session, ride, booking, "pickup", config=settings, now=when)
        emergency_reason = (None if child_restraint_refusal
                            else rideshare_detour.cancellation_reason(protected, emergency))
        schedule_state = booking.schedule_offer_state
        if ride_reschedule.pending(booking):
            if user.id == ride.driver_id and raw_reason == "no_show":
                ride_reschedule.require_answer(booking)
            if user.id == booking.passenger_id:
                schedule_state = "expired" if when >= booking.schedule_offer_pickup_at else "declined"
            else:
                schedule_state = "closed"
        # «Отклонил» ставит только сервер: подделанный код от клиента — «другое» (ревью Opus 23.10).
        # Отказ помечаем всегда, даже с причиной: экран брони и пуш говорят одно и то же;
        # причину водителя сохраняем отдельным полем — для пуша, разборов и статистики.
        reason = raw_reason if raw_reason in CANCEL_REASONS or child_restraint_refusal else ("other" if raw_reason else None)
        причина_код = emergency_reason or (reason if reason != "driver_declined" else ("other" if not declined else None))
        if ride_reschedule.pending(booking) and user.id == booking.passenger_id:
            причина_код = ride_reschedule.EXPIRED if schedule_state == "expired" else ride_reschedule.DECLINED
        if detour_shortfall_key is not None:
            причина_код = DETOUR_SHORTFALL_CANCEL_REASON
        if detour_driver_refusal:
            причина_код = DETOUR_DRIVER_REFUSAL_CANCEL_REASON
        replacement = (rideshare_replacement.capture(booking, ride, when)
                       if driver and raw_reason != "no_show" and not child_restraint_refusal else None)
        changed = session.execute(update(Booking).where(
            Booking.id == booking_id, Booking.status == booking.status,
            Booking.schedule_offer_version.is_not_distinct_from(booking.schedule_offer_version),
            Booking.schedule_offer_state.is_not_distinct_from(booking.schedule_offer_state),
        ).values(
            status=BookingStatus.cancelled, cancelled_at=when,
            contact_then_cancel=contact_opened and not detour_driver_refusal,
            cancel_reason="driver_declined" if declined else причина_код,
            decline_reason=причина_код if declined else None,
            schedule_offer_state=schedule_state,
            cancelled_by=user.id,
            replacement_snapshot_json=replacement,
            # RS-03 Б: отмена снимает активное предложение места (+meet_version).
            **meeting_points.clear_proposal_on_transition(booking),
        ).execution_options(synchronize_session=False))
        if changed.rowcount == 0:
            if not keyed:
                session.rollback()
            session.refresh(booking)
            if booking.status in (BookingStatus.cancelled, BookingStatus.done):
                return _booking_result(session, booking, ride, user.id, keyed)
            # Стадия успела перейти pending→confirmed/onboard. Снова применяем
            # правила отмены к новой стадии, включая запрет пассажиру в машине. Без замков (SQLite)
            # стадия может меняться снова и снова — не больше трёх попыток, потом «обнови экран».
            if attempts <= 1:
                raise herr(409, "Бронь уже изменилась — обнови экран", "Бронь үҙгәргән инде — экранды яңырт")
            return _cancel_booking(booking_id, body, user, session, attempts=attempts - 1,
                                   background=background, keyed=keyed, detour_shortfall_key=detour_shortfall_key,
                                   detour_driver_refusal=detour_driver_refusal)
        safety_notice = None
        if child_restraint_refusal:
            safety_notice = rideshare_child_restraint.stage_refusal(session, booking, ride, when, is_driver=driver)
        elif driver and emergency_reason is None:
            safety_notice = rideshare_disruption.record(session, booking, ride, when)
        # Место возвращается только на СВОЁМ участке брони (RS-02 А) — той же CAS, что списание;
        # статус брони уже сменили выше, поэтому нетронутый снимок пересчитается из живых броней.
        if ride_seats.holds_seat(booking):
            ride_seats.release(session, ride.id,
                               ride_seats.span(ride, booking.pickup_stop, booking.dropoff_stop),
                               booking.seats)
        def notify():
            if safety_notice is not None:
                send_recorded_notification(session, safety_notice)
            _notify_booking_cancelled(session, booking, ride, user.id, declined, причина_код, background)

        if keyed:
            session.refresh(booking)
            return idempotency.booking_applied(session, booking, ride, user.id, after_commit=notify)
        session.commit()
        session.refresh(booking)
        notify()
    return _booking_result(session, booking, ride, user.id, keyed)


def _notify_booking_cancelled(session: Session, booking: Booking, ride: Ride, user_id: int,
                              declined: bool, reason: Optional[str], background: Optional[BackgroundTasks]) -> None:
    trip_wake.poke(booking.id)
    notify_map_changed()
    if cancelled_in_transit(booking):
        notify_cancelled_in_transit(session, booking, ride, background)
        return
    other_id = ride.driver_id if user_id == booking.passenger_id else booking.passenger_id
    route = f"{ride.from_city} → {ride.to_city}"
    отменил_водитель = user_id != booking.passenger_id
    причина_ru, причина_ba = cancel_reason_text(reason if declined and reason not in (None, "other")
                                                else booking.cancel_reason)
    тело_ru = route + (f". {причина_ru}" if причина_ru else "")
    тело_ba = route + (f". {причина_ba}" if причина_ba else "")
    if booking.replacement_snapshot_json:
        тело_ru += " Открой бронь, чтобы посмотреть варианты и связаться с поддержкой."
        тело_ba += " Варианттарҙы ҡарарға һәм ярҙам хеҙмәтенә яҙырға бронде ас."
    elif booking.cancel_reason in DETOUR_EMERGENCY_TEXT:
        тело_ru += " Если нужна помощь, открой бронь."
        тело_ba += " Ярҙәм кәрәк булһа, бронде ас."
    elif отменил_водитель:
        тело_ru += " Можно поискать другие поездки по этому маршруту."
        тело_ba += " Был маршрут буйынса башҡа сәфәрҙәрҙе эҙләп ҡарарға була."
    заголовок_ru, заголовок_ba = (("Водитель отклонил бронь", "Йөрөтөүсе бронде кире ҡаҡты") if declined
                                  else ("Бронь отменена", "Бронь ҡалдырылды"))
    push_notification(
        session, other_id, "booking",
        заголовок_ru, заголовок_ba,
        тело_ru, тело_ba,
        ref_kind="booking", ref_id=booking.id,
    )


def notify_cancelled_in_transit(session: Session, booking: Booking, ride: Ride,
                                background: Optional[BackgroundTasks] = None) -> None:
    """Бронь отменили, когда пассажир был в машине (`cancelled_in_transit`): пассажиру — срочный пуш
    с путём к помощи (SOS и «Застрял» работают и по отменённой брони), близким, с кем он поделился
    поездкой, — SMS «отменили в пути» (один раз, под общим потолком SMS, «Только SOS» не тревожим);
    несовершеннолетний — ещё SMS взрослому из брони (решение 24.10.2026, тот же шлюз и потолок).
    Причину отмены не пишем: «пассажир опоздал» и прочие причины до посадки здесь неправда.

    Отмена к этому моменту уже сохранена — ни один шаг здесь её не роняет: дежурный первым, сбой
    шага SMS близким только в лог (приёмка PR205: иначе водитель получал 500, дежурный — ничего,
    а остальные пассажиры «Снять поездку» — ни слова, и повтор отмены уже ничего не досылал)."""
    route = f"{ride.from_city} → {ride.to_city}"
    bid = booking.id
    # Дежурному — номер брони и поездки, без телефонов и координат: человек мог остаться на трассе,
    # а SOS он может и не нажать. Сбой Telegram отмену не откатывает (она уже сохранена). После
    # ответа (как SEVERE-инцидент): медленный Telegram не держит водителя у кнопки «Отменить».
    from .. import services
    text = (f"⚠️ Поездку отменили в пути: бронь #{bid}, поездка #{ride.id} ({route})"
            + (", пассажир — несовершеннолетний" if booking.minor_passenger else ""))
    if background is not None:
        background.add_task(services.notify_admin_telegram, text)
    else:
        services.notify_admin_telegram(text)
    push_notification(
        session, booking.passenger_id, "booking",
        "Поездку отменили в пути", "Сәфәр юлда кире алынды",
        f"{route}. Если нужна помощь — SOS или «Застрял на трассе» в приложении.",
        f"{route}. Ярҙам кәрәк булһа — ҡушымтала SOS йәки «Юлда ҡалдым».",
        # Мимо потолка «шторма»: отмена в пути бывает раз на бронь, а чат перед ней (6–8 сообщений
        # водителя за минуту) иначе глушил ровно этот пуш (приёмка PR205).
        ref_kind="booking", ref_id=booking.id, urgent=True, storm_exempt=True,
    )
    passenger = session.get(User, booking.passenger_id)
    if passenger is not None:
        from .family import notify_family_trip_status, notify_guardian_cancelled_in_transit
        try:
            notify_family_trip_status(session, bid, passenger, "cancelled_onboard")
        except Exception as e:  # noqa: BLE001 — отмена уже сохранена, остальные уведомления важнее
            session.rollback()
            log.warning(f"[CANCEL-IN-TRANSIT] сбой на шаге SMS близким по брони #{bid} "
                        f"(часть могла уйти): {type(e).__name__}")
        # Несовершеннолетний: SMS взрослому из брони (решение 24.10.2026) — ПОСЛЕ близких: так видно,
        # кому из них «отменили в пути» уже ушло, и маме, которая и близкий, и взрослый, второе SMS не идёт.
        try:
            notify_guardian_cancelled_in_transit(session, bid, passenger)
        except Exception as e:  # noqa: BLE001 — отмена уже сохранена
            session.rollback()
            log.warning(f"[CANCEL-IN-TRANSIT] сбой на шаге SMS взрослому по брони #{bid}: {type(e).__name__}")


def _onboard_cancel_refusal() -> HTTPException:
    """Отказ отмены пассажиру «в пути»: что делать вместо отмены — на двух языках.

    «В пути» ставит водитель своей отметкой «Сел» (17.10.2026), и отказ видит прежде всего тот,
    кто НЕ садился: водитель отметил не того или уехал без него. Поэтому текст говорит, что
    случилось, и ведёт к разбору — «Сообщить о проблеме» есть на экране поездки (приёмка PR174)."""
    return HTTPException(status_code=409, detail={
        "ru": "Водитель отметил посадку. Не садился — сообщи о проблеме.",
        "ba": "Йөрөтөүсе ултырыуҙы билдәләне. Ултырмаған булһаң — проблема тураһында хәбәр ит.",
        "code": "onboard_no_cancel",
    })


def _no_show_onboard_refusal(booking: Booking) -> HTTPException:
    """Отказ «неявки» по брони «в пути»: что случилось и что делать дальше — на двух языках.
    `code` — машинная причина: по ней клиент сразу меняет «Не пришёл» на «Пассажир в машине».
    С 17.10.2026 посадку отмечает сам водитель: промахнулся — «Отменить» в первые минуты.
    `boarding_undo_sec` — сколько их осталось: карточка показывает «Отменить» с верным отсчётом,
    а не сразу разбор (приёмка PR174)."""
    minutes = int(BOARDING_UNDO_WINDOW.total_seconds() // 60)
    return HTTPException(status_code=409, detail={
        "ru": f"Пассажир уже отмечен в машине — неявку не отметить. Отметил по ошибке — нажми «Исправить посадку» "
              f"в первые {minutes} минут: исправление подтвердит пассажир. Позже — сообщи о проблеме: разберёмся.",
        "ba": f"Пассажир машинала тип билдәләнгән инде — килмәүҙе билдәләп булмай. Яңылыш билдәләһәң — "
              f"тәүге {minutes} минутта «Ултырыуҙы төҙәтергә»гә баҫ: пассажир раҫлаясаҡ. "
              "Һуңыраҡ — проблема тураһында хәбәр ит: тикшерербеҙ.",
        "code": "passenger_onboard",
        "boarding_undo_sec": _boarding_undo_request_left(booking),
        **_boarding_undo_fields(booking),
    })


def _no_show_too_early_refusal(ride: Ride, booking: Optional[Booking] = None, now=None) -> HTTPException:
    """Отказ «Не пришёл» раньше срока: пассажир ещё может подойти (решение 18.10.2026).

    `code` — машинная причина, `no_show_wait_sec` — сколько секунд осталось (для клиента, как
    `boarding_undo_sec` в отказе `passenger_onboard`), `no_show_at` — момент, с которого можно.
    Клиент по ним не гадает про срок, а берёт его отсюда. Текст называет, от чего считаем: от
    выезда или от «Подъезжаю», если водитель нажал его позже выезда."""
    control_mode = ride_control_call.applies(ride, booking)
    minutes = int((ride_control_call.WAIT if control_mode else NO_SHOW_WAIT).total_seconds() // 60)
    at = no_show_available_at(ride, booking)
    arriving = booking.arriving_at if booking else None
    agreed_pickup_at = ride_timetable.roadway_pickup_at(booking)
    if control_mode:
        since_ru, since_ba = "после контрольного звонка", "тикшереү шылтыратыуынан"
    elif arriving and (not (agreed_pickup_at or ride.depart_at) or arriving > (agreed_pickup_at or ride.depart_at)):
        since_ru, since_ba = "после «Подъезжаю»", "«Яҡынлашам»дан һуң"
    elif agreed_pickup_at is not None:
        since_ru, since_ba = "после согласованного времени посадки", "килешелгән ултырыу ваҡытынан һуң"
    else:
        since_ru, since_ba = "после времени выезда", "сығыу ваҡытынан"   # слово в слово как в PR182
    return HTTPException(status_code=409, detail={
        "ru": f"Пока рано: пассажир ещё может подойти. Неявку можно отметить через {minutes} минут {since_ru}.",
        "ba": f"Әле иртә: пассажир килеп етеүе мөмкин. Килмәүҙе {since_ba} {minutes} минут үткәс кенә билдәләп була.",
        "code": "no_show_too_early",
        "no_show_wait_sec": no_show_wait_left(ride, now, booking),
        "no_show_at": at.isoformat() if at else None,
        **({"control_call_started": True} if booking is not None and ride_control_call.unresolved(booking) else {}),
    })


class ControlCallIn(BaseModel):
    epoch: int = Field(ge=0)


class ControlCallReviewIn(ControlCallIn):
    continued: bool = Field(strict=True)


def _lock_control_call(session: Session, booking_id: int, user: User):
    _, original_ride = booking_and_ride_for_user(session, booking_id, user)
    ride_reschedule.lock_sqlite_ride(session, original_ride.id)
    booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Подтвердить звонок может только водитель.", "Шылтыратыуҙы тик йөрөтөүсе раҫлай ала.")
    return booking, ride


@router.post("/bookings/{booking_id}/control-call/reconciliation")
def reconcile_control_call(booking_id: int, body: ControlCallReviewIn, user: User = Depends(current_user),
                           session: Session = Depends(get_session)):
    booking, ride = _lock_control_call(session, booking_id, user)
    case = ride_control_call.find_case(session, booking, body.epoch)
    if case:
        return ride_control_call.reconcile(session, booking, ride, case, body.continued, utcnow())
    now = utcnow()
    _require_current_call(booking, ride, body.epoch, now)
    ride_control_call.require_no_review(booking)
    if booking.control_call_at is not None and not body.continued:
        return {"state": "resolved", "continued": False}
    if booking.control_call_at is None:
        _require_call_window(session, booking, ride, user, now)
    return ride_control_call.reconcile(session, booking, ride, None, body.continued, now)


def _require_current_call(booking: Booking, ride: Ride, epoch: int, now: datetime):
    if ride.status != RideStatus.active or booking.status != BookingStatus.confirmed:
        raise herr(409, "Звонок сейчас нельзя подтвердить.", "Шылтыратыуҙы хәҙер раҫлап булмай.",
                   code="control_call_unavailable")
    ride_reschedule.require_answer(booking)
    if booking.control_call_epoch != epoch:
        raise herr(409, "Посадка изменилась. Обнови бронь перед звонком.",
                   "Ултырыу үҙгәрҙе. Шылтыратыр алдынан бронде яңырт.",
                   code="control_call_stale", **_no_show_fields(ride, booking, now))


def _require_call_window(session: Session, booking: Booking, ride: Ride, user: User, now: datetime):
    if not ride_control_call.applies(ride, booking):
        raise herr(409, "Контрольный звонок пока недоступен.", "Тикшереү шылтыратыуы әлегә мөмкин түгел.",
                   code="control_call_unavailable")
    if not booking_contacts_open(booking, ride, now) or is_blocked(session, user.id, booking.passenger_id):
        raise herr(409, "Связь по этой брони сейчас недоступна.", "Был бронь буйынса бәйләнеш хәҙер мөмкин түгел.",
                   code="control_call_contact_unavailable")
    if no_show_needs_arriving(ride, booking):
        raise herr(409, "Сначала нажми «Подъезжаю».", "Тәүҙә «Яҡынлашам»ға баҫ.",
                   code="no_show_needs_arriving", **_no_show_fields(ride, booking, now))
    pickup_at = ride_control_call.planned_pickup(ride, booking)
    if pickup_at is None or now < pickup_at:
        raise herr(409, "Звонок можно подтвердить с планового времени посадки.",
                   "Шылтыратыуҙы планлаштырылған ултырыу ваҡытынан раҫлап була.",
                   code="control_call_too_early", **_no_show_fields(ride, booking, now))
    detour_seasonal.require_stored_side(session, ride, booking, "pickup", config=settings, now=now)


@router.get("/bookings/{booking_id}/control-call/contact")
def control_call_contact(booking_id: int, epoch: int, response: Response,
                         user: User = Depends(current_user), session: Session = Depends(get_session)):
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if ride.driver_id != user.id:
        raise herr(403, "Контрольный звонок пока недоступен.",
                   "Тикшереү шылтыратыуы әлегә мөмкин түгел.")
    now = utcnow()
    _require_current_call(booking, ride, epoch, now)
    ride_control_call.require_no_review(booking)
    _require_call_window(session, booking, ride, user, now)
    if booking.control_call_at is not None:
        raise herr(409, "Контрольный звонок пока недоступен.", "Тикшереү шылтыратыуы әлегә мөмкин түгел.",
                   code="control_call_unavailable")
    if booking.minor_passenger:
        number = normalize_guardian_phone(booking.minor_guardian_phone or "")
    else:
        number = _completed_phone_value(session.get(User, booking.passenger_id))
    if not number:
        raise herr(409, "Связь по этой брони сейчас недоступна.", "Был бронь буйынса бәйләнеш хәҙер мөмкин түгел.",
                   code="control_call_contact_unavailable")
    response.headers["Cache-Control"] = "no-store"
    return {"number": number, "guardian": bool(booking.minor_passenger)}


@router.post("/bookings/{booking_id}/control-call")
def confirm_control_call(booking_id: int, body: ControlCallIn, user: User = Depends(current_user),
                         session: Session = Depends(get_session)):
    booking, ride = _lock_control_call(session, booking_id, user)
    now = utcnow()
    _require_current_call(booking, ride, body.epoch, now)
    ride_control_call.require_no_review(booking)
    if booking.control_call_at is not None:
        return _no_show_fields(ride, booking, now)
    _require_call_window(session, booking, ride, user, now)
    now = utcnow()
    booking.control_call_at = now
    session.add(booking)
    note = stage_notification(
        session, booking.passenger_id, "booking",
        "Водитель ждёт у места посадки", "Йөрөтөүсе ултырыу урынында көтә",
        "Водитель подтвердил попытку звонка. Если нет спора, через 10 минут он может отметить неявку.",
        "Йөрөтөүсе шылтыратырға тырышыуын раҫланы. Бәхәс булмаһа, 10 минуттан ул килмәүҙе билдәләй ала.",
        ref_kind="booking", ref_id=booking.id,
    )
    session.commit()
    send_recorded_notification(session, note, urgent=True)
    return _no_show_fields(ride, booking, now)


def _guard_no_show_window(booking: Booking, ride: Ride) -> None:
    ride_control_call.require_no_review(booking)
    ride_reschedule.require_answer(booking)
    if ride_control_call.applies(ride, booking) and booking.control_call_at is None:
        raise herr(409, "Сначала позвони пассажиру и подтверди попытку звонка.",
                   "Тәүҙә юлсыға шылтырат һәм шылтыратыуҙы раҫла.",
                   code="control_call_required", **_no_show_fields(ride, booking))
    if booking.control_call_at is None and no_show_needs_arriving(ride, booking):
        raise _no_show_needs_arriving_refusal()
    if no_show_wait_left(ride, booking=booking) > 0:
        raise _no_show_too_early_refusal(ride, booking)


def _no_show_needs_arriving_refusal() -> HTTPException:
    """Отказ «Не пришёл» на поездке с остановками до «Подъезжаю» по этой брони (решение 18.10.2026).

    Пассажир на остановке ещё не знает, что машина рядом: «Водитель подъезжает» ему приходит только
    после «Подъезжаю». `code` — машинная причина: по ней клиент вместо кнопки пишет «Сначала нажми
    «Подъезжаю»». `no_show_at` — null: срока ещё нет, он появится после «Подъезжаю»."""
    minutes = int(NO_SHOW_WAIT.total_seconds() // 60)
    return HTTPException(status_code=409, detail={
        "ru": f"Сначала нажми «Подъезжаю» — пассажир получит уведомление. Неявку можно отметить через {minutes} минут после этого.",
        "ba": f"Башта «Яҡынлашам»ға баҫ — пассажир хәбәр алыр. Килмәүҙе унан һуң {minutes} минут үткәс кенә билдәләп була.",
        "code": "no_show_needs_arriving",
        "no_show_at": None,
    })


@router.post("/bookings/{booking_id}/commands/v1/no-show", response_model=meeting_points.BookingPublicOut,
             dependencies=[Depends(idempotency.require_wire_command_without_body)])
@router.post("/bookings/{booking_id}/no-show", response_model=meeting_points.BookingPublicOut)
def mark_no_show(booking_id: int, user: User = Depends(current_user), session: Session = Depends(get_session),
                 idempotency_key: idempotency.IdempotencyKey = None):
    if idempotency_key is None:
        return _mark_no_show(booking_id, user, session)
    command = idempotency.Command.from_body(idempotency_key, idempotency.Scope.BOOKING_NO_SHOW, booking_id)
    return idempotency.execute(session, user.id, command, lambda: _mark_no_show(booking_id, user, session, keyed=True))


def _mark_no_show(booking_id: int, user: User, session: Session, *, keyed: bool = False):
    """Водитель отмечает, что пассажир НЕ ЯВИЛСЯ (no-show): бронь → cancelled, места возвращаются,
    ставим no_show + cancel_reason='no_show'. Только водитель этой поездки и только по ПОДТВЕРЖДЁННОЙ
    брони. Идемпотентно. Сигнал доверия «между своими» (отдельно от обычной отмены).

    Не раньше чем через NO_SHOW_WAIT после позднего из «время выезда» и первого «Подъезжаю» по этой
    брони (решение 18.10.2026, образец BlaBlaCar): раньше — 409 `no_show_too_early` с
    `no_show_wait_sec`. На поездке с остановками без «Подъезжаю» — 409 `no_show_needs_arriving`:
    пассажира на остановке сажают позже выезда, и он должен получить «Водитель подъезжает».
    Проверки стоят ДО смены статуса и повторяются под замком, по свежим строкам поездки и брони.
    Время выезда при живых бронях не меняется (`rides.edit_ride` отвечает 409), так что перепроверка —
    защита на будущее и от «Подъезжаю», нажатого в ту же секунду, а не обычный путь. Повтор уже
    отмеченной неявки сроки не проверяет — итог тот же, красной ошибки после успеха нет.

    «В пути» (onboard) — отказ 409 (решение 14.10.2026, docs/decisions.md). С 17.10.2026 посадку
    отмечает сам водитель («Сел»): неявка снимает бронь и возвращает места в продажу, а «Сел» →
    «Не пришёл» перечеркнул бы его же слово. Промахнулся карточкой — «Отменить» в первые
    BOARDING_UNDO_WINDOW (`undo_boarded`), позже — двусторонний разбор (POST /incidents по брони,
    тип passenger_no_show): пассажир объясняется, решает админ, и только подтверждённая неявка
    бьёт по Надёжности. Сторожа — `test_no_show_refused_onboard.py`, `test_driver_marks_boarding.py`."""
    get_booking = lock_booking_and_ride_for_user if keyed else booking_and_ride_for_user
    booking, ride = get_booking(session, booking_id, user)
    if user.id != ride.driver_id:
        raise herr(403, "Отметить неявку может только водитель поездки", "Килмәүҙе тик сәфәр йөрөтөүсеһе генә билдәләй ала")
    if booking.status == BookingStatus.onboard:
        raise _no_show_onboard_refusal(booking)
    if booking.status == BookingStatus.cancelled and booking.no_show:
        # Повтор (двойное нажатие или повтор после потерянного ответа) — неявка уже отмечена, места
        # возвращены один раз. Отвечаем как confirm/cancel/complete: тем же итогом, а не красной
        # ошибкой после успеха (сквозной проход волны 1, 16.10.2026).
        return _booking_result(session, booking, ride, user.id, keyed)
    if booking.status != BookingStatus.confirmed:
        raise herr(409, "Неявку можно отметить только по подтверждённой брони",
                   "Килмәүҙе тик раҫланған бронь буйынса ғына билдәләп була",
                   code="no_show_requires_confirmed" if keyed else None)
    # Порядок локов Ride → Booking — ЕДИНЫЙ с cancel_booking/cancel_ride (V4, без deadlock).
    # populate_existing — по той же причине, что в cancel_booking: обе строки уже загружены выше,
    # и без него «перепроверка под локом» смотрела бы на устаревшие значения (аудит 2026-08-07).
    if not keyed:
        ride_reschedule.lock_sqlite_ride(session, ride.id)
        booking, ride = lock_booking_and_ride_for_user(session, booking_id, user)
        if booking.status == BookingStatus.onboard:
            raise _no_show_onboard_refusal(booking)
        if booking.status != BookingStatus.confirmed:
            return _booking_out(session, booking, ride, user.id)
    detour_seasonal.require_stored_side(session, ride, booking, "pickup", config=settings, now=utcnow())
    rideshare_detour.require_pickup_review(booking, ride)
    _guard_no_show_window(booking, ride)
    # Условный UPDATE, как в отмене: на SQLite нет FOR UPDATE, и отмена пассажира в ту же секунду иначе
    # вернула бы места дважды, а «неявка» затёрла бы её причину (приёмка #189). cancelled_by — кто отметил
    # (неявка бьёт по Надёжности пассажира только после инцидента-подтверждения).
    moved = session.execute(update(Booking).where(
        Booking.id == booking.id, Booking.status == BookingStatus.confirmed,
        Booking.schedule_offer_state.is_distinct_from("pending"),
        Booking.control_call_epoch == booking.control_call_epoch,
    ).values(status=BookingStatus.cancelled, cancelled_at=utcnow(), no_show=True,
             **meeting_points.clear_proposal_on_transition(booking),
             cancel_reason="no_show", cancelled_by=user.id)
        .execution_options(synchronize_session=False)).rowcount
    if not moved:
        if not keyed:
            session.rollback()
        session.refresh(booking)
        if booking.status == BookingStatus.onboard:
            raise _no_show_onboard_refusal(booking)
        return _booking_result(session, booking, ride, user.id, keyed)
    # Вернуть освобождённые места на участке брони (RS-02 А) — той же CAS, что списание;
    # статус уже сменили выше, нетронутый снимок пересчитается из живых броней.
    ride_seats.release(session, ride.id,
                       ride_seats.span(ride, booking.pickup_stop, booking.dropoff_stop),
                       booking.seats)
    if not keyed:
        session.commit()
    session.refresh(booking)
    if keyed:
        return idempotency.booking_applied(
            session, booking, ride, user.id, after_commit=lambda: _notify_no_show(session, booking, ride),
        )
    _notify_no_show(session, booking, ride)
    return _booking_out(session, booking, ride, user.id)


def _notify_no_show(session: Session, booking: Booking, ride: Ride) -> None:
    trip_wake.poke(booking.id)   # канал координат закрывается сразу (см. cancel_booking)
    notify_map_changed()
    route = f"{ride.from_city} → {ride.to_city}"
    push_notification(
        session, booking.passenger_id, "booking",
        "Отмечена неявка", "Килмәгәнлек билдәләнде",
        route, route,
        ref_kind="booking", ref_id=booking.id,
    )


@router.get("/bookings/mine")
def my_bookings(
    limit: Optional[int] = None,        # пагинация (опц., None = все — обратносовместимо)
    offset: int = 0,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    q = select(Booking).where(Booking.passenger_id == user.id).order_by(Booking.id.desc())
    if limit is not None:
        q = q.offset(max(0, offset)).limit(max(1, min(limit, 200)))
    bookings = session.exec(q).all()
    # Джойн сводки поездки (маршрут/водитель/время), чтобы экран «Мои поездки» показывал реальные
    # карточки, а не заглушку. Батч-выборка против N+1. Поле id сохранено → старый клиент не ломается.
    ride_ids = {b.ride_id for b in bookings}
    rides = (
        {r.id: r for r in session.exec(select(Ride).where(Ride.id.in_(ride_ids))).all()}
        if ride_ids else {}
    )
    driver_ids = {r.driver_id for r in rides.values()}
    drivers = (
        {u.id: u for u in session.exec(select(User).where(User.id.in_(driver_ids))).all()}
        if driver_ids else {}
    )
    entry = snapshot_cached()
    out = []
    for b in bookings:
        r = rides.get(b.ride_id)
        drv = drivers.get(r.driver_id) if r else None
        in_transit = cancelled_in_transit(b)
        out.append({
            "id": b.id,
            "ride_id": b.ride_id,
            "seats": b.seats,
            **meeting_points.booking_party_fields(b),
            "price": b.price,
            "status": b.status.value if hasattr(b.status, "value") else b.status,
            "boarding_code": b.boarding_code,
            "onboard_at": b.onboard_at,
            "pay_method": b.pay_method.value if hasattr(b.pay_method, "value") else b.pay_method,
            "pay_amount": b.pay_amount,
            "front_seat": bool(b.front_seat),
            "cancelled_in_transit": in_transit,
            "cancelled_in_transit_at": b.cancelled_at if in_transit else None,
            # Отказ водителя — не «отмена»: «Мои поездки» подписывают его «Отклонена», как экран брони
            # (`/details` → `declined`, приёмка PR210).
            "declined": b.cancel_reason == "driver_declined",
            # Где садится (18.10.2026): "" — начало, «Акъяр» — остановка, null — не указано.
            "pickup_stop": (b.pickup_stop if r is not None and ride_has_stops_raw(r, entry) else ""),
            "dropoff_stop": b.dropoff_stop,
            "ride_has_stops": r is not None and ride_has_stops_raw(r, entry),
            "from_city": r.from_city if r else "",
            "to_city": r.to_city if r else "",
            "depart_at": r.depart_at.isoformat() if r and r.depart_at else "",
            "driver_name": (drv.name if drv and drv.name else ""),
            "driver_verified": bool(drv.verified) if drv else False,
        })
    return out


@router.get("/driver/bookings")
def driver_bookings(response: Response, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Брони на поездки текущего водителя — чтобы оценить пассажиров после поездки."""
    response.headers["Cache-Control"] = "no-store"
    my_rides = session.exec(select(Ride).where(Ride.driver_id == user.id)).all()
    if not my_rides:
        return []
    rides_by_id = {r.id: r for r in my_rides}
    bookings = session.exec(select(Booking).where(Booking.ride_id.in_(list(rides_by_id)))).all()
    # Пассажиры — одним запросом пачкой (анти-N+1), вместо session.get в цикле.
    passenger_ids = {b.passenger_id for b in bookings}
    passengers_by_id = {
        u.id: u for u in session.exec(select(User).where(User.id.in_(passenger_ids))).all()
    } if passenger_ids else {}
    # Что водитель уже поставил по каждой брони. Без этого список после перезагрузки снова
    # показывал пустые звёзды по оценённым пассажирам — человек ставил оценку второй раз,
    # не понимая, засчиталась ли первая. Одним запросом пачкой (анти-N+1).
    my_stars = {
        r.booking_id: r.stars
        for r in session.exec(
            select(Rating).where(Rating.rater_id == user.id,
                                 Rating.booking_id.in_([b.id for b in bookings]))
        ).all()
    } if bookings else {}
    entry = snapshot_cached()
    out: list = []
    now = timeutil.utcnow()
    for b in bookings:
        ride = rides_by_id.get(b.ride_id)
        passenger = passengers_by_id.get(b.passenger_id)
        avg, cnt = user_rating(session, b.passenger_id)
        has_stops = ride is not None and ride_has_stops_raw(ride, entry)
        # Место посадки — только у живых и недавно завершённых броней, как контакты взрослого (P3):
        # отменённая бронь села пассажирки водителю больше не показывает.
        stop_visible = not ride_control_call.review_hides_trip(b, ride) and b.status != BookingStatus.cancelled and (
            b.status != BookingStatus.done or booking_contacts_open(b, ride, now))
        out.append({
            "booking_id": b.id,
            # Своя поездка этой брони: «Снять поездку» предупреждает, сколько её пассажиров уже
            # в машине (23.10.2026). Id своей поездки водитель и так знает — новых данных нет.
            "ride_id": b.ride_id,
            # Вторая сторона для «Сообщить о проблеме» (разбор POST /incidents ждёт respondent_id):
            # по брони «в пути» неявку не отметить, спорную посадку разбирает админ (14.10.2026).
            "passenger_id": b.passenger_id,
            "passenger_name": (passenger.name if passenger and passenger.name else "Пассажир"),
            **_traveler_details(b, ride, stop_visible),
            "passenger_rating": (round(avg, 1) if cnt > 0 else None),
            # RS-02 А: водитель видит, кто сколько мест занял и за сколько (для загрузки по участкам).
            "seats": b.seats,
            **meeting_points.booking_party_fields(
                b, child_restraint_terms_version=ride.terms_version if ride else None,
            ),
            "price": b.price,
            "route": (f"{ride.from_city} → {ride.to_city}" if ride else ""),
            "from_city": ride.from_city if ride else "",
            "to_city": ride.to_city if ride else "",
            "status": b.status,
            "manual_request_expires_at": b.manual_request_expires_at,
            "large_baggage": b.large_baggage,
            "baggage_surcharge_requested": b.baggage_surcharge_rubles is not None,
            "route_detour": b.route_detour,
            "boarding_assistance": ride_booking_policy.boarding_assistance_visible(b),
            "completed_contact_remaining_ms": _completed_contact_remaining_ms(b, ride, now) if stop_visible else None,
            # 0 = ещё не оценивал. Иначе — сколько звёзд поставил (оценку можно изменить).
            "my_stars": my_stars.get(b.id, 0),
            "front_seat": bool(b.front_seat),   # «просит переднее место» в карточке заявки
            "minor_passenger": b.status == BookingStatus.pending and b.minor_passenger,
            # Где садится (18.10.2026): "" — начало маршрута, «Акъяр» — остановка, null — не указано
            # (клиент пишет «Место посадки не указано — уточни в чате») или уже не видно (отмена).
            "pickup_stop": ((b.pickup_stop if has_stops else "") if stop_visible else None),
            "dropoff_stop": (b.dropoff_stop if stop_visible else None),
            "ride_has_stops": has_stops,
            # Сколько секунд ещё можно отменить свою отметку «Сел» (0 — уже нельзя): «Отменить»
            # в карточке переживает перезапуск приложения и не зависит от часов телефона.
            "boarding_undo_sec": _boarding_undo_request_left(b),
            **_boarding_undo_fields(b),
            "onboard_at": b.onboard_at,
            # С какого момента «Не пришёл» доступна (наивный UTC, как `depart_at`): поздний из «выезд»
            # и первого «Подъезжаю» + ожидание (решения 18.10.2026). Клиент срок не хардкодит — до
            # этого момента вместо кнопки подпись, а раньше времени сервер всё равно ответит 409
            # `no_show_too_early`. null — считать не от чего. `no_show_needs_arriving` — поездка с
            # остановками ждёт «Подъезжаю» по этой брони: вместо кнопки «Сначала нажми «Подъезжаю»».
            **(_no_show_fields(ride, b) if ride else
               {"no_show_at": None, "no_show_wait_sec": 0, "no_show_needs_arriving": False,
                "arriving_opens_at": None, "arriving_wait_sec": 0}),
            # RS-03 А: точка встречи/высадки — при confirmed/onboard полностью (нужна «Маршруту»),
            # иначе только флаги «указано»/«ждёт ответа»; после закрытия — ничего.
            **meeting_points.driver_row_meeting_fields(session, b, ride),
            **(_child_restraint_refusal_fields(session, b, ride, is_driver=True) if ride else {}),
        })
    return out


@router.post("/bookings/{booking_id}/lost-item")
def booking_lost_item(booking_id: int, user: User = Depends(current_user),
                      session: Session = Depends(get_session)):
    """«Я забыл вещь в машине» — открывает чат брони на запись ещё на 48 часов.

    У такси такой выход был с 2026-07-26, а у попутки нет. Пока чат попутки оставался
    открытым навсегда, дыры не было — но 2026-08-06 мы его закрыли через сутки после
    поездки, и телефон, забытый на заднем сиденье, стало не вернуть: номер второй стороны
    после поездки не виден. Дыру создало само закрытие чата, поэтому выход обязан быть.

    Доступно обеим сторонам: водитель тоже находит вещи и ищет, чьи они."""
    from datetime import timedelta
    from sqlalchemy import and_, func, or_

    booking, ride = booking_and_ride_for_user(session, booking_id, user)   # 403/404 если не участник
    participant_id = user.id
    other_id = ride.driver_id if participant_id == booking.passenger_id else booking.passenger_id
    contact_block = select(Block.id).where(or_(
        and_(Block.user_id == participant_id, Block.blocked_user_id == other_id),
        and_(Block.user_id == other_id, Block.blocked_user_id == participant_id),
    ))

    def require_unblocked_contact() -> None:
        if session.exec(contact_block).first() is not None:
            raise herr(403, "Переписка недоступна", "Яҙышыу мөмкин түгел")

    if booking.status != BookingStatus.done:
        raise herr(409, "Доступно после завершения поездки",
                   "Сәфәр тамамланғандан һуң мөмкин")
    require_unblocked_contact()
    # Кнопка открывает чат заново — и раньше её можно было жать бесконечно (волна 151).
    #
    # Проверено пробой: поездка была 400 дней назад, пять нажатий подряд — пять раз «готово»
    # и пять уведомлений человеку. Нажимая раз в двое суток, водитель держал бы переписку
    # с пассажиркой открытой сколько угодно, а каждое нажатие ещё и дёргало её уведомлением.
    # Ровно та «травля кнопкой», от которой закрывали брони в волне 51.
    #
    # Две границы. Первая: искать вещь имеет смысл, пока о ней помнят, — через месяц после
    # поездки это уже не поиск вещи, а способ написать человеку. Вторая: не больше трёх раз,
    # иначе даже в пределах месяца получается тот же бесконечный стук.
    now = utcnow()
    if ride.depart_at is not None and now - ride.depart_at > LOST_ITEM_WINDOW:
        raise herr(409,
                   "Поездка была слишком давно. Если вещь так и не нашлась — напиши в поддержку.",
                   "Сәфәр бик күптән булған. Әйбер табылмаһа — ярҙам хеҙмәтенә яҙ.")
    # Ответ мог потеряться: пока чат уже открыт, это повтор того же открытия.
    if booking.lost_item_until is not None and booking.lost_item_until > now:
        return {"ok": True, "chat_open_until": booking.lost_item_until.isoformat()}
    if (booking.lost_item_calls or 0) >= LOST_ITEM_MAX_CALLS:
        raise herr(409,
                   "Чат уже открывали несколько раз. Дальше поможет поддержка.",
                   "Чат бер нисә тапҡыр асылған инде. Артабан ярҙам хеҙмәте кәрәк.")
    # Два запроса могли прочитать старое закрытое окно. Уведомляет только победитель.
    moved = session.execute(update(Booking).where(
        Booking.id == booking.id, Booking.status == BookingStatus.done,
        ~contact_block.exists(),
        func.coalesce(Booking.lost_item_calls, 0) < LOST_ITEM_MAX_CALLS,
        or_(Booking.lost_item_until.is_(None), Booking.lost_item_until <= now),
    ).values(lost_item_calls=func.coalesce(Booking.lost_item_calls, 0) + 1,
             lost_item_until=now + timedelta(hours=48)).execution_options(synchronize_session=False)).rowcount
    session.commit()
    session.refresh(booking)
    if not moved:
        require_unblocked_contact()
        if booking.lost_item_until is not None and booking.lost_item_until > now:
            return {"ok": True, "chat_open_until": booking.lost_item_until.isoformat()}
        raise herr(409,
                   "Чат уже открывали несколько раз. Дальше поможет поддержка.",
                   "Чат бер нисә тапҡыр асылған инде. Артабан ярҙам хеҙмәте кәрәк.")
    if other_id:
        push_notification(
            session, other_id, "message",
            "Забытая вещь", "Онотолған әйбер",
            "Вторая сторона ищет вещь из этой поездки — чат снова открыт на 48 часов.",
            "Сәфәрҙән әйбер эҙләйҙәр — чат 48 сәғәткә асыҡ.",
            ref_kind="booking", ref_id=booking.id,
            record_if=lambda notification_session: notification_session.exec(contact_block).first() is None,
        )
    return {"ok": True, "chat_open_until": booking.lost_item_until.isoformat()}
