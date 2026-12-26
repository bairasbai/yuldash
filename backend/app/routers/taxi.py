"""Гейт такси + онбординг таксиста (волна 2, 580-ФЗ).

Пассажиру: /instant/availability — доступно ли такси в его точке (глобальный флаг + города).
Водителю: /taxi/apply, /taxi/application — заявка «Стать таксистом» (ИНН, разрешение, ОСАГО).
Админу: очередь заявок (approve/reject + push заявителю) и CRUD городов такси.

ПОПУТКА этим роутером не затрагивается. Фото документов — приватное хранилище
(/upload/photo → /secure/docs, как license_url водителя). Персональные данные не логируем.
"""
import hashlib
import json
from datetime import date, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from ..config import settings
from ..db import get_session
from ..driver_doc_files import drop_unreferenced_docs, lock_doc_owner
from ..logs import admin_action
from ..errors import herr
from ..models import (
    Booking, DriverProfile, InstantOrder, InstantOrderStatus as S, PreTripCheck, TaxiApplication,
    TaxiApplicationStatus, TaxiCity, User,
)
from ..security import current_user, require_telegram_admin
from ..services import notify_admin_telegram, push_notification
from ..timeutil import client_dt_to_utc, local_date, local_day_bounds_utc, utcnow
import logging

from .. import antifraud as af_mod
from .. import car_class as cc
from .. import class_rollout
from .. import funnel as funnel_mod
from .. import geo as geo_mod
from .. import instant_service as isv
from .. import pretrip as pretrip_mod
from .. import taxi as taxi_mod
from .drivers import _ensure_owned_doc_url, policy_photo

log = logging.getLogger("yuldash")

router = APIRouter(tags=["taxi"])

MIN_AGE_YEARS = 20        # возраст 20+ (бизнес-правило, юрист подтвердит минимум)
MIN_LICENSE_YEARS = 3     # стаж от 3 лет (580-ФЗ; было 2 — расхождение с законом, аудит 2026-07-26)


# ------------------------------ доступность такси ------------------------------
@router.get("/instant/availability")
def instant_availability(lat: Optional[float] = None, lng: Optional[float] = None,
                         user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Доступно ли такси в точке пользователя. Клиент дёргает ДО пикера заказа:
    выключено → экран «Такси скоро в вашем городе» (тёплый текст на двух языках)."""
    if lat is not None and not (-90 <= lat <= 90):
        raise herr(400, "Некорректная широта", "Киңлек дөрөҫ түгел")
    if lng is not None and not (-180 <= lng <= 180):
        raise herr(400, "Некорректная долгота", "Оҙонлоҡ дөрөҫ түгел")
    return taxi_mod.availability(session, lat, lng)


# ------------------------------ заявка таксиста ------------------------------
class TaxiApplyIn(BaseModel):
    inn: str = Field(..., max_length=20)
    permit_number: str = Field(..., min_length=1, max_length=60)
    birth_date: date
    license_since_year: int = Field(..., ge=1900, le=2100)
    # Точная дата выдачи прав — опционально (старые клиенты шлют только год). Если пришла,
    # стаж считаем ПО ДАТАМ: год в одиночку давал допуск при реальном стаже 2 года и 1 день.
    license_since_date: Optional[date] = None
    permit_photo_url: str = Field("", max_length=500)
    osago_url: str = Field("", max_length=500)
    # Проверки водителя, Уровень 1: селфи с правами в руках (сверка лица) + справка о несудимости (опц.).
    selfie_url: str = Field("", max_length=500)
    criminal_record_url: str = Field("", max_length=500)
    # Сроки документов (580-ФЗ, аудит 2026-07-26). Необязательные НАМЕРЕННО: поля появились
    # позже живого приложения, и жёсткое требование выбило бы 422 всем, кто ещё не обновился.
    # Кто их не заполнил — получает напоминания от app/doc_check.py, а модератор видит пропуск
    # в очереди заявок (`docs_missing`) и может не одобрять до заполнения.
    osago_until: Optional[date] = None          # до какого числа действует ОСАГО
    permit_until: Optional[date] = None         # срок разрешения на такси
    inspection_until: Optional[date] = None     # диагностическая карта (техосмотр)
    # ОСГОП — страхование ответственности перевозчика. Обязателен для всех с 01.09.2024,
    # включая самозанятых; стоит 1 300–5 400 ₽/год. Поля опциональные, как и остальные сроки:
    # напоминания шлёт doc_check.py, модератор видит пропуск в очереди заявок.
    osgop_url: str = Field("", max_length=500)
    osgop_until: Optional[date] = None
    # Старое поле не даёт допуска. Дополнительные классы подтверждает модератор.
    car_class: Literal["economy", "comfort"] = "economy"
    # Характеристики машины для классификатора. Год — из СТС: без него доступен только Эконом.
    car_year: Optional[int] = Field(None, ge=1950, le=2100)
    seats: Optional[int] = Field(None, ge=1, le=20)   # пассажирских мест; >8 — уже автобус
    car_color: str = Field("", max_length=40)
    car_ac: bool = False                              # рабочий кондиционер
    car_sedan: bool = False                           # кузов седан (нужно Бизнесу)
    car_leather: bool = False                         # кожа или комбинированный салон (Бизнес)
    car_light_salon: bool = False                     # светлый салон — альтернатива коже (Бизнес)
    # Опции салона и классы, которые водитель хочет брать (коды из app/car_class.py).
    # Пустой список классов = берёт все доступные ему.
    car_options: list[str] = Field(default_factory=list)
    car_classes_enabled: list[str] = Field(default_factory=list)


class TaxiDocsIn(BaseModel):
    """Обновление сроков и фото документов БЕЗ пере-подачи заявки.

    Нужно уже одобренным: ОСАГО кончается каждый год, и заставлять человека заново проходить
    модерацию из-за нового полиса — значит гарантированно оставить его без работы на пару дней.
    Присланные поля перезаписываются, пропущенные остаются как были (частичное обновление).
    """
    osago_until: Optional[date] = None
    permit_until: Optional[date] = None
    inspection_until: Optional[date] = None
    # ОСГОП продлевается так же, как ОСАГО: раз в год. Без этого поля водитель мог указать
    # срок только при первой подаче — и больше никогда (аудит сценариев 30.08).
    osgop_until: Optional[date] = None
    osago_url: Optional[str] = Field(None, max_length=500)
    permit_photo_url: Optional[str] = Field(None, max_length=500)
    osgop_url: Optional[str] = Field(None, max_length=500)


def _eligible_classes(dp: DriverProfile) -> list[str]:
    """Подходящие по фактам классы ограничивают выбор модератора, но не дают допуск."""
    spec = cc.CarSpec(
        year=dp.car_year, seats=dp.seats or 0, has_ac=bool(dp.car_ac),
        clean_salon=bool(dp.car_clean), body_ok=bool(dp.car_body_ok),
        is_sedan=bool(dp.car_sedan), leather=bool(dp.car_leather),
        light_salon=bool(dp.car_light_salon),
        color=dp.car_color, premium=bool(dp.car_premium_verified),
    )
    return cc.available_classes(
        spec, utcnow().year,
        comfort_max_age=settings.car_comfort_max_age,
        business_max_age=settings.car_business_max_age,
        minivan_max_age=settings.car_minivan_max_age,
        minivan_min_seats=settings.car_minivan_min_seats,
    )


def _apply_car(session: Session, user_id: int, body: "TaxiApplyIn") -> None:
    """Характеристики машины → профиль водителя. До решения доступен только Эконом. Профиля нет → создаём
    выключенный (online=False): заявку таксиста подают и до первого выхода на линию."""
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user_id)
                      .with_for_update().execution_options(populate_existing=True)).first()
    if dp is None:
        dp = DriverProfile(user_id=user_id, online=False)
    color = body.car_color.strip()
    known_car = any((dp.car_make, dp.car_model, dp.car_color, dp.car_plate, dp.car_photo_url))
    if known_car and ((color and color.casefold() != (dp.car_color or "").strip().casefold())
                      or (body.seats is not None and body.seats != dp.seats)):
        raise herr(400, "Сначала обнови машину в профиле водителя и отправь её на проверку",
                   "Башта водитель профилендә машинаны яңырт һәм тикшереүгә ебәр")
    if body.car_year is not None:
        dp.car_year = int(body.car_year)
    if body.seats is not None and not known_car:
        dp.seats = int(body.seats)
    if color and not known_car:
        dp.car_color = color
    for field in ("car_ac", "car_sedan", "car_leather", "car_light_salon"):
        if field in body.model_fields_set:
            setattr(dp, field, getattr(body, field))
    if "car_options" in body.model_fields_set:
        dp.car_options = cc.dump_options(body.car_options)
    if "car_classes_enabled" in body.model_fields_set:
        dp.car_classes_enabled = cc.dump_classes(body.car_classes_enabled)
    dp.car_classes_available = dp.car_class = cc.ECONOMY
    dp.car_premium_verified = False
    session.add(dp)


def _full_years_since(d: date, today: date) -> int:
    return today.year - d.year - ((today.month, today.day) < (d.month, d.day))


def license_start_date(license_since_date: Optional[date], license_since_year: int) -> date:
    """С какой даты считаем стаж вождения.

    Есть точная дата выдачи прав → берём её. Пришёл только год (старые клиенты) → берём
    31 ДЕКАБРЯ этого года: внутри года дата неизвестна, и ошибиться нужно в пользу
    безопасности пассажира, а не в пользу допуска. Раньше стаж считался вычитанием годов
    (`today.year - year`), и права от 31.12.2023 проходили 01.01.2026 при реальном стаже
    2 года и 1 день — прямое нарушение требования к перевозчику (аудит 2026-08-03)."""
    if license_since_date is not None:
        return license_since_date
    return date(int(license_since_year), 12, 31)


def _validate_apply(body: TaxiApplyIn) -> None:
    """Валидация требований 580-ФЗ/бизнес-правил. Ошибки — понятной русской строкой.

    «Сегодня» здесь — по Уфе, а не по мировому времени (аудит 2026-08-08, волна 144). Ночная
    задача снимает таксиста с линии за просроченный полис по МЕСТНОМУ дню, а эта дверь раньше
    считала по мировому — и с полуночи до пяти утра дни расходились. Водитель, у которого полис
    кончился в местную полночь, открывал профиль, жал «Сохранить» с той же старой датой,
    и сервер возвращал его на линию. Ровно те пять часов ночной смены, ради которых проверка
    документов и делалась.
    """
    inn = body.inn.strip()
    if not (inn.isdigit() and 10 <= len(inn) <= 12):
        raise herr(400, "ИНН должен состоять из 10–12 цифр", "ИНН 10–12 һандан торорға тейеш")
    today = local_date(utcnow())
    if _full_years_since(body.birth_date, today) < MIN_AGE_YEARS:
        raise herr(400, f"Возить такси можно с {MIN_AGE_YEARS} лет", f"Такси йөрөтөргә {MIN_AGE_YEARS} йәштән мөмкин")
    if body.car_year is not None and body.car_year > today.year + 1:
        raise herr(400, "Проверь год выпуска", "Сығарылған йылын тикшер")
    if body.license_since_year > today.year:
        raise herr(400, "Год получения прав не может быть в будущем", "Права алған йыл киләсәктә була алмай")
    if body.license_since_date is not None and body.license_since_date > today:
        raise herr(400, "Дата получения прав не может быть в будущем",
                   "Права алған дата киләсәктә була алмай")
    # Стаж считаем по ДАТАМ, а не вычитанием годов (см. license_start_date).
    since = license_start_date(body.license_since_date, body.license_since_year)
    if _full_years_since(since, today) < MIN_LICENSE_YEARS:
        raise herr(400, f"Нужен стаж вождения от {MIN_LICENSE_YEARS} лет", f"Руль артында {MIN_LICENSE_YEARS} йыл стаж кәрәк")
    _validate_doc_dates(body.osago_until, body.permit_until, body.inspection_until, body.osgop_until)
    # Мест больше восьми — это уже не легковое такси, а автобус: водителю нужна категория D,
    # а службе заказа лицензия на перевозки. Пропустить такого — подставить обоих.
    if body.seats is not None and int(body.seats) > cc.MAX_PASSENGER_SEATS:
        raise herr(400, f"В такси не больше {cc.MAX_PASSENGER_SEATS} пассажирских мест — "
                        "с большим числом нужна лицензия на автобусные перевозки",
                   f"Таксиҙа {cc.MAX_PASSENGER_SEATS} пассажир урынынан күп булмаҫҡа тейеш")
    # Цвет кузова: в Башкирии такси — только чёрное, белое или жёлтое (закон РБ № 77-з
    # ст. 15.2). Это самый жёсткий фильтр для сельского водителя, поэтому говорим о нём
    # ЧЕСТНО И СРАЗУ, а не после заполнения всей анкеты. Не распознали цвет — пропускаем,
    # решит модератор по фото: отказывать из-за «мокрого асфальта» в поле нельзя.
    if body.car_color and cc.color_allowed(body.car_color) is False:
        raise herr(400, "В Башкирии такси может быть только чёрным, белым или жёлтым. "
                        "Попутка работает с любым цветом — там это не требуется.",
                   "Башҡортостанда такси ҡара, аҡ йәки һары ғына була ала. "
                   "Юлдаш (попутка) теләһә ниндәй төҫ менән эшләй.")


def _validate_doc_dates(osago: Optional[date], permit: Optional[date], inspection: Optional[date],
                       osgop: Optional[date] = None) -> None:
    """Общая проверка сроков (подача заявки и обновление документов — одно правило)."""
    today = local_date(utcnow())
    for value, ru, ba in (
        (osago, "ОСАГО", "ОСАГО"),
        (permit, "разрешения на такси", "такси рөхсәтенең"),
        (inspection, "диагностической карты", "диагностика картаһының"),
        (osgop, "ОСГОП", "ОСГОП"),
    ):
        if value is None:
            continue
        if value < today:
            raise herr(400, f"Срок {ru} уже истёк — обнови документ и укажи новую дату",
                       f"{ba} ваҡыты үткән — документты яңыртып, яңы датаны күрһәт")
        if value.year > today.year + 20:
            raise herr(400, "Проверь дату — она слишком далеко в будущем",
                       "Датаны тикшер — ул артыҡ алыҫ киләсәктә")


def _doc_dates(app: TaxiApplication) -> dict:
    """Сроки документов + производные флаги для экрана (клиент не считает даты сам)."""
    today = local_date(utcnow())
    dates = {
        "osago_until": getattr(app, "osago_until", None),
        "permit_until": getattr(app, "permit_until", None),
        "inspection_until": getattr(app, "inspection_until", None),
        # ОСГОП поехал в общий словарь со всеми (аудит сценариев 30.08): раньше поле в базе
        # было, а на экран не уходило — страховка, обязательная по закону, нигде не
        # показывалась и никогда не истекала.
        "osgop_until": getattr(app, "osgop_until", None),
    }
    filled = [d for d in dates.values() if d is not None]
    soonest = min(filled) if filled else None
    return {
        **{k: (v.isoformat() if v else None) for k, v in dates.items()},
        "docs_expired": taxi_mod._docs_expired_now(app),
        "osago_photo_required": app.docs_photo_due_at is not None,
        # Пропущенные сроки: модератору — сигнал «не одобряй вслепую», водителю — что дозаполнить.
        "docs_missing": [k for k, v in dates.items() if v is None],
        # Сколько дней до ближайшего истечения (None = сроков нет; отрицательное = просрочен).
        "docs_days_left": ((soonest - today).days if soonest else None),
        # --- Что ответил государственный реестр (580-ФЗ) ---
        # Три состояния, и клиент обязан их различать: «реестр подтвердил» (зелено),
        # «реестр сказал нет» (красное, с путём получить), «не спрашивали или реестр молчит»
        # (ничего не показываем — человек не виноват в нашем таймауте и пугать его нечем).
        "permit_registry_checked": getattr(app, "fgis_checked_at", None) is not None,
        "permit_registry_ok": bool(getattr(app, "fgis_permit_ok", False)),
        "permit_registry_until": (app.fgis_permit_until.isoformat()
                                  if getattr(app, "fgis_permit_until", None) else None),
    }


def _application_payload(app: TaxiApplication) -> dict:
    return {
        **_doc_dates(app),
        "id": app.id,
        "status": app.status.value,
        "inn": app.inn,
        "permit_number": app.permit_number,
        "permit_photo_url": app.permit_photo_url or "",
        "osago_url": app.osago_url or "",
        "selfie_url": app.selfie_url or "",
        "criminal_record_url": app.criminal_record_url or "",
        "birth_date": app.birth_date.isoformat(),
        "license_since_year": app.license_since_year,
        # Точная дата выдачи прав — модератору видно, по чему считался стаж (None = только год).
        "license_since_date": (app.license_since_date.isoformat()
                               if getattr(app, "license_since_date", None) else None),
        "comment": app.comment or "",
        "created_at": app.created_at.isoformat(),
        "reviewed_at": app.reviewed_at.isoformat() if app.reviewed_at else None,
    }


def _locked_application(session: Session, user_id: int):
    return session.exec(select(TaxiApplication).where(TaxiApplication.user_id == user_id)
                        .with_for_update().execution_options(populate_existing=True)).first()


@router.post("/taxi/apply")
def taxi_apply(body: TaxiApplyIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Подать заявку «Стать таксистом». Повторная подача после reject разрешена —
    обновляет ту же заявку (status → pending, комментарий админа очищается).
    Уже approved → 409 (заявка одна на пользователя, менять нечего)."""
    user_id = user.id
    lock_doc_owner(session, user_id)
    app = _locked_application(session, user_id)
    _validate_apply(body)
    if app and app.status == TaxiApplicationStatus.approved:
        raise herr(409, "Заявка уже одобрена — ты в такси Юлдаша", "Заявка раҫланған — һин Юлдаш таксиһында")
    # Была ли заявка УЖЕ на рассмотрении: от этого зависит, новость ли её подача для Александра
    # (см. уведомление в конце). Повтор при pending разрешён — человек досылает фото, — но
    # будить админа каждым нажатием нельзя, это волна 50 ровно про то же.
    was_pending = bool(app and app.status == TaxiApplicationStatus.pending)
    # Фото — только СВОИ загруженные защищённые документы (анти-подмена чужих URL).
    permit_url = _ensure_owned_doc_url(body.permit_photo_url, user, None) if body.permit_photo_url.strip() else None
    osago_url = policy_photo(user, body.osago_url, app.osago_url if app else None)
    if app:
        # Пропущенное поле при повторной подаче не стирает прежний срок.
        _validate_doc_dates(body.osago_until or app.osago_until, body.permit_until or app.permit_until,
                            body.inspection_until or app.inspection_until, body.osgop_until or app.osgop_until)
    if (app and app.osago_until and body.osago_until and body.osago_until > app.osago_until
            and osago_url == app.osago_url):
        raise herr(400, "Для нового срока загрузи новое фото ОСАГО",
                   "Яңы ваҡыт өсөн ОСАГО-ның яңы фотоһын йөклә")
    selfie_url = _ensure_owned_doc_url(body.selfie_url, user, None) if body.selfie_url.strip() else None
    criminal_url = _ensure_owned_doc_url(body.criminal_record_url, user, None) if body.criminal_record_url.strip() else None
    if app is None:
        app = TaxiApplication(user_id=user.id)
    app.inn = body.inn.strip()
    app.permit_number = body.permit_number.strip()
    previous_docs = (app.permit_photo_url, app.osago_url, app.selfie_url, app.criminal_record_url)
    next_docs = (permit_url, osago_url, selfie_url, criminal_url)
    obsolete_docs = [old for old, new in zip(previous_docs, next_docs, strict=True) if old != new]
    app.permit_photo_url = permit_url
    if osago_url and osago_url != app.osago_url:
        app.docs_photo_due_at = None
    app.osago_url = osago_url
    app.selfie_url = selfie_url
    app.criminal_record_url = criminal_url
    app.birth_date = body.birth_date
    app.license_since_date = body.license_since_date
    # Год держим в согласии с датой: пришла точная дата — год берём из неё (иначе в карточке
    # модератора год и дата могли бы противоречить друг другу).
    app.license_since_year = (body.license_since_date.year if body.license_since_date
                              else body.license_since_year)
    app.osago_until = body.osago_until or app.osago_until
    app.permit_until = body.permit_until or app.permit_until
    app.inspection_until = body.inspection_until or app.inspection_until
    app.osgop_until = body.osgop_until or app.osgop_until
    if body.osgop_url.strip():
        app.osgop_url = _ensure_owned_doc_url(body.osgop_url, user, None)
    if app.docs_photo_due_at is None:
        app.docs_expired = False
    app.docs_warned_at = None
    app.status = TaxiApplicationStatus.pending
    app.comment = None
    app.reviewed_at = None
    app.created_at = utcnow()
    session.add(app)
    _apply_car(session, user_id, body)     # характеристики машины → профиль до проверки
    session.flush()
    # Очистка уже после commit. Повторная подача может успеть обновить ту же строку.
    submitted = _application_payload(app)
    applicant_name = user.name or "водитель"
    session.commit()
    drop_unreferenced_docs(session, user_id, obsolete_docs)
    # Сказать Александру, что кто-то ждёт решения. Уведомления о новой заявке ТАКСИСТА не было
    # вовсе: она молча ложилась в очередь `/admin/taxi/applications`, а он смотрит Telegram,
    # а не админку (у него 5–10 минут в день). Про заявку КУРЬЕРА сообщение приходит с самого
    # начала, про документы водителя — тоже; заявку на 580-ФЗ просто забыли (аудит 2026-08-14,
    # волна 68). Человек собрал ИНН, разрешение, ОСАГО и ждёт — а о нём никто не знает.
    #
    # Без персональных данных: id заявки и имя, как в курьерском уведомлении.
    #
    # Повторную подачу, пока заявка ВСЁ ЕЩЁ на рассмотрении, не шлём: человек досылает фото
    # или правит опечатку, а для админа это не новая заявка. Первая подача и подача ПОСЛЕ
    # отказа — новость всегда: во втором случае человек исправил замечания и ждёт ответа.
    if not was_pending:
        try:
            notify_admin_telegram(
                f"🚕 Новая заявка таксиста\nID: {submitted['id']}\n"
                f"От: {applicant_name}\n"
                f"→ Кабинет админа → Заявки таксистов"
            )
        except Exception:  # noqa: BLE001 — уведомление вторично, заявку не роняем
            pass
    return submitted


@router.get("/taxi/application")
def my_taxi_application(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Моя заявка таксиста (для экрана статуса). Не подавал → 404."""
    app = taxi_mod.my_application(session, user.id)
    if not app:
        raise herr(404, "Заявка не подана", "Заявка бирелмәгән")
    return _application_payload(app)


@router.post("/taxi/documents")
def update_taxi_documents(body: TaxiDocsIn, user: User = Depends(current_user),
                          session: Session = Depends(get_session)):
    """Обновить сроки (и фото) документов, НЕ пере-подавая заявку.

    Раньше выхода не было вообще: продлил ОСАГО — а сказать об этом системе нечем, кроме
    повторной подачи заявки, которая сбрасывает статус в pending и оставляет человека без
    работы до следующей модерации. Это наказание за законопослушность (аудит 2026-07-26).

    Срок подтверждения полиса не продлевается повторной отправкой дат.
    """
    from .. import doc_check

    lock_doc_owner(session, user.id)
    app = _locked_application(session, user.id)
    if not app:
        raise herr(404, "Заявка не подана", "Заявка бирелмәгән")
    _validate_doc_dates(body.osago_until, body.permit_until, body.inspection_until,
                        body.osgop_until)
    # Граница местного дня и даты из БД сравниваются в UTC без tzinfo.
    now = client_dt_to_utc(utcnow(), naive_means="utc")
    today = local_date(now)
    old_expiry = app.osago_until
    renewed_policy = (old_expiry is not None and body.osago_until is not None
                      and body.osago_until > old_expiry)
    previous_photo = app.osago_url
    if body.osago_until is not None:
        app.osago_until = body.osago_until
    if body.permit_until is not None:
        app.permit_until = body.permit_until
    if body.inspection_until is not None:
        app.inspection_until = body.inspection_until
    if body.osgop_until is not None:
        app.osgop_until = body.osgop_until
    # Фото — только СВОИ загруженные защищённые документы (анти-подмена чужих URL).
    if body.osago_url is not None and body.osago_url.strip():
        app.osago_url = policy_photo(user, body.osago_url, previous_photo)
    if body.permit_photo_url is not None and body.permit_photo_url.strip():
        app.permit_photo_url = _ensure_owned_doc_url(body.permit_photo_url, user, None)
    if body.osgop_url is not None and body.osgop_url.strip():
        app.osgop_url = _ensure_owned_doc_url(body.osgop_url, user, None)
    fresh_photo = bool(app.osago_url and app.osago_url != previous_photo)
    if fresh_photo:
        app.docs_photo_due_at = None
    # Продление до прохода ночной задачи подчиняется тем же правилам.
    # Сохранённое фото предыдущего полиса не подтверждает новый срок.
    # Сохраняем старое правило возврата по датам для анкет без фото.
    restored_without_photo = (app.docs_expired and not app.osago_url
                              and not doc_check.overdue_docs(app, today)
                              and any((body.osago_until, body.permit_until, body.inspection_until, body.osgop_until)))
    if (renewed_policy or restored_without_photo) and not fresh_photo and app.docs_photo_due_at is None:
        # Досрочное продление не сокращает уже оплаченный срок действующего полиса.
        start = max(now, local_day_bounds_utc(old_expiry)[1]) if renewed_policy else now
        app.docs_photo_due_at = start + timedelta(days=settings.taxi_doc_photo_grace_days)
        notify_admin_telegram(
            "📄 Таксист обновил срок ОСАГО без фото\n"
            f"Заявка #{app.id}. Срок подтверждения — {settings.taxi_doc_photo_grace_days} дн."
        )
    if not doc_check.photo_overdue(app, now) and not doc_check.overdue_docs(app, today):
        if app.docs_expired and any((app.osago_until, app.permit_until, app.inspection_until, app.osgop_until)):
            app.docs_expired = False
            app.docs_warned_at = None
    session.add(app)
    session.commit()
    session.refresh(app)
    return _application_payload(app)


# ------------------------------ классы и опции водителя ------------------------------
class DriverClassesIn(BaseModel):
    """Что водитель берёт и что у него есть в салоне. Характеристики машины сюда НЕ входят:
    их меняет модератор, иначе классификатор обходится одной правкой поля."""
    car_classes_enabled: Optional[list[str]] = None
    car_options: Optional[list[str]] = None


def _classes_payload(session: Session, dp: Optional[DriverProfile]) -> dict:
    """Витрина классов для экрана водителя.

    Показываем три вещи сразу: что машине доступно, чего не хватает до остальных классов
    (кодами — подписи живут в клиенте на двух языках) и сколько водителей уже набралось
    в его районе. Последнее — не статистика ради статистики: видя «не хватает одного»,
    человек сам зовёт знакомого, и класс открывается им обоим.
    """
    if dp is None:
        dp = DriverProfile(user_id=0, online=False)
    spec = cc.CarSpec(
        year=dp.car_year, seats=dp.seats or 0, has_ac=bool(dp.car_ac),
        clean_salon=bool(dp.car_clean), body_ok=bool(dp.car_body_ok),
        is_sedan=bool(dp.car_sedan), leather=bool(dp.car_leather),
        light_salon=bool(dp.car_light_salon),
        color=dp.car_color, premium=bool(dp.car_premium_verified),
    )
    year_now = utcnow().year
    avail = cc.available_or_legacy(dp.car_classes_available, dp.car_class)
    enabled = cc.effective_classes(avail, dp.car_classes_enabled)
    place = class_rollout.place_of_driver(session, dp) if dp.user_id else ""
    prog = {p["car_class"]: p for p in class_rollout.progress(session, place)}
    classes = []
    for c in cc.CLASSES:
        missing = cc.missing_for(
            c, spec, year_now,
            comfort_max_age=settings.car_comfort_max_age,
            business_max_age=settings.car_business_max_age,
            minivan_max_age=settings.car_minivan_max_age,
            minivan_min_seats=settings.car_minivan_min_seats,
        )
        p = prog.get(c, {})
        classes.append({
            "car_class": c,
            "category": cc.class_to_category(c),
            "available": c in avail,
            "enabled": c in enabled,
            "missing": missing,
            "drivers_have": p.get("have", 0),
            "drivers_need": p.get("need", 0),
            "open": p.get("open", True),
            "first": p.get("first", False),
        })
    return {
        "place": place,
        "classes": classes,
        "options": cc.parse_options(dp.car_options),
        "all_options": list(cc.OPTIONS),
        "car": {
            "year": dp.car_year, "seats": dp.seats, "color": dp.car_color,
            "ac": bool(dp.car_ac), "sedan": bool(dp.car_sedan),
            "leather": bool(dp.car_leather), "light_salon": bool(dp.car_light_salon),
            "premium": bool(dp.car_premium_verified),
            "clean": bool(dp.car_clean), "body_ok": bool(dp.car_body_ok),
            "color_ok": cc.color_allowed(dp.car_color),
        },
    }


@router.get("/taxi/classes")
def my_classes(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мои классы, чего не хватает до остальных и сколько нас набралось в районе."""
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    if dp is not None:
        dp.user_id = user.id
    return _classes_payload(session, dp)


@router.post("/taxi/classes")
def set_my_classes(body: DriverClassesIn, user: User = Depends(current_user),
                   session: Session = Depends(get_session)):
    """Включить/выключить классы и отметить опции салона.

    Без пере-подачи заявки: возить кресло человек начинает в среду, а не в день модерации.
    Включить можно только то, что машине доступно, — фильтрует `effective_classes`.
    """
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    if dp is None:
        dp = DriverProfile(user_id=user.id, online=False)
    if body.car_classes_enabled is not None:
        dp.car_classes_enabled = cc.dump_classes(body.car_classes_enabled)
    if body.car_options is not None:
        dp.car_options = cc.dump_options(body.car_options)
    session.add(dp)
    session.commit()
    session.refresh(dp)
    return _classes_payload(session, dp)


# ------------------------------ предрейсовое подтверждение (580-ФЗ) ------------------------------
class PreTripIn(BaseModel):
    """Три пункта готовности. Все обязательны — «частично готов» это не готов."""
    health_ok: bool = False
    car_ok: bool = False
    no_alcohol: bool = False
    note: str = Field("", max_length=300)


@router.get("/taxi/pretrip")
def get_pretrip(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Подтвердил ли водитель готовность на сегодня (для экрана «Выйти на линию»)."""
    return pretrip_mod.payload(session, user.id)


@router.post("/taxi/pretrip")
def confirm_pretrip(body: PreTripIn, user: User = Depends(current_user),
                    session: Session = Depends(get_session)):
    """Подтвердить готовность на сегодня. Запись остаётся — это след, а не тумблер.

    Мы честно называем это самодекларацией, а не медосмотром: медцентра у платформы нет.
    Но осознанное действие работает и без врача, а при разборе ДТП видно, что человек заявил.
    """
    pretrip_mod.confirm(session, user.id, body.health_ok, body.car_ok, body.no_alcohol, body.note)
    return pretrip_mod.payload(session, user.id)


# ------------------------------ админ: заявки ------------------------------
@router.get("/admin/taxi/pretrip")
def admin_pretrip_journal(day: Optional[date] = None, user: User = Depends(require_telegram_admin),
                          session: Session = Depends(get_session)):
    """Журнал предрейсовых подтверждений за день (по умолчанию — сегодня).

    Смысл записи: при разборе ДТП или проверки видно, что водитель заявил в этот день.
    Отдаём только факт и заметку — никаких координат и телефонов пассажиров тут нет.
    """
    target = day or pretrip_mod.local_day()
    rows = session.exec(
        select(PreTripCheck).where(PreTripCheck.day == target).order_by(PreTripCheck.created_at.desc())
    ).all()
    if not rows:
        return {"day": target.isoformat(), "items": []}
    ids = {r.driver_id for r in rows}
    users = {u.id: u for u in session.exec(select(User).where(User.id.in_(ids))).all()}
    return {
        "day": target.isoformat(),
        "items": [
            {
                "driver_id": r.driver_id,
                "name": ((users.get(r.driver_id).name if users.get(r.driver_id) else "") or "Водитель"),
                "phone": ((users.get(r.driver_id).phone if users.get(r.driver_id) else "") or ""),
                "confirmed_at": r.created_at.isoformat(),
                "note": r.note or "",
            }
            for r in rows
        ],
    }


def _review_vehicle(dp: DriverProfile | None) -> dict | None:
    if not dp or not any((dp.car_make, dp.car_model, dp.car_color, dp.car_year, dp.car_plate,
                          dp.car_ac, dp.car_sedan, dp.car_leather, dp.car_light_salon, dp.seats != 4)):
        return None
    return {
        "make": dp.car_make or "", "model": dp.car_model or "", "color": dp.car_color or "",
        "year": dp.car_year, "seats": dp.seats, "ac": dp.car_ac, "sedan": dp.car_sedan,
        "leather": dp.car_leather, "light_salon": dp.car_light_salon,
        "classes": cc.available_or_legacy(dp.car_classes_available, dp.car_class),
    }


def _review_version(app: TaxiApplication, dp: DriverProfile | None) -> str:
    """Версия карточки, а не право доступа. Номер и ссылки на фото машины клиенту не нужны."""
    application = app.model_dump(mode="json", exclude={"docs_warned_at"})
    car = dp.model_dump(mode="json", include={
        "car_make", "car_model", "car_plate", "car_color", "car_year", "seats",
        "car_ac", "car_sedan", "car_leather", "car_light_salon", "car_premium_verified",
        "car_body_ok", "car_clean", "car_photo_url", "license_url", "docs_status",
        "verify_submitted_at", "car_class", "car_classes_available",
    }) if dp else None
    data = json.dumps([application, car], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@router.get("/admin/taxi-applications")
def admin_taxi_applications(status: str = "pending", user: User = Depends(require_telegram_admin),
                            session: Session = Depends(get_session)):
    """Очередь заявок таксистов для модерации. status=pending|approved|rejected|all."""
    q = select(TaxiApplication)
    if status != "all":
        try:
            q = q.where(TaxiApplication.status == TaxiApplicationStatus(status))
        except ValueError:
            raise HTTPException(400, "status: pending|approved|rejected|all")
    apps = session.exec(q.order_by(TaxiApplication.id.desc())).all()
    if not apps:
        return []
    ids = {a.user_id for a in apps}
    users = {u.id: u for u in session.exec(select(User).where(User.id.in_(ids))).all()}
    profs = {p.user_id: p for p in session.exec(select(DriverProfile).where(DriverProfile.user_id.in_(ids))).all()}
    # «Кто пригласил» (доверие «между своими»): имя пригласившего по User.referred_by.
    ref_ids = {u.referred_by for u in users.values() if u.referred_by}
    referrers = {u.id: u for u in session.exec(select(User).where(User.id.in_(ref_ids))).all()} if ref_ids else {}
    out = []
    for a in apps:
        u = users.get(a.user_id)
        p = profs.get(a.user_id)
        ref = referrers.get(u.referred_by) if (u and u.referred_by) else None
        out.append({
            **_application_payload(a),
            "user_id": a.user_id,
            "name": (u.name if u and u.name else "Водитель"),
            "phone": (u.phone if u else ""),
            "car_class": p.car_class if p and p.car_class else cc.ECONOMY,
            "vehicle": _review_vehicle(p),
            "class_review_supported": True,
            "review_version": _review_version(a, p),
            "invited_by": (ref.name if ref and ref.name else None),   # кто пригласил (доверие между своими)
        })
    return out


def _locked_review(session: Session, app_id: int, version: str | None):
    # Как при принятии заказа, фиксируем владельца, заявку и только затем машину.
    uid = session.exec(select(TaxiApplication.user_id).where(TaxiApplication.id == app_id)).first()
    if uid is None:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    session.exec(select(User.id).where(User.id == uid).with_for_update(key_share=True)).one()
    app = _locked_application(session, uid)
    if not app or app.id != app_id:
        raise herr(404, "Заявка не найдена", "Заявка табылманы")
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == uid)
                      .with_for_update().execution_options(populate_existing=True)).first()
    if version is not None and version != _review_version(app, dp):
        raise herr(409, "Заявка изменилась. Обнови список.", "Ғариза үҙгәрҙе. Исемлекте яңырт.")
    return app, dp


class ApproveIn(BaseModel):
    """Список — полное решение по дополнительным классам. Эконом включён всегда."""
    confirmed_classes: list[Literal["comfort", "business", "minivan"]] | None = Field(None, max_length=3)
    review_version: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    car_class: Optional[Literal["economy", "comfort", "business", "minivan"]] = None
    # Проверки по фото/видео. None = не трогать то, что есть.
    car_premium_verified: Optional[bool] = None   # очный допуск в Бизнес (видеозвонок + осмотр)
    car_clean: Optional[bool] = None              # салон без чехлов, целый, без запаха
    car_body_ok: Optional[bool] = None            # кузов без вмятин, ржавчины, «разных» деталей
    car_year: Optional[int] = Field(None, ge=1950, le=2100)
    seats: Optional[int] = Field(None, ge=1, le=20)
    car_ac: Optional[bool] = None
    car_sedan: Optional[bool] = None
    car_leather: Optional[bool] = None
    car_light_salon: Optional[bool] = None


def _admin_apply_car(session: Session, user_id: int, dp: DriverProfile | None, body: ApproveIn) -> None:
    if body.car_class is not None and body.confirmed_classes is not None:
        raise herr(400, "Укажи классы одним списком", "Кластарҙы бер исемлектә күрһәт")
    selected = set(body.confirmed_classes or [])
    if body.car_class and body.car_class != cc.ECONOMY:
        selected.add(body.car_class)
    if (selected or body.confirmed_classes is not None) and not body.review_version:
        raise herr(409, "Обнови заявку перед выбором классов", "Кластарҙы һайлар алдынан ғаризаны яңырт")
    if selected and dp is None:
        raise herr(400, "Сначала нужны данные машины", "Башта машина тураһында мәғлүмәт кәрәк")
    if dp is None:
        dp = DriverProfile(user_id=user_id, online=False)
    year = body.car_year if body.car_year is not None else dp.car_year
    if year is not None and year > utcnow().year + 1 and (selected or body.car_year is not None):
        raise herr(400, "Проверь год выпуска", "Сығарылған йылын тикшер")
    if body.seats is not None and body.seats != dp.seats:
        raise herr(400, "Водителю нужно обновить число мест в профиле",
                   "Водителгә профилдә урындар һанын яңыртырға кәрәк")
    if cc.BUSINESS in selected and body.car_premium_verified is not True:
        raise herr(400, "Для Бизнеса подтверди очный осмотр", "Бизнес өсөн машинаны ҡарап сығыуҙы раҫла")
    dp.car_premium_verified = cc.BUSINESS in selected
    for field in ("car_clean", "car_body_ok",
                  "car_ac", "car_sedan", "car_leather", "car_light_salon"):
        val = getattr(body, field)
        if val is not None:
            setattr(dp, field, bool(val))
    if body.car_year is not None:
        dp.car_year = int(body.car_year)
    requested = selected | {cc.ECONOMY}
    if not requested.issubset(_eligible_classes(dp)):
        raise herr(400, "Машина не подходит для выбранных классов. Проверь характеристики.",
                   "Машина һайланған кластарға тап килмәй. Характеристикаларын тикшер.")
    dp.car_classes_available = cc.dump_classes(requested)
    dp.car_class = dp.car_classes_available.split(",")[-1]
    session.add(dp)


@router.post("/admin/taxi-applications/{app_id}/approve")
def admin_approve_taxi(app_id: int, body: ApproveIn | None = None,
                       user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Первый допуск и отдельная повторная проверка машины после одобрения."""
    body = body or ApproveIn()
    app, dp = _locked_review(session, app_id, body.review_version)
    if app.status == TaxiApplicationStatus.approved:
        # Повторное одобрение со старого клиента не должно менять допуск или слать push.
        if body.confirmed_classes is not None or body.car_class is not None:
            if not body.review_version:
                raise herr(409, "Обнови заявку перед выбором классов", "Кластарҙы һайлар алдынан ғаризаны яңырт")
            _admin_apply_car(session, app.user_id, dp, body)
            # Дата первого допуска определяет льготы и срок фотоконтроля.
            session.commit()
            admin_action(user.id, "taxi.classes", app_id=app.id, target_user=app.user_id)
        return {"id": app.id, "status": app.status.value}
    _admin_apply_car(session, app.user_id, dp, body)
    app.status = TaxiApplicationStatus.approved
    app.comment = None
    app.reviewed_at = utcnow()
    session.add(app)
    session.commit()
    # Спрашиваем государственный реестр сразу при одобрении: госномер уже известен, а
    # человек в этот момент как раз готов работать. Реестр промолчал — не беда, фоновая
    # задача переспросит; допуск от этого не зависит (см. taxi.permit_missing).
    try:
        taxi_mod.refresh_permit_from_registry(session, app, force=True)
    except Exception as e:  # noqa: BLE001 — сбой реестра не должен рвать одобрение заявки
        log.warning("[FGIS] проверка при одобрении не удалась: %s", type(e).__name__)
    # Допуск к заработку человек ждёт днями — такое нельзя слать так, что оно может не дойти
    # (аудит 2026-08-08, волна 20). Запись остаётся, тап ведёт на экран заявки.
    push_notification(
        session, app.user_id, "system",
        "Ты в такси Юлдаша! 🚕", "Һин Юлдаш таксиһында! 🚕",
        "Заявка одобрена — выходи на линию.", "Ғариза хупланды — линияға сыҡ.",
        ref_kind="taxi_apply", ref_id=app.id,
    )
    admin_action(user.id, "taxi.approve", app_id=app.id, target_user=app.user_id)
    return {"id": app.id, "status": app.status.value}


class RejectIn(BaseModel):
    review_version: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    comment: str = Field("", max_length=500)


@router.post("/admin/taxi-applications/{app_id}/reject")
def admin_reject_taxi(app_id: int, body: RejectIn, user: User = Depends(require_telegram_admin),
                      session: Session = Depends(get_session)):
    """Отклонить заявку (с комментарием — водитель увидит и сможет подать снова)."""
    app, _ = _locked_review(session, app_id, body.review_version)
    app.status = TaxiApplicationStatus.rejected
    app.comment = body.comment.strip() or None
    app.reviewed_at = utcnow()
    session.add(app)
    session.commit()
    push_notification(
        session, app.user_id, "system",
        "Заявка в такси отклонена", "Такси ғаризаһы кире ҡағылды",
        (app.comment or "Поправь документы и подай снова."),
        (app.comment or "Документтарҙы төҙәт тә яңынан ебәр."),
        ref_kind="taxi_apply", ref_id=app.id,
    )
    admin_action(user.id, "taxi.reject", app_id=app.id, target_user=app.user_id)
    return {"id": app.id, "status": app.status.value}


# ------------------------------ админ: пульс такси (B7b-3) ------------------------------
ORDER_ACTIVE_STATUSES = (S.searching, S.offered, S.accepted, S.arriving, S.onboard)


def _online_driver_positions() -> dict:
    """Живые водители «на линии» из Redis GEO: {driver_id: (lat, lng)}. Без Redis — пусто
    (панель честно показывает 0, не падает). Координаты НЕ логируем — только агрегат по городам."""
    r = isv._redis()
    if r is None:
        return {}
    out: dict = {}
    try:
        members = r.zrange(isv.PRESENCE_KEY, 0, -1)
    except Exception:  # noqa: BLE001 — сбой Redis → панель без presence, не 500
        return {}
    for m in members:
        try:
            did = isv._member_driver_id(m)
        except (ValueError, IndexError, AttributeError):
            continue
        if not isv.presence_alive(r, did):
            continue   # «залипшие» координаты без свежего heartbeat — не считаем
        try:
            pos = r.geopos(isv.PRESENCE_KEY, m)
        except Exception:  # noqa: BLE001
            pos = None
        lnglat = pos[0] if pos else None
        out[did] = (float(lnglat[1]), float(lnglat[0])) if lnglat else None
    return out


def _city_of(session: Session, lat: Optional[float], lng: Optional[float]) -> str:
    if lat is None or lng is None:
        return "—"
    st = geo_mod.nearest_settlement(session, lat, lng)
    return st.name_ru if st else "—"


@router.get("/admin/taxi/pulse")
def admin_taxi_pulse(user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """«Пульс такси» — живая сводка для админа: кто на линии (живой presence из Redis),
    активные заказы, счётчики дня, средний подбор и разбивка по городам (ближайший
    Settlement, как в availability). Прагматично: без Redis presence = 0."""
    now = utcnow()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    # Заказы: активные (по статусу) + все созданные/закрытые сегодня — двумя запросами.
    active_orders = session.exec(
        select(InstantOrder).where(InstantOrder.status.in_(ORDER_ACTIVE_STATUSES))
    ).all()
    today_orders = session.exec(
        select(InstantOrder).where(InstantOrder.created_at >= day_start)
    ).all()
    done_today = len(session.exec(
        select(InstantOrder.id).where(InstantOrder.status == S.done, InstantOrder.done_at >= day_start)
    ).all())
    cancelled_rows = session.exec(
        select(InstantOrder).where(InstantOrder.status == S.cancelled, InstantOrder.cancelled_at >= day_start)
    ).all()
    # B8-8: «увод мимо приложения» за день — отмены ПОСЛЕ открытия телефона/чата
    # (такси + попутка). Паттерн виден админу, наказывает только человек.
    ctc_bookings = len(session.exec(
        select(Booking.id).where(
            Booking.contact_then_cancel == True,  # noqa: E712
            Booking.cancelled_at >= day_start,
        )
    ).all())
    ctc_today = sum(1 for o in cancelled_rows if o.contact_then_cancel) + ctc_bookings
    # Средний подбор: created → accepted по принятым СЕГОДНЯ заказам (сколько пассажир ждал машину).
    waits = [
        (o.accepted_at - o.created_at).total_seconds()
        for o in session.exec(select(InstantOrder).where(InstantOrder.accepted_at >= day_start)).all()
        if o.accepted_at is not None and o.created_at is not None
        and o.accepted_at >= o.created_at   # аномалии (правленые задним числом записи) не портят метрику
    ]
    positions = _online_driver_positions()
    # Разбивка по городам: онлайн-водители по их живым координатам, активные заказы — по точке подачи.
    by_city: dict = {}
    for latlng in positions.values():
        city = _city_of(session, *(latlng or (None, None)))
        by_city.setdefault(city, {"online": 0, "active": 0})["online"] += 1
    for o in active_orders:
        city = _city_of(session, o.from_lat, o.from_lng)
        by_city.setdefault(city, {"online": 0, "active": 0})["active"] += 1
    return {
        "drivers_online": len(positions),
        "orders_active": len(active_orders),
        "orders_today": len(today_orders),
        "done_today": done_today,
        "cancelled_today": len(cancelled_rows),
        "no_show_today": sum(1 for o in cancelled_rows if o.no_show),
        # Анти-фрод (B8-3): сколько пользователей сегодня помечено GPS-подозрительными
        # (3+ телепорта за час; их точки игнорируются, разбирается человек).
        "gps_suspects_today": af_mod.gps_suspects_today(isv._redis()),
        # Модерация текста: сколько пользователей за сегодня набрали порог помеченных текстов
        # (телефон в открытом объявлении, грубость, фишинг). Тоже только сигнал — решает человек.
        "text_suspects_today": af_mod.text_suspects_today(isv._redis()),
        # Анти-фрод (B8-8): отмены после открытия телефона/чата за день (такси + попутка).
        "contact_then_cancel_today": ctc_today,
        "avg_search_sec_today": (round(sum(waits) / len(waits), 1) if waits else None),
        # Воронка «посмотрел цену → заказал» (app/funnel.py). Единственная цифра, по которой
        # видно, что цена отпугнула: заказов стало меньше — это «людей мало» или «дорого»?
        "funnel": funnel_mod.stats(isv._redis()),
        "by_city": [
            {"city": city, **counts}
            for city, counts in sorted(by_city.items(), key=lambda kv: -(kv[1]["online"] + kv[1]["active"]))
        ],
    }


# ------------------------------ админ: города такси ------------------------------
class TaxiCityIn(BaseModel):
    city: str = Field(..., min_length=1, max_length=80)
    enabled: bool = True


@router.get("/admin/taxi-cities")
def admin_taxi_cities(user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    rows = session.exec(select(TaxiCity).order_by(TaxiCity.id)).all()
    return [{"id": c.id, "city": c.city, "enabled": c.enabled, "created_at": c.created_at.isoformat()} for c in rows]


@router.post("/admin/taxi-cities")
def admin_add_taxi_city(body: TaxiCityIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Добавить город (или обновить enabled существующего — без дублей по имени)."""
    name = body.city.strip()
    existing = next((c for c in session.exec(select(TaxiCity)).all()
                     if c.city.strip().casefold() == name.casefold()), None)
    row = existing or TaxiCity(city=name)
    row.enabled = body.enabled
    session.add(row)
    session.commit()
    session.refresh(row)
    admin_action(user.id, "taxi_city.add", city=body.city)
    return {"id": row.id, "city": row.city, "enabled": row.enabled, "created_at": row.created_at.isoformat()}


@router.delete("/admin/taxi-cities/{city_id}")
def admin_delete_taxi_city(city_id: int, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    row = session.get(TaxiCity, city_id)
    if not row:
        raise herr(404, "Город не найден", "Ҡала табылманы")
    session.delete(row)
    session.commit()
    admin_action(user.id, "taxi_city.remove", city_id=city_id)
    return {"ok": True}
