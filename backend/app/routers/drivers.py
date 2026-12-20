"""Водитель: онлайн-статус, профиль авто, загрузка фото документов (приватно),
отправка на проверку, статус проверки, выдача защищённых документов, модерация админом."""
import hashlib
import json
import os
from urllib.parse import urlparse
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from ..antifraud import moderate_open_text
from ..card_payments import card_blockers, reject_card_enable
from ..config import settings
from ..db import get_session
from ..driver_pay_settings import DIRECT_METHODS, decode_methods
from ..driver_docs_review import driver_review_version, require_driver_review
from ..logs import admin_action
from ..account import _safe_unlink_media
from ..errors import herr
from ..models import Booking, BookingStatus, DriverPaySettings, DriverProfile, Rating, Ride, TaxiApplication, User, UserRole
from ..rideshare_bank_booking import BankCheckoutUnavailable, BankRuntime, bank_switches
from ..rideshare_bank_models import RideshareBankRecipient
from ..rideshare_bank_recipient import recipient_matches_scope
from ..rideshare_bank_runtime import configure_rideshare_test_checkout
from ..security import bearer, current_user, lock_authenticated_user, require_telegram_admin
from ..services import (
    DOC_DIR, clear_driver_docs, enforce_upload_quota, notify_admin_telegram, push_notification, read_upload,
    revoke_verification_on_car_change, secure_docs_url, set_driver_docs_verdict,
    set_user_gender, tell_driver_docs_verdict, short_name, user_rating,
)
from ..storage import get_storage
from ..timeutil import utcnow

router = APIRouter(tags=["drivers"])


class DriverPaySettingsIn(BaseModel):
    methods: list[str]
    expected_updated_at: datetime | None
    accepts_card: StrictBool | None = None
    expected_recipient_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


def _test_card_settings(session: Session, user: User, runtime: BankRuntime, *, lock: bool
                        ) -> tuple[bool, RideshareBankRecipient | None, list[dict[str, str]]]:
    blockers = []
    try:
        bank_switches(session, lock=lock)
        switch_on = True
    except BankCheckoutUnavailable:
        switch_on = False
        blockers.append({"code": "bank_paused", "ru": "Оплата картой на паузе.",
                         "ba": "Карта менән түләү туҡтатылған."})
    if user.role != UserRole.driver or not user.verified:
        blockers.append({"code": "bank_driver_not_ready", "ru": "Сначала пройди проверку водителя.",
                         "ba": "Тәүҙә водителде тикшереүҙе үт."})
        return switch_on, None, blockers
    recipient = session.get(RideshareBankRecipient, user.id, populate_existing=True)
    if recipient is None or not recipient_matches_scope(runtime.cipher, runtime.recipient_scope, recipient):
        blockers.append({"code": "bank_recipient_changed", "ru": "Подтверди реквизит для выплат.",
                         "ba": "Түләү реквизитын раҫла."})
        recipient = None
    return switch_on, recipient, blockers


def _driver_pay_view(row: DriverPaySettings | None, *, switch_on: bool, recipient: RideshareBankRecipient | None,
                     blockers: list[dict[str, str]], test_mode: bool) -> dict:
    view = {
        "methods": decode_methods(row.methods if row else None),
        "updated_at": row.updated_at.replace(tzinfo=timezone.utc).isoformat() if row else None,
        "card_switch_on": switch_on,
        "accepts_card": bool(row and row.accepts_card and recipient and row.accepts_card_at is not None
                             and row.accepts_card_at >= recipient.updated_at),
        "card_blockers": blockers,
    }
    if test_mode:
        view["card_test_mode"] = True
        view["card_recipient_version"] = recipient.version if recipient is not None else None
    return view


def _driver_pay_row(session: Session, user_id: int) -> DriverPaySettings | None:
    return session.exec(select(DriverPaySettings).where(DriverPaySettings.user_id == user_id)).first()


@router.get("/driver/pay-settings")
def get_driver_pay_settings(user: User = Depends(current_user), session: Session = Depends(get_session)):
    configuration = configure_rideshare_test_checkout(settings)
    switch_on, recipient, blockers = (
        _test_card_settings(session, user, configuration.runtime, lock=False)
        if configuration is not None else (False, None, card_blockers())
    )
    return _driver_pay_view(_driver_pay_row(session, user.id), switch_on=switch_on, recipient=recipient,
                            blockers=blockers, test_mode=configuration is not None)


@router.put("/driver/pay-settings")
def put_driver_pay_settings(body: DriverPaySettingsIn, cred: HTTPAuthorizationCredentials = Depends(bearer),
                            session: Session = Depends(get_session)):
    user, _ = lock_authenticated_user(cred, session)
    configuration = configure_rideshare_test_checkout(settings)
    if body.accepts_card is True and configuration is None:
        raise reject_card_enable()
    chosen = set(body.methods)
    if len(chosen) != len(body.methods) or any(method not in DIRECT_METHODS for method in chosen):
        raise herr(400, "Выбери наличные, СБП или оба способа по одному разу.",
                   "Ҡулаҡсаны, СБП-ны йәки икеһен дә берәр тапҡыр һайла.", code="pay_method_unknown")
    normalized = [method for method in DIRECT_METHODS if method in chosen]
    row = _driver_pay_row(session, user.id)
    switch_on, recipient, blockers = (
        _test_card_settings(session, user, configuration.runtime, lock=body.accepts_card is True)
        if configuration is not None else (False, None, card_blockers())
    )
    if body.accepts_card is True:
        if blockers:
            first = blockers[0]
            raise herr(409, first["ru"], first["ba"], code=first["code"], blockers=blockers)
        if recipient is None or body.expected_recipient_version != recipient.version:
            raise herr(409, "Реквизит изменился. Проверь его и подтверди оплату заново.",
                       "Реквизит үҙгәргән. Уны тикшер һәм түләүҙе ҡабат раҫла.", code="bank_recipient_changed")
    current = _driver_pay_view(row, switch_on=switch_on, recipient=recipient, blockers=blockers,
                               test_mode=configuration is not None)
    enable_card = body.accepts_card is True and not current["accepts_card"]
    clear_card = row is not None and body.accepts_card is False and (row.accepts_card or row.accepts_card_at is not None)
    if normalized == current["methods"] and not (enable_card or clear_card):
        return current
    expected = body.expected_updated_at
    if expected is not None and expected.tzinfo is not None:
        expected = expected.astimezone(timezone.utc).replace(tzinfo=None)
    updated_at = row.updated_at if row else None
    if expected != updated_at:
        raise herr(409, "Способы оплаты уже изменились. Проверь текущий выбор.",
                   "Түләү ысулдары үҙгәргән. Әлеге һайлауҙы тикшер.", code="pay_settings_changed", current=current)
    when = utcnow()
    if updated_at is not None:
        when = max(when, updated_at + timedelta(microseconds=1))
    if row is None:
        row = DriverPaySettings(user_id=user.id)
    row.methods = ",".join(normalized)
    if enable_card:
        row.accepts_card = True
        row.accepts_card_at = when
    elif clear_card:
        row.accepts_card = False
        row.accepts_card_at = None
    row.updated_at = when
    saved = _driver_pay_view(row, switch_on=switch_on, recipient=recipient, blockers=blockers,
                             test_mode=configuration is not None)
    session.add(row)
    session.commit()
    return saved


def _doc_name_from_url(url: str) -> str:
    value = (url or "").strip().split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return os.path.basename(value)


def _profile_doc_names(profile: DriverProfile | None) -> set[str]:
    if not profile:
        return set()
    return {
        name for name in (
            _doc_name_from_url(profile.license_url),
            _doc_name_from_url(profile.car_photo_url),
        ) if name
    }


def _is_owned_doc_name(name: str, user_id: int, profile: DriverProfile | None) -> bool:
    # New uploads are bound to the uploader by filename prefix. Exact profile match keeps
    # old already-submitted documents readable after deploy.
    return name.startswith(f"{user_id}_") or name in _profile_doc_names(profile)


def _ensure_owned_doc_url(url: str, user: User, profile: DriverProfile | None) -> str:
    """Ссылка на документ → она же, если это СВОЙ загруженный файл. Иначе 400/403/404.

    Одна дверь для всех документов: права и фото авто водителя, разрешение/ОСАГО/селфи/справка
    таксиста, селфи курьера. Без неё в заявку въезжает чужой адрес, а модерация грузит его
    с токеном админа в заголовке (аудит 2026-08-08).
    """
    name = _doc_name_from_url(url)
    if not name:
        raise herr(400, "Нужен защищённый файл документа", "Документтың һаҡланған файлы кәрәк")
    if not _is_owned_doc_name(name, user.id, profile):
        raise herr(403, "Можно отправить только свои загруженные документы", "Тик үҙең йөкләгән документтарҙы ебәреп була")
    # Наличие файла спрашиваем У ХРАНИЛИЩА, а не у диска. Загрузка идёт через
    # `get_storage().save(...)`, и при STORAGE_BACKEND=s3 файла на диске нет вовсе — прямая
    # проверка `os.path.isfile` отвечала бы «не найден» на КАЖДУЮ заявку водителя, таксиста и
    # курьера. Сегодня включён локальный диск, поэтому мина не сработала ни разу; сработала бы
    # в день переезда в облако, и выглядело бы это как «проверка документов сломалась».
    if not get_storage().exists(f"docs/{name}"):
        raise herr(404, "Файл документа не найден", "Документ файлы табылманы")
    return url.strip()


def drop_replaced_doc(old_url: str, new_url: str) -> None:
    """Старый документ заменили новым — стираем прежний файл.

    Документы лежат в приватной области `docs/`, и ретеншен её НЕ трогает намеренно: пока
    человек работает, 580-ФЗ требует хранить действующие документы. Но ПРЕЖНЯЯ версия —
    просроченные права, старое ОСАГО, устаревшее селфи — цели больше не служит и оставалась
    на диске навсегда (аудит 2026-08-08, волна 11). Ст. 5 п. 7 152-ФЗ: хранить ровно столько,
    сколько нужно.

    Зовётся ПОСЛЕ commit: пока строка не сохранена, файл ещё нужен. Ничего не делает, если
    ссылка не изменилась (обычный случай — человек прислал ту же) или старой не было.
    """
    old, new = (old_url or "").strip(), (new_url or "").strip()
    if not old or _doc_name_from_url(old).casefold() == _doc_name_from_url(new).casefold():
        return
    name = os.path.basename(urlparse(old).path)
    if not name or name in (".", ".."):
        return
    try:
        get_storage().delete(f"docs/{name}")
    except Exception:  # noqa: BLE001 — уборка мусора не вправе ронять сохранение документов
        pass


def _drop_unused_driver_photos(session: Session, submitted: DriverProfile, previous: tuple[str, str]) -> None:
    kept = {name.casefold() for name in _profile_doc_names(submitted)}
    obsolete = {_doc_name_from_url(url).casefold(): url for url in previous if url}
    if not (obsolete.keys() - kept):
        return
    # После commit другой запрос мог снова привязать снимок. Берём тот же порядок
    # блокировок, что и при подаче, и держим их до конца удаления.
    try:
        user_id = session.exec(select(User.id).where(User.id == submitted.user_id)
                               .with_for_update(key_share=True)).first()
        if user_id is None:
            return
        current = session.exec(select(DriverProfile).where(DriverProfile.user_id == user_id)
                               .with_for_update().execution_options(populate_existing=True)).first()
        if current is None:
            return
        active = {name.casefold() for name in _profile_doc_names(current)}
        for name in obsolete.keys() - active:
            drop_replaced_doc(obsolete[name], "")
    except SQLAlchemyError:
        # Документы уже сохранены. При недоступной проверке файл сохраняем.
        pass
    finally:
        session.rollback()


class OnlineIn(BaseModel):
    online: bool


@router.post("/driver/online", response_model=DriverProfile)
def driver_online(body: OnlineIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    if not dp:
        dp = DriverProfile(user_id=user.id, online=body.online)
    if body.online:
        # Тумблер спрашивает те же правила, что и линия (аудит сценариев 30.08, P0). Раньше
        # он не проверял НИЧЕГО: человек нажимал, видел зелёный и 200 OK, а линия была
        # закрыта долгом, отдыхом, документами или паузой — и он узнавал об этом только по
        # тому, что заказы не приходят. Отказ приходит в момент нажатия и со словами, что
        # именно чинить.
        #
        # Спрашиваем только у ТАКСИСТА (есть одобренная заявка). У водителя попутки заявки
        # нет, и для него тумблер значит другое — ломать ему выход на линию мы не вправе.
        from .. import taxi as taxi_mod
        if taxi_mod.my_application(session, user.id) is not None:
            from .instant import guard_driver_ready
            guard_driver_ready(session, user.id)
        dp.online = True
        session.add(dp)
    else:
        # Снял тумблер — вместе с флагом убираем координаты из Redis: у GEO-множества нет
        # срока жизни (в отличие от heartbeat), и точка человека лежала бы там вечно
        # (аудит 2026-08-08, волна 12). Общая дверь — чтобы то же самое делали и те, кто
        # снимает водителя принудительно (просроченные документы).
        from ..instant_service import driver_go_offline
        driver_go_offline(session, dp)
    session.commit()
    session.refresh(dp)
    return dp


_ALLOWED_GENDERS = ("", "female", "male")


class GenderIn(BaseModel):
    # "" — снять/не указывать (opt-out), female / male. Пол — деликатное поле,
    # меняет его только сам водитель.
    gender: str = ""


@router.post("/driver/gender", response_model=DriverProfile)
def set_driver_gender(body: GenderIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """F9 «Женщинам — водитель-женщина»: пол по желанию (opt-in). Публично раскрывается только
    полезный сигнал «женщина за рулём» (female); male/пусто наружу не выпячиваются
    (см. schemas.RideOut.driver_is_woman).

    Пишем в `User.gender` — пол переехал на человека (аудит 2026-08-08), потому что он нужен
    и пассажиру: отметка «только женщины» на попутке проверяется у обеих сторон. Ручку
    оставляем как есть: установленные приложения зовут именно её.

    Это ЗАЯВКА, а не подтверждение: публичный бейдж и фильтр включает модератор
    (`/admin/drivers/{id}/moderate`, поле `DriverProfile.gender_verified`), сверив с фото прав.
    Иначе любой назовётся женщиной и попадёт в выдачу — жалоба, которая копится у Uber.
    Смена заявления сбрасывает подтверждение, и сброс живёт ОДНОЙ точкой
    (`services.set_user_gender`): дверей к полу две, вторая — `POST /me/update`.
    """
    g = (body.gender or "").strip().lower()
    if g not in _ALLOWED_GENDERS:
        raise herr(400, "Недопустимое значение пола", "Ярамаған енес мәғәнәһе")
    # Профиль водителя создаём ДО записи: в нём живёт ПОДТВЕРЖДЕНИЕ пола, которое
    # `set_user_gender` гасит при смене заявления.
    dp = _get_or_create_profile(session, user.id)
    # Пол меняем только через общий хелпер — там же сброс подтверждения. Раньше это
    # правило было переписано здесь, а в `/me/update` его не было (см. services.set_user_gender).
    set_user_gender(session, user, g)
    session.commit()
    session.refresh(dp)
    return dp


def _policy_tag(nonce: str, previous: str) -> str:
    # Отпечаток привязан к разовому имени загрузки. Ни путь, ни постоянный
    # идентификатор предыдущего полиса в URL других документов не попадают.
    name = _doc_name_from_url(previous).casefold()
    return hashlib.sha256(f"{nonce}:{name}".encode()).hexdigest()[:32]


def policy_photo(user: User, supplied: str, current: str | None) -> str | None:
    """Под блокировкой заявки принимаем только загрузку для её текущей версии."""
    if not supplied.strip():
        return current
    name = _doc_name_from_url(_ensure_owned_doc_url(supplied, user, None))
    if current:
        if name.casefold() == _doc_name_from_url(current).casefold():
            return current
        stem, _, ext = name.rpartition(".")
        nonce = stem.partition("_")[2].partition("_")[0]
        if not ext or stem != f"{user.id}_{nonce}_{_policy_tag(nonce, current)}":
            raise herr(409, "Полис изменился. Загрузи новое фото ОСАГО",
                       "Полис үҙгәрҙе. ОСАГО-ның яңы фотоһын йөклә")
    return secure_docs_url(name)


@router.post("/upload/photo")
async def upload_photo(request: Request, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Загрузка фото документа/авто (multipart `file` ИЛИ base64 — обратная совместимость со
    старым клиентом) → приватная папка → защищённый URL (только админ/владелец)."""
    enforce_upload_quota(session, user.id)
    data, ext = await read_upload(request, settings.image_ext_set, "jpg", "фото", sniff_image=True)
    previous = session.exec(select(TaxiApplication.osago_url).where(
        TaxiApplication.user_id == user.id)).first()
    nonce = uuid.uuid4().hex
    tag = f"_{_policy_tag(nonce, previous)}" if previous else ""
    name = f"{user.id}_{nonce}{tag}.{ext}"
    # синхронный save() в async-хендлере → threadpool, чтобы заливка/зависший S3 не морозил event-loop.
    await run_in_threadpool(get_storage().save, f"docs/{name}", data)
    return {"url": secure_docs_url(name)}


@router.get("/secure/docs/{name}")
def secure_doc(name: str, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Отдать фото документа водителя. Доступ: админ ИЛИ владелец этого документа.

    URL стабильный (/secure/docs/{name}) — авторизацию всегда делает приложение (152-ФЗ).
    Локально отдаём файл; в S3-режиме после проверки доступа редиректим на подписанный URL."""
    safe = os.path.basename(name)   # защита от path traversal
    if user.role != UserRole.admin:
        prof = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
        if not _is_owned_doc_name(safe, user.id, prof):
            raise herr(403, "Нет доступа к документу", "Документҡа инеү юҡ")
    storage = get_storage()
    if not storage.exists(f"docs/{safe}"):
        raise herr(404, "Файл не найден", "Файл табылманы")
    if storage.is_remote:
        return RedirectResponse(storage.url(f"docs/{safe}"))
    return FileResponse(os.path.join(DOC_DIR, safe))


class DriverProfileIn(BaseModel):
    car_make: str = Field("", max_length=60)
    car_model: str = Field("", max_length=60)
    car_color: str = Field("", max_length=40)
    car_plate: str = Field("", max_length=16)
    seats: int = Field(4, ge=1, le=8)   # мест в машине — реальный диапазон (было: примут −5 и 9999)


def _get_or_create_profile(session: Session, user_id: int) -> DriverProfile:
    # Те же порядок и блокировка пользователя, что при принятии заказа.
    session.exec(select(User).where(User.id == user_id).with_for_update(key_share=True)
                 .execution_options(populate_existing=True)).first()
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user_id)
                      .with_for_update().execution_options(populate_existing=True)).first()
    if not dp:
        dp = DriverProfile(user_id=user_id)
        session.add(dp)
        session.flush()
    return dp


@router.post("/driver/profile", response_model=DriverProfile)
def set_driver_profile(body: DriverProfileIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Водитель заполняет реальные данные авто (вместо захардкоженных)."""
    dp = _get_or_create_profile(session, user.id)
    # Марку, модель, цвет и номер видит КАЖДЫЙ пассажир в карточке поездки — это такое же
    # открытое поле, как комментарий, и телефон в нём работал бы как объявление «звони мимо
    # приложения». Проверка стояла на комментариях и описаниях, а сюда её не донесли (волна 40).
    moderate_open_text(
        "\n".join(p for p in (body.car_make, body.car_model, body.car_color, body.car_plate) if p),
        user.id, place="car_profile", session=session,
    )
    # Машина, которую сверяет пассажир, — это марка, модель, цвет и госномер. Если она
    # изменилась, прежнее подтверждение относится к другому автомобилю (аудит 2026-08-08,
    # волна 169).
    #
    # Проба: водитель проходит проверку на «Lada Granta А123БВ102», потом вписывает
    # «Toyota Camry Х999ХХ777» — и бейдж «Проверен» остаётся. Женщина у подъезда сверяет
    # номер, видит зелёную галочку и садится в машину, которую не проверял никто.
    #
    # Тот же приём уже применён рядом к подтверждению пола: прислал другие права —
    # подтверждение гасим, модератор сверит заново. Здесь ровно та же логика, только про
    # автомобиль. Работать водителю это не мешает: бейдж — про доверие, а не про допуск.
    было = (dp.car_make or "", dp.car_model or "", dp.car_color or "", dp.car_plate or "")
    old_seats = dp.seats
    dp.car_make = body.car_make.strip()
    dp.car_model = body.car_model.strip()
    dp.car_color = body.car_color.strip()
    dp.car_plate = body.car_plate.strip()
    dp.seats = body.seats
    стало = (dp.car_make, dp.car_model, dp.car_color, dp.car_plate)
    машина_сменилась = any(было) and было != стало
    if было != стало or old_seats != dp.seats:
        # Даже первое заполнение пустого профиля не должно наследовать старый класс.
        dp.car_class = dp.car_classes_available = "economy"
        dp.car_premium_verified = False
        if было != стало:
            # Факты прежней машины нельзя показывать как сведения о новой.
            dp.car_year = None
            dp.car_ac = dp.car_sedan = dp.car_leather = dp.car_light_salon = False
    if машина_сменилась and dp.car_photo_url:
        # Снимаем также ещё не рассмотренную пару с модерации. Старый файл
        # остаётся у владельца до замены, но для новой машины не подходит.
        dp.docs_status = "car_changed"
    notify_change = машина_сменилась and revoke_verification_on_car_change(session, user, dp)
    driver_id = user.id
    session.add(dp)
    session.commit()
    if notify_change:
        push_notification(
            session, driver_id, "driver",
            "Машина изменилась — нужна проверка", "Машина үҙгәрҙе — тикшереү кәрәк",
            "Бейдж «Проверен» снят: попутчики сверяют машину по этим данным. "
            "Отправь документы на проверку — вернём.",
            "«Тикшерелгән» билдәһе алынды: юлдаштар машинаны ошо мәғлүмәт буйынса тикшерә. "
            "Документтарҙы тикшереүгә ебәр — кире ҡайтарабыҙ.",
        )
    session.refresh(dp)
    return dp


class DriverVerifyIn(BaseModel):
    license_url: str = Field("", max_length=500)
    car_photo_url: str = Field("", max_length=500)


def _run_autocheck(session: Session, dp: DriverProfile) -> None:
    """Авто-проверка документов (OCR прав): помечает заявку и опц. авто-решает.

    Никогда не валит отправку: любая ошибка → autocheck_result='error', статус
    остаётся 'pending' (заявка уходит к человеку). Авто-одобрение по умолчанию
    выключено (settings.driver_autoapprove_enabled) — финальная кнопка за админом.
    """
    if not settings.driver_autocheck_enabled:
        return
    try:
        from ..driver_check import check_driver_docs
        from ..taxi import my_application
        # Дата рождения из заявки — чтобы автопроверка отвечала не только «похоже на права»,
        # но и «его ли это права» (волна 67). Заявки может не быть (документы шлют и до неё) —
        # тогда сверять нечем, и вердикт как раньше.
        app_row = my_application(session, dp.user_id)
        res = check_driver_docs(dp.license_url, dp.car_photo_url,
                                birth_date=getattr(app_row, "birth_date", None))
        dp.autocheck_result = res["result"]
        dp.autocheck_score = float(res["score"])
        dp.autocheck_data = json.dumps(res["data"], ensure_ascii=False)
        dp.autocheck_at = utcnow()
        # Вердикт ставим общим хелпером: там же гаснет подтверждение пола при отказе
        # (пол подтверждают по фото прав — см. services.set_driver_docs_verdict).
        if settings.driver_autoreject_enabled and res["result"] == "reject":
            target = session.get(User, dp.user_id)
            if target:
                set_driver_docs_verdict(session, target, dp, approved=False)
        elif settings.driver_autoapprove_enabled and res["result"] == "pass":
            target = session.get(User, dp.user_id)
            if target:
                set_driver_docs_verdict(session, target, dp, approved=True)
        # иначе остаётся 'pending' → решает админ (с готовыми данными из autocheck_data)
    except Exception as e:  # OCR/разбор упали — не наказываем водителя, отдаём человеку
        dp.autocheck_result = "error"
        dp.autocheck_data = json.dumps({"reasons": ["autocheck_error"], "error": str(e)[:200]}, ensure_ascii=False)


# Как часто одна и та же заявка на проверку может дёргать Александра. Повторно слать документы
# водителю НУЖНО (плохо снял права — переснял), но само нажатие ничего не меняет для модератора:
# заявка уже висит у него на разборе. Пять минут, а не час: человек, который переснял права
# и ждёт, должен дождаться проверки сегодня, а не завтра.
_VERIFY_PING_EVERY = timedelta(minutes=5)


def _worth_telling_admin(prev_status: str, prev_sent_at, prev_license: str, prev_car: str,
                         dp: DriverProfile) -> bool:
    """Стоит ли будить Александра этой подачей документов.

    Заявка курьера и регистрация бизнеса на повтор отвечают «уже на рассмотрении» — то есть
    дверь закрыта. У водителя повтор разрешён (и правильно: фото переснимают), но уведомление
    уходило КАЖДЫЙ раз: 30 нажатий = 30 сообщений в Telegram (проверено запросом, аудит
    2026-08-12, волна 50). Внимание админа — общий ресурс: среди тридцати дублей теряется
    и настоящая срочная заявка, и чужая жалоба.

    Говорим админу, когда это для него новость:
      • заявки на разборе ещё не было (первая подача или после отказа) — всегда;
      • документы реально заменили — значит смотреть надо заново;
      • но не чаще раза в пять минут: перезаливать одни и те же права десять раз подряд человеку
        незачем, а модератору тем более.
    """
    if prev_status != "pending":
        return True
    changed = (dp.license_url != prev_license) or (dp.car_photo_url != prev_car)
    if not changed:
        return False
    return prev_sent_at is None or (utcnow() - prev_sent_at) >= _VERIFY_PING_EVERY


@router.post("/me/driver-docs/delete")
def delete_driver_docs(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Водитель убирает свои документы: фото прав и фото машины.

    Зачем отдельная кнопка. Документы водителя — единственное, что ретеншен
    не чистит НИКОГДА (прямо сказано в `cleanup.py`): человек подал заявку в июне,
    передумал, ездит пассажиром — а скан его прав лежит у нас бессрочно. Снести
    можно было только вместе со всем аккаунтом, что несоразмерно.

    Вместе с файлами снимаем всё, что на них держалось: проверку, бейдж «проверен»
    и подтверждение пола. Иначе остаётся обещание без основания — пассажирка видит
    «водитель проверен», а документа, по которому проверяли, больше нет. Тот же
    принцип уже действует при СМЕНЕ фото прав (см. submit_driver_verify).

    На проверке — не даём: админ разбирает заявку, и вынимать из-под него документы
    посреди разбора нечестно к обоим. Сначала дождись ответа.
    """
    dp = _get_or_create_profile(session, user.id)
    if not (dp.license_url or dp.car_photo_url):
        raise herr(404, "Документов нет", "Документтар юҡ")
    if dp.online:
        raise herr(409, "Сначала уйди с линии", "Башта линиянан сыҡ")
    if dp.docs_status == "pending":
        raise herr(409,
                   "Документы на проверке. Дождись ответа — потом сможешь удалить.",
                   "Документтар тикшереүҙә. Яуапты көт — шунан юя алаһың.")
    for url in (dp.license_url, dp.car_photo_url):
        _safe_unlink_media(url)
    # Состояние снимает единая дверь в services: бейдж «проверен» нельзя гасить из роутера.
    clear_driver_docs(session, user, dp)
    session.commit()
    return {"ok": True, "docs_status": dp.docs_status, "verified": user.verified}


@router.post("/driver/verify", response_model=DriverProfile)
def submit_driver_verify(body: DriverVerifyIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Водитель отправляет документы на проверку → 'pending' + авто-проверка (OCR прав)."""
    if not body.license_url or not body.car_photo_url:
        raise herr(400, "Нужны фото прав и фото автомобиля", "Права һәм машина фотоһы кәрәк")
    dp = _get_or_create_profile(session, user.id)
    prev_license, prev_car = dp.license_url, dp.car_photo_url
    prev_status, prev_sent_at = dp.docs_status, dp.verify_submitted_at
    dp.license_url = _ensure_owned_doc_url(body.license_url, user, dp)
    dp.car_photo_url = _ensure_owned_doc_url(body.car_photo_url, user, dp)
    if (prev_status == "car_changed" and
            _doc_name_from_url(prev_car).casefold() == _doc_name_from_url(dp.car_photo_url).casefold()):
        raise herr(400, "Машина изменилась. Добавь её новое фото",
                   "Машина үҙгәрҙе. Яңы фотоһын өҫтә")
    dp.docs_status = "pending"
    # Пол подтверждали по ФОТО ПРАВ, а прежнее фото ниже стирается насовсем. Прислали другие
    # права — подтверждение висит на документе, которого больше нет: гасим, модератор сверит
    # заново. Фото не менялось (переотправили ту же пару) — подтверждение остаётся.
    if prev_license and dp.license_url != prev_license:
        dp.gender_verified = False
    same_pending_review = prev_status == "pending" and (
        dp.license_url, dp.car_photo_url
    ) == (prev_license, prev_car)
    if not same_pending_review:
        submitted_at = utcnow()
        if prev_sent_at is not None and submitted_at <= prev_sent_at:
            submitted_at = prev_sent_at + timedelta(microseconds=1)
        dp.verify_submitted_at = submitted_at
        _run_autocheck(session, dp)   # может сменить статус на verified/rejected (если включено)
    session.add(dp)
    # Снимок до commit нужен и для ответа, и для уведомления о той же подаче.
    submitted = dp.model_copy()
    user_id = user.id
    notice = None
    if submitted.docs_status == "pending" and _worth_telling_admin(prev_status, prev_sent_at,
                                                                   prev_license, prev_car, submitted):
        car = " ".join(x for x in [submitted.car_make, submitted.car_model, submitted.car_color,
                                   submitted.car_plate] if x).strip() or "авто не указано"
        details = f"OCR: {submitted.autocheck_result or 'нет'} · score {submitted.autocheck_score:.2f}"
        notice = (
            f"🚗 Проверка водителя\nID: {user_id}\nИмя: {user.name or 'Водитель'}\n"
            f"Телефон: {user.phone}\nАвто: {car}\n{details}\n\n"
            "Одобрить или отклонить можно прямо тут:",
            driver_review_version(user, submitted),
        )
    session.commit()
    _drop_unused_driver_photos(session, submitted, (prev_license, prev_car))
    if submitted.docs_status in ("verified", "rejected"):
        tell_driver_docs_verdict(session, user_id, approved=submitted.docs_status == "verified")
    if notice is not None:
        text, version = notice
        notify_admin_telegram(
            text,
            reply_markup={
                "inline_keyboard": [[
                    {"text": "✅ Одобрить", "callback_data": f"drv:ok:{user_id}:{version}"},
                    {"text": "❌ Отклонить", "callback_data": f"drv:no:{user_id}:{version}"},
                ]]
            },
        )
    return submitted


@router.get("/driver/status")
def driver_status(user: User = Depends(current_user), session: Session = Depends(get_session)):
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == user.id)).first()
    return {
        "docs_status": dp.docs_status if dp and dp.docs_status != "car_changed" else "none",
        "verified": user.verified,
        "car_make": dp.car_make if dp else "",
        "car_model": dp.car_model if dp else "",
        "car_color": dp.car_color if dp else "",
        "car_plate": dp.car_plate if dp else "",
        "seats": dp.seats if dp else 4,
        "license_url": dp.license_url if dp else "",
        "car_photo_url": dp.car_photo_url if dp and dp.docs_status != "car_changed" else "",
        "online": dp.online if dp else False,
        "gender": user.gender or "",   # виден только самому себе; источник — User.gender
        # Подтверждён ли пол модератором. Без этого поля кабинет водителя обещал женщине
        # бейдж и женские заказы сразу после тумблера, хотя и то и другое включает только
        # проверка прав (см. `set_driver_gender`): она ждала заказы, которых не будет.
        "gender_verified": bool(dp.gender_verified) if dp else False,
        "autocheck_result": dp.autocheck_result if dp else "",
        "autocheck_score": dp.autocheck_score if dp else 0.0,
        "autocheck_data": dp.autocheck_data if dp else "",
        # Реквизит для денежных чаевых. Водителю нужен, чтобы видеть, включены ли они
        # у него сейчас: включает он их сам, а до этого экрана не было вовсе.
        "tips_sbp": dp.tips_sbp if dp else "",
    }


# ----------------------------- Публичный профиль водителя -----------------------------
class PublicReviewOut(BaseModel):
    author: str                              # имя автора (без телефона/ПДн)
    stars: int
    text: str
    created_at: datetime


class DriverPublicOut(BaseModel):
    """Публичная витрина водителя (тапом с карточки поездки). БЕЗ ПДн: без телефона.
    Доверие «между своими»: стаж, поездки, средний рейтинг, отзывы прошедшие модерацию, бейдж."""
    id: int
    name: str
    avatar_url: str = ""
    verified: bool = False                   # бейдж «Проверен»
    joined_at: datetime                      # дата регистрации → стаж в Юлдаше
    days_in_service: int = 0                 # стаж в днях (клиент покажет «X лет/мес» на 2 языках)
    trips_count: int = 0                     # число завершённых поездок как водитель
    car: str = ""                            # марка+модель (без госномера — не публично)
    rating: Optional[float] = None           # средний рейтинг (None если оценок нет)
    rating_count: int = 0
    reviews: List[PublicReviewOut] = []      # последние отзывы, прошедшие модерацию


@router.get("/drivers/{driver_id}/public", response_model=DriverPublicOut)
def driver_public(driver_id: int, limit: int = 5, session: Session = Depends(get_session)):
    """Публичные данные водителя + агрегаты + последние модерированные текстовые отзывы.
    Без auth и без ПДн (телефон/точные координаты не отдаём) — открывается тапом с карточки."""
    limit = max(1, min(20, limit))
    u = session.get(User, driver_id)
    if not u:
        raise herr(404, "Пользователь не найден", "Ҡулланыусы табылманы")
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).first()

    # СОСТОЯВШИЕСЯ поездки как водитель: бронь закрыта И поездка уже выехала.
    # Второе условие обязательно (независимая проверка аудита 2026-08-07): эту карточку
    # отдают БЕЗ входа, по ней человек решает, садиться ли в машину. Без планки по времени
    # цикл «опубликовал на 2030 год → забронировал вторым аккаунтом → завершил рейс»
    # рисовал «5 поездок, рейтинг 5.0» тому, кто не проехал ни метра. То же правило —
    # в `services.driver_trips_agg` (лента) и `safety_logic.completed_trips_for` (доверие).
    ride_ids = list(session.exec(select(Ride.id).where(Ride.driver_id == driver_id)).all())
    # Это витрина ВОДИТЕЛЯ, и открыта она без входа. Раньше id в адресе не проверялся ничем:
    # подставив номер обычного пассажира, посторонний получал его имя, фото, дату регистрации,
    # рейтинг и тексты отзывов о нём — и мог перебрать так всю базу по возрастанию id
    # (аудит 2026-08-08). Для приложения «между своими» это ровно то, от чего мы прячем
    # закрытые поездки и точные координаты заявок.
    #
    # Водителем считаем по трём признакам, любого достаточно: роль, кабинет водителя или хоть
    # одна опубликованная поездка. Роль здесь не «слово пользователя о себе» — подделать её
    # можно только СЕБЕ, а закрываем мы перебор ЧУЖИХ профилей. Никто из трёх — 404 тем же
    # текстом, существование аккаунта не раскрываем.
    if u.role != UserRole.driver and dp is None and not ride_ids:
        raise herr(404, "Пользователь не найден", "Ҡулланыусы табылманы")
    trips_done = 0
    if ride_ids:
        trips_done = len(session.exec(
            select(Booking.id)
            .join(Ride, Booking.ride_id == Ride.id)
            .where(Booking.ride_id.in_(ride_ids), Booking.status == BookingStatus.done,
                   Ride.depart_at <= utcnow())
        ).all())

    avg, cnt = user_rating(session, driver_id)

    # Последние текстовые отзывы, прошедшие модерацию (text_published=True), новые сверху.
    #
    # Снятые разбором (`excluded`) не показываем даже если текст когда-то был опубликован
    # (аудит 2026-08-08, волна 146). Щит убирал звёзды из среднего, а слова оставлял: страница
    # водителя показывала «оценок нет» и прямо под этим «этот водитель ворует и хамит» — любому,
    # даже без входа. Разбор признал отзыв клеветой, значит на витрине его быть не должно.
    #
    # Второе условие оставлено намеренно: страховка на случай, если оценку снимут в обход
    # общего щита — тогда текст всё равно не выйдет наружу.
    rows = session.exec(
        select(Rating)
        .where(Rating.ratee_id == driver_id, Rating.text_published == True,  # noqa: E712
               Rating.excluded == False, Rating.text != "")  # noqa: E712
        .order_by(Rating.created_at.desc())
        .limit(limit)
    ).all()
    # Автора отзыва показываем ТОЛЬКО именем-инициалом: «Гульнара А.» вместо «Гульнара
    # Ахметова» (аудит 2026-08-08, волна 146).
    #
    # Страница водителя открыта без входа, а оценка в самом коде объявлена анонимной. При этом
    # опубликованный текст нёс полное имя автора из профиля — и посторонний мог по одной ссылке
    # собрать поимённый список тех, кто с этим водителем ездит. В районе, где все друг друга
    # знают, это готовый ответ на вопрос «с кем она ездит».
    #
    # Полностью прятать не стали: отзыв без человека читается как накрутка, а доверие в Юлдаше
    # и держится на том, что за словами стоит сосед, а не аноним.
    author_ids = {r.rater_id for r in rows}
    authors = {a.id: a for a in session.exec(select(User).where(User.id.in_(author_ids))).all()} if author_ids else {}
    reviews = [
        PublicReviewOut(
            author=short_name((authors.get(r.rater_id).name if authors.get(r.rater_id) else "")),
            stars=r.stars, text=r.text, created_at=r.created_at,
        )
        for r in rows
    ]

    joined = u.created_at
    now = utcnow()
    # created_at и utcnow() оба наивные UTC → вычитание безопасно.
    days = max(0, (now - joined).days) if joined else 0
    car = " ".join(x for x in [dp.car_make, dp.car_model] if x).strip() if dp else ""

    return DriverPublicOut(
        id=u.id, name=(u.name or "Водитель"), avatar_url=u.avatar_url or "",
        verified=u.verified, joined_at=joined, days_in_service=days,
        trips_count=trips_done, car=car,
        rating=(round(avg, 1) if cnt > 0 else None), rating_count=cnt,
        reviews=reviews,
    )


class PendingDriverOut(BaseModel):
    user_id: int
    review_version: str
    name: str
    phone: str
    car: str
    license_url: str
    car_photo_url: str
    autocheck_result: str = ""        # pass / needs_human / reject / error / "" — подсказка админу
    autocheck_score: float = 0.0
    autocheck_data: str = ""          # JSON: распознанные поля + коды причин
    # Что водитель ЗАЯВИЛ о поле ("" / female / male) и подтверждено ли это. Админ и так
    # смотрит фото прав — сверить там же дешевле, чем строить отдельный процесс.
    gender_claimed: str = ""
    gender_verified: bool = False


@router.get("/admin/drivers/pending", response_model=List[PendingDriverOut])
def pending_drivers(user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Водители, ждущие проверки (docs_status=pending) — для модерации админом."""
    pending = session.exec(select(DriverProfile, User).join(User, User.id == DriverProfile.user_id)
                           .where(DriverProfile.docs_status == "pending")).all()
    out: list = []
    for p, u in pending:
        car = " ".join(x for x in [p.car_make, p.car_model, p.car_color, p.car_plate] if x).strip()
        out.append(PendingDriverOut(
            user_id=p.user_id, review_version=driver_review_version(u, p),
            name=u.name or "Водитель", phone=u.phone, car=car,
            license_url=p.license_url, car_photo_url=p.car_photo_url,
            autocheck_result=p.autocheck_result, autocheck_score=p.autocheck_score,
            autocheck_data=p.autocheck_data,
            # Заявленный пол берём у ЧЕЛОВЕКА: он переехал на User (аудит 2026-08-08), а в
            # профиле водителя осталось только подтверждение. Читали бы старое поле — модератор
            # видел бы пустую строку и не понимал, что вообще подтверждает.
            gender_claimed=u.gender or "", gender_verified=p.gender_verified,
        ))
    return out


class ModerateIn(BaseModel):
    approve: bool = True
    review_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # Подтверждение пола по фото прав применяется при одобрении. None сохраняет текущую отметку.
    gender_verified: Optional[bool] = None


@router.post("/admin/drivers/{user_id}/moderate")
def moderate_driver(user_id: int, body: ModerateIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Модерация водителя админом: подтвердить (verified=True) или отклонить.

    Здесь же подтверждается пол: бейдж «женщина за рулём» и фильтр «только женщины» включает
    модератор, сверив с фото прав, а не сам водитель (см. models.DriverProfile.gender_verified).
    """
    target, dp, apply = require_driver_review(session, user_id, body.review_version,
                                               approve=body.approve, gender_verified=body.gender_verified)
    if apply:
        changed = set_driver_docs_verdict(session, target, dp, approved=body.approve)
        if body.approve and body.gender_verified is not None:
            dp.gender_verified = body.gender_verified and (target.gender or "") in ("female", "male")
    result = {
        "user_id": user_id, "verified": target.verified, "docs_status": dp.docs_status,
        "gender_verified": dp.gender_verified,
    }
    if apply:
        moderator = user.id
        session.commit()
        admin_action(moderator, "driver.moderate", target_user=user_id, approve=body.approve,
                     gender_verified=result["gender_verified"])
        if changed:
            tell_driver_docs_verdict(session, user_id, approved=body.approve)
    return result
