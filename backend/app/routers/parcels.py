"""M3 — доставка посылок между сёлами/городами (реальная боль села).

Философия (красные линии):
- Попутка ЛЮДЕЙ бесплатна; сбор берём ТОЛЬКО за вещь-доставку — символический и видимый,
  за реальную услугу «свели отправителя и попутного курьера» (fee_kop из PARCEL_FEES по размеру,
  фиксируется при создании заявки).
- Приватность: телефон получателя виден курьеру ТОЛЬКО после того, как он ПРИНЯЛ посылку.
  До принятия скрыт из /available. Телефоны не логируем (в уведомлениях/логах — без phone).
- Безопасность: отправитель обязан принять правила «не возим запрещённое» (rules_accepted=True)
  при создании — мы логистика между своими, не перевозчик запрещёнки.
- Все пользовательские 4xx — двуязычные через herr(status, ru, ba).

Устройство повторяет стиль этой волны (coupons.py/promo.py): herr, идемпотентность создания,
закрытый IDOR (чужая заявка → 404), короткий код вручения через _gen_code (как в coupons),
admin через _require_admin (обычный HTTPException-строка), уведомления best-effort try/except.

Флоу: отправитель POST /parcels (получает confirm_code, передаёт получателю вне приложения) →
курьер видит открытые заявки в /available (БЕЗ телефона) → POST /parcels/{id}/accept (теперь
видит телефон) → двигает статус accepted→in_transit→delivered; для delivered вводит code, который
получатель называет при передаче → status=delivered. Сбор fee_kop по delivered — доход платформы.
"""
import secrets
from datetime import date, timedelta
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, func, or_, update
from sqlmodel import Session, select

from ..config import settings
from ..db import get_session
from ..logs import admin_action
from ..errors import herr
from ..features import guard_parcels
from ..flood import (TOO_FAST_CREATING, TOO_MANY_CARRYING, TOO_MANY_PARCELS, guard_burst,
                     guard_open_items)
from ..geo import require_qualified_settlements
from ..models import ParcelDelivery, User
from ..parcel_reassignment import (
    ParcelCourierRelease, archive_legacy_costs, courier_service_price, custody_free_conditions,
    has_committed_custody, has_legacy_courier_state, reassigned_service_price, release_assignment,
)
from ..safety_logic import (ensure_active,
                            guard_own_evidence, is_own_media_url)
from ..security import current_user, require_telegram_admin
from ..antifraud import moderate_open_text
from ..services import is_blocked, notify_admin_telegram, push_notification
from ..visibility import FEED_MAX, visible_parcels
from ..timeutil import utcnow
from ..workday import local_day

router = APIRouter(tags=["parcels"])

# Символический сервисный сбор платформы за посредничество (свели отправителя и попутного курьера).
# В копейках: 30 / 60 / 120 ₽ — стартовая гипотеза по размеру посылки. Правится ЗДЕСЬ, без пересборки
# клиента (тариф продукта, не .env). Сбор фиксируется в заявке при создании (fee_kop) и не меняется.
PARCEL_FEES = {"small": 3000, "medium": 6000, "large": 12000}

# Алфавит кода вручения — без похожих символов (0/O, 1/I), чтобы диктовать/вводить без ошибок.
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LEN = 6

# Статусы движения посылки у курьера (accepted → in_transit → delivered).
_COURIER_MOVE = ("in_transit", "delivered")
# Заявка «в работе» у курьера (для /carrying): принята и ещё не завершена. `returning` тоже в
# работе — коробка физически у курьера, он везёт её ОБРАТНО отправителю (аудит 2026-07-26:
# раньше такой посылки не было ни в одном списке — «в пути» навсегда).
_CARRYING_STATUSES = ("accepted", "in_transit", "returning")

# Посылка на руках у курьера: отсюда он может начать возврат (return-start).
_COURIER_HOLDS = ("accepted", "in_transit")
# Откуда курьер снимает СЕБЯ с заказа — только пока коробки у него ещё нет. Из `in_transit`
# снятие означало бы, что заявка уходит в общий список, а посылка при этом едет в машине
# человека, которого в заказе больше нет: другой курьер приезжает к отправителю за тем, чего
# там уже нет, а отправитель не может ни открыть спор (курьер не назначен), ни написать в чат
# (заявка снова «в поиске»). Ровно поэтому и фоновый воркер из `in_transit` заявку в ленту НЕ
# возвращает и courier_id не обнуляет: след «кто вёз» — единственное, по чему потом можно найти
# посылку. Выходы из «везу, но не могу» остаются: «везу обратно» и спор (аудит 2026-08-07).
_RELEASE_STATUSES = ("accepted",)
# Финальные статусы: движения больше нет (нужны для идемпотентности и понятных 409).
_FINAL_STATUSES = ("delivered", "canceled", "returned")
# Статусы, в которых отмена отправителем даёт курьеру компенсацию (он уже выехал за посылкой).
_CANCEL_FEE_STATUSES = ("accepted", "in_transit")


def _guard_papers_not_expired(session: Session, user_id: int) -> None:
    """Просроченные документы закрывают и доставку — но только тому, кто их нам сдавал.

    Дыра была зеркальной той, что чинили с усталостью (2026-08-29). У таксиста истекало
    ОСАГО, гейт закрывал ему такси — и он на ТОЙ ЖЕ машине шёл возить посылки. Полис у
    машины один, дорога одна, и «страховки нет, но коробки вози» не выдерживает ни одной
    проверки: ни здравым смыслом, ни первым же ДТП с чужим грузом в багажнике.

    Граница ровно по тому, что мы знаем. Курьеру, который никогда не подавался в такси,
    ОСАГО никто не показывал — требовать его задним числом значило бы менять условия входа
    для людей, которых мы уже приняли. Такое решение принимает Александр, а не гейт.
    А вот про таксиста мы знаем ТОЧНО: полис кончился, он сам вписал дату. Закрывать на это
    глаза, пока он возит чужие вещи, нельзя.

    Активную доставку не трогаем: гейт стоит на приёме нового заказа. Ту, что уже в машине,
    надо довезти — бросить чужую посылку посреди дороги хуже.
    """
    from .. import taxi as taxi_mod
    if taxi_mod.taxi_docs_expired(session, user_id):
        raise herr(403, taxi_mod.MSG_DOCS_EXPIRED["ru"], taxi_mod.MSG_DOCS_EXPIRED["ba"])


def _guard_courier_can_take(session: Session, user: User, *, settle_wallet: bool = True) -> None:
    """ВЕСЬ список проверок ЧЕЛОВЕКА на приёме курьерского заказа (волна 223).

    Зачем отдельной функцией. Волна 222 донесла до рассылки «новая доставка рядом» ОДНУ
    проверку с этой двери — допуск курьера — и на этом остановилась. А проверок тут восемь,
    и почти все отваливаются САМИ, посреди смены: часы набегают, готовность к рейсу
    становится вчерашней, заказ такси принимается, полис истекает в местную полночь.
    Человек при этом остаётся «на линии».

    Урок волны 221 был «копируй УСЛОВИЕ целиком»; волна 222 скопировала целиком одну
    ФУНКЦИЮ — а дверью оказался весь список у неё на пороге. Поэтому список теперь один,
    и рассылка спрашивает его же (`courier_can_take_now` ниже).

    Мастер-флаг режима (`_guard_courier_enabled`) сюда НЕ входит: он про весь сервис, а не
    про человека, и стоит отдельной строкой у вызывающего.

    Порядок проверок сохранён от исходной двери: у каждой свой текст и свой код ответа,
    и человек должен получить самый понятный ему.
    """
    from .. import pretrip as pretrip_mod
    from .. import quality as quality_mod
    from .. import workday as workday_mod
    from .courier import _guard_courier, _guard_courier_debt, _guard_not_paused, _my_profile
    _guard_courier(user, session)
    # Отдых — общий на оба режима (2026-08-29). Доставка это те же километры и та же ночная
    # трасса, что поездка с пассажиром.
    workday_mod.guard_rested(session, user.id)
    # Готовность к рейсу — тоже общая на оба режима (волна 213): руль, ночная трасса
    # Сибай–Акъяр и встречный свет у курьера те же.
    pretrip_mod.guard_pretrip(session, user.id)
    # Заказ такси уже в работе: крюк за коробкой оплачивает ПАССАЖИР, который платит
    # за время в пути и ждёт машину, едущую к нему.
    _guard_no_live_taxi_order(session, user.id)
    _guard_papers_not_expired(session, user.id)
    # Мягкая пауза по качеству стояла на «выйти на линию» и на витрине, но не на приёме:
    # id заказа курьер уже знал из пуша, и «взять» проходило в один запрос (аудит 2026-08-07).
    _guard_not_paused(_my_profile(session, user.id))
    # Разбор ТЯЖЁЛОЙ жалобы снимает человека с платной работы целиком, а не только с такси
    # (волна 214). Пауза выше — про его оценки за доставки; эта — про руль.
    quality_mod.guard_not_under_severe_review(session, user.id)
    # Комиссия платформы копится долгом (Модель А). У такси блокировка была с начала,
    # у курьера — не было вообще: можно было возить месяцами и не платить (аудит 2026-07-26).
    _guard_courier_debt(session, user.id, settle_wallet=settle_wallet)


def courier_can_take_now(session: Session, user_id: int) -> bool:
    """Тот же список ответом «да/нет» — для рассылки (волна 223).

    Спрашиваем через сами гейты, а не через копию их условий: копия — это второй список,
    а два списка расходятся всегда. Гейты отвечают исключением, поэтому его тут и ловим:
    рассылке нужен факт, а не текст.
    """
    человек = session.get(User, user_id)
    if человек is None:
        return False
    try:
        _guard_courier_can_take(session, человек)
    except HTTPException:
        return False
    return True


def _guard_no_live_taxi_order(session: Session, user_id: int) -> None:
    """Нельзя брать доставку, пока на руках живой заказ такси.

    Раньше между режимами не было ни одной границы: водитель, который едет за пассажиром
    или уже везёт его, мог взять посылку из ленты — система не мешала. Со стороны пассажира
    это выглядит просто: машина, за которую он платит поминутно, вдруг едет не туда.

    Граница ровно одна и по делу: активный такси-заказ. Коробка, лежащая в багажнике с
    прошлой доставки, никому не мешает — её не трогаем. Освободился (высадил, завершил) —
    бери доставку сколько хочешь.
    """
    from ..models import InstantOrder, InstantOrderStatus as S
    живой = session.exec(
        select(InstantOrder).where(
            InstantOrder.driver_id == user_id,
            InstantOrder.status.in_([S.accepted, S.arriving, S.onboard]),
        ).limit(1)
    ).first()
    if живой is not None:
        raise herr(409,
                   "Сначала закончи поездку с пассажиром — потом бери доставку",
                   "Башта юлаусы менән сәфәрҙе тамамла — аҙаҡ илтеү ал")


def _cancel_fee_kop(parcel, *, separate_expenses: bool = False) -> int:
    """Компенсация курьеру за отмену: штраф + дорога к посылке + ожидание (см. courier.py).
    Одна формула на предпросмотр и на саму отмену — иначе человеку показывают одно число,
    а фиксируют другое."""
    from .courier import courier_cancel_fee_kop   # ленивый импорт: цикл courier↔parcels
    return courier_cancel_fee_kop(parcel, separate_expenses=separate_expenses)


def _cancel_fee_parts(parcel, *, separate_expenses: bool = False) -> dict:
    """Разбор той же суммы по строкам — для экрана отмены."""
    from .courier import courier_cancel_fee_parts_kop   # ленивый импорт: цикл courier↔parcels
    return courier_cancel_fee_parts_kop(parcel, separate_expenses=separate_expenses)


def _return_fee_parts(parcel, *, reassigned_price: int | None = None) -> dict:
    """Сколько отправитель вернёт курьеру за дорогу, если получателя так и не будет.
    Ноль, пока курьер не отметил ни одной попытки вручения — см. courier.py."""
    from .courier import courier_return_fee_parts_kop   # ленивый импорт: цикл courier↔parcels
    return courier_return_fee_parts_kop(parcel, reassigned_price=reassigned_price)


def _freeze_return_fee(session: Session, parcel) -> int:
    """Зафиксировать компенсацию курьеру за возврат, если она ещё не зафиксирована.

    Момент важен. Считаем В НАЧАЛЕ возврата, до того как `return-start` добавит свою единицу
    в `delivery_attempts`: сам разворот домой — это решение везти коробку назад, а не попытка
    её вручить. Считай мы после, деньги полагались бы даже тому, кто до двери не доехал.

    Заодно останавливаем часы ожидания: время уже вошло в сумму, а закрытое дело не должно
    дорожать само по себе.
    """
    from .courier import courier_return_fee_kop   # ленивый импорт: цикл courier↔parcels
    if int(getattr(parcel, "return_fee_kop", 0) or 0) > 0:
        return int(parcel.return_fee_kop)
    reassigned_price = reassigned_service_price(session, parcel)
    if reassigned_price is not None:
        _settle_waiting_if_courier(session, parcel)
    parcel.return_fee_kop = courier_return_fee_kop(parcel, reassigned_price=reassigned_price)
    parcel.waiting_started_at = None
    return int(parcel.return_fee_kop)
# Типы доставки, где у комиссии платформы есть РЕАЛЬНЫЙ путь оплаты: одобренный курьер видит
# долг в кабинете и гасит его через /courier/pay-commission. У «по пути» такого пути нет —
# поэтому в отчёте админа эти деньги считаются отдельно и не называются «собрано»
# (дубль _COURIER_TYPES из courier.py: импортировать оттуда нельзя — цикл, courier импортирует нас).
_BILLABLE_TYPES = ("courier", "buy_bring")

# СРОК доставки («нужно к какому дню»): окно выбора — сегодня … +30 дней. Дальше это уже не срок,
# а опечатка в календаре: посылка «к 2027 году» не помогает ни отправителю, ни курьеру.
_DELIVER_BY_MAX_DAYS = 30

# Окно, внутри которого одинаковая заявка от одного человека считается ПОВТОРНЫМ ТАПОМ, а не
# второй посылкой. Минуты хватает с запасом: авто-ретрай запроса и «нажал ещё раз, потому что
# не отреагировало» укладываются в секунды. Отправить вторую такую же посылку тому же человеку
# через минуту — сценарий настолько редкий, что цена ошибки (подождать минуту) ничтожна рядом
# с ценой дубля (две заявки у курьеров, двойная оплата, спор).
_DUPLICATE_WINDOW_SEC = 60

# Что за груз. Закрытый список: свободный текст никто не фильтрует и не агрегирует, а курьеру
# нужно одно слово, по которому он за секунду решит — берусь или нет. «Лекарство» и «рассада»
# требуют разного обращения, но в описании они выглядели одинаково.
CARGO_TYPES = {"documents", "medicine", "food", "clothes", "tech", "other"}


def validate_cargo_type(value: str) -> str:
    """Пусто = не указан (так шлёт старый клиент, это валидно). Незнакомое → «другое»:
    ронять заявку из-за категории нельзя, посылка важнее ярлыка."""
    v = (value or "").strip().lower()
    if not v:
        return ""
    return v if v in CARGO_TYPES else "other"

# Анти-абуз отказов курьера: снялся с заказа больше стольких раз за окно → сигнал админу
# (не блокируем автоматически — «между своими» разбирается человеком).
_RELEASE_ABUSE_LIMIT = 3
_RELEASE_ABUSE_WINDOW_DAYS = 7
# Тип записи в Центре уведомлений, по которой считаем отказы курьера за окно. Отдельной таблицы
# «отказы» нет, а courier_id при снятии обнуляется — след остаётся только здесь (≤16 символов).
_NOTIF_RELEASE = "courier_release"

# Типы спора по доставке (подмножество safety_logic.INCIDENT_TYPES, раздел «B. Курьер / посылки»).
_PARCEL_INCIDENT_TYPES = ("parcel_damage", "parcel_lost", "parcel_delay",
                          "recipient_absent", "wrong_contents")
# Тип по умолчанию для старого клиента (он шлёт только текст `reason`): НЕ severe, чтобы обычная
# жалоба шла в двусторонний разбор (обвинённый объясняется), а не будила админа среди ночи.
_DEFAULT_INCIDENT_TYPE = "parcel_damage"

# data-payload пуша: по нему клиент понимает, КУДА вести человека по тапу. Android открывает
# экран «Посылки», когда type начинается на "parcel". Без этого пуш «Курьер найден» вёл просто
# в приложение, и отправитель узнавал статус, только если сам догадывался переключить вкладку
# (аудит 2026-08-03). Тип держим один на весь жизненный цикл доставки — маршрут-то один.
_PARCEL_PUSH_TYPE = "parcel_status"
# Отдельный тип для рассылки курьерам о НОВОЙ заявке: экран тот же, но это не «мой статус».
_PARCEL_NEW_PUSH_TYPE = "parcel_new"


def _parcel_data(parcel_id: Optional[int], ptype: str = _PARCEL_PUSH_TYPE) -> dict:
    """data для FCM: тип события + id посылки (клиент открывает нужную карточку)."""
    return {"type": ptype, "id": parcel_id}


# ---------- Тела запросов ----------

def blank_date_to_none(v):
    """Пустая строка от клиента = «срок не выбран», а не кривая дата.

    Форма, где поле просто не заполнили, не должна отвечать 422 — «когда получится» это
    нормальный заказ. Общий before-валидатор для обеих точек приёма (ParcelIn, CourierOrderIn)."""
    return None if isinstance(v, str) and not v.strip() else v


class ParcelIn(BaseModel):
    from_city: str = Field("", max_length=80)
    to_city: str = Field("", max_length=80)
    # «Куда именно» — дом/квартира/ориентир. Опциональны (старый клиент их не шлёт), свободный
    # текст: в селе адрес чаще ориентир («у мечети», «синие ворота»), чем улица с табличкой.
    from_address: str = Field("", max_length=200)
    to_address: str = Field("", max_length=200)
    size: str = Field("small", max_length=16)
    description: str = Field("", max_length=2000)
    receiver_name: str = Field("", max_length=120)
    receiver_phone: str = Field("", max_length=40)
    rules_accepted: bool = False
    from_lat: Optional[float] = Field(None, ge=-90, le=90)
    from_lng: Optional[float] = Field(None, ge=-180, le=180)
    to_lat: Optional[float] = Field(None, ge=-90, le=90)
    to_lng: Optional[float] = Field(None, ge=-180, le=180)
    # Объявленная ценность (коп) — ориентир при споре. Раньше форма «по пути» её не слала, и в
    # разборе всегда была ветка «ценность не объявлена» (аудит 2026-07-26). Потолок 100 000 ₽.
    declared_value_kop: int = Field(0, ge=0, le=100_000_00)
    # Сколько отправитель платит курьеру за доставку (коп). У «по пути» цены не было ВООБЩЕ:
    # курьер видел маршрут и размер, а за сколько везти — нигде (аудит 2026-07-26). Теперь
    # отправитель называет сумму сам, и она видна ДО принятия. 0 — тоже честный ответ:
    # «по-соседски, бесплатно», и так и подписано. Деньги идут напрямую (Модель А). Потолок 100 000 ₽.
    price_kop: int = Field(0, ge=0, le=100_000_00)
    # «Нужно доставить не позже этого дня» (ГГГГ-ММ-ДД). Не прислали / null → «не срочно,
    # когда получится» (поведение как раньше). Проверка окна — validate_deliver_by.
    deliver_by: Optional[date] = None
    # Что именно везём. Всё опционально (старый клиент не шлёт → 0/пусто/false, как раньше).
    # Потолок веса 100 кг: выше — это уже не «посылка между своими», а грузоперевозка,
    # для которой нужен другой транспорт и другая ответственность.
    weight_kg: float = Field(0.0, ge=0, le=100)
    cargo_type: str = Field("", max_length=16)
    fragile: bool = False

    @field_validator("deliver_by", mode="before")
    @classmethod
    def _blank_deliver_by(cls, v):
        return blank_date_to_none(v)


class ParcelAcceptIn(BaseModel):
    """Тело /accept — необязательное (старый клиент шлёт пустой POST, это по-прежнему работает)."""
    pickup_photo_url: str = Field("", max_length=500)   # фото «взял целой» (только НАШ URL)


class ParcelStatusIn(BaseModel):
    status: str = Field("", max_length=16)
    code: str = Field("", max_length=12)   # обязателен только для перехода в delivered
    delivery_photo_url: str = Field("", max_length=500)   # фото «отдал целой» (только НАШ URL)
    # Фото «взял целой» на переходе accepted→in_transit. Поле принималось только в /accept, а
    # это разные моменты: заказ берут за час до выезда, у посылки курьер оказывается позже —
    # и снимок в момент «беру заказ» физически невозможен. Без снимка на границе ответственности
    # спор «было битое / стало битое» упирается в слово против слова.
    pickup_photo_url: str = Field("", max_length=500)


class ParcelReasonIn(BaseModel):
    """Причина (снятие курьера / возврат / админ-действие) — видна обеим сторонам, ≤200."""
    reason: str = Field("", max_length=200)


def validate_deliver_by(value: Optional[date]) -> Optional[date]:
    """Проверить срок «нужно доставить не позже этого дня» и вернуть его же.

    Пустое/не прислали → None и никакой ошибки: «не срочно, когда получится» — нормальный
    ответ, а не забытое поле. Прошлое → 422 (срок, который уже вышел, не может быть целью).
    Дальше окна → 422 (см. _DELIVER_BY_MAX_DAYS).

    День МЕСТНЫЙ (Уфа UTC+5, workday.local_day), а не UTC: человек живёт по своим суткам, и
    «сегодня» у него наступает на пять часов раньше, чем у сервера. ОДНА функция на обе точки
    приёма — «по пути» (ParcelIn) и заказ курьера (CourierOrderIn) судят срок одинаково."""
    if value is None:
        return None
    today = local_day()
    if value < today:
        raise herr(422, "Срок доставки уже прошёл — выбери сегодняшний день или позже",
                   "Доставка ваҡыты үткән — бөгөнгө йәки һуңғараҡ көндө һайла")
    if value > today + timedelta(days=_DELIVER_BY_MAX_DAYS):
        raise herr(422, f"Срок доставки — не дальше {_DELIVER_BY_MAX_DAYS} дней",
                   f"Доставка ваҡытын {_DELIVER_BY_MAX_DAYS} көндән алыҫҡа ҡуйып булмай")
    return value


def _is_overdue(p: ParcelDelivery) -> bool:
    """Срок вышел, а доставка ещё не завершена.

    Считаем на СЕРВЕРЕ: у телефона свои часы, свой часовой пояс и своё представление о полуночи —
    «просрочено» должно быть одинаковым и у отправителя, и у курьера. Завершённая доставка
    (delivered/canceled/returned) не просрочена никогда: везти уже нечего, а красный значок на
    вручённой посылке — просто враньё."""
    deadline = getattr(p, "deliver_by", None)
    if deadline is None or p.status in _FINAL_STATUSES:
        return False
    return deadline < local_day()


def _gen_code(session: Session) -> str:
    """Уникальный короткий код вручения (проверка коллизии по БД). Как _gen_code в coupons.py."""
    for _ in range(20):
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LEN))
        exists = session.exec(select(ParcelDelivery.id).where(ParcelDelivery.confirm_code == code)).first()
        if not exists:
            return code
    # практически недостижимо (32^6 пространство) — на всякий случай удлиняем
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LEN + 2))


# ---------- Сериализация ----------

def _settlement(p: ParcelDelivery, delivery: int) -> Optional[dict]:
    """C2: «к оплате получателем» для buy_bring — товар (по факту) + доставка = итого.
    None для не-buy_bring (обычная доставка платится отдельно). goods_actual_kop=0 → товар ещё
    не подтверждён курьером (получатель увидит только доставку, итог обновится после ввода)."""
    if (getattr(p, "delivery_type", "poputka") or "poputka") != "buy_bring":
        return None
    goods = getattr(p, "goods_actual_kop", 0) or 0
    return {
        "goods_actual_kop": goods,      # сколько курьер потратил на товар (0 = ещё не введено)
        "delivery_kop": delivery,       # цена доставки для получателя (без комиссии платформы)
        "total_due_kop": goods + delivery,   # итого к оплате получателем
        "settled": bool(getattr(p, "settled", False)),   # получатель уже рассчитался?
    }


def owed_to_courier_kop(p: ParcelDelivery, session: Optional[Session] = None) -> int:
    """Сколько отправитель остался должен курьеру, когда доставка закрылась. ОДНО правило.

    Случай ровно один, но денежный: «купи и привези», курьер сходил в магазин на СВОИ деньги,
    а получателя не оказалось дома — товар уехал обратно к отправителю. Лекарства теперь
    у отправителя, деньги — потрачены курьером, и вернуть их должен тот, кто заказ сделал.

    Почему это вообще пришлось писать (аудит 2026-08-08, волна 185). Правило «после закупки
    расчёт только через разбор» стояло на двух дверях: отправитель не может отменить,
    курьер не может сняться — обе отвечают «открой спор, чтобы вернуть деньги». А третья
    дверь, возврат, была открыта настежь и молчала: заказ закрывался в `returned`, курьеру
    не приходило вообще ничего, отправителю приходило «комиссию за возврат мы не берём» —
    и человек читал это как «я ничего не должен». Полторы тысячи рублей чужих денег
    исчезали без единой записи. Именно этой дверью и пользуются чаще всех: получателя нет
    дома — обычное дело, а отмена и снятие — редкость.

    Ноль во всех остальных случаях: при вручении получатель рассчитался на месте
    (`settled`), в обычной доставке своих денег курьер не тратит.
    """
    товар = max(int(getattr(p, "goods_actual_kop", 0) or 0), 0)
    тип = getattr(p, "delivery_type", "poputka") or "poputka"
    if p.status == "returned":
        # Возврат «получателя не было» (решение Александра, 29.08): курьер съездил и отстоял,
        # а раньше получал ноль — Сибай → Акъяр это 180 км туда-обратно за свой счёт.
        # Сумма зафиксирована при закрытии возврата, здесь её только читаем.
        возврат = max(int(getattr(p, "return_fee_kop", 0) or 0), 0)
        return (товар if тип == "buy_bring" else 0) + возврат
    # Второй случай (волна 191): доставку ВРУЧИЛИ, а денег курьеру не отдали, и разбор это
    # подтвердил. Тогда отправитель должен и за товар (это деньги курьера из магазина),
    # и за саму доставку: услуга-то оказана, коробка у получателя.
    if p.status == "delivered" and session is not None and p.courier_id:
        from ..debt import unpaid_confirmed_parcel_ids
        if p.id in unpaid_confirmed_parcel_ids(session, p.courier_id):
            price = courier_service_price(p, reassigned_service_price(session, p))
            return товар + max(price, 0)
    return 0


def _parcel_base(p: ParcelDelivery, blur_coords: bool = False, *,
                 reassigned_price: int | None = None, courier_view: bool = False) -> dict:
    """Общие поля заявки БЕЗ приватного телефона, БЕЗ кода вручения и БЕЗ адресов.

    blur_coords=True — округляем точки отправления/получения до ~1 км (2 знака): в открытом
    списке заявок (до принятия) точный адрес дома отправителя/получателя показывать нельзя
    (152-ФЗ, приватность). Точные координаты открываются только принявшему курьеру.

    from_address/to_address («у мечети», «синие ворота») сюда НЕ кладём по той же причине, что
    и телефон получателя: до принятия заявку видит любой курьер. Их добавляет _addresses()."""
    service_price = courier_service_price(p, reassigned_price)
    separate_expenses = reassigned_price is not None

    def _blur(v):
        return round(v, 2) if (blur_coords and v is not None) else v

    return {
        "id": p.id,
        "sender_id": p.sender_id,
        "courier_id": p.courier_id,
        "from_city": p.from_city,
        "to_city": p.to_city,
        "from_lat": _blur(p.from_lat),
        "from_lng": _blur(p.from_lng),
        "to_lat": _blur(p.to_lat),
        "to_lng": _blur(p.to_lng),
        "size": p.size,
        "description": p.description,
        # Условия груза — видны ДО принятия: именно по ним курьер решает, берётся ли он вообще.
        "weight_kg": float(getattr(p, "weight_kg", 0.0) or 0.0),
        "cargo_type": getattr(p, "cargo_type", "") or "",
        "fragile": bool(getattr(p, "fragile", False)),
        "receiver_name": p.receiver_name,
        "fee_kop": p.fee_kop,
        "status": p.status,
        # C1: тип доставки и поля курьерского режима (аддитивно; старый клиент их игнорирует).
        "delivery_type": getattr(p, "delivery_type", "poputka") or "poputka",
        "urgency": getattr(p, "urgency", "bypath") or "bypath",
        # СРОК доставки и серверный флаг «срок вышел». Это НЕ персональные данные, а УСЛОВИЕ
        # заказа: курьер решает, берётся ли он успеть, — значит должен видеть срок ДО принятия,
        # в том числе в открытом списке (в отличие от телефона и адресов, которые скрыты).
        "deliver_by": (p.deliver_by.isoformat() if getattr(p, "deliver_by", None) else None),
        "overdue": _is_overdue(p),
        "declared_value_kop": getattr(p, "declared_value_kop", 0) or 0,
        "cod_amount_kop": getattr(p, "cod_amount_kop", 0) or 0,
        "commission_kop": getattr(p, "commission_kop", 0) or 0,
        # Цена доставки (courier/buy_bring): курьер должен видеть СВОЙ заработок, а не наш сбор.
        # Отдаём под ключом price_kop — его читает клиент (ParcelDto.priceKop). Для попутки = 0.
        "price_kop": service_price if courier_view else p.delivery_price_kop,
        "courier_service_price_kop": reassigned_price,
        # C2: расчёт с получателем (buy_bring) — товар+доставка; None для остальных типов.
        "settlement": _settlement(p, service_price),
        "created_at": p.created_at.isoformat() if p.created_at else None,
        "accepted_at": p.accepted_at.isoformat() if p.accepted_at else None,
        "delivered_at": p.delivered_at.isoformat() if p.delivered_at else None,
        # --- Ветка «что-то пошло не так» (аудит 2026-07-26), аддитивно: старый клиент игнорирует.
        # Фото сюда НЕ кладём: они только для сторон и админа (см. _parcel_for_sender/_courier).
        "return_reason": getattr(p, "return_reason", "") or "",
        "returned_at": p.returned_at.isoformat() if getattr(p, "returned_at", None) else None,
        "delivery_attempts": getattr(p, "delivery_attempts", 0) or 0,
        "cancel_fee_kop": getattr(p, "cancel_fee_kop", 0) or 0,   # компенсация курьеру за отмену
        # СКОЛЬКО будет стоить отмена, если нажать сейчас. Раньше приложение честно
        # предупреждало «будет компенсация», но сумму показывало ТОЛЬКО ПОСЛЕ отмены —
        # человек принимал денежное решение вслепую (аудит 2026-08-06). Ноль означает
        # «отмена бесплатна»: курьера ещё нет или посылка уже закрыта.
        "cancel_fee_preview_kop": (
            _cancel_fee_kop(p, separate_expenses=separate_expenses)
            if (p.courier_id and p.status in _CANCEL_FEE_STATUSES) else 0
        ),
        # Из ЧЕГО сложится эта сумма. Одно число человек читает как «обобрали»;
        # «100 ₽ штраф + 300 ₽ дорога курьера + 70 ₽ ожидание» — то же самое, но
        # с ним не спорят. Форма как у такси (`cancel_fee_parts` в заказе).
        "cancel_fee_parts": (
            _cancel_fee_parts(p, separate_expenses=separate_expenses)
            if (p.courier_id and p.status in _CANCEL_FEE_STATUSES) else None
        ),
        # Возврат «получателя не было»: сколько отправитель вернёт курьеру за дорогу.
        # После закрытия — зафиксированная сумма; до него — сколько выйдет, если вернуть
        # сейчас (ноль, пока курьер не отметил ни одной попытки вручения).
        "return_fee_kop": int(getattr(p, "return_fee_kop", 0) or 0),
        "return_fee_parts": (
            _return_fee_parts(p, reassigned_price=reassigned_price)
            if (p.courier_id and p.status in ("in_transit", "returning")) else None
        ),
        # Повторный заезд по просьбе отправителя. Сколько уже попросил, сколько всего можно
        # и открыта ли кнопка прямо сейчас — считает СЕРВЕР: у клиента нет ни числа попыток
        # курьера, ни предела из конфига, и две реализации этого правила разошлись бы.
        "redeliver_requests": int(getattr(p, "redeliver_requests", 0) or 0),
        "redeliver_max": int(settings.courier_redeliver_max),
        "can_request_redelivery": bool(
            p.courier_id
            and p.status == "in_transit"
            and int(p.delivery_attempts or 0) > 0
            and int(getattr(p, "redeliver_requests", 0) or 0) < int(p.delivery_attempts or 0)
            and int(getattr(p, "redeliver_requests", 0) or 0) < int(settings.courier_redeliver_max)
        ),
    }


def _photos(p: ParcelDelivery) -> dict:
    """Фото-фиксация границ ответственности («взял целой» / «отдал целой»). Отдаём только
    сторонам сделки и админу — в открытом списке заявок их не показываем."""
    return {
        "pickup_photo_url": getattr(p, "pickup_photo_url", "") or "",
        "delivery_photo_url": getattr(p, "delivery_photo_url", "") or "",
    }


def _addresses(p: ParcelDelivery) -> dict:
    """«Куда именно»: точка забора и точка вручения (дом/квартира/ориентир). Персональные данные —
    отдаём ровно тем же, кому уже отдаём receiver_phone: принявшему курьеру, отправителю и админу.
    В открытом списке заявок (_parcel_available) адресов нет вообще; получателю по трекинг-ссылке
    уходит только его собственный to_address (см. routers/share._parcel_state)."""
    return {
        "from_address": getattr(p, "from_address", "") or "",
        "to_address": getattr(p, "to_address", "") or "",
    }


def _courier_public(courier: Optional[User], session: Optional[Session] = None) -> Optional[dict]:
    """Публичная карточка курьера для отправителя (без приватного — только имя/рейтинг/телефон водителя).
    C3: rating — реальный агрегат оценок доставки (средний stars по Rating где ratee=курьер) +
    count. Анонимно (кто оценил — не раскрываем)."""
    if not courier:
        return None
    avg, cnt = (0.0, 0)
    if session is not None:
        from ..services import user_rating
        avg, cnt = user_rating(session, courier.id)
    return {
        "id": courier.id,
        "name": courier.name or "",
        "rating": round(avg, 1) if cnt > 0 else None,   # None = ещё нет оценок (новый курьер)
        "rating_count": cnt,
        "phone": courier.phone or "",   # телефон ВОДИТЕЛЯ (публичный контакт для связи по доставке)
    }


def _parcel_for_sender(p: ParcelDelivery, session: Session) -> dict:
    """Для отправителя: базовое + мой confirm_code (я его передаю получателю) + инфо курьера, если принята.
    Телефон ПОЛУЧАТЕЛЯ отправитель и так знает сам — возвращаем как есть (это его собственные данные)."""
    out = _parcel_base(p, reassigned_price=reassigned_service_price(session, p))
    out.update(_photos(p))
    out.update(_addresses(p))          # отправитель их сам вводил — отдаём как есть
    out["receiver_phone"] = p.receiver_phone
    out["confirm_code"] = p.confirm_code
    out["courier"] = _courier_public(session.get(User, p.courier_id), session) if p.courier_id else None
    return out


def _parcel_available(p: ParcelDelivery, *, reassigned_price: int | None = None) -> dict:
    """Для курьера в списке открытых заявок: БЕЗ телефона получателя (скрыт до принятия), БЕЗ кода,
    БЕЗ адресов «куда именно» и с ОКРУГЛёнными координатами (точная точка — только принявшему)."""
    out = _parcel_base(p, blur_coords=True, reassigned_price=reassigned_price, courier_view=True)
    # …и БЕЗ имени получателя. Правило «до принятия — только то, что нужно для решения» стояло
    # на телефоне и адресе, а имя проезжало мимо: открытую заявку видит ЛЮБОЙ курьер района,
    # и получатель — вообще не наш пользователь, согласия он не давал и убрать своё имя не может
    # (аудит 2026-08-12, волна 53). Курьеру для решения «берусь ли» нужны маршрут, размер, вес
    # и оплата — фамилия адресата в этом списке не участвует. После принятия имя открывается.
    out["receiver_name"] = ""
    return out


def parcel_contacts_open(p: ParcelDelivery, now=None) -> bool:
    """Открыты ли ПРЯМО СЕЙЧАС телефоны и адреса сторон доставки (волна 128).

    В такси это правило есть давно: после поездки связь живёт 48 часов, потом закрывается —
    иначе водитель вечно видел бы имя и номер пассажирки, которую вёз год назад
    (`instant_service.phones_open`). В доставке такого правила не было вовсе.

    Что из этого выходило. Айгуль из Темясово Юлдашем не пользуется — её имя, телефон и адрес
    «дом 7, синие ворота» вписал отправитель. Доставка закончилась месяц назад, а курьер
    открывает «Что я везу», листает до завершённых — и там по-прежнему её телефон и точный
    адрес, в один тап, у человека, который к ней домой уже приезжал.

    Пока доставка живая — открыто. После закрытия — то же короткое окно, что и в такси:
    забытая вещь, недовоз, «а куда вы это оставили» случаются именно в первые часы.
    """
    from ..instant_service import CONTACTS_AFTER_DONE

    if p.status in ("created", "accepted", "in_transit", "returning"):
        return True
    now = now or utcnow()
    # Отсчитываем от вручения; у отменённой и возвращённой отдельной отметки времени нет,
    # поэтому берём создание — такие доставки и так закрываются в тот же день.
    since = p.delivered_at or p.created_at
    return since is None or (now - since) <= CONTACTS_AFTER_DONE


def _parcel_for_courier(p: ParcelDelivery, session: Optional[Session] = None) -> dict:
    """Для принявшего курьера: базовое + телефоны ОБЕИХ сторон (открыты после accept). Код вручения
    курьер НЕ видит заранее — его называет получатель при передаче (иначе подтверждение бессмысленно).

    sender_phone (аудит 2026-07-26): раньше курьеру отдавали ТОЛЬКО receiver_phone — приехал
    забирать, дома никого, позвонить отправителю нечем, разворачивается. До accept телефон
    по-прежнему скрыт (этот сериализатор используется только после принятия заказа).

    from_address/to_address — по той же логике: «куда именно» нужно только тому, кто уже везёт."""
    reassigned_price = reassigned_service_price(session, p) if session is not None else None
    out = _parcel_base(p, reassigned_price=reassigned_price, courier_view=True)
    out.update(_photos(p))
    открыто = parcel_contacts_open(p)
    if открыто:
        out.update(_addresses(p))
        out["receiver_phone"] = p.receiver_phone
        sender = session.get(User, p.sender_id) if (session is not None and p.sender_id) else None
        out["sender_phone"] = (sender.phone or "") if sender else ""
        out["sender_name"] = (sender.name or "") if sender else ""
    else:
        # Доставка давно закрыта: телефоны и точные адреса гаснут — как в такси (волна 128).
        # Города и статус остаются: курьеру нужна своя история заработка, а получателю —
        # чтобы её адрес не лежал вечно в чужом телефоне.
        out["from_address"] = ""
        out["to_address"] = ""
        out["receiver_phone"] = ""
        out["sender_phone"] = ""
        out["sender_name"] = ""
    return out


# ---------- Отправитель ----------

@router.post("/parcels")
def parcel_create(body: ParcelIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Создать заявку на доставку посылки. Отправителю возвращаем заявку + confirm_code
    (он передаёт код получателю вне приложения; получатель назовёт его курьеру при вручении).

    Валидация: from_city/to_city/receiver_name обязательны (422); size ∈ PARCEL_FEES (422);
    rules_accepted обязателен True (422).

    Деньги (аудит 2026-07-26):
    - `price_kop` — сколько отправитель платит курьеру. Фиксируем в заявке и показываем курьеру
      ДО принятия: раньше он брал посылку, не зная, заплатят ли вообще.
    - `fee_kop` — сервисный сбор платформы. Начисляем ТОЛЬКО если settings.parcel_fee_enabled:
      пока платить его некому и нечем (см. комментарий у флага), а «начислили и показали как
      собранное» — это выдуманная выручка."""
    # Запуск волнами (13.10.2026): посылки «по пути» включаются своим флагом. Первым — до
    # проверок человека: пока направление закрыто, ответ один для всех — «скоро».
    guard_parcels()
    # Гейт «Справедливости»: приостановленный за нарушения (напр. кража груза) не заводит новые
    # доставки. Раньше проверки не было ни здесь, ни в accept — отстранённый в тот же день брал
    # следующую посылку, и пауза была декорацией (аудит 2026-07-26).
    ensure_active(session, user.id)
    # Анти-флуд: посылок «в работе» у одного отправителя — не больше потолка. Каждая висит
    # в ленте курьеров, шестьдесят подряд её просто топят (аудит 2026-08-06).
    # Считаем ЖИВЫЕ: посылки в пути плюс открытые, но ещё не протухшие. Иначе пятнадцать
    # заброшенных заявок запирали бы отправителя навсегда.
    now_cut = utcnow() - timedelta(days=settings.parcel_open_days)
    guard_open_items(session, ParcelDelivery.id, ParcelDelivery.sender_id == user.id,
                     or_(
                         ParcelDelivery.status.in_(("accepted", "in_transit", "returning")),
                         and_(ParcelDelivery.status == "created",
                              ParcelDelivery.created_at >= now_cut),
                     ),
                     limit=settings.flood_active_parcels_max,
                     ru=TOO_MANY_PARCELS[0], ba=TOO_MANY_PARCELS[1])
    # Потолок на ТЕМП рядом с потолком на «сколько висит»: второй обходится отменой (место
    # освободилось — создавай заново), а каждая посылка уходит в ленту курьеров и Александру
    # в Telegram (волна 49). Отменённые из счёта темпа не исчезают.
    guard_burst(session, ParcelDelivery.id, ParcelDelivery.created_at, ParcelDelivery.sender_id == user.id,
                per_minute=settings.flood_create_per_minute,
                ru=TOO_FAST_CREATING[0], ba=TOO_FAST_CREATING[1])
    from_city = body.from_city.strip()
    to_city = body.to_city.strip()
    receiver_name = body.receiver_name.strip()
    if not from_city:
        raise herr(422, "Укажи город отправления", "Ебәреү ҡалаһын күрһәт")
    if not to_city:
        raise herr(422, "Укажи город получения", "Алыу ҡалаһын күрһәт")
    if not receiver_name:
        raise herr(422, "Укажи имя получателя", "Алыусы исемен күрһәт")
    size = (body.size or "").strip()
    if size not in PARCEL_FEES:
        raise herr(422, "Выбери размер посылки", "Бандероль үлсәмен һайла")
    if not body.rules_accepted:
        raise herr(422, "Прими правила доставки", "Доставка ҡағиҙәләрен ҡабул ит")
    cargo_type = validate_cargo_type(body.cargo_type)
    # Срок «к какому дню нужно» (опционально). Проверяем ДО создания: заявка с сроком из
    # прошлого родилась бы уже просроченной.
    deliver_by = validate_deliver_by(body.deliver_by)

    # Двойное создание (разбор №2, 2026-08-03). У такси серверный гард был, у доставки — нет:
    # держалось всё на `enabled = !working` в приложении. Лаг сети или авто-ретрай запроса —
    # и у человека две одинаковые посылки, обе видны курьерам, за обе он платит.
    # Одну активную на человека, как у такси, тут запретить НЕЛЬЗЯ: отправить сразу три посылки
    # разным людям — нормальный сценарий. Поэтому дедуп по СОДЕРЖИМОМУ в коротком окне:
    # тот же отправитель, маршрут, получатель и размер за последнюю минуту = тот же самый тап.
    # Лочим строку отправителя, иначе два одновременных запроса оба пройдут SELECT и оба вставят.
    session.exec(select(User).where(User.id == user.id).with_for_update()).first()
    twin = session.exec(
        select(ParcelDelivery).where(
            ParcelDelivery.sender_id == user.id,
            ParcelDelivery.from_city == from_city,
            ParcelDelivery.to_city == to_city,
            ParcelDelivery.receiver_phone == body.receiver_phone.strip(),
            ParcelDelivery.size == size,
            # Сверяем ВЕСЬ смысл заявки, а не только маршрут: повторный тап шлёт байт в байт
            # тот же запрос, а «исправил адрес и отправил заново» — это уже другая заявка,
            # и схлопнуть её означало бы потерять правку.
            ParcelDelivery.from_address == body.from_address.strip(),
            ParcelDelivery.to_address == body.to_address.strip(),
            ParcelDelivery.description == body.description.strip(),
            ParcelDelivery.deliver_by == deliver_by,
            ParcelDelivery.declared_value_kop == int(body.declared_value_kop or 0),
            ParcelDelivery.delivery_price_kop == int(body.price_kop or 0),
            ParcelDelivery.weight_kg == float(body.weight_kg or 0.0),
            ParcelDelivery.cargo_type == cargo_type,
            ParcelDelivery.fragile == bool(body.fragile),
            # Имя получателя и тип доставки — тоже в ключе. На один номер шлют разным людям
            # (общий семейный телефон), и схлопнуть такие заявки значило бы потерять посылку.
            ParcelDelivery.receiver_name == receiver_name,
            ParcelDelivery.delivery_type == "poputka",
            ParcelDelivery.status == "created",
            ParcelDelivery.created_at >= utcnow() - timedelta(seconds=_DUPLICATE_WINDOW_SEC),
        ).order_by(ParcelDelivery.id.desc())
    ).first()
    if twin is not None:
        return _parcel_for_sender(twin, session)

    require_qualified_settlements(session, from_city=from_city, to_city=to_city)

    # Описание посылки видит каждый курьер в ленте — это открытое объявление на 2000 знаков,
    # самое просторное поле в приложении. С курьера берётся комиссия, поэтому телефон в описании
    # помечаем так же, как в заказе такси. Проверялись заявка, отклик и отзыв — это поле нет
    # (аудит 2026-08-06). Текст не режем и заявку не роняем: решает человек, метка лишь копится.
    # Вместе с описанием проверяем ИМЯ ПОЛУЧАТЕЛЯ: оно едет в открытом списке заявок
    # (`_parcel_base`) рядом с описанием, поле свободное на 120 знаков, а проверка стояла
    # только на описании — «Марат 89871234567» приезжал в ленту без метки (аудит 2026-08-08).
    # `place`/`session` из второй ветки сохраняем: без них метка не попадает в кабинет админа
    # («Помеченные тексты») и разбирать её некому.
    moderate_open_text("\n".join(p for p in (body.description.strip(), receiver_name) if p), user.id, place="parcel", session=session)

    parcel = ParcelDelivery(
        sender_id=user.id,
        from_city=from_city,
        to_city=to_city,
        # «Куда именно»: дом/квартира/ориентир. Не обязательны (город остаётся минимумом), но
        # без них курьер ехал «в Баймак» и искал получателя по телефону уже на месте.
        from_address=body.from_address.strip(),
        to_address=body.to_address.strip(),
        from_lat=body.from_lat,
        from_lng=body.from_lng,
        to_lat=body.to_lat,
        to_lng=body.to_lng,
        size=size,
        description=body.description.strip(),
        receiver_name=receiver_name,
        receiver_phone=body.receiver_phone.strip(),
        fee_kop=(PARCEL_FEES[size] if settings.parcel_fee_enabled else 0),
        # Сколько отправитель платит курьеру (0 = «по-соседски», это честный вариант).
        delivery_price_kop=int(body.price_kop or 0),
        # Объявленная ценность — ориентир при разборе спора (0 = не объявлена).
        declared_value_kop=int(body.declared_value_kop or 0),
        # «Нужно не позже этого дня» (None = не срочно, когда получится).
        deliver_by=deliver_by,
        # Что везём: вес отвечает на «унесу ли», тип — на «возьмусь ли» (лекарство ≠ рассада),
        # «хрупкое» — на «как положить». Размер ни на один из этих вопросов не отвечает.
        weight_kg=float(body.weight_kg or 0.0),
        cargo_type=cargo_type,
        fragile=bool(body.fragile),
        status="created",
        confirm_code=_gen_code(session),
    )
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    try:  # уведомление админа — best-effort. Телефон получателя НЕ включаем (приватность).
        notify_admin_telegram(
            f"📦 Новая посылка на доставку\n"
            f"ID: {parcel.id}\n"
            f"Маршрут: {parcel.from_city} → {parcel.to_city}\n"
            f"Размер: {parcel.size} · курьеру {parcel.delivery_price_kop // 100} ₽"
            + (f" · сбор {parcel.fee_kop // 100} ₽" if parcel.fee_kop else "") + "\n"
            f"От: {user.name or 'отправитель'}"
        )
    except Exception:
        pass
    _notify_couriers_new_parcel(session, parcel)
    return _parcel_for_sender(parcel, session)


def _notify_couriers_new_parcel(session: Session, parcel: ParcelDelivery) -> int:
    """Пуш курьерам на линии о новой заявке. Возврат: скольким отправили.

    Раньше уведомлений курьерам не было вообще: заявка висела в пустоте, пока кто-то сам не
    откроет список и не обновит его. Бабушке срочно нужно лекарство из Сибая, три курьера в
    этот момент едут мимо — и не знают (аудит 2026-07-26). Для «по пути» не шлём: там заявку
    берёт попутчик, у которого и так свой маршрут, а рассылка была бы спамом."""
    if (getattr(parcel, "delivery_type", "poputka") or "poputka") == "poputka":
        return 0
    try:
        from ..models import CourierProfile
        rows = session.exec(
            select(CourierProfile).where(CourierProfile.online == True)  # noqa: E712
        ).all()
        # Наказанным рассылку не шлём. Это тот же класс, что подбор такси в волне 60: гейты
        # стоят на выходе на линию и на приёме заказа, а рассылка звала кого угодно, кто
        # когда-то остался «на линии». Отстранённый разбором получал адреса новых доставок
        # и приглашение взять заказ, который ему всё равно закроют (аудит 2026-08-13, волна 61).
        from ..safety_logic import suspended_user_ids
        punished = suspended_user_ids(session)
        # И те, от кого отправитель закрылся (волна 129). Блокировка — обещание «мы больше
        # не пересекаемся», а рассылка звала заблокированного на заказ: у него звенел телефон
        # «Новая доставка рядом», он открывал список — пусто, пробовал взять по ссылке —
        # «нельзя». Для него это либо поломка приложения, либо подсказка «кто-то тут от меня
        # прячется»; оба варианта плохие. Список считаем ОДИН раз на рассылку, как наказанных.
        from ..services import blocked_user_ids
        закрылись = set(blocked_user_ids(session, parcel.sender_id))
        sent = 0
        from .. import geo as geo_mod
        from ..config import settings as _settings
        area_a = geo_mod.area_by_parcel_name(session, parcel.from_city or "")
        area_b = geo_mod.area_by_parcel_name(session, parcel.to_city or "")
        resolve_work_settlement = geo_mod.parcel_work_settlement_lookup(session)
        for prof in rows:
            if prof.user_id == parcel.sender_id:
                continue                       # свою же посылку курьеру не предлагаем
            if prof.user_id in punished:
                continue                       # отстранён разбором (§2)
            if prof.user_id in закрылись:
                continue                       # блокировка в любую сторону (волна 129)
            # Всё остальное про самого человека — ОДНИМ вопросом к той же двери, на которую
            # мы его зовём (волна 223). Раньше тут стоял свой список: пауза качества и долг
            # (волна 61) плюс допуск (волна 222), — а на двери проверок шесть. Отдыха, живого
            # заказа такси и просроченных документов рассылка не знала: все три отваливаются
            # САМИ посреди смены, а человек остаётся «на линии» и получает приглашение
            # на работу, которую взять уже не может.
            if not courier_can_take_now(session, prof.user_id):
                continue
            # Зона курьера — те же правила, что в списке заказов (`geo.zone_allows`). Раньше
            # здесь стояла своя проверка «по городу строкой»: пуш звал на заказ, которого
            # человек потом не находил в списке — район и «загород» она не понимала.
            if not geo_mod.zone_allows(
                session,
                zone=prof.zone, work_city=prof.work_city, work_district=prof.work_district,
                intercity=bool(prof.work_intercity), regions=bool(prof.work_regions),
                direction_id=prof.work_direction_id, a=area_a, b=area_b,
                local_km=_settings.instant_intercity_km,
                resolve_work_settlement=resolve_work_settlement,
            ):
                continue
            push_notification(
                session, prof.user_id, "parcel",
                "Новая доставка рядом 📦", "Яҡында яңы доставка 📦",
                f"{parcel.from_city} → {parcel.to_city}. Открой «Курьер», чтобы взять.",
                f"{parcel.from_city} → {parcel.to_city}. Алыр өсөн «Курьер»ҙы ас.",
                ref_kind="parcel", ref_id=parcel.id,
                data=_parcel_data(parcel.id, _PARCEL_NEW_PUSH_TYPE),
            )
            sent += 1
        return sent
    except Exception:  # noqa: BLE001 — уведомления вторичны, создание заявки важнее
        return 0


@router.get("/parcels/mine")
def parcels_mine(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мои отправленные заявки (все статусы, новые сверху) + мой confirm_code + инфо курьера, если принята."""
    rows = session.exec(
        select(ParcelDelivery).where(ParcelDelivery.sender_id == user.id).order_by(ParcelDelivery.id.desc())
    ).all()
    return [_parcel_for_sender(p, session) for p in rows]


@router.post("/parcels/{parcel_id}/cancel")
def parcel_cancel(parcel_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Отменить свою заявку, пока не доставлена. Чужая → 404 (IDOR закрыт); уже delivered/canceled → 409.

    Компенсация курьеру (аудит 2026-07-26): отмена в статусе accepted/in_transit — курьер уже
    выехал (мог проехать 40 км) и раньше получал только пуш. Теперь фиксируем cancel_fee_kop =
    settings.courier_cancel_fee_kop и говорим об этом обоим. Модель А: деньги идут мимо платформы,
    мы только фиксируем сумму — стороны договариваются напрямую."""
    # Под row-lock: одновременный accept курьером и cancel отправителем иначе разъезжаются
    # (курьер «принял» уже отменённую посылку).
    parcel = session.exec(
        select(ParcelDelivery).where(ParcelDelivery.id == parcel_id).with_for_update()
    ).one_or_none()
    if not parcel or parcel.sender_id != user.id:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status == "delivered":
        raise herr(409, "Посылка уже доставлена", "Бандероль инде еткерелгән")
    if parcel.status == "canceled":
        raise herr(409, "Заявка уже отменена", "Заявка инде кире алынған")
    if parcel.status == "returned":
        raise herr(409, "Посылка уже возвращена", "Бандероль инде кире ҡайтарылған")
    if parcel.status == "returning":
        raise herr(409, "Курьер уже везёт посылку обратно", "Курьер бандерольде кире алып ҡайта инде")
    # B5: для «Купи и привези» после закупки товара курьером (goods_actual_kop>0) отмена запрещена —
    # иначе курьер остаётся с товаром и без денег. Разбирается только через спор (parcel_dispute).
    if (getattr(parcel, "delivery_type", "poputka") or "poputka") == "buy_bring" \
            and (getattr(parcel, "goods_actual_kop", 0) or 0) > 0:
        raise herr(409, "Курьер уже купил товар — отмена только через спор",
                   "Курьер тауарҙы һатып алған — кире алыу тик бәхәс аша")
    prev_courier = parcel.courier_id
    # Курьер уже в пути → фиксируем компенсацию (он потратил время и бензин).
    separate_expenses = reassigned_service_price(session, parcel) is not None
    fee_kop = (_cancel_fee_kop(parcel, separate_expenses=separate_expenses)
               if prev_courier and parcel.status in _CANCEL_FEE_STATUSES else 0)
    if separate_expenses:
        _settle_waiting_if_courier(session, parcel)
    # Коробка УЖЕ в машине курьера — отмена не может просто закрыть дело (аудит 2026-08-08,
    # волна 162). Раньше заказ уходил в `canceled`, и курьер оставался с чужой посылкой без
    # единого пути в приложении: возврат отвечал «возврат доступен, пока посылка у тебя»
    # (а она у него и есть — просто статус уже не тот), и человеку предлагали открыть спор.
    # То есть чтобы отдать коробку назад, надо было завести конфликт с тем, кто ничего плохого
    # не сделал: отправитель имеет полное право передумать.
    #
    # Теперь такая отмена переводит доставку в «везу обратно»: дело живое, отправитель ждёт
    # свою коробку, курьер закрывает её обычным `return-done`. Компенсация за бензин при этом
    # фиксируется ровно так же.
    коробка_у_курьера = bool(prev_courier) and parcel.status == "in_transit"
    parcel.status = "returning" if коробка_у_курьера else "canceled"
    parcel.cancel_fee_kop = fee_kop
    # Ожидание уже посчитано внутри fee_kop — закрываем счётчик, иначе он остался бы
    # открытым и сумма «росла» бы каждый раз, когда кто-нибудь откроет экран.
    parcel.waiting_started_at = None
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    route = f"{parcel.from_city} → {parcel.to_city}"
    if prev_courier:  # курьер уже вёз — предупредим (best-effort), без телефонов
        try:
            if коробка_у_курьера:
                push_notification(
                    session, prev_courier, "parcel",
                    "Отправитель отменил — вези обратно", "Ебәреүсе кире алды — кире алып ҡайт",
                    f"{route} · посылка у тебя. Отвези её обратно и отметь «вернул»."
                    + (f" Компенсация {fee_kop // 100} ₽ — договоритесь напрямую." if fee_kop else ""),
                    f"{route} · бандероль һиндә. Уны кире алып ҡайт та «ҡайтарҙым» тип билдәлә."
                    + (f" Компенсация {fee_kop // 100} һ — үҙ-ара килешегеҙ." if fee_kop else ""),
                    ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
                )
            elif fee_kop > 0:
                push_notification(
                    session, prev_courier, "parcel",
                    "Доставка отменена", "Доставка кире алынды",
                    f"{route} · отправитель отменил. Компенсация {fee_kop // 100} ₽ — договоритесь напрямую.",
                    f"{route} · ебәреүсе кире алды. Компенсация {fee_kop // 100} һ — үҙ-ара килешегеҙ.",
                    ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
                )
            else:
                push_notification(
                    session, prev_courier, "parcel",
                    "Доставка отменена", "Доставка кире алынды",
                    f"Отправитель отменил посылку {route}.", f"Ебәреүсе {route} бандеролен кире алды.",
                    ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
                )
        except Exception:
            pass
    return _parcel_for_sender(parcel, session)


# ---------- Курьер-водитель ----------
# Любой может помочь (не блокируем жёстко по роли), НО телефон получателя видит только принявший.


def live_parcel_conds():
    """Условия «посылку ещё имеет смысл показывать»: открыта И не протухла.

    Раньше везде стояло просто `status == "created"`, и закрывать посылку было нечем: никем
    не взятая висела в ленте курьеров вечно. Через три месяца курьер её брал, звонил — а
    отправитель давно отвёз гостинцы сам. Плюс с потолком на число посылок в работе такие
    вечные заявки превращали его в пожизненный запрет (аудит 2026-08-06).

    Срок считаем ТОЛЬКО от создания. Первая версия смотрела ещё и на «нужно доставить к дате»
    и прятала посылку, если та дата прошла, — и сломала живую вещь: у просроченной посылки
    поднимается флаг `overdue`, она ОСТАЁТСЯ в ленте, и курьер видит «срок сорван, но везти
    всё равно надо». Срок доставки — это обещание, а не срок годности объявления: отправителю
    посылка нужна и на следующий день. Поймал существующий тест `test_parcel_deadline`.

    Тридцать дней, а не неделя как у заявки: посылка не привязана к часу, её нормально ждать
    неделями. Тридцать дней без единого курьера — это уже не ожидание, а забытая заявка."""
    created_cut = utcnow() - timedelta(days=settings.parcel_open_days)
    return [
        ParcelDelivery.status == "created",
        ParcelDelivery.created_at >= created_cut,
        *custody_free_conditions(),
    ]


@router.get("/parcels/available")
def parcels_available(
    from_city: Optional[str] = None,
    to_city: Optional[str] = None,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Открытые заявки «по пути» (status=created, delivery_type=poputka), НЕ мои. Приватность:
    БЕЗ телефона получателя (скрыт до принятия). Фильтр по городам опционален. Новые сверху.

    C1: courier/buy_bring-заказы сюда НЕ попадают — их видят только одобренные курьеры
    в /courier/available (профессиональный режим, гейт _guard_courier).

    Посылки выключены (запуск волнами) → 403 «скоро», а не пустой список: «рядом ничего нет»
    было бы неправдой, и человек ждал бы заказов, которых не будет."""
    guard_parcels()
    q = select(ParcelDelivery).where(
        *live_parcel_conds(),                       # протухшие в ленту не попадают
        ParcelDelivery.sender_id != user.id,
        ParcelDelivery.delivery_type == "poputka",
    )
    rows = session.exec(q.order_by(ParcelDelivery.id.desc()).limit(FEED_MAX)).all()   # потолок витрины (волна 89)
    # Заблокированных не показываем вовсе — правило общее с витриной проф-курьеров (волна 73).
    rows = visible_parcels(rows, user, session)
    if from_city:
        fc = from_city.strip().lower()
        rows = [p for p in rows if p.from_city and p.from_city.strip().lower() == fc]
    if to_city:
        tc = to_city.strip().lower()
        rows = [p for p in rows if p.to_city and p.to_city.strip().lower() == tc]
    return [_parcel_available(p) for p in rows]


def _settle_waiting_if_courier(session: Session, parcel) -> int:
    """Закрыть открытое ожидание курьера. Для «по пути» ничего не делаем — там нет тарифа."""
    if (getattr(parcel, "delivery_type", "poputka") or "poputka") == "poputka":
        return 0
    from .courier import settle_courier_waiting
    return settle_courier_waiting(session, parcel)


def _far_from_kop(parcel, point) -> float | None:
    """Далеко ли курьер от точки прямо сейчас, в метрах. None — проверить нечем.

    Ровно тот же приём, что у такси (`bookings._verify_arrival`): живую позицию курьера уже
    пишет WS-трек доставки (`location.py`, `livepos_set("parcel", …)`). Блокируем ТОЛЬКО когда
    точно знаем, что он далеко: нет координат, молчит Redis, выключен рубильник — доверяем
    слову, потому что ложный отказ дороже пропущенного обмана.
    """
    if not settings.arrival_verify_enabled:
        return None
    if point is None or point[0] is None or point[1] is None:
        return None
    try:
        from .. import livepos
        поз = livepos.livepos_get("parcel", parcel.id)
    except Exception:  # noqa: BLE001 — кэш позиции best-effort, он не вправе ронять кнопку
        return None
    if not поз or поз.get("lat") is None or поз.get("lng") is None:
        return None
    from ..services import haversine_km
    return haversine_km(float(поз["lat"]), float(поз["lng"]), point[0], point[1]) * 1000.0


def _where_point(parcel):
    """Куда курьер сейчас должен приехать: к отправителю или к получателю.

    `accepted` — едет за посылкой, `returning` — везёт её обратно: оба раза точка отправителя.
    `in_transit` — везёт получателю.
    """
    if (parcel.status or "") == "in_transit":
        return (parcel.to_lat, parcel.to_lng)
    return (parcel.from_lat, parcel.from_lng)


def _guard_really_there(parcel) -> None:
    """Не дать отметить приезд, стоя за километры. Молчит, когда проверить нечем."""
    метры = _far_from_kop(parcel, _where_point(parcel))
    if метры is not None and метры > float(settings.arrival_verify_radius_m):
        raise herr(
            409,
            "По карте ты ещё не на месте. Подъедь ближе и нажми снова",
            "Карта буйынса һин әле урында түгел. Яҡыныраҡ кил дә ҡабат бас",
        )


@router.post("/parcels/{parcel_id}/arrived")
def parcel_arrived(parcel_id: int, user: User = Depends(current_user),
                   session: Session = Depends(get_session)):
    """«Я на месте» — одна кнопка на ОБА конца: у отправителя и у получателя.

    Зачем. Чтобы считать платное ожидание, нужен момент «приехал». У такси это кнопка
    «Я на месте», у курьера её не было вообще: путь шёл «принял → везу → вручил», и оба
    приезда в нём не отмечались — курьер стоял у двери сорок минут бесплатно.

    Одна кнопка, а не две: сервер сам понимает по статусу, у кого курьер стоит
    (`accepted` — у отправителя, `in_transit` — у получателя). Курьеру нечего запоминать.

    Правила ожидания — общие с такси: первые минуты бесплатно, дальше поминутно, потолок
    на всю доставку. Повторное нажатие ничего не ломает: счётчик уже идёт.
    """
    parcel = session.get(ParcelDelivery, parcel_id, with_for_update=True, populate_existing=True)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.courier_id != user.id:
        raise herr(403, "Это не твоя доставка", "Был һинең илтеүең түгел")
    if (getattr(parcel, "delivery_type", "poputka") or "poputka") == "poputka":
        raise herr(409, "У доставки «по пути» нет платного ожидания",
                   "«Юл ыңғайы» илтеүҙә түләүле көтөү юҡ")
    # `returning` добавлен 29.08: курьер привёз коробку ОБРАТНО, а отправителя нет дома.
    # Раньше кнопка здесь не работала — курьер стоял у чужой двери бесплатно и не мог
    # ни закрыть дело, ни получить за это время. Возврат — такая же поездка, как доставка.
    if parcel.status not in ("accepted", "in_transit", "returning"):
        raise herr(409, "Сейчас отметить приезд нельзя", "Хәҙер килеүҙе билдәләп булмай")
    _guard_really_there(parcel)
    started = parcel.waiting_started_at is None
    if started:
        parcel.waiting_started_at = utcnow()
        session.add(parcel)
    from .courier import courier_waiting_total_kop
    response = {
        "ok": True,
        "where": "receiver" if parcel.status == "in_transit" else "sender",
        "waiting_started_at": parcel.waiting_started_at.isoformat(),
        "wait_free_min": settings.wait_free_minutes,
        "wait_fee_rub_per_min": settings.wait_fee_rub_per_min,
        "waiting_fee_kop": courier_waiting_total_kop(parcel),
    }
    if started:
        session.commit()
    return response


def _courier_load_filters(courier_id: int):
    return (ParcelDelivery.courier_id == courier_id, ParcelDelivery.status.in_(_CARRYING_STATUSES))


def _lock_and_check_parcel_accept(
        session: Session, courier_id: int, parcel_id: int, *, settle_wallet: bool) -> tuple[ParcelDelivery, bool]:
    # Такси и доставка берут общий замок водителя до проверки действующего назначения.
    user = session.exec(select(User).where(User.id == courier_id).with_for_update(key_share=True)
                        .execution_options(populate_existing=True)).one_or_none()
    if user is None:
        raise herr(404, "Пользователь не найден", "Ҡулланыусы табылманы")
    transaction = session.get_transaction()
    ensure_active(session, courier_id, refresh=False)
    parcel = session.get(ParcelDelivery, parcel_id, with_for_update=True, populate_existing=True)
    if not parcel or parcel.status == "canceled":
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status == "created" and has_committed_custody(parcel):
        raise herr(409, "По этой доставке нужен разбор поддержки",
                   "Был илтеүҙе ярҙам хеҙмәте тикшерергә тейеш")
    # Протухшая: из ленты она уже ушла, но прямая ссылка (старый пуш, открытый экран) обходила
    # бы фильтр — курьер вёз бы то, что отправитель давно отвёз сам (аудит 2026-08-06).
    if parcel.status == "created" and session.exec(
        select(ParcelDelivery.id).where(ParcelDelivery.id == parcel_id, *live_parcel_conds())
    ).first() is None:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.sender_id == user.id:
        raise herr(409, "Нельзя взять свою посылку", "Үҙ бандеролеңде алып булмай")
    if parcel.status != "created":
        raise herr(409, "Посылку уже взяли", "Бандерольде инде алғандар")
    # Блокировка между людьми (проверка сценариев 2026-08-05). Кнопка «заблокировать» —
    # это обещание безопасности: человек не хочет больше пересекаться. В попутках, заявках
    # и чате оно выполнялось, в такси матчер тоже фильтрует заблокированных, а в доставке
    # проверки не было вообще: заблокированный курьер брал посылку того, кто его заблокировал,
    # и вместе с ней получал адрес, имя и телефон получателя.
    if is_blocked(session, user.id, parcel.sender_id):
        raise herr(403, "Эту посылку взять нельзя", "Был бандерольде алып булмай")
    # Потолок на «сколько посылок у курьера на руках». Потолки на публикацию есть у водителя,
    # у пассажира и у отправителя — а на ПРИЁМЕ не было ничего (аудит 2026-08-06). Один человек
    # мог нажать «взять» на всех посылках района: каждая уходит из ленты, другие курьеры её
    # больше не видят, а отправитель уверен, что она едет. У такси такой захват невозможен
    # (занятому водителю заказы не предлагают), у попутки его ограничивают места в машине —
    # у доставки не ограничивало ничто. Доставил → место освободилось.
    guard_open_items(session, ParcelDelivery.id, *_courier_load_filters(user.id),
                     limit=settings.flood_carrying_parcels_max,
                     ru=TOO_MANY_CARRYING[0], ba=TOO_MANY_CARRYING[1])
    # C1: courier/buy_bring-заказы берут только одобренные курьеры на линии (гейт).
    # «По пути» (poputka) — без проверки курьера (любой попутчик помогает), но за флагом
    # направления: выключены посылки — новую не берут (запуск волнами, 13.10.2026).
    if (getattr(parcel, "delivery_type", "poputka") or "poputka") == "poputka":
        guard_parcels()
    else:
        # локальный импорт — избегаем цикла
        from .courier import _guard_courier_enabled
        _guard_courier_enabled()          # мастер-флаг режима: про сервис, а не про человека
        # Весь остальной список — одной функцией, потому что ТУ ЖЕ дверь спрашивает рассылка
        # «новая доставка рядом» (`courier_can_take_now`). Два списка расходятся всегда:
        # волна 222 донесла до рассылки одну проверку из восьми, остальные остались за бортом
        # (отдых, готовность к рейсу, живой заказ такси, документы, разбор жалобы) — волна 223.
        _guard_courier_can_take(session, user, settle_wallet=settle_wallet)
    return parcel, session.get_transaction() is transaction


@router.post("/parcels/{parcel_id}/accept")
def parcel_accept(parcel_id: int, body: Optional[ParcelAcceptIn] = None,
                  user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Стать курьером заявки (created→accepted). Нельзя принять свою (409) или уже принятую/иную (409).
    Отменённой/несуществующей нет → 404. После принятия курьер видит телефоны отправителя и получателя.

    pickup_photo_url (опц.) — фото «взял целой». Принимаем ТОЛЬКО свой URL (/media, /secure/evidence):
    чужой хост при открытии у оппонента слил бы его IP. Чужой/пустой — молча игнорируем."""
    courier_id = user.id
    ensure_active(session, courier_id)
    parcel, holds_locks = _lock_and_check_parcel_accept(session, courier_id, parcel_id, settle_wallet=True)
    if not holds_locks:
        # Зачёт мог освободить замки. Сверяем состояние заново без второго удержания.
        parcel, holds_locks = _lock_and_check_parcel_accept(session, courier_id, parcel_id, settle_wallet=False)
    if not holds_locks:
        raise herr(503, "Не получилось принять посылку. Повтори.",
                   "Бандеролде алып булманы. Ҡабатла.")
    # Проверяем фото до назначения: отказ 403 не должен оставлять заказ принятым.
    photo = ((body.pickup_photo_url if body else "") or "").strip()
    guard_own_evidence([photo] if photo else None, courier_id, already=parcel.pickup_photo_url or "")
    legacy_expenses = has_legacy_courier_state(parcel)
    now = utcnow()
    # SQLite игнорирует строковые замки. Условия проверяются и в самом UPDATE.
    conditions = _courier_load_filters(courier_id)
    load = select(func.count(ParcelDelivery.id)).where(*conditions).correlate(None).scalar_subquery()
    taken = session.execute(
        update(ParcelDelivery)
        .where(
            ParcelDelivery.id == parcel_id,
            ParcelDelivery.status == "created",
            *custody_free_conditions(),
            load < settings.flood_carrying_parcels_max,
        )
        .values(courier_id=courier_id, status="accepted", accepted_at=now)
    )
    if taken.rowcount == 0:
        session.rollback()
        current = session.get(ParcelDelivery, parcel_id)
        if current is not None and current.status == "created":
            guard_open_items(session, ParcelDelivery.id, *conditions,
                             limit=settings.flood_carrying_parcels_max,
                             ru=TOO_MANY_CARRYING[0], ba=TOO_MANY_CARRYING[1])
        raise herr(409, "Посылку уже взяли", "Бандерольде инде алғандар")
    session.refresh(parcel)
    if legacy_expenses:
        archive_legacy_costs(session, parcel)
    # Дорога КУРЬЕРА к посылке: до этого момента честного числа не было (курьера не было).
    # Считается от города, где он работает, — координат курьера у нас нет.
    if (getattr(parcel, "delivery_type", "poputka") or "poputka") != "poputka":
        from .courier import settle_courier_pickup
        settle_courier_pickup(session, parcel, courier_id)
    if photo and is_own_media_url(photo):
        parcel.pickup_photo_url = photo
    session.add(parcel)
    payload = _parcel_for_courier(parcel, session)
    sender_id = parcel.sender_id
    route = f"{parcel.from_city} → {parcel.to_city}"
    who = user.name or "Курьер"
    session.commit()
    try:  # отправителю — best-effort, без телефонов
        push_notification(
            session, sender_id, "parcel",
            "Курьер найден 📦", "Курьер табылды 📦",
            f"{who} везёт твою посылку {route}.",
            f"{who} һинең бандеролеңде {route} алып бара.",
            ref_kind="parcel", ref_id=parcel_id, data=_parcel_data(parcel_id),
        )
    except Exception:
        pass
    return payload


@router.post("/parcels/{parcel_id}/status")
def parcel_status(parcel_id: int, body: ParcelStatusIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Курьер двигает статус accepted→in_transit→delivered. Только courier_id==me (иначе 404, IDOR закрыт).

    delivered требует code (получатель называет курьеру при передаче): совпал → delivered + delivered_at;
    не совпал → 422. Сбор fee_kop по delivered учитывается доходом платформы (statement в /admin/parcels)."""
    parcel = session.get(ParcelDelivery, parcel_id, with_for_update=True, populate_existing=True)
    if not parcel or parcel.courier_id != user.id:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    new_status = (body.status or "").strip()
    if new_status not in _COURIER_MOVE:
        raise herr(422, "Недопустимый статус", "Ярамаған статус")
    # Финал — это все ТРИ финальных статуса, а не два. Раньше `returned` через эту проверку
    # проходил, и закрытая возвратом доставка воскресала: курьер привозил коробку обратно
    # отправителю, закрывал заказ («комиссию за возврат не берём»), а через час объявлял
    # посылку вручённой по коду, который отправитель когда-то диктовал получателю. Комиссия
    # начислялась заново и сразу считалась ОПЛАЧЕННОЙ — при возврате мы ставим
    # commission_paid=True, и никто её не сбрасывал. В отчёте админа эти деньги вставали
    # в строку «собрано»: выручка, которой никогда не было (аудит 2026-08-07).
    if parcel.status in _FINAL_STATUSES:
        raise herr(409, "Посылка уже завершена", "Бандероль инде тамамланған")

    if new_status == "in_transit":
        if parcel.status != "accepted":
            raise herr(409, "Сначала прими посылку", "Башта бандерольде ал")
        pickup_photo = (body.pickup_photo_url or "").strip()
        guard_own_evidence([pickup_photo] if pickup_photo else None, user.id,
                           already=parcel.pickup_photo_url or "")
        # Курьер тронулся — закрываем ожидание У ОТПРАВИТЕЛЯ (статус ещё accepted, по нему
        # функция и понимает, на чьей стороне он стоял).
        _settle_waiting_if_courier(session, parcel)
        parcel.status = "in_transit"
        # Фото «взял целой» — именно здесь, а не при взятии заказа: это момент, когда курьер
        # реально стоит у посылки. Чужой хост не принимаем (открытие такой ссылки у оппонента
        # слило бы его IP) — то же правило, что у фото вручения. Пустое/чужое молча игнорим,
        # снимок необязателен и не должен ломать сам переход в путь.
        if pickup_photo and is_own_media_url(pickup_photo):
            parcel.pickup_photo_url = pickup_photo
    else:  # delivered — нужен верный код вручения
        # Вручить можно только то, что курьер реально забрал. Прежний статус тут не проверялся
        # вообще (в отличие от перехода «забрал», который требует «принял»), и это давало два
        # выдуманных исхода. Из `accepted`: доставка закрывается, хотя отметки «забрал» не было —
        # а фото «взял целой» снимается именно на переходе accepted→in_transit, значит первой
        # границы ответственности не существует и спор «оно уже было битым» упирается в слово.
        # Из `returning`: курьер везёт коробку ОБРАТНО отправителю и одновременно «вручает» её
        # получателю — одно из двух событий всегда ложь (аудит 2026-08-07).
        if parcel.status == "returning":
            raise herr(409, "Ты везёшь посылку обратно отправителю — вручить её уже нельзя",
                       "Һин бандерольде ебәреүсегә кире алып бараһың — тапшырып булмай")
        if parcel.status != "in_transit":
            raise herr(409, "Сначала отметь, что забрал посылку",
                       "Башта бандерольде алғаныңды билдәлә")
        # C2 «купи и привези»: сперва курьер должен ввести фактическую стоимость товара
        # (получатель возвращает её + доставку). Без неё расчёт невозможен → 409.
        if (getattr(parcel, "delivery_type", "poputka") or "poputka") == "buy_bring" \
                and (getattr(parcel, "goods_actual_kop", 0) or 0) <= 0:
            raise herr(409, "Сначала укажи стоимость покупки", "Башта һатып алыу хаҡын күрһәт")
        code = (body.code or "").strip().upper()
        if not code or code != (parcel.confirm_code or "").upper():
            raise herr(422, "Неверный код получения", "Ялған алыу коды")
        delivery_photo = (body.delivery_photo_url or "").strip()
        guard_own_evidence([delivery_photo] if delivery_photo else None, user.id,
                           already=parcel.delivery_photo_url or "")
        # Вручил — закрываем ожидание У ПОЛУЧАТЕЛЯ (статус ещё in_transit).
        _settle_waiting_if_courier(session, parcel)
        parcel.status = "delivered"
        parcel.delivered_at = utcnow()
        # Фото «отдал целой» — вторая граница ответственности, парная к pickup_photo_url выше.
        # Поле объявлено в схеме и в модели с самого начала, но присвоения не было НИГДЕ: снимок
        # приходил с телефона, экран рисовал «Фото приложено ✓» — и сервер его молча выбрасывал.
        # В споре «привёз битой» доказательства не оказывалось, хотя курьер был уверен, что снял.
        # Чужой хост не принимаем: открытие такой ссылки оппонентом слило бы его IP.
        if delivery_photo and is_own_media_url(delivery_photo):
            parcel.delivery_photo_url = delivery_photo
        # C4: комиссия платформы финализируется ЗДЕСЬ — теперь известен назначенный курьер и его
        # стаж (лесенка 3/5/8 + промо + минимум + надбавка buy_bring). При создании commission_kop
        # был лишь оценкой. Для «по пути» (poputka) не трогаем (там свой fee_kop из конфига).
        dtype = (getattr(parcel, "delivery_type", "poputka") or "poputka")
        if dtype in ("courier", "buy_bring") and parcel.courier_id:
            from . import courier as courier_mod   # ленивый импорт — избегаем цикла courier↔parcels
            courier_mod.finalize_commission_kop(session, parcel, utcnow())
        if dtype == "buy_bring":
            parcel.settled = True          # получатель рассчитался (товар + доставка)
            parcel.settled_at = utcnow()

    session.add(parcel)
    payload = _parcel_for_courier(parcel, session)
    sender_id = parcel.sender_id
    route = f"{parcel.from_city} → {parcel.to_city}"
    session.commit()
    # Отправителю — на каждом шаге, а не только в конце. Раньше про «курьер забрал и поехал»
    # он не узнавал вообще: посылка молча висела «принята» до самой доставки (аудит 2026-08-03).
    try:  # best-effort, без телефонов
        if new_status == "in_transit":
            push_notification(
                session, sender_id, "parcel",
                "Посылка в пути 🚗", "Бандероль юлда 🚗",
                f"Курьер забрал посылку и повёз её {route}.",
                f"Курьер бандерольде алды һәм {route} юлға сыҡты.",
                ref_kind="parcel", ref_id=parcel_id, data=_parcel_data(parcel_id),
            )
        elif new_status == "delivered":
            push_notification(
                session, sender_id, "parcel",
                "Посылка доставлена ✅", "Бандероль еткерелде ✅",
                f"Твоя посылка {route} вручена получателю. Спасибо!",
                f"Һинең бандеролең {route} алыусыға тапшырылды. Рәхмәт!",
                ref_kind="parcel", ref_id=parcel_id, data=_parcel_data(parcel_id),
            )
    except Exception:
        pass
    return payload


@router.post("/parcels/{parcel_id}/release")
def parcel_release(parcel_id: int, body: Optional[ParcelReasonIn] = None,
                   user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Курьер снимает себя с заказа: «не смогу везти».

    Раньше отказаться было НЕЛЬЗЯ — снятия courier_id не существовало нигде в коде. Замело
    дорогу на Баймак, курьер заболел, сломалась машина: посылка у него дома, заказ мёртвый,
    отправитель ничего не понимает (аудит 2026-07-26). Для зимнего Башкортостана это норма.

    Посылка возвращается в общий список (created), отправитель получает пуш с причиной.
    Анти-абуз: слишком частые отказы — сигнал админу, но НЕ авто-блокировка: «между своими»
    разбирается человеком (может, у человека правда неделя тяжёлая).

    Только до того, как курьер забрал коробку (_RELEASE_STATUSES): дальше это уже не «не смогу
    везти», а «уехал с чужой посылкой» — там работают возврат и спор."""
    parcel = session.exec(
        select(ParcelDelivery).where(ParcelDelivery.id == parcel_id).with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if not parcel or parcel.courier_id != user.id:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status not in _RELEASE_STATUSES:
        # Отдельный ответ для «посылка уже у меня»: человеку нужен не отказ, а следующий шаг —
        # общий текст «открой спор» отправил бы в разбор даже того, кому достаточно отвезти
        # коробку назад.
        if parcel.status == "in_transit":
            raise herr(409, "Посылка уже у тебя — вези её обратно отправителю или открой спор",
                       "Бандероль һиндә инде — уны ебәреүсегә кире алып бар йәки бәхәс ас")
        raise herr(409, "На этом этапе сняться уже нельзя — открой спор",
                   "Был этапта баш тартып булмай — бәхәс ас")
    # «Купи и привези» после закупки: курьер уже потратил СВОИ деньги (до 5000 ₽). Отправителю
    # отмену на этом шаге запретили давно (см. parcel_cancel), а курьер мог сняться — и заказ
    # уходил в общий список без единой записи о том, что платформа (или получатель) должна ему
    # за товар: деньги просто терялись (аудит 2026-08-03).
    # Почему запрет, а не «зафиксируем компенсацию»: компенсация за отмену — это фиксированные
    # 100 ₽ за бензин, она не возвращает стоимость товара. Курьеру честнее оставить дело живым
    # и увести его в спор: там есть и разбор человеком, и поле компенсации (Incident.
    # compensation_kop), то есть реальный путь получить свои деньги. Молчаливое «снялся» —
    # это гарантированный минус курьеру.
    if (getattr(parcel, "delivery_type", "poputka") or "poputka") == "buy_bring" \
            and (getattr(parcel, "goods_actual_kop", 0) or 0) > 0:
        raise herr(409, "Ты уже купил товар — сняться нельзя. Открой спор, чтобы вернуть деньги",
                   "Һин тауарҙы һатып алғанһың — баш тартып булмай. Аҡсаны ҡайтарыр өсөн бәхәс ас")
    reason = ((body.reason if body else "") or "").strip()[:200]
    sender_id = parcel.sender_id
    if not release_assignment(session, parcel, "courier", reason):
        raise herr(409, "На этом этапе сняться нельзя — открой спор",
                   "Был этапта баш тартып булмай — бәхәс ас")
    session.commit()
    session.refresh(parcel)
    # Счётчик частых отказов использует прежний тип уведомлений.
    try:
        push_notification(
            session, user.id, _NOTIF_RELEASE,
            "Ты снялся с доставки", "Доставканан баш тарттың",
            f"{parcel.from_city} → {parcel.to_city}. Посылка снова в общем списке.",
            f"{parcel.from_city} → {parcel.to_city}. Бандероль кире дөйөм исемлектә.",
            ref_kind="parcel", ref_id=parcel.id, push=False, data=_parcel_data(parcel.id),
        )
        push_notification(
            session, sender_id, "parcel",
            "Курьер не смог везти", "Курьер алып бара алманы",
            (f"Причина: {reason}. " if reason else "") + "Ищем другого курьера — посылка снова в поиске.",
            (f"Сәбәбе: {reason}. " if reason else "") + "Башҡа курьер эҙләйбеҙ.",
            ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
        )
    except Exception:  # noqa: BLE001 — уведомления вторичны
        pass
    _check_release_abuse(session, user)
    return _parcel_base(parcel, reassigned_price=reassigned_service_price(session, parcel))


def _check_release_abuse(session: Session, user: User) -> None:
    """Частые отказы курьера за окно → сигнал админу (без авто-наказания)."""
    try:
        from ..models import Notification
        since = utcnow() - timedelta(days=_RELEASE_ABUSE_WINDOW_DAYS)
        n = len(session.exec(
            select(Notification.id).where(
                Notification.user_id == user.id,
                Notification.type == _NOTIF_RELEASE,
                Notification.created_at >= since,
            ).limit(_RELEASE_ABUSE_LIMIT + 1)
        ).all())
        if n > _RELEASE_ABUSE_LIMIT:
            notify_admin_telegram(
                f"🚩 Частые отказы курьера (Юлдаш): пользователь #{user.id}, "
                f"{n} снятий за {_RELEASE_ABUSE_WINDOW_DAYS} дней — стоит посмотреть."
            )
    except Exception:  # noqa: BLE001
        pass


@router.post("/parcels/{parcel_id}/attempt-failed")
def parcel_attempt_failed(parcel_id: int, body: Optional[ParcelReasonIn] = None,
                          user: User = Depends(current_user), session: Session = Depends(get_session)):
    """«Приехал — никого нет дома», но посылка остаётся у курьера и он попробует ещё раз.

    Зачем отдельно от возврата (разбор №2, 2026-08-03). Раньше у сценария «получателя нет» был
    ровно один исход — везти коробку обратно. Между Сибаем и Акъяром это 60 км в один конец,
    и всё ради того, что человек вышел в магазин и вернётся через два часа. Курьер терял
    полдня, отправитель — доставку, а посылка — смысл.

    Что делает: фиксирует попытку и говорит отправителю, что нужно связаться с получателем.
    Статус НЕ меняется — посылка по-прежнему «в пути», курьер везёт её дальше по своим делам
    и заедет позже. Возврат остаётся отдельной, осознанной кнопкой: если не вышло и со второго
    раза, никого не заставляем ездить бесконечно.

    Число попыток видно обеим сторонам (`delivery_attempts`) — это и мера терпения курьера,
    и аргумент в споре «он даже не приезжал».
    """
    parcel = session.exec(
        select(ParcelDelivery).where(ParcelDelivery.id == parcel_id).with_for_update()
    ).one_or_none()
    if not parcel or parcel.courier_id != user.id:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status != "in_transit":
        raise herr(409, "Отметить неудачную попытку можно, пока посылка в пути",
                   "Уңышһыҙ барыуҙы бандероль юлда саҡта билдәләп була")
    # Попытка — это деньги: она открывает компенсацию за возврат. Значит она должна быть
    # ПОЕЗДКОЙ, а не нажатием кнопки. Сверяем с живой позицией курьера ровно так же, как
    # такси сверяет «Я на месте»; проверить нечем — засчитываем, как раньше.
    _guard_really_there(parcel)
    reason = ((body.reason if body else "") or "").strip()[:200]
    parcel.delivery_attempts = (parcel.delivery_attempts or 0) + 1
    if reason:
        parcel.return_reason = reason   # последняя причина неудачи; при возврате перезапишется
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    attempts = parcel.delivery_attempts or 1
    try:
        push_notification(
            session, parcel.sender_id, "parcel",
            "Курьер не застал получателя", "Курьер алыусыны тапманы",
            (f"Причина: {reason}. " if reason else "")
            + f"Попытка {attempts}. Свяжись с получателем и напиши курьеру, когда заехать.",
            (f"Сәбәбе: {reason}. " if reason else "")
            + f"{attempts}-се тапҡыр. Алыусы менән бәйләнеш тот һәм курьерға ҡасан килергә яҙ.",
            ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
        )
    except Exception:  # noqa: BLE001 — уведомление не должно ломать отметку попытки
        pass
    return _parcel_for_courier(parcel, session)


@router.post("/parcels/{parcel_id}/redeliver-request")
def parcel_redeliver_request(parcel_id: int, body: Optional[ParcelReasonIn] = None,
                             user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Отправитель просит курьера заехать ещё раз: «получатель уже дома».

    Зачем отдельной кнопкой (29.08). Между «курьер не застал» и «плати за возврат» не было
    ни одной ступеньки: посылка либо чудом вручалась, либо ехала обратно, и отправитель
    платил почти полную стоимость доставки за то, что человека не оказалось дома. У Royal
    Mail в этом месте восемнадцать дней и заказ передоставки, у UPS — платный повторный
    выезд. Мы берём от UPS главное: платит тот, кто ПОПРОСИЛ изменение.

    Что это даёт каждому. Отправителю — дешёвый выход: половина маршрута вместо целого
    возврата. Курьеру — оплаченный крюк вместо «съезди по-человечески» бесплатно. Нам —
    доставку, которая состоялась, вместо коробки, вернувшейся в никуда.

    Почему просьба, а не автоматика: заезд по инициативе курьера счётчик не двигает.
    Иначе «заехал ещё разок» можно накрутить в одиночку, а платить будет отправитель.

    Границы: просить можно только после неудачной попытки и только по одной просьбе на
    попытку — иначе кнопка нажимается десять раз подряд, пока курьер едет. Верхний предел
    оплачиваемых заездов (`courier_redeliver_max`) курьер и отправитель видят заранее.
    """
    parcel = session.exec(
        select(ParcelDelivery).where(ParcelDelivery.id == parcel_id).with_for_update()
    ).one_or_none()
    if not parcel or parcel.sender_id != user.id:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status != "in_transit" or not parcel.courier_id:
        raise herr(409, "Попросить заехать снова можно, пока посылка в пути",
                   "Ҡабаттан инеүҙе бандероль юлда саҡта ғына һорап була")
    попыток = int(parcel.delivery_attempts or 0)
    if попыток <= 0:
        raise herr(409, "Курьер ещё не приезжал — просить заехать снова рано",
                   "Курьер әле килмәгән — ҡабат инеүҙе һорау иртә")
    просили = int(getattr(parcel, "redeliver_requests", 0) or 0)
    if просили >= попыток:
        raise herr(409, "Курьер уже едет к получателю ещё раз",
                   "Курьер алыусыға ҡабат бара инде")
    предел = int(settings.courier_redeliver_max)
    if просили >= предел:
        raise herr(409, f"Больше {предел} повторных заездов не оплачиваем — дальше только возврат",
                   f"{предел} тапҡырҙан күберәк ҡабат инеүгә түләмәйбеҙ — артабан тик кире ҡайтарыу")
    parcel.redeliver_requests = просили + 1
    комментарий = ((body.reason if body else "") or "").strip()[:200]
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    reassigned_price = reassigned_service_price(session, parcel)
    доплата = _return_fee_parts(parcel, reassigned_price=reassigned_price).get("redeliver_kop", 0) // 100
    try:
        push_notification(
            session, parcel.courier_id, "parcel",
            "Отправитель просит заехать ещё раз", "Ебәреүсе ҡабат инеүҙе һорай",
            (f"«{комментарий}» " if комментарий else "")
            + (f"Этот заезд оплачивается — {доплата} ₽ сверху. " if доплата else "")
            + "Не получится и на этот раз — вези обратно, дорога всё равно твоя.",
            (f"«{комментарий}» " if комментарий else "")
            + (f"Был инеү түләнә — өҫтәп {доплата} һум. " if доплата else "")
            + "Был юлы ла булмаһа — кире алып бар, юл барыбер һинеке.",
            ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
        )
    except Exception:  # noqa: BLE001 — уведомление не должно ломать просьбу
        pass
    return _parcel_base(parcel, reassigned_price=reassigned_price)


@router.post("/parcels/{parcel_id}/return-start")
def parcel_return_start(parcel_id: int, body: Optional[ParcelReasonIn] = None,
                        user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Курьер везёт посылку ОБРАТНО: получателя нет дома / отказался / не выходит на связь.

    Раньше возврата не существовало вообще — в статусах были только «доставлена» и «отменена».
    Курьер физически вёз коробку назад, а в приложении заказ навсегда висел «в пути»: закрыть
    его не мог никто, даже админ (аудит 2026-07-26)."""
    parcel = session.exec(
        select(ParcelDelivery).where(ParcelDelivery.id == parcel_id).with_for_update()
    ).one_or_none()
    if not parcel or parcel.courier_id != user.id:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status not in _COURIER_HOLDS:
        raise herr(409, "Возврат доступен, пока посылка у тебя", "Кире ҡайтарыу бандероль һиндә саҡта мөмкин")
    # Закрываем ожидание на прежней стороне до начала обратной дороги.
    # Сам разворот домой попыткой вручения не считается.
    _freeze_return_fee(session, parcel)
    parcel.status = "returning"
    parcel.return_reason = ((body.reason if body else "") or "").strip()[:200]
    parcel.delivery_attempts = (parcel.delivery_attempts or 0) + 1
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    try:
        push_notification(
            session, parcel.sender_id, "parcel",
            "Посылку везут обратно", "Бандерольде кире алып киләләр",
            (f"Причина: {parcel.return_reason}. " if parcel.return_reason else "")
            + "Курьер возвращает посылку тебе.",
            (f"Сәбәбе: {parcel.return_reason}. " if parcel.return_reason else "")
            + "Курьер бандерольде һиңә кире ҡайтара.",
            ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
        )
    except Exception:  # noqa: BLE001
        pass
    return _parcel_for_courier(parcel, session)


@router.post("/parcels/{parcel_id}/return-done")
def parcel_return_done(parcel_id: int, user: User = Depends(current_user),
                       session: Session = Depends(get_session)):
    """Курьер вернул посылку отправителю → заказ закрыт (returned).

    Комиссию платформы за возврат НЕ берём: услуга не оказана, груз не доставлен."""
    parcel = session.exec(
        select(ParcelDelivery).where(ParcelDelivery.id == parcel_id).with_for_update()
    ).one_or_none()
    if not parcel or parcel.courier_id != user.id:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status == "returned":
        return _parcel_for_courier(parcel, session)      # идемпотентно
    if parcel.status != "returning":
        raise herr(409, "Сначала начни возврат", "Башта кире ҡайтарыуҙы башла")
    # Ожидание У ОТПРАВИТЕЛЯ закрываем ДО смены статуса: на чей счёт лечь времени, решает
    # именно статус (`returning` — отправитель), и после переключения на `returned` оно ушло
    # бы получателю, которого курьер сегодня даже не видел.
    #
    # Компенсацию за дорогу зафиксировал `return-start` — до того как сам разворот домой
    # добавил свою единицу в счётчик попыток; пересчёт здесь насчитал бы деньги и тому, кто
    # до двери не доехал. А вот это ожидание наступило ПОСЛЕ фиксации и в неё попасть
    # не могло: курьер привёз коробку обратно и снова стоял под дверью (29.08).
    ждал_у_отправителя = _settle_waiting_if_courier(session, parcel)
    parcel.status = "returned"
    parcel.returned_at = utcnow()
    parcel.commission_kop = 0            # услуга не оказана — комиссии нет
    parcel.commission_paid = True        # и в «к оплате» она попасть не должна
    if ждал_у_отправителя > 0 and reassigned_service_price(session, parcel) is None:
        parcel.return_fee_kop = int(parcel.return_fee_kop or 0) + ждал_у_отправителя
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    # Деньги курьера, потраченные в магазине, не исчезают вместе со статусом (волна 185).
    # К ним добавилась компенсация за дорогу, если получателя не оказалось дома (29.08).
    долг = owed_to_courier_kop(parcel)
    рубли = долг // 100
    возврат = max(int(getattr(parcel, "return_fee_kop", 0) or 0), 0)
    # Называем деньги своими именами: товар из магазина и дорога курьера — разные вещи,
    # и «верни 1 230 ₽» без объяснения читается как счёт за услугу, которой не было.
    за_что_ru = ("за товар и за дорогу курьера" if возврат and рубли > возврат // 100
                 else "за дорогу курьера" if возврат else "за товар")
    за_что_ba = ("тауар һәм курьер юлы өсөн" if возврат and рубли > возврат // 100
                 else "курьер юлы өсөн" if возврат else "тауар өсөн")
    try:
        if долг:
            # Отправителю: это не штраф и не комиссия, а деньги курьера — потраченные
            # в магазине и/или проеханные по его заказу.
            push_notification(
                session, parcel.sender_id, "parcel",
                "Посылка вернулась к тебе", "Бандероль һиңә ҡайтты",
                f"Курьер приезжал, но получателя не было. Верни ему {рубли} ₽ {за_что_ru}. "
                "Саму доставку и комиссию за возврат мы не берём."
                if возврат else
                f"Курьер вернул покупку и потратил на неё свои {рубли} ₽ — верни ему эту сумму. "
                "Комиссию за возврат мы не берём.",
                f"Курьер килде, әммә алыусы булманы. Уға {рубли} һум {за_что_ba} ҡайтар. "
                "Илтеү хаҡын һәм кире ҡайтарыу комиссияһын алмайбыҙ."
                if возврат else
                f"Курьер һатып алғанды кире ҡайтарҙы һәм уға үҙенең {рубли} һумын тотҡан — "
                "был сумманы ҡайтар. Кире ҡайтарыу өсөн комиссия алмайбыҙ.",
                ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
            )
            # Курьеру раньше не приходило НИЧЕГО: он закрывал заказ и оставался один на один
            # со своим чеком из магазина. Теперь дело закрыто вслух, и назван выход, если
            # договориться не вышло, — тот же, что обещают две соседние двери.
            push_notification(
                session, parcel.courier_id, "parcel",
                "Возврат закрыт", "Кире ҡайтарыу ябылды",
                f"Отправитель должен вернуть тебе {рубли} ₽ {за_что_ru}. "
                "Не получится договориться — открой спор, там разберёт человек.",
                f"Ебәреүсе һиңә {рубли} һум {за_что_ba} ҡайтарырға тейеш. "
                "Килешеп булмаһа — бәхәс ас, кеше ҡарар.",
                ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
            )
        else:
            push_notification(
                session, parcel.sender_id, "parcel",
                "Посылка вернулась к тебе", "Бандероль һиңә ҡайтты",
                "Курьер вернул посылку. Комиссию за возврат мы не берём.",
                "Курьер бандерольде кире ҡайтарҙы. Кире ҡайтарыу өсөн комиссия алмайбыҙ.",
                ref_kind="parcel", ref_id=parcel.id, data=_parcel_data(parcel.id),
            )
    except Exception:  # noqa: BLE001
        pass
    return _parcel_for_courier(parcel, session)


@router.get("/parcels/carrying")
def parcels_carrying(include_recent: bool = False, recent_limit: int = 10,
                     user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Что я везу: активные доставки, новые сверху.

    ``include_recent=true`` аддитивно возвращает до ``recent_limit`` последних завершённых
    доставок этого же курьера. Это нужно Android-клиенту, чтобы после вручения, отмены или
    возврата не исчезала квитанция с компенсацией, оценкой и входом в спор. Старые клиенты
    без параметра по-прежнему получают только активные статусы.

    Закрытая витрина всегда сериализуется с ``session``: после принятия курьеру нужны контакты
    и получателя, и отправителя — в том числе для забора и возврата посылки.
    """
    active = session.exec(
        select(ParcelDelivery).where(
            ParcelDelivery.courier_id == user.id,
            ParcelDelivery.status.in_(_CARRYING_STATUSES),
        ).order_by(ParcelDelivery.id.desc())
    ).all()
    rows = list(active)
    if include_recent:
        limit = max(1, min(int(recent_limit or 10), 20))
        recent = session.exec(
            select(ParcelDelivery).where(
                ParcelDelivery.courier_id == user.id,
                ParcelDelivery.status.in_(_FINAL_STATUSES),
            ).order_by(ParcelDelivery.id.desc()).limit(limit)
        ).all()
        rows.extend(recent)
        rows.sort(key=lambda p: int(p.id or 0), reverse=True)
    return [_parcel_for_courier(p, session) for p in rows]


# ---------- Спор по доставке (ответственность) ----------

class DisputeIn(BaseModel):
    reason: str = Field("", max_length=1000)   # что случилось (повреждение/недоставка/расчёт)
    type: str = Field("", max_length=32)       # см. _DISPUTE_TYPES; пусто = совместимость со старым клиентом
    evidence_urls: Optional[List[str]] = Field(None, max_length=10)   # фото «до/после» (наши /secure/evidence)


@router.post("/parcels/{parcel_id}/dispute")
def parcel_dispute(parcel_id: int, body: DisputeIn, background: BackgroundTasks,
                   user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Открыть спор по доставке — через настоящую «Справедливость», а не урезанную жалобу.

    Было (аудит 2026-07-26): спор создавал обычный Report — одно текстовое поле, БЕЗ фото, без
    ответа второй стороны и без поля компенсации. Курьер даже не узнавал, что на него пожаловались.
    А полноценная система разбора уже existовала, и типы parcel_damage/parcel_lost/parcel_delay/
    recipient_absent были заведены — но недостижимы: у спора не было привязки к посылке.

    Стало: Incident(parcel_id=…) — обвинённый получает пуш и может объясниться, обе стороны
    прикладывают фото (/upload/evidence), у админа есть компенсация и лестница решений.
    Кто может: отправитель или назначенный курьер (получатель без аккаунта — через отправителя)."""
    parcel = session.get(ParcelDelivery, parcel_id)
    if not parcel or user.id not in (parcel.sender_id, parcel.courier_id):
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    counterparty = parcel.courier_id if user.id == parcel.sender_id else parcel.sender_id
    if not counterparty or counterparty == user.id:
        raise herr(409, "Курьер ещё не назначен — спорить не с кем",
                   "Курьер әле билдәләнмәгән — бәхәсләшергә кем менән юҡ")
    dispute_type = (body.type or "").strip() or _DEFAULT_INCIDENT_TYPE
    if dispute_type not in _PARCEL_INCIDENT_TYPES:
        raise herr(422, "Неизвестный тип спора", "Билдәһеҙ бәхәс төрө")
    role = "sender" if user.id == parcel.sender_id else "courier"
    from .incidents import create_incident
    inc = create_incident(
        session, reporter=user, respondent_id=counterparty, type=dispute_type,
        description=(body.reason or "").strip(), parcel_id=parcel.id, reporter_role=role,
        background=background, evidence_urls=body.evidence_urls,
    )
    return {
        "id": inc.id,
        "parcel_id": parcel.id,
        "type": inc.type,
        "status": inc.status,
        "declared_value_kop": getattr(parcel, "declared_value_kop", 0) or 0,
        "created_at": inc.created_at.isoformat() if inc.created_at else None,
    }


# ---------- Админ ----------
# Админские ошибки — обычный HTTPException-строка (двуязычие требуется только для 4xx пользователю).

def _parcel_admin(p: ParcelDelivery, releases: list[ParcelCourierRelease]) -> dict:
    """Карточка заявки и расходы курьеров для разбора администратором."""
    price = releases[0].service_price_kop if releases else None
    out = _parcel_base(p, reassigned_price=price)
    out["can_release_courier"] = p.status == "accepted" and p.courier_id is not None and not has_committed_custody(p)
    if releases:
        out["courier_expense_review"] = {
            "released": [release.model_dump(mode="json", exclude={"parcel_id"}) for release in releases],
            "current": {
                "courier_id": p.courier_id,
                "pickup_fee_kop": p.pickup_fee_kop,
                "pickup_km": p.pickup_km,
                "waiting_started_at": p.waiting_started_at.isoformat() if p.waiting_started_at else None,
                "waiting_sender_kop": p.waiting_sender_kop,
                "waiting_receiver_kop": p.waiting_receiver_kop,
            } if p.courier_id is not None or has_legacy_courier_state(p) else None,
        }
    out.update(_addresses(p))          # адреса нужны для разбора «не довёз / не открыли»
    out["receiver_phone"] = p.receiver_phone
    out["confirm_code"] = p.confirm_code
    return out


@router.get("/admin/parcels")
def admin_parcels(limit: int = 200, offset: int = 0,
                  user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Все заявки (контроль/поддержка) + ЧЕСТНЫЙ statement по деньгам доставки.

    Раньше здесь была одна строка «собрано» = сумма fee_kop по доставленным. Она врала: сбор
    «по пути» не выставляется никому (платить его некому — попутчик не курьер), то есть цифра
    показывала деньги, которых нет (аудит 2026-07-26). Теперь три разных числа, и каждое
    означает ровно то, что написано:

    - collected_fee_kop — РЕАЛЬНО оплаченные курьерами комиссии (деньги дошли);
    - owed_commission_kop — начислено курьерам и ещё не оплачено (долг, путь оплаты есть);
    - unbilled_fee_kop — сбор по «по пути»: начислен тарифом, но никому не выставлен (не выручка).
    """
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    rows = session.exec(
        select(ParcelDelivery).order_by(ParcelDelivery.id.desc()).offset(offset).limit(limit)
    ).all()
    _delivered_billable = (ParcelDelivery.status == "delivered",
                           ParcelDelivery.delivery_type.in_(_BILLABLE_TYPES))
    collected = session.exec(
        select(func.coalesce(func.sum(ParcelDelivery.commission_kop), 0))
        .where(*_delivered_billable, ParcelDelivery.commission_paid == True)   # noqa: E712
    ).one()
    owed = session.exec(
        select(func.coalesce(func.sum(ParcelDelivery.commission_kop), 0))
        .where(*_delivered_billable, ParcelDelivery.commission_paid == False)  # noqa: E712
    ).one()
    unbilled = session.exec(
        select(func.coalesce(func.sum(ParcelDelivery.fee_kop), 0))
        .where(ParcelDelivery.status == "delivered")
    ).one()
    delivered_count = session.exec(
        select(func.count()).select_from(ParcelDelivery).where(ParcelDelivery.status == "delivered")
    ).one()
    history: dict[int, list[ParcelCourierRelease]] = {}
    if rows:
        for entry in session.exec(select(ParcelCourierRelease).where(
            ParcelCourierRelease.parcel_id.in_([p.id for p in rows])
        ).order_by(ParcelCourierRelease.id)):
            history.setdefault(entry.parcel_id, []).append(entry)
    return {
        "parcels": [_parcel_admin(p, history.get(p.id, [])) for p in rows],
        "statement": {
            "delivered_count": int(delivered_count or 0),
            "collected_fee_kop": int(collected or 0),      # деньги дошли (курьеры оплатили комиссию)
            "owed_commission_kop": int(owed or 0),         # начислено, ещё не оплачено
            "unbilled_fee_kop": int(unbilled or 0),        # сбор «по пути» — выставить некому
        },
    }


# ---------- Админ: рычаги на «зависшую» доставку (аудит 2026-07-26) ----------
# Раньше по посылкам была ОДНА ручка — GET /admin/parcels (просмотр). Звонит бабушка из
# Темясово: «посылка две недели висит, курьер трубку не берёт» — а сделать нельзя ничего:
# ни отменить, ни переназначить, ни закрыть. Единственный способ был — лезть руками в базу.

def _notify_parties(session: Session, parcel: ParcelDelivery, title_ru: str, title_ba: str,
                    body_ru: str, body_ba: str) -> None:
    """Уведомить обе стороны доставки (best-effort, без ПДн)."""
    for uid in {parcel.sender_id, parcel.courier_id} - {None}:
        try:
            push_notification(session, uid, "parcel", title_ru, title_ba, body_ru, body_ba,
                              ref_kind="parcel", ref_id=parcel.id,
                              data=_parcel_data(parcel.id))
        except Exception:  # noqa: BLE001 — уведомления вторичны
            pass


@router.post("/admin/parcels/{parcel_id}/cancel")
def admin_cancel_parcel(parcel_id: int, body: Optional[ParcelReasonIn] = None,
                        user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Принудительно отменить доставку (разбор вручную, обе стороны получают причину)."""
    parcel = session.get(ParcelDelivery, parcel_id, with_for_update=True, populate_existing=True)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status in _FINAL_STATUSES:
        return {"ok": True, "status": parcel.status, "already": True}
    reason = ((body.reason if body else "") or "").strip()[:200]
    if parcel.courier_id is not None and reassigned_service_price(session, parcel) is not None:
        _settle_waiting_if_courier(session, parcel)
    parcel.status = "canceled"
    parcel.return_reason = reason
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    _notify_parties(session, parcel, "Доставка отменена", "Доставка кире алынды",
                    (f"Причина: {reason}. " if reason else "") + "Отменено поддержкой Юлдаша.",
                    (f"Сәбәбе: {reason}. " if reason else "") + "Юлдаш ярҙамы кире алды.")
    admin_action(user.id, "parcel.cancel", parcel_id=parcel_id)
    return {"ok": True, "status": parcel.status, "reason": reason}


@router.post("/admin/parcels/{parcel_id}/release-courier")
def admin_release_courier(parcel_id: int, body: Optional[ParcelReasonIn] = None,
                          user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Снять курьера с доставки: он пропал, не отвечает, физически не может довезти.
    Посылка возвращается в общий список и её сможет взять другой курьер."""
    parcel = session.get(ParcelDelivery, parcel_id, with_for_update=True, populate_existing=True)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.status in _FINAL_STATUSES:
        raise herr(409, "Доставка уже завершена", "Доставка инде тамамланған")
    if parcel.status == "created" and parcel.courier_id is None and not has_committed_custody(parcel):
        return {"ok": True, "status": parcel.status, "already": True}
    prev_courier = parcel.courier_id
    reason = ((body.reason if body else "") or "").strip()[:200]
    if not release_assignment(session, parcel, "admin", reason):
        raise herr(409, "Снять курьера можно до получения посылки или покупки товара",
                   "Курьерҙы бандеролде алғансы йәки тауар һатып алғансы алырға мөмкин")
    session.commit()
    session.refresh(parcel)
    if prev_courier:
        try:
            push_notification(session, prev_courier, "parcel",
                              "Тебя сняли с доставки", "Һине доставканан алдылар",
                              (f"Причина: {reason}. " if reason else "") + "Вопросы — напиши в поддержку.",
                              (f"Сәбәбе: {reason}. " if reason else "") + "Һорауҙар — ярҙамға яҙ.",
                              ref_kind="parcel", ref_id=parcel.id,
                              data=_parcel_data(parcel.id))
        except Exception:  # noqa: BLE001
            pass
    try:
        push_notification(session, parcel.sender_id, "parcel",
                          "Ищем другого курьера", "Башҡа курьер эҙләйбеҙ",
                          "Прежний курьер снят с доставки, посылка снова в поиске.",
                          "Элекке курьер алынды, бандероль яңынан эҙләүҙә.",
                          ref_kind="parcel", ref_id=parcel.id,
                          data=_parcel_data(parcel.id))
    except Exception:  # noqa: BLE001
        pass
    admin_action(user.id, "parcel.release_courier", parcel_id=parcel_id, target_user=prev_courier)
    return {"ok": True, "status": parcel.status, "released_courier_id": prev_courier}


class AdminCloseIn(BaseModel):
    status: str = Field("returned", max_length=16)   # delivered | returned | canceled
    reason: str = Field("", max_length=200)


@router.post("/admin/parcels/{parcel_id}/close")
def admin_close_parcel(parcel_id: int, body: AdminCloseIn,
                       user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Принудительно закрыть доставку по итогам разбора (когда стороны договорились вне приложения).

    Комиссию берём только за реально доставленное: при returned/canceled обнуляем — услуга
    не оказана, брать деньги не за что."""
    if session.get_bind().dialect.name == "sqlite":
        # SQLite ignores SELECT FOR UPDATE. Reserve its writer before reading a possible winner.
        session.execute(update(ParcelDelivery).where(
            ParcelDelivery.id == parcel_id, ParcelDelivery.status.not_in(_FINAL_STATUSES),
        ).values(status=ParcelDelivery.status))
    parcel = session.get(ParcelDelivery, parcel_id, with_for_update=True, populate_existing=True)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    status = (body.status or "").strip()
    if status not in _FINAL_STATUSES:
        raise HTTPException(422, f"status: {' | '.join(_FINAL_STATUSES)}")
    if parcel.status in _FINAL_STATUSES:
        if parcel.status == status:
            return {"ok": True, "status": parcel.status, "reason": parcel.return_reason, "already": True}
        raise herr(409, "Доставка уже закрыта. Обнови карточку, чтобы увидеть итог.",
                   "Илтеү ябылған. Һөҙөмтәне күрер өсөн карточканы яңырт.",
                   code="parcel_close_conflict", parcel_status=parcel.status)
    reason = (body.reason or "").strip()[:200]
    if parcel.courier_id is not None and reassigned_service_price(session, parcel) is not None:
        _settle_waiting_if_courier(session, parcel)
    parcel.status = status
    parcel.return_reason = reason
    now = utcnow()
    if status == "delivered":
        parcel.delivered_at = parcel.delivered_at or now
    elif status == "returned":
        parcel.returned_at = parcel.returned_at or now
    if status in ("returned", "canceled"):
        parcel.commission_kop = 0
        parcel.commission_paid = True
    session.add(parcel)
    session.commit()
    session.refresh(parcel)
    _notify_parties(session, parcel, "Доставка закрыта", "Доставка ябылды",
                    (f"Итог: {status}. " if status else "") + (reason or "Решение поддержки Юлдаша."),
                    (f"Һөҙөмтә: {status}. " if status else "") + (reason or "Юлдаш ярҙамы ҡарары."))
    admin_action(user.id, "parcel.close", parcel_id=parcel_id, status=parcel.status)
    return {"ok": True, "status": parcel.status, "reason": reason}


@router.get("/parcels/{parcel_id}/receipt")
def parcel_receipt(parcel_id: int, user: User = Depends(current_user),
                   session: Session = Depends(get_session)):
    """Квитанция за доставку (по образцу /trips/{id}/receipt и /instant/orders/{id}/receipt).

    Чек был у попутки и у такси, а у доставки его не было — хотя деньги тут настоящие:
    цена доставки, комиссия платформы, а у «купи и привези» ещё и стоимость товара, которую
    курьер потратил из своего кармана (аудит 2026-08-06). Без чека спор «я отдал / он не
    отдал» упирается в память двух людей, а «мне на работе нужен документ» некуда деть.

    Телефоны и адреса в квитанцию НЕ кладём: чеком делятся, а адрес получателя — это его дом.
    """
    parcel = session.get(ParcelDelivery, parcel_id)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if user.id not in (parcel.sender_id, parcel.courier_id):
        raise herr(403, "Это не твоя доставка", "Был һинең илтеүең түгел")
    # Пока везут — итоговых сумм ещё нет (товар может стоить не столько, сколько заявляли).
    if parcel.status not in ("delivered", "returned"):
        raise herr(409, "Квитанция появится после завершения доставки",
                   "Квитанция илтеү тамамланғандан һуң күренәсәк")
    courier = session.get(User, parcel.courier_id) if parcel.courier_id else None
    # «Купи и привези»: получатель возвращает то, что курьер ФАКТИЧЕСКИ потратил, если сумма
    # зафиксирована; иначе — заявленную при заказе.
    goods_kop = int(parcel.goods_actual_kop or 0)
    if parcel.status == "delivered" and not goods_kop:
        goods_kop = int(parcel.cod_amount_kop or 0)
    reassigned_price = reassigned_service_price(session, parcel)
    delivery_kop = courier_service_price(parcel, reassigned_price)
    separate_expenses = reassigned_price is not None
    долг_курьеру = owed_to_courier_kop(parcel, session)
    cancel_fee_kop = int(parcel.cancel_fee_kop or 0)
    # После возврата чек учитывает уже сохранённую компенсацию за отмену.
    # Стоимость самой доставки при возврате в итог не входит.
    if parcel.status == "returned":
        total_kop = долг_курьеру + cancel_fee_kop
    else:
        total_kop = долг_курьеру or delivery_kop + goods_kop
    return {
        "parcel_id": parcel.id,
        "role": "courier" if parcel.courier_id == user.id else "sender",
        "status": parcel.status,
        "from_city": parcel.from_city, "to_city": parcel.to_city,
        "delivery_type": parcel.delivery_type,
        "created_at": parcel.created_at.isoformat() if parcel.created_at else "",
        "delivered_at": parcel.delivered_at.isoformat() if parcel.delivered_at else "",
        "returned_at": parcel.returned_at.isoformat() if parcel.returned_at else "",
        # Деньги. Разделяем доставку и товар: это разные карманы и разные основания.
        "delivery_price_kop": delivery_kop,
        "quoted_delivery_price_kop": parcel.delivery_price_kop if separate_expenses else None,
        "goods_kop": goods_kop,
        "total_kop": total_kop,
        # Сколько отправитель возвращает курьеру за товар, купленный на свои (волна 185).
        # Отдельным полем, а не «догадайся по статусу»: экран должен назвать это словами.
        "owed_to_courier_kop": долг_курьеру,
        "amount": total_kop // 100,
        "commission_kop": int(parcel.commission_kop or 0),
        "commission_paid": bool(parcel.commission_paid),
        "cancel_fee_kop": cancel_fee_kop,
        # Возврат: за доставку не берём, но дорогу и ожидание курьера отправитель возвращает.
        # Отдельной строкой, чтобы «Итого» не читалось как счёт за услугу, которой не было.
        "return_fee_kop": int(getattr(parcel, "return_fee_kop", 0) or 0),
        "distance_km": float(getattr(parcel, "distance_km", 0.0) or 0.0),
        "delivery_attempts_final": int(getattr(parcel, "delivery_attempts", 0) or 0),
        # Сколько повторных заездов попросил сам отправитель — в чеке это его собственное
        # решение, а не наша надбавка: «два заезда по твоей просьбе» не оспаривают.
        "redeliver_requests": int(getattr(parcel, "redeliver_requests", 0) or 0),
        "settled": bool(parcel.settled),
        "declared_value_kop": int(parcel.declared_value_kop or 0),
        # --- Из чего сложилась доставка (2026-08-28, «курьер догоняет такси») ---
        # Раньше здесь была одна сумма, и на вопрос «за что» ответить было нечем — ровно та
        # же беда, что была у чека такси. Компенсации курьеру показываем отдельно: с них
        # комиссия не берётся, и человек должен видеть, что эти деньги идут ему целиком.
        "pickup_fee_kop": 0 if separate_expenses else parcel.pickup_fee_kop,
        "pickup_km": 0.0 if separate_expenses else parcel.pickup_km,
        "weather_fee_kop": int(getattr(parcel, "weather_fee_kop", 0) or 0),
        "weather_kind": str(getattr(parcel, "weather_kind", "") or ""),
        "night_k": float(getattr(parcel, "night_k", 1.0) or 1.0),
        # Ожидание — раздельно по концам: задерживают курьера разные люди, и в чеке должно
        # быть видно, кто именно. Делят это между собой отправитель с получателем сами.
        "waiting_sender_kop": 0 if separate_expenses else parcel.waiting_sender_kop,
        "waiting_receiver_kop": 0 if separate_expenses else parcel.waiting_receiver_kop,
        "waiting_fee_kop": 0 if separate_expenses else parcel.waiting_sender_kop + parcel.waiting_receiver_kop,
        "courier_name": (courier.name if courier and courier.name else "Курьер"),
        "courier_verified": bool(courier.verified) if courier else False,
    }
