"""Pydantic-схемы, общие для нескольких роутеров/сервисов.

`RideOut` витрина поездки используется и в `services` (батч-сборка против N+1),
и в роутерах `rides`. Чтобы не плодить циклический импорт — держим её здесь.
Узко-локальные In-схемы остаются внутри своих роутеров.
"""
from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from .models import RideCategory, RideStatus


class StopPriceOut(BaseModel):
    """Цена до одной остановки (RS-02 Б), целые рубли (D7). Единственная форма выдачи."""
    stop: str
    price: int


class ChildRestraintCount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seats: StrictInt = Field(ge=0, le=8)
    boosters: StrictInt = Field(ge=0, le=8)


class RideDepartureOut(BaseModel):
    id: int
    actual_departed_at: datetime


class RideIn(BaseModel):
    from_city: str = Field(..., max_length=120)   # города — короткие; отсекаем мусорную строку в БД
    to_city: str = Field(..., max_length=120)
    depart_at: datetime
    # Диапазон 1..8 клампится в create_ride («клампим, а не падаем»). По умолчанию 4 — обычная
    # легковая: 1 спереди + 3 сзади (решение Александра 2026-10-14; раньше было 3).
    seats_total: int = 4
    price: int = 0         # диапазон 0..100000 клампится в create_ride
    category: RideCategory = RideCategory.regular
    comment: str = Field("", max_length=2000)
    pickup: str = Field("", max_length=500)
    pickup_lat: Optional[float] = Field(None, ge=-90, le=90)      # валидные координаты (не NaN/мусор)
    pickup_lng: Optional[float] = Field(None, ge=-180, le=180)
    pickup_point_id: Optional[int] = None   # F14: выбрана известная точка сбора из справочника → привязать
    pets_allowed: bool = False
    child_seat: bool = False
    women_only: bool = False
    smoking: bool = False
    baggage: bool = False
    air_conditioner: bool = False
    only_trusted: bool = False        # «только для своих» — поездку увидят/забронируют лишь L3
    quiet: bool = False
    no_minors: bool = False           # не беру пассажиров младше 18 без сопровождения взрослого
    back_max_two: bool = False        # сзади максимум двое → мест не больше 3 (клампит create_ride)
    front_seat_available: bool = True  # переднее место свободно для пассажира
    # Остановки по пути одной строкой. Потолок обязателен: без него сюда влезали сотни тысяч
    # символов, и такая поездка раздувала КАЖДЫЙ ответ ленты — на сельском интернете это
    # мегабайты трафика и зависший экран у всех подряд (аудит 2026-08-08, волна 96).
    # Десяти остановок с запасом хватает: длиннее человек и не пишет.
    waypoints: str = Field("", max_length=500)
    recurrence: str = Field("none", max_length=20)   # none / daily / weekdays / weekly
    # RS-02 Б: цена ДО каждой остановки в порядке частей waypoints, целые рубли (D7).
    # Пусто — одна цена на весь маршрут. Выходные объекты {stop, price} обратно не посылаются.
    stop_prices: list[int] = Field(default_factory=list)
    stop_boarding_minutes: list[StrictInt] = Field(default_factory=list)
    receiver_name: Optional[str] = Field(None, max_length=120)   # посылка: кому отдать
    parcel_size: Optional[str] = Field(None, max_length=80)      # посылка: габарит/вес
    partner_id: Optional[int] = None  # F22: клиника-назначение (для category=hospital), опционально


class RideSeriesDraft(RideIn):
    depart_at: datetime | None = Field(None, exclude=True)

    @field_validator("depart_at", mode="before")
    @classmethod
    def ignore_depart_at(cls, _value):
        return None


class RideSeriesIn(BaseModel):
    ride: RideSeriesDraft
    departures: list[datetime] = Field(min_length=1)


class RideSeriesItem(BaseModel):
    depart_at: datetime
    outcome: Literal["applied", "rejected", "unknown"]
    ride_id: int | None = None
    already: bool = False
    code: str | None = None
    ru: str | None = None
    ba: str | None = None


class RideSeriesOut(BaseModel):
    published: int
    failed: int
    unresolved: int
    items: list[RideSeriesItem]


class RideTemplateOut(BaseModel):
    """Поля для новой обратной поездки в формате RideIn, без времени выезда."""

    from_city: str
    to_city: str
    waypoints: str
    seats_total: int
    price: int
    stop_prices: list[int]
    category: RideCategory
    pets_allowed: bool
    child_seat: bool
    women_only: bool
    smoking: bool
    baggage: bool
    air_conditioner: bool
    only_trusted: bool
    quiet: bool
    no_minors: bool
    back_max_two: bool
    front_seat_available: bool
    dropped: list[str]
    suggested_date: Optional[date] = None


class RideSeatReviewOut(BaseModel):
    seats: int
    terms_version: int
    confirmed: bool


class CodriverPublicOut(BaseModel):
    name: str
    verified: bool


class RideOut(BaseModel):
    """Поездка + витрина водителя (имя/рейтинг/авто) — чтобы приложение рисовало карточку."""
    id: int
    driver_id: int
    codriver: CodriverPublicOut | None = None
    codriver_crew_version: int | None = None
    from_city: str
    to_city: str
    depart_at: datetime
    has_departed: bool = False
    boarding_closed: bool = False
    seat_review: Optional[RideSeatReviewOut] = None
    direct_booking_policy_v52: bool = False
    requires_manual_confirmation: Optional[bool] = None
    instant_booking_ends_at: Optional[datetime] = None
    booking_server_at: Optional[datetime] = None
    child_restraint_stock: ChildRestraintCount | None = None
    boarding_assistance_available: bool = False
    traveler_count_available: bool = False
    seats_total: int
    seats_left: int
    price: int
    category: RideCategory
    comment: str
    pickup: str = ""
    pickup_lat: Optional[float] = None
    pickup_lng: Optional[float] = None
    receiver_name: Optional[str] = None   # посылка: кому отдать
    parcel_size: Optional[str] = None     # посылка: габарит/вес
    partner_id: Optional[int] = None      # F22: клиника-назначение (для category=hospital)
    pets_allowed: bool = False
    child_seat: bool = False
    women_only: bool = False
    smoking: bool = False
    baggage: bool = False
    air_conditioner: bool = False
    only_trusted: bool = False        # «только для своих» — клиент рисует бейдж «круг своих»
    quiet: bool = False
    no_minors: bool = False           # клиент прячет кнопку брони «за подростка» и объясняет почему
    back_max_two: bool = False        # значок «сзади двое»
    front_seat_available: bool = True  # водитель предлагает переднее место
    # Переднее уже обещано другому пассажиру (живая бронь с front_seat). Считается при выдаче,
    # в базе поездки не хранится: правду держит индекс броней, а не копия флага.
    front_seat_taken: bool = False
    waypoints: str = ""
    # Поиск по остановкам (18.10.2026): где этот человек сядет по СВОЕМУ запросу «Откуда».
    # `matched_stop` — название остановки или null; `matched_from_start` — садится в начале
    # маршрута. Клиент сам выбирает место посадки только по ним: названную остановку или начало
    # при `matched_from_start == true`; иначе — ничего (P2-5). Без фильтра — null / false.
    matched_stop: Optional[str] = None
    matched_dropoff_stop: Optional[str] = None
    matched_to_end: bool = False
    matched_from_start: bool = False
    # RS-02 А: версия условий рейса (маршрут/цена/места) — клиент присылает её обратно при брони,
    # и несовпадение даёт 409 вместо брони по устаревшим условиям. Сырой leg_free наружу не идёт:
    # свободные места по участкам — списком ниже (загрузка без имён, как «осталось N мест»).
    terms_version: int = 0
    seats_by_leg: list[int] = []
    # Свободно на участке СВОЕГО запроса, если он однозначен (иначе null — смотри seats_by_leg).
    seats_on_segment: Optional[int] = None
    # Занято мест всего — только в выдаче водителю о его рейсе (/driver/rides).
    seats_booked: Optional[int] = None
    can_edit_stop_timetable: Optional[bool] = None
    can_edit_stops: Optional[bool] = None
    can_price_new_bookings_only: Optional[bool] = None
    can_reschedule: Optional[bool] = None
    # RS-02 Б: цены до каждой остановки (в порядке маршрута) и цена участка запроса в рублях;
    # участок не выбран/неоднозначен — segment_price = полная цена.
    stop_prices: list[StopPriceOut] = []
    stop_boarding_minutes: list[int] = Field(default_factory=list)
    segment_price: Optional[int] = None
    status: RideStatus
    boosted: bool = False             # активный Boost (для подсветки/бейджа на клиенте)
    driver_name: str
    driver_pay_methods: list[str] = Field(default_factory=list)
    card_payment: Literal[False] = False
    driver_rating: float
    driver_rating_count: int = 0   # число учтённых оценок → клиент: «Новичок» при <5 или «★ X · N оценок» (честно, не фейк)
    driver_verified: bool
    driver_car: str
    driver_avatar: str = ""
    driver_online: bool = False
    # F8 «Стаж своего»: вычисляемые бейджи доверия (агрегаты, без новых таблиц).
    driver_trips: int = 0        # завершённых поездок водителя (done-брони, distinct поездок) → бейдж «N поездок»
    driver_since: str = ""       # месяц регистрации водителя "YYYY-MM" → бейдж «С нами с …»
    # Деликатный opt-in сигнал: водитель указала пол «женщина». True только для female;
    # male и «не указан» дают False (мужской пол не выпячиваем, приватность водителя).
    driver_is_woman: bool = False


class DriverRideOut(RideOut):
    """Driver-only controls and saved state for the owner's ride."""

    can_close_detour_requests: bool
    detour_requests_closed_at: datetime | None
    series_managed: bool = False
    has_bookings: bool = False
