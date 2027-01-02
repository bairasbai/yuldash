"""Безопасность: SOS (с SMS доверенным контактам), жалобы (§9 Качество), блокировки."""
from datetime import datetime, timedelta
import hashlib
import json
import re

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select
from typing import List, Literal, Optional

from ..db import get_session
from ..errors import herr
from ..chat_receipts import lock_receipt_pair
from ..config import settings
from ..logs import admin_action, log
from ..middleware import user_over_limit
from ..observability import scrub_exc
from ..models import (
    Block, Booking, BookingStatus, DriverProfile, InstantOrder, InstantOrderStatus, Report, Ride, SosEvent,
    TripShare, TrustedContact, User,
)
from ..safety_logic import have_met
from ..security import current_user, require_telegram_admin
from ..services import (booking_and_ride_for_user, notify_admin_telegram, pick_lang, push_bilingual,
                        sms_lang_of, push_notification, send_text, sms_will_reach)
from ..timeutil import utcnow
from ..taxi_guest import booked_for_guest, guest_order_condition
from ..visibility import booking_contacts_open, cancelled_in_transit
from .. import boarding_vehicle, quality, trip_wake

router = APIRouter(tags=["safety"])

# F12 «Зимний протокол»: авто-проверка «доехал?».
# Если участник не подтвердил «всё в порядке» за это время после пуша — эскалация доверенным контактам.
# Порог живёт в `winter_escalate` — одно число на ручку и на робота (волна 114).
from ..winter_escalate import ESCALATE_AFTER_MIN as WINTER_ESCALATE_AFTER_MIN  # noqa: E402

# Анти-спам SMS: SOS-событие пишем ВСЕГДА (жизнь дороже), но рассылку доверенным контактам
# глушим, если за последний час их уже оповещали > N раз — иначе мэш-кнопка = поток SMS и расходы.
SOS_SMS_PER_HOUR = 6


def _send_sos_sms(phones: list, text: str) -> None:
    """Рассылка SOS-SMS доверенным контактам — в фоне (после ответа), чтобы не держать
    коннект БД и не заставлять паникующего ждать sms.ru по ~10с на контакт."""
    for ph in phones:
        if ph:
            send_text(ph, text)


def _sos_text(session: Session, user_id: int, ru: str, ba: str) -> str:
    """Текст беды на языке того, кто её отправляет (аудит 2026-08-08, волна 121).

    Спокойные сообщения близким давно двуязычные (волна 95), а единственное срочное — «SOS,
    место, машина» — уходило всегда по-русски. Получалось наоборот: про «сел в машину» мама
    читала по-башкирски, а про беду — на чужом языке, и в тот момент, когда разбираться
    некогда.

    Язык берём у того, кто завёл контакт: про язык его мамы мы ничего не знаем, а он знает.
    """
    return pick_lang(sms_lang_of(session, user_id), ru, ba)


class SosIn(BaseModel):
    category: Literal["medical", "breakdown", "other"] = "other"   # закрытый список (было: любая строка в БД/админу)
    booking_id: Optional[int] = None
    order_id: Optional[int] = None      # контекст такси-заказа (B7b-2): админ видит, из какой поездки SOS
    note: str = Field("", max_length=2000)
    # Где человек. Мягкая кнопка «застрял на трассе» слала близким ссылку на карту, а красный
    # SOS — нет: родные получали «нужна срочная помощь» и не знали, куда ехать (аудит 2026-08-06).
    # Необязательны: GPS мог не схватиться — тогда шлём хотя бы сам сигнал.
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lng: Optional[float] = Field(None, ge=-180, le=180)


def _car_of(session: Session, driver_id: "int | None", *, with_plate: bool = True) -> str:
    """Описание машины: «белая Лада Гранта А123БВ102». Пусто, если анкета не заполнена.

    Черта, по которой мы делим данные водителя при SOS (решение 2026-08-06):
    ЧТО ВИДНО СНАРУЖИ МАШИНЫ — можно отдать близким; ЧТО ЗАПИСАНО В АНКЕТЕ (имя, телефон) —
    только дежурному. Госномер висит на машине ровно затем, чтобы посторонний мог её опознать,
    и это первое, что спросит полиция. Имя и телефон родным действовать не помогают.

    `with_plate=False` — без госномера: близким по брони, которую водитель ещё не подтвердил
    (решение Александра 16.10.2026, см. вызов в `sos`).
    """
    if not driver_id:
        return ""
    prof = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).first()
    if not prof:
        return ""
    # Марку раньше теряли: анкета хранит её отдельно от модели, и «Лада» + «Гранта» доходила
    # родным как «белая Гранта». Но часть водителей вписывает марку и в модель — не задваиваем.
    марка = prof.car_make or ""
    модель = prof.car_model or ""
    if марка and модель.lower().startswith(марка.lower()):
        марка = ""
    номер = prof.car_plate if with_plate else ""
    return " ".join(x for x in (prof.car_color, марка, модель, номер) if x).strip()


def _recorded_rideshare_vehicle_label(color: str, make: str, model: str, plate: str) -> str:
    if make and model and model.lower().startswith(make.lower()):
        make = ""
    return " ".join(part for part in (color, make, model, plate) if part).strip()


def _ride_context_line(session: Session, ride: "Ride | None", *, recorded_car: str | None = None) -> str:
    """Строка «с кем и на чём человек уехал» для SOS из попутки — админу в Telegram.

    Отдаётся ТОЛЬКО админу и только в момент сигнала: это тот случай, когда данные второй
    стороны важнее её приватности. В stdout не пишем (§8), в само событие не кладём.
    """
    if ride is None:
        return ""
    driver = session.get(User, ride.driver_id)
    car = _car_of(session, ride.driver_id) if recorded_car is None else recorded_car
    return (f"Попутка: #{ride.id} {ride.from_city or '?'} → {ride.to_city or '?'}\n"
            f"Водитель: {(driver.name if driver else None) or '—'}, тел {(driver.phone if driver else None) or '—'}"
            f"{(', ' + car) if car else ''}\n")


def _order_for_participant(session: Session, order_id: int, user: User) -> InstantOrder:
    """Такси-заказ, если пользователь — его участник (пассажир или назначенный водитель)."""
    order = session.get(InstantOrder, order_id)
    if not order:
        raise herr(404, "Заказ не найден", "Заказ табылманы")
    if user.id != order.passenger_id and (order.driver_id is None or user.id != order.driver_id):
        raise herr(403, "Ты не участник этого заказа", "Һин был заказда ҡатнашмайһың")
    return order


def _active_taxi_for_sos(session: Session, order_id: int, user_id: int) -> InstantOrder | None:
    # Удерживаем назначение до записи сигнала. Если заказ сейчас меняют, пишем SOS без привязки.
    return session.exec(select(InstantOrder).where(
        InstantOrder.id == order_id,
        InstantOrder.driver_id.is_not(None),
        InstantOrder.status.in_((InstantOrderStatus.accepted, InstantOrderStatus.arriving, InstantOrderStatus.onboard)),
        or_(InstantOrder.passenger_id == user_id, InstantOrder.driver_id == user_id),
    ).with_for_update(read=True, skip_locked=True).execution_options(populate_existing=True)).first()


def _taxi_requester_ordered_for_another(session: Session, order_id: int, user_id: int) -> bool:
    # Без блокировки проверяем только роль заказчика. Его GPS не указывает, где искать гостя.
    return session.exec(select(InstantOrder.id).where(
        InstantOrder.id == order_id, InstantOrder.passenger_id == user_id,
        guest_order_condition(),
    )).first() is not None


def _нажал_заказчик(order, нажал_id: int) -> bool:
    """«Для другого» значит ТОЛЬКО когда сигнал подал тот, кто заказывал поездку для мамы/бабушки.

    N2 (независимое ревью). Такси может вызвать себе и сам водитель — у него тоже есть кнопка
    SOS в активном заказе. Поля `for_name`/`for_phone` при этом всё ещё заполнены (это данные
    заказа, а не того, кто сейчас жмёт кнопку). Без этой проверки сигнал бедствия ВОДИТЕЛЯ
    подменялся сигналом «за маму»: его близким уходили чужие имя и телефон пассажирки, а
    место брали с трека машины вместо GPS самого водителя — ровно наоборот тому, что нужно."""
    return bool(order) and order.passenger_id == нажал_id


def _кто_в_беде(order, нажал: User) -> str:
    """Чьё имя уйдёт близким. Обычно — того, кто нажал; в заказе «для другого» — того, кого везут,
    но ТОЛЬКО если нажал сам заказчик (см. `_нажал_заказчик`, N2).

    Сын из Уфы вызывает такси маме в Баймаке — это рабочий сценарий, поле `for_name` для него
    и заведено. Мама звонит: «везут не туда», сын жмёт SOS. Близкие получали «СЫН просит
    срочной помощи», хотя сын дома и в безопасности, а в машине мама (волна 192).
    """
    if _нажал_заказчик(order, нажал.id) and booked_for_guest(order):
        return order.for_name.strip() or "Пассажир"
    return нажал.name or нажал.phone or ""


def _место_беды(order, booking_id, нажал_lat, нажал_lng, *,
                booking=None, ride=None, session=None, за_пассажира=False) -> tuple:
    """Где человек, которому нужна помощь. Возврат: (lat, lng) или (None, None).

    Раньше брали координаты ТОГО ТЕЛЕФОНА, ЧТО НАЖАЛ. Для обычной поездки это правильно —
    человек в машине сам и жмёт. А в заказе «для другого» нажимает тот, кто остался дома:
    близкие получали ссылку на Уфу, пока мама ехала под Баймаком, и ехали за триста
    километров не туда (волна 192).

    Место берём у МАШИНЫ (её позицию сервер знает по живому треку поездки) — но ТОЛЬКО когда
    нажал сам заказчик (N2, независимое ревью): если кнопку нажал ВОДИТЕЛЬ того же заказа,
    место беды — это ОН, и брать нужно его собственный GPS, а не трек машины (это его же
    трек, но подмена рушит саму логику «место беды = где человек, а не где телефон»).

    Нет свежей позиции — не пишем НИЧЕГО: сигнал без места честнее сигнала с чужим местом.

    Попутка (18.10.2026, P2-Б второй проверки безопасности): запасная точка машины — ТОЛЬКО когда
    бронь «в пути» (водитель отметил «Сел»). До посадки машина — не место человека: пассажирка ещё
    дома или на остановке, и сигнал с точкой машины где-то за 30 км увёл бы близких не туда. Точку
    берём по любой живой брони рейса и по правилам этой брони (`location.driver_point_for_booking`:
    блокировки, окно) — водитель мог открыть поездку другого пассажира.
    Для сигнала за пассажира попутки GPS заказчика пропускаем. Без разрешённой точки машины
    сигнал остаётся без координат.
    """
    from ..livepos import livepos_get
    if not за_пассажира and нажал_lat is not None and нажал_lng is not None:
        return (нажал_lat, нажал_lng)
    # Кэш по заказу не различает назначения. После замены водителя его точку использовать нельзя.
    if order is not None and order.reassigns == 0:
        поз = livepos_get("order", order.id)
        if поз:
            return (поз.get("lat"), поз.get("lng"))
    if booking_id is not None and booking is not None and ride is not None and session is not None \
            and booking.status == BookingStatus.onboard:
        from .location import driver_point_for_booking
        поз = driver_point_for_booking(session, booking, ride)
        if поз:
            return (поз.get("lat"), поз.get("lng"))
    return (None, None)


def _телефон_в_беде(order, нажал: User) -> str:
    """Номер того, кому надо звонить, — ТОЛЬКО в заказе «для другого», и ТОЛЬКО когда нажал
    сам заказчик (`_нажал_заказчик`, N2). Нажал водитель — чужой номер его близким не идёт.

    Свой номер близкие знают наизусть, писать его им незачем. А номер мамы, которую везут,
    они видят впервые: его вписал сын при заказе, и без него «свяжитесь скорее» — совет
    без адреса.
    """
    if not _нажал_заказчик(order, нажал.id):
        return ""
    чужой = (getattr(order, "for_phone", "") or "").strip()
    return чужой if чужой and чужой != (нажал.phone or "") else ""


def _текст_сигнала(*, кто: str, время: str, телефон: str, машина: str, место: str,
                   по_русски: bool, за_пассажира: bool = False) -> str:
    """SMS близким. Порядок строк = порядок действий человека, который её читает.

    Прежний текст был написан для системы, а не для человека в панике: «SOS! Имя просит
    срочной помощи (Юлдаш). Свяжитесь скорее. Место: <ссылка> Машина: …» — одним абзацем,
    без времени, без номера («связаться» — с кем?) и без запасного хода. Ночью, спросонья,
    из такого текста не выцепить главное.

    Теперь по строкам, в том порядке, в каком человек действует:
        1. что случилось и когда — понять, свежий ли сигнал (SMS приходят с задержкой);
        2. кому звонить — первое действие;
        3. что делать, если не отвечает, — 112, а не растерянность;
        4. приметы машины — по ним ищут и их называют полиции;
        5. где искать — ссылка последней: она длинная, и глаз об неё спотыкается.

    Машина и номер стоят ДО ссылки намеренно: на кнопочном телефоне ссылка не откроется,
    и человек должен суметь действовать вообще без интернета.
    """
    строки = []
    if по_русски:
        строки.append(f"SOS · Юлдаш, {время}")
        строки.append(f"{кто} просит помощи для пассажира." if за_пассажира else f"{кто}: нужна срочная помощь.")
        кому = "Свяжись с заказчиком." if за_пассажира else "Свяжись скорее."
        строки.append(f"Звони: {телефон}. Не отвечает — 112." if телефон else f"{кому} Не получается — звони 112.")
        if машина:
            строки.append(f"Машина: {машина}")
        if место:
            строки.append(f"Где искать: {место}")
    else:
        строки.append(f"SOS · Юлдаш, {время}")
        строки.append(f"{кто} юлсыға ярҙам һорай." if за_пассажира else f"{кто}: ашығыс ярҙам кәрәк.")
        кому = "Заказ биреүсе менән бәйләнешкә сыҡ." if за_пассажира else "Тиҙерәк бәйләнешкә сыҡ."
        строки.append(f"Шылтырат: {телефон}. Яуап бирмәһә — 112." if телефон else f"{кому} Булмаһа — 112-гә шылтырат.")
        if машина:
            строки.append(f"Машина: {машина}")
        if место:
            строки.append(f"Ҡайҙа эҙләргә: {место}")
    return chr(10).join(строки)


def _sos_intent(body: BaseModel, raw_key: str | None, *, namespace: str = "sos-v1",
                context: dict | None = None) -> tuple[str | None, str | None]:
    # Ошибочный необязательный заголовок не должен блокировать экстренный сигнал.
    if raw_key is None or re.fullmatch(r"[A-Za-z0-9_-]{16,128}", raw_key) is None:
        return None, None
    canonical = json.dumps({**body.model_dump(), **(context or {})}, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False)
    payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    # Повторно использованный ключ с НОВЫМ телом — новый SOS, а не ложный успех прежнего.
    effective = hashlib.sha256(f"{namespace}\0{raw_key}\0{payload_hash}".encode("utf-8")).hexdigest()
    return effective, payload_hash


def _sos_public(event: SosEvent) -> dict:
    return {field: getattr(event, field) for field in (
        "id", "user_id", "booking_id", "order_id", "category", "note", "status", "created_at",
    )}


# Android добавлял тот же GPS отдельным суффиксом. Оставляем введённое описание.
_ANDROID_SOS_LOCATION = re.compile(
    r"(?:^|\s)Координаты: -?\d+\.\d{5}, -?\d+\.\d{5} "
    r"\(https://yandex\.ru/maps/\?pt=[+\-\d.eE]+,[+\-\d.eE]+&z=17\)$"
)


def _sos_replay(event: SosEvent, *, taxi_note: str | None = None) -> dict:
    # Исходные счётчики рассылки не сохраняются: не выдаём их догадку за доставку.
    public = _sos_public(event)
    if taxi_note is not None:
        # В сохранённом событии нет версии назначения. Возвращаем квитанцию и текст самого запроса.
        public.update(booking_id=None, order_id=None, note=taxi_note)
    return {
        **public,
        "hint_ru": "Сигнал уже сохранён в Юлдаш. Доставка сообщений не подтверждена. Позвони 112 и близким, если можешь.",
        "hint_ba": "Сигнал Юлдашта һаҡланған. Хәбәрҙәрҙең барып етеүе раҫланмаған. Мөмкин булһа, 112-гә һәм яҡындарыңа шылтырат.",
    }


def _saved_sos(session: Session, user_id: int, intent_key: str | None) -> SosEvent | None:
    if intent_key is None:
        return None
    return session.exec(select(SosEvent).where(
        SosEvent.user_id == user_id, SosEvent.idempotency_key == intent_key,
    )).first()


# Повтором считаем только СВЕЖЕЕ событие: клиент держит неотправленное намерение не дольше 15 минут
# (`MAX_AGE_MS` в webapp/src/utils/sosIntent.ts) и потом заводит новый ключ. Тот же ключ и то же тело
# через час или через сутки — это уже НОВАЯ беда, а не потерянный ответ на старую: «сигнал уже
# сохранён» в такой момент оставил бы человека без рассылки близким и дежурному (ревью PR190, 23.10.2026).
SOS_RETRY_WINDOW = timedelta(minutes=15)


def _is_retry_of(saved: SosEvent | None, payload_hash: str | None) -> bool:
    return (saved is not None and saved.payload_hash == payload_hash
            and saved.created_at >= utcnow() - SOS_RETRY_WINDOW)


def _hand_over_stale_key(session: Session, saved: SosEvent) -> None:
    """Старое событие (старше окна повтора) отдаёт ключ НОВОМУ событию того же намерения.

    Ключ уникален на человека (`uq_sos_owner_intent`), поэтому освобождаем его у старой строки
    сейчас же, в той же транзакции, где следом вставляется новое событие С ключом. Дальше всё как у
    обычного сигнала: ручной повтор нового — тот же ответ без второй рассылки, а проигравший
    параллельный повтор упирается в уникальный индекс и возвращает свежее событие. Запись нового
    события без ключа (первая версия) оставляла каждый следующий повтор старого ключа без защиты:
    подряд и параллельно выходило по событию и по рассылке на каждый (ревью PR190, 23.10.2026)."""
    saved.idempotency_key = None
    session.add(saved)
    session.flush()         # UPDATE сейчас: вставка нового события с этим ключом идёт следом, до commit


@router.post("/sos")
def sos(body: SosIn, background: BackgroundTasks, user: User = Depends(current_user),
        session: Session = Depends(get_session), idempotency_key: str | None = Header(default=None)):
    intent_key, payload_hash = _sos_intent(body, idempotency_key)
    taxi_note = _ANDROID_SOS_LOCATION.sub("", body.note.strip()).rstrip() if body.order_id is not None else None
    saved = _saved_sos(session, user.id, intent_key)
    if saved is not None:
        if _is_retry_of(saved, payload_hash):
            return _sos_replay(saved, taxi_note=taxi_note)
        if saved.payload_hash == payload_hash:
            # Старое событие того же намерения (старше окна повтора): это новый сигнал, и ключ
            # переходит к нему — у его повторов та же защита, что у любого сигнала.
            _hand_over_stale_key(session, saved)
        else:
            # Повреждённые внутренние метаданные не подтверждают чужое тело: новый сигнал без ключа.
            intent_key = payload_hash = None
    # N5 (независимое ревью). Раньше проверка брони/заказа стояла ДО записи сигнала: чужой
    # или удалённый booking_id/order_id (403/404) означал, что SosEvent вообще не создавался —
    # ни Telegram дежурному, ни SMS близким, эскалатору нечего повторять. Красная кнопка не
    # имеет права отказывать из-за неверной привязки: пишем сигнал ВСЕГДА, а чужой контекст
    # (не свою машину, не чужой маршрут) просто не берём и помечаем в событии.
    booking = ride = order = None
    отклонено: list[str] = []
    неоднозначно = body.booking_id is not None and body.order_id is not None
    if неоднозначно:
        отклонено.append("неоднозначная привязка поездки")
    elif body.booking_id is not None:
        try:
            booking, ride = booking_and_ride_for_user(session, body.booking_id, user)
        except HTTPException:
            отклонено.append(f"бронь #{body.booking_id} не подошла")
    elif body.order_id is not None:
        order = _active_taxi_for_sos(session, body.order_id, user.id)
        if order is None:
            отклонено.append(f"заказ #{body.order_id} не подошёл")
    эфф_booking_id = body.booking_id if ride is not None else None
    # Сколько SOS уже было за последний час (ДО записи нового) — для кепа SMS.
    recent = session.exec(
        select(SosEvent).where(
            SosEvent.user_id == user.id, SosEvent.created_at >= utcnow() - timedelta(hours=1)
        )
    ).all()
    # Место кладём в ТЕКСТ события (как у «застрял»): отдельной колонки под координаты нет,
    # а заводить её ради ссылки — миграция ради ссылки. В stdout координаты НЕ пишем (152-ФЗ).
    за_пассажира = (order is None and booking is not None and booking.traveler_name is not None
                    and booking.passenger_id == user.id)
    такси_за_другого = False
    if order is not None:
        такси_за_другого = _нажал_заказчик(order, user.id) and booked_for_guest(order)
    elif body.order_id is not None and not неоднозначно:
        такси_за_другого = _taxi_requester_ordered_for_another(session, body.order_id, user.id)
    без_gps_отправителя = неоднозначно or за_пассажира or такси_за_другого
    место_lat, место_lng = _место_беды(order, эфф_booking_id, body.lat, body.lng,
                                       booking=booking, ride=ride, session=session,
                                       за_пассажира=без_gps_отправителя)
    car = ""
    if order is not None:
        car = _car_of(session, order.driver_id)
        session.expunge(order)  # После commit не перечитываем назначение для сообщения.
    link = _maps_link(место_lat, место_lng)
    where = f" Место: {link}" if link else ""
    fields = body.model_dump(exclude={"lat", "lng"})
    # Чужая/несуществующая привязка не идёт в событие как своя (не угнать чужую машину/
    # маршрут в SMS), но сам факт попытки остаётся в note — для админа.
    fields["booking_id"] = эфф_booking_id
    fields["order_id"] = order.id if order is not None else None
    note = (fields.get("note") or "").strip()
    if taxi_note is not None and без_gps_отправителя:
        note = taxi_note
    if отклонено:
        note = (note + " [" + "; ".join(отклонено) + "]").strip()
    fields["note"] = note + where
    event = SosEvent(user_id=user.id, idempotency_key=intent_key, payload_hash=payload_hash, **fields)
    session.add(event)
    try:
        session.commit()             # событие и намерение фиксируются вместе ДО любой рассылки.
    except IntegrityError:
        session.rollback()
        saved = _saved_sos(session, user.id, intent_key)
        if _is_retry_of(saved, payload_hash):
            return _sos_replay(saved, taxi_note=taxi_note)  # Параллельный повтор ничего не рассылает.
        raise                       # Другая ошибка БД не означает «сигнал сохранён».
    session.refresh(event)
    # Машина, в которой человек едет. Родные — самые быстрые помощники: они уже за рулём, пока
    # дежурный читает Telegram. «Уехала на попутке в Сибай» действовать не помогает, «белая Лада
    # А123БВ102» — помогает, и это же первое, что спросит полиция (решение 2026-08-06).
    # Имя и телефон водителя сюда НЕ идут: родным они не нужны, это уже данные из анкеты.
    # Госномер — не больше, чем видно в самом приложении (решение Александра 16.10.2026, N13):
    # пассажиру он открыт только после подтверждения брони (`booking_contacts_open`). Иначе SOS
    # был обходным ходом: забронировал чужую поездку, нажал SOS — номер машины пришёл SMS-кой.
    # До подтверждения родным уходят цвет, марка и модель. Водитель жмёт в своей поездке —
    # машина его собственная, номер его родным отдаём всегда. Дежурному — всё (`_ride_context_line`).
    recorded_car = None
    if ride is not None:
        if cancelled_in_transit(booking):
            vehicle = boarding_vehicle.after_cancellation(booking, utcnow())
            recorded_car = _recorded_rideshare_vehicle_label(
                vehicle.get("color", ""), vehicle.get("make", ""), vehicle.get("model", ""), vehicle.get("plate", ""),
            )
            car = recorded_car
        else:
            номер_открыт = ride.driver_id == user.id or booking_contacts_open(booking, ride)
            car = _car_of(session, ride.driver_id, with_plate=номер_открыт)
    # Телефоны доверенных контактов собираем ПОКА сессия открыта, рассылку SMS — в фон (после ответа).
    contacts = session.exec(select(TrustedContact).where(TrustedContact.user_id == user.id)).all()
    phones_all = [c.phone for c in contacts if c.phone]
    notified = 0
    if len(recent) < SOS_SMS_PER_HOUR:
        who = _кто_в_беде(order, user)
        phones = phones_all
        # Скольким SMS РЕАЛЬНО уйдёт, а не скольким мы собирались написать. На проде канал SMS
        # молчит (`sms_provider=mock`), и раньше здесь стояла длина списка контактов: женщина
        # в беде читала «двоим близким отправлено» и ждала маму, которая ничего не получила
        # (волна 184). Правило одно на все ручки — `services.sms_will_reach`.
        notified = sms_will_reach(phones)
        # Ссылка на карту — главное в этом SMS: без неё родные знают, что беда, но не знают куда ехать.
        # Время сигнала — местное (Уфа UTC+5): «21:40» человек сверяет со своими часами.
        местное = (utcnow() + timedelta(hours=settings.local_tz_offset_hours)).strftime("%H:%M")
        звонить = _телефон_в_беде(order, user)
        background.add_task(
            _send_sos_sms, phones,
            _sos_text(
                session, user.id,
                _текст_сигнала(кто=who, время=местное, телефон=звонить,
                               машина=car, место=link, по_русски=True, за_пассажира=за_пассажира),
                _текст_сигнала(кто=who, время=местное, телефон=звонить,
                               машина=car, место=link, по_русски=False, за_пассажира=за_пассажира),
            ),
        )
    else:
        log.info(f"[SOS] user={user.id} SMS подавлены (кеп {SOS_SMS_PER_HOUR}/час), событие записано")
    # Уведомление админу в Telegram — тоже в фон (httpx-вызов не держит коннект БД и не тормозит ответ SOS).
    # Контекст такси-заказа (B7b-2): админу — маршрут и вторая сторона, чтобы среагировать по делу.
    order_line = ""
    if order is not None:
        order_line = (f"Такси-заказ: #{order.id} {order.from_text or '?'} → {order.to_text or '?'}"
                      f" (статус {order.status.value})\n")
    # То же самое для попутки (аудит 2026-08-06). Раньше booking_id только ПРОВЕРЯЛСЯ и
    # выбрасывался: из такси админ узнавал маршрут и вторую сторону, а из попутки — ничего,
    # хотя именно там человек садится в машину к незнакомцу. Первый вопрос спасателя —
    # «с кем и на чём уехали», ответ должен быть в самом сигнале, а не искаться потом руками.
    ride_line = _ride_context_line(session, ride, recorded_car=recorded_car)
    booking_line = "Сигнал от заказчика за пассажира попутки. Перезвони заказчику.\n" if за_пассажира else ""
    background.add_task(
        notify_admin_telegram,
        f"🆘 SOS (Юлдаш) — {(utcnow() + timedelta(hours=settings.local_tz_offset_hours)).strftime('%H:%M')} по Уфе\n"
        f"От: {user.name or '—'}\n"
        + (f"⚠️ В машине НЕ заказчик: {_кто_в_беде(order, user)}"
           f"{(', тел ' + _телефон_в_беде(order, user)) if _телефон_в_беде(order, user) else ''}\n"
           if _кто_в_беде(order, user) != (user.name or user.phone or "") else "")
        + 
        f"Тел: {user.phone or '—'}\n"
        f"{booking_line}"
        f"Категория: {body.category}\n"
        f"{order_line}"
        f"{ride_line}"
        f"Контактов уведомлено (SMS): {notified}"
        f"{' — канал SMS молчит, близким никто не написал' if (notified == 0 and phones_all) else ''}\n"
        f"Детали: {note or '—'}{where}"
    )
    # 🌙 SMS админу вдобавок к Telegram. Раньше весь ночной контур безопасности сводился к
    # ОДНОМУ сообщению в Telegram: админ спит — никто не узнает, что сигнал вообще был
    # (списка SOS не существовало, статус не менялся никогда). Аудит 2026-07-26.
    # Тот же часовой кеп, что и на SMS близким. SMS платные, а сорок нажатий подряд дают
    # сорок сообщений админу — и настоящий сигнал тонет среди них (аудит 2026-08-06).
    # Telegram намеренно НЕ капим: он бесплатный и там нужна полная картина, включая флуд.
    if settings.sos_sms_to_admin and len(recent) < SOS_SMS_PER_HOUR:
        admin_phones = [p.strip() for p in (settings.admin_phones or "").split(",") if p.strip()]
        if admin_phones:
            background.add_task(
                _send_sos_sms, admin_phones,
                f"SOS Юлдаш: {user.name or 'пользователь'}, {body.category}, "
                f"тел {user.phone or '—'}.{where} "
                + ("Сигнал за пассажира. " if за_пассажира else "") + "Открой админку.",
            )
    log.info(f"[SOS] user={user.id} category={body.category} contacts_notified={notified}")
    # Человек обязан знать, дошёл ли сигнал до РОДНЫХ (аудит 2026-08-08, волна 172).
    #
    # Рассылка близким глушится после SOS_SMS_PER_HOUR сигналов за час — правильная защита:
    # заевшая кнопка в кармане иначе даёт поток платных SMS, и настоящий сигнал тонет среди
    # сорока одинаковых. Но ответ ручки был просто событием, без единого слова о рассылке.
    #
    # Значит седьмое нажатие выглядело для человека ровно как первое: «сигнал отправлен».
    # Женщина в беде видит успех и ждёт маму, которая ничего не получила. Молчание в такой
    # момент опаснее самого потолка — потому что вместо «звони сама» человек выбирает ждать.
    #
    # Фоновая отправка в Telegram не подтверждает прочтение дежурным.
    # Подтверждаем только сохранение сигнала: родным SMS не ушло — позвони им сама.
    заглушено = notified == 0 and len(recent) >= SOS_SMS_PER_HOUR
    # Вторая причина того же молчания: канал SMS выключен целиком (на проде он такой и есть).
    # Для человека разницы с потолком нет — родные не получат ничего, — а вот текст нужен свой:
    # «слишком много сигналов» тут было бы неправдой и сбило бы с толку (волна 184).
    канал_молчит = notified == 0 and not заглушено and bool(phones_all)
    подсказка_ru = подсказка_ba = ""
    if канал_молчит:
        подсказка_ru = ("Сигнал сохранён в Юлдаш. Отправка SMS сейчас не работает — "
                        "родным сообщение не уйдёт. Позвони им, если можешь.")
        подсказка_ba = ("Сигнал Юлдашта һаҡланды. SMS ебәреү хәҙер эшләмәй — "
                        "яҡындарыңа хәбәр китмәйәсәк. Мөмкин булһа, үҙең шылтырат.")
    if заглушено:
        подсказка_ru = ("Сигнал сохранён в Юлдаш. Родным SMS сейчас не уходит — "
                        "слишком много сигналов подряд. Позвони им, если можешь.")
        подсказка_ba = ("Сигнал Юлдашта һаҡланды. Яҡындарға SMS хәҙер "
                        "китмәй — сигналдар артыҡ күп. Мөмкин булһа, үҙең шылтырат.")
    return {
        **_sos_public(event),
        "contacts_notified": notified,      # скольким близким SMS реально уйдёт прямо сейчас
        "contacts_total": len(phones_all),  # сколько доверенных вообще заведено
        "sms_suppressed": заглушено,        # рассылка близким заглушена потолком
        "hint_ru": подсказка_ru,
        "hint_ba": подсказка_ba,
    }


# ----------------------------- Админ: лента SOS (аудит 2026-07-26) -----------------------------
class SosHandleIn(BaseModel):
    note: str = Field("", max_length=500)


@router.get("/admin/sos")
def admin_sos_list(status: str = "open", limit: int = 100,
                   user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Лента сигналов SOS: открытые сверху. Раньше её НЕ СУЩЕСТВОВАЛО — сигнал уходил одним
    сообщением в Telegram, поле status не менялось никем и никогда, и если сообщение не
    прочитали (ночь, шумный чат), следа о происшествии не оставалось нигде."""
    q = select(SosEvent).order_by(SosEvent.created_at.desc()).limit(max(1, min(limit, 300)))
    if status in ("open", "handled"):
        q = q.where(SosEvent.status == status)
    rows = session.exec(q).all()
    out = []
    for e in rows:
        u = session.get(User, e.user_id)
        route = ""
        if e.order_id:
            o = session.get(InstantOrder, e.order_id)
            if o:
                route = f"{o.from_text or '?'} → {o.to_text or '?'}"
        elif e.booking_id:
            b = session.get(Booking, e.booking_id)
            r = session.get(Ride, b.ride_id) if b else None
            if r:
                route = f"{r.from_city} → {r.to_city}"
        out.append({
            "id": e.id, "status": e.status, "category": e.category, "note": e.note,
            "created_at": e.created_at, "handled_at": e.handled_at, "handled_note": e.handled_note,
            "user_id": e.user_id,
            "user_name": (u.name if u else "") or "—",
            "user_phone": (u.phone if u else "") or "—",   # админу телефон нужен, чтобы позвонить
            "booking_id": e.booking_id, "order_id": e.order_id, "route": route,
        })
    return out


#: Двойное нажатие красной кнопки (или повтор после обрыва связи) пишет ДВА независимых
#: события — и это правильно (жизнь дороже дедупа на входе). Но без склейки на выходе
#: дежурный принимает первое, а второе час шлёт ему «SOS НЕ ПРИНЯТ» — ложная тревога по
#: уже разобранному случаю (N4, независимое ревью). Окно — то же, что у winter-эскалации:
#: «событие того же человека рядом по времени» = тот же случай, пока не доказано обратное.
#: Назад (к более СТАРЫМ открытым сигналам) можно смотреть на все 15 минут — ровно это и есть
#: окно эскалации (`sos_escalate.py`), и дубль двойного нажатия обычно лежит именно тут.
SOS_DUPLICATE_WINDOW_BACK_MIN = 15
#: Вперёд (к сигналам, пришедшим ПОСЛЕ принятого) — всего 3 минуты (Б3, повторное ревью).
#: Было 15 в обе стороны без учёта категории/вида — и «Принял» по мягкому «застрял» успевал
#: закрыть НАСТОЯЩИЙ красный SOS, который пришёл следом: дежурный видел «закрыт вместе с #…»,
#: а страховочный повтор эскалации для него выключался. 3 минуты — это ещё «та же рука ещё раз
#: жмёт кнопку», а не «через 10 минут что-то другое случилось».
SOS_DUPLICATE_WINDOW_FORWARD_MIN = 3


def _dup_kind(note: str) -> str:
    """«Вид» сигнала для склейки дублей (Б3): зимняя тревога / «застрял на трассе» / обычный
    SOS — три РАЗНЫХ повода, и закрывать их друг другом нельзя, даже если категория совпала
    случайно (у «застрял» она тоже "breakdown", как и у обычного SOS с той же категорией)."""
    n = note or ""
    if n.startswith("Зимний протокол ("):
        return "winter"
    if n.startswith("Застрял на трассе"):
        return "stuck"
    return "sos"


@router.post("/admin/sos/{event_id}/handle")
def admin_sos_handle(event_id: int, body: SosHandleIn | None = None,
                     user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """«Принял» — сигнал взят в работу: кто, когда, что сделал. Без этой отметки нельзя было
    отличить разобранный SOS от потерянного, и авто-эскалация была невозможна.

    Заодно закрывает НАСТОЯЩИЕ дубли того же человека (N4, уточнено в Б3): та же категория,
    тот же вид сигнала (`_dup_kind`), и только в коротком окне — иначе двойное нажатие или
    повтор после обрыва связи создают отдельные события, и без склейки дежурный, уже принявший
    один сигнал, ещё час получает «SOS НЕ ПРИНЯТ» по второму — тому же самому случаю."""
    e = session.get(SosEvent, event_id)
    if not e:
        raise herr(404, "Событие не найдено", "Ваҡиға табылманы")
    if e.status == "handled":
        return {"ok": True, "already": True, "status": e.status}
    note = ((body.note if body else "") or "").strip()[:500]
    e.status = "handled"
    e.handled_at = utcnow()
    e.handled_by = user.id
    e.handled_note = note
    session.add(e)
    dup_ids: list[int] = []
    e_kind = _dup_kind(e.note)
    candidates = session.exec(select(SosEvent).where(
        SosEvent.user_id == e.user_id,
        SosEvent.id != e.id,
        SosEvent.status == "open",
        SosEvent.category == e.category,
        SosEvent.created_at >= e.created_at - timedelta(minutes=SOS_DUPLICATE_WINDOW_BACK_MIN),
        SosEvent.created_at <= e.created_at + timedelta(minutes=SOS_DUPLICATE_WINDOW_FORWARD_MIN),
    )).all()
    for d in candidates:
        if _dup_kind(d.note) != e_kind:
            continue   # тот же человек, та же категория, но другой ПОВОД — не дубль
        d.status = "handled"
        d.handled_at = e.handled_at
        d.handled_by = user.id
        d.handled_note = (note + f" (закрыт вместе с #{e.id})").strip()
        session.add(d)
        dup_ids.append(d.id)
    session.commit()
    admin_action(user.id, "sos.handle", event_id=event_id, target_user=e.user_id,
                closed_duplicates=len(dup_ids) or None)
    return {"ok": True, "status": e.status, "handled_at": e.handled_at, "closed_with": dup_ids}


class CallbackIn(BaseModel):
    note: str = Field("", max_length=500)


@router.post("/callback")
def request_callback(body: CallbackIn, user: User = Depends(current_user)):
    """Запрос «перезвоните мне» (помощь пожилым/без интернета). Уведомляет админа в Telegram
    с телефоном пользователя, чтобы реально перезвонили. Запись не храним — это поддержка."""
    delivered = notify_admin_telegram(
        f"📞 Запрос звонка (Юлдаш)\n"
        f"От: {user.name or '—'}\n"
        f"Тел: {user.phone}\n"
        f"Сообщение: {body.note or '—'}"
    )
    if not delivered:
        raise herr(
            503,
            "Не удалось отправить просьбу. Повтори позже или напиши в поддержку.",
            "Үтенесте ебәреп булманы. Һуңыраҡ ҡабатла йәки ярҙамға яҙ.",
        )
    return {"ok": True}


ReportCategory = Literal[
    "rude", "kicked_out", "dangerous_driving", "price_fraud", "dirty_car",
    "late", "safety_threat", "no_show", "damage", "unpaid", "other",
]


# Потолок НОВЫХ жалоб на человека в час. Дедуп (`_dedup_report`) держит «один автор — одна
# жалоба по одному поводу», но повод включает ЦЕЛЬ: меняя target_user_id, один вошедший
# создаёт сколько угодно разных жалоб, а тяжёлая категория на каждой дёргает Telegram
# Александра (`quality.escalate_severe`). Ровно та причина, по которой /callback и /donate
# живут в строгом бюджете лимитера, — а /reports в него не попал (аудит 2026-08-08).
# Живой человек жалуется по итогу поездки, то есть единицы раз в день.
MAX_REPORTS_PER_HOUR = 10


class ReportIn(BaseModel):
    # target_user_id опционален при привязке к поездке (вторая сторона вычисляется сервером).
    target_user_id: Optional[int] = None
    reason: str = Field("", max_length=1000)   # свободные детали (анти-раздувание таблицы)
    category: ReportCategory = "other"         # закрытый перечень §9 (default — совместимость)
    order_id: Optional[int] = None             # привязка к быстрому заказу
    booking_id: Optional[int] = None           # привязка к брони попутки
    # Привязка к доставке (волна 191). Поля не было вовсе: курьер, которому не заплатили,
    # физически не мог указать, о какой доставке речь, — жалоба уходила без привязки,
    # а разбор такую не обрабатывает. У такси и попутки привязка есть с самого начала.
    parcel_id: Optional[int] = None            # привязка к доставке курьера


class ReportCreatedOut(BaseModel):
    """Ответ автору жалобы — БЕЗ reporter_id в теле (анонимность: наружу автора не отдаём,
    даже самому себе не нужен — он и так знает)."""
    id: int
    category: str
    status: str
    created_at: datetime


class ReportOut(BaseModel):
    id: int
    reporter_name: str        # видит ТОЛЬКО админ (эта ручка admin-only)
    target_name: str
    target_phone: str
    reason: str
    created_at: datetime
    # Волна 2 §9 (старые поля выше не убираем — совместимость со старым админ-экраном).
    category: str = "other"
    status: str = "new"
    resolution: Optional[str] = None
    order_id: Optional[int] = None
    booking_id: Optional[int] = None
    parcel_id: Optional[int] = None   # C2: спор по доставке (category=parcel_dispute)
    target_user_id: Optional[int] = None


def _guard_single_link(body: ReportIn) -> None:
    """Ровно ОДНА привязка к поездке/заказу/доставке — не несколько сразу (N7, независимое
    ревью).

    `ReportIn` принимает `order_id`, `booking_id` и `parcel_id` одновременно, и раньше все три
    сохранялись в саму жалобу. Но четыре функции, которые их потом читают (вторая сторона,
    «не заплатил», дедуп, «была ли встреча»), разбирают привязки в РАЗНОМ порядке и проверяют
    участие только для ПЕРВОЙ попавшейся — вторая и третья остаются непроверенными и потом
    используются побочками разбора (списание/возврат комиссии, страйк пассажиру) там, где
    стороны никогда не пересекались. Как у `TripShare` — ровно один из трёх, иначе понятный
    отказ сразу, а не тихая порча чужих данных позже."""
    links = [x for x in (body.order_id, body.booking_id, body.parcel_id) if x is not None]
    if len(links) > 1:
        raise herr(400, "Жалоба может ссылаться только на ОДНУ поездку, заказ или доставку — не на несколько сразу",
                   "Ялыу тик БЕР сәфәргә, заказҡа йәки илтеүгә генә һылтана ала — бер нисәүһенә түгел")


def _report_counterparty(session: Session, user: User, body: ReportIn) -> int:
    """Вторая сторона поездки/заказа. Проверяем: reporter — участник, цель — второй участник.
    Без привязки — прежнее поведение (target_user_id обязателен)."""
    if body.order_id is not None:
        order = session.get(InstantOrder, body.order_id)
        if not order:
            raise herr(404, "Заказ не найден", "Заказ табылманы")
        if user.id == order.passenger_id:
            other = order.driver_id
        elif order.driver_id is not None and user.id == order.driver_id:
            other = order.passenger_id
        else:
            raise herr(403, "Ты не участник этого заказа", "Һин был заказда ҡатнашмайһың")
        if other is None:
            raise herr(409, "У заказа нет второй стороны", "Заказдың икенсе яғы юҡ")
        return other
    if body.parcel_id is not None:
        # Вторая сторона доставки (волна 191). Получатель посылки аккаунта не имеет —
        # он человек отправителя, и отвечает за расчёт именно отправитель: это он заказал
        # «купи и привези» и это ему курьер вернёт покупку, если дело дойдёт до разбора.
        from ..models import ParcelDelivery
        p = session.get(ParcelDelivery, body.parcel_id)
        if not p:
            raise herr(404, "Доставка не найдена", "Илтеү табылманы")
        if p.courier_id is not None and user.id == p.courier_id:
            return p.sender_id
        if user.id == p.sender_id:
            if p.courier_id is None:
                raise herr(409, "У доставки ещё нет курьера", "Илтеүҙең әле курьеры юҡ")
            return p.courier_id
        raise herr(403, "Ты не участник этой доставки", "Һин был илтеүҙә ҡатнашмайһың")
    if body.booking_id is not None:
        b = session.get(Booking, body.booking_id)
        ride = session.get(Ride, b.ride_id) if b else None
        if not b or not ride:
            raise herr(404, "Бронь не найдена", "Бронь табылманы")
        if user.id == b.passenger_id:
            return ride.driver_id
        if user.id == ride.driver_id:
            return b.passenger_id
        raise herr(403, "Ты не участник этой поездки", "Һин был сәфәрҙә ҡатнашмайһың")
    if body.target_user_id is None:
        raise herr(400, "Укажи, на кого жалоба, или поездку", "Ялыу кемгә икәнен йәки сәфәрҙе күрһәт")
    return body.target_user_id


@router.get("/admin/reports", response_model=List[ReportOut])
def admin_reports(status: Optional[str] = None, category: Optional[str] = None,
                  user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Жалобы для разбора админом (кто на кого, категория, статус). Автора жалобы видит
    ТОЛЬКО эта admin-ручка. Фильтры: ?status=new|reviewing|resolved|rejected, ?category=…"""
    q = select(Report)
    if status:
        q = q.where(Report.status == status)
    if category:
        q = q.where(Report.category == category)
    reports = session.exec(q.order_by(Report.id.desc()).limit(200)).all()
    if not reports:
        return []
    ids: set = set()
    for r in reports:
        ids.add(r.reporter_id)
        if r.target_user_id is not None:      # обвиняемый мог удалить аккаунт (обезличено)
            ids.add(r.target_user_id)
    users = {u.id: u for u in session.exec(select(User).where(User.id.in_(ids))).all()}
    out: list = []
    for r in reports:
        rep = users.get(r.reporter_id)
        tgt = users.get(r.target_user_id)
        out.append(ReportOut(
            id=r.id,
            reporter_name=(rep.name if rep and rep.name else "—"),
            target_name=(tgt.name if tgt and tgt.name else "—"),
            target_phone=(tgt.phone if tgt else ""),
            reason=r.reason, created_at=r.created_at,
            category=r.category, status=r.status, resolution=r.resolution,
            order_id=r.order_id, booking_id=r.booking_id,
            parcel_id=getattr(r, "parcel_id", None), target_user_id=r.target_user_id,
        ))
    return out


def _guard_unpaid_report(session: Session, user: User, body: ReportIn) -> Optional[Report]:
    """B8-7 «Пассажир не заплатил» одним тапом. Правила для category=unpaid с привязкой:
    жалуется ТОЛЬКО водитель, поездка ЗАВЕРШЕНА (done), одна жалоба на заказ/бронь (дедуп —
    повтор возвращает существующую). Возврат: существующая жалоба (дедуп) или None (создаём)."""
    if body.category != "unpaid" or (body.order_id is None and body.booking_id is None
                                     and body.parcel_id is None):
        return None
    if body.parcel_id is not None and body.order_id is None and body.booking_id is None:
        # Третья дверь у того же правила (волна 191). У водителя такси кнопка «пассажир
        # не заплатил» есть с самого начала, у водителя попутки тоже, а у курьера её не было —
        # при том что рискует он больше всех: в «купи и привези» он оставляет в магазине СВОИ
        # деньги. Жалоба с привязкой к доставке создавалась (общий путь её пропускал), но
        # правилами не обрастала и разбором не обрабатывалась: комиссию с курьера не снимали,
        # в заработке доставка оставалась, а сама она числилась «получатель рассчитался».
        from ..models import ParcelDelivery
        parcel = session.get(ParcelDelivery, body.parcel_id)
        if parcel is None:
            raise herr(404, "Доставка не найдена", "Илтеү табылманы")
        if parcel.courier_id != user.id:
            raise herr(403, "«Не заплатили» отмечает курьер доставки",
                       "«Түләмәнеләр» тип илтеү курьеры билдәләй")
        if parcel.status != "delivered":
            raise herr(409, "Отметить можно только вручённую доставку",
                       "Тик тапшырылған илтеүҙе билдәләп була")
        dup = session.exec(select(Report).where(
            Report.parcel_id == body.parcel_id, Report.category == "unpaid",
        )).first()
        if dup:
            return dup
        return None
    if body.order_id is not None:
        order = session.get(InstantOrder, body.order_id)   # существование проверено в _report_counterparty
        if order.driver_id != user.id:
            raise herr(403, "«Не заплатил» отмечает водитель поездки", "«Түләмәне» тип сәфәр водителе билдәләй")
        if order.status.value != "done":
            raise herr(409, "Отметить можно только завершённую поездку", "Тик тамамланған сәфәрҙе билдәләп була")
        dup = session.exec(select(Report).where(
            Report.order_id == body.order_id, Report.category == "unpaid",
        )).first()
        if dup:
            return dup
        order.unpaid_reported = True   # пометка на заказе (для истории/админа)
        session.add(order)
    else:
        b = session.get(Booking, body.booking_id)
        ride = session.get(Ride, b.ride_id)
        if ride.driver_id != user.id:
            raise herr(403, "«Не заплатил» отмечает водитель поездки", "«Түләмәне» тип сәфәр водителе билдәләй")
        if (b.status.value if hasattr(b.status, "value") else b.status) != "done":
            raise herr(409, "Отметить можно только завершённую поездку", "Тик тамамланған сәфәрҙе билдәләп була")
        dup = session.exec(select(Report).where(
            Report.booking_id == body.booking_id, Report.category == "unpaid",
        )).first()
        if dup:
            return dup
        b.unpaid_reported = True
        session.add(b)
    return None



def _dedup_report(session: Session, user: User, body: ReportIn, target_id: int) -> Optional[Report]:
    """Одна жалоба от одного человека на одного человека по одному поводу.

    Зачем. Три resolved-жалобы за месяц автоматически ставят такси на паузу
    (`quality.apply_ladder_after_resolve`), а считаются СТРОКИ, без учёта того, кто их подал.
    Значит один человек, нажав «Пожаловаться» три раза, собирал всю лестницу в одиночку —
    и не обязательно со зла: на слабой связи люди жмут повторно, потому что «ничего
    не произошло» (аудит 2026-08-06).

    Повод — это (автор, цель, категория) плюс конкретная поездка, если она указана. По РАЗНЫМ
    поездкам и по разным категориям пожаловаться по-прежнему можно: это разные события.
    Без привязки к поездке ограничиваемся сутками — иначе человек не сможет пожаловаться
    на соседа второй раз спустя месяц.

    Повтор не отвергаем ошибкой, а возвращаем уже созданную жалобу: для человека это выглядит
    как «сработало», и он не жмёт снова. Тот же приём уже применён к «не заплатил» (B8-7)."""
    conds = [
        Report.reporter_id == user.id,
        Report.target_user_id == target_id,
        Report.category == body.category,
    ]
    if body.order_id is not None:
        conds.append(Report.order_id == body.order_id)
    elif body.booking_id is not None:
        conds.append(Report.booking_id == body.booking_id)
    elif body.parcel_id is not None:
        # N6 (независимое ревью): без этой ветки доставка проваливалась в «без привязки,
        # окно суток» — курьер, которому не заплатили по ДВУМ разным посылкам одного
        # отправителя в один день, получал за вторую жалобу идемпотентный возврат ПЕРВОЙ:
        # комиссия за вторую посылку оставалась списанной, а «получатель рассчитался» —
        # не снималось. Вопреки собственному докстрингу функции («по разным поездкам можно»).
        conds.append(Report.parcel_id == body.parcel_id)
    else:
        conds.append(Report.created_at >= utcnow() - timedelta(days=1))
    return session.exec(select(Report).where(*conds).order_by(Report.id.desc())).first()


def _maybe_ask_for_salon_photo(session: Session, report: Report) -> None:
    """Жалоба «грязная машина» → требование фото за сутки. Иначе разбирать нечего.

    Требуем ТОЛЬКО по жалобе, привязанной к реально состоявшейся поездке или доставке —
    ровно как авто-пауза по тяжёлым категориям (волна 158). Без этого условия любой вошедший
    одним запросом заставлял бы незнакомого водителя фотографировать машину, а через сутки
    молчания получал бы ему подтверждённую жалобу. Проверка «стороны действительно ехали
    вместе» здесь не формальность, а единственное, что отделяет разбор от травли.

    Ошибки глотаем: жалоба уже принята, и падение побочного действия не должно её потерять.
    """
    if report.category != "dirty_car" or report.target_user_id is None:
        return
    try:
        from .. import carphoto as cp
        from ..safety_logic import trip_really_happened
        if not trip_really_happened(session, booking_id=report.booking_id,
                                    order_id=report.order_id, parcel_id=report.parcel_id):
            return
        mode = cp.COURIER if report.parcel_id else cp.TAXI
        cp.open_complaint(session, report, mode)
    except Exception as e:  # noqa: BLE001 — жалоба важнее нашего требования
        # Текст исключения — через scrub_exc (§8/152-ФЗ): carphoto читает Booking/Order/User,
        # и сырой текст SQLAlchemy-ошибки может нести телефон человека (та же беда, что
        # middleware.py уже лечит для общего обработчика — здесь исключение ловится раньше).
        log.warning(f"[carphoto] требование по жалобе {report.id}: {type(e).__name__}: {scrub_exc(e)}")


@router.post("/reports", response_model=ReportCreatedOut)
def create_report(body: ReportIn,
                  user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Пожаловаться (§9). Категория из перечня + опциональная привязка к поездке/заказу
    (тогда цель = вторая сторона, участие проверяется). Анонимно: цель получает пуш с
    категорией БЕЗ автора; тяжёлая категория → мгновенно админу + пауза такси до разбора.
    B8-7: category=unpaid с привязкой — кнопка «Пассажир не заплатил» (только водитель,
    только done, дедуп на заказ/бронь; страйк пассажиру через механику B3/B5)."""
    _guard_single_link(body)
    target_id = _report_counterparty(session, user, body)
    if body.target_user_id is not None and body.target_user_id != target_id:
        raise herr(400, "Цель жалобы не совпадает со второй стороной поездки", "Ялыу кемгә тигәне сәфәрҙең икенсе яғы менән тап килмәй")
    if target_id == user.id:
        raise herr(400, "Нельзя пожаловаться на себя", "Үҙеңә ялыу яҙып булмай")
    if not session.get(User, target_id):
        raise herr(404, "Пользователь не найден", "Ҡулланыусы табылманы")
    dup = _guard_unpaid_report(session, user, body)
    if dup is None:
        # Общий дедуп: один автор — одна жалоба по одному поводу (см. _dedup_report).
        dup = _dedup_report(session, user, body, target_id)
    if dup is not None:   # повторный тап идемпотентен: возвращаем уже созданную жалобу
        return ReportCreatedOut(id=dup.id, category=dup.category,
                                status=dup.status, created_at=dup.created_at)
    # Потолок считаем ЗДЕСЬ, а не в начале: повторный тап по той же жалобе выше вернулся
    # идемпотентно и бюджет не потратил. Ограничиваем только создание НОВОЙ жалобы.
    if user_over_limit("report_create", user.id, MAX_REPORTS_PER_HOUR, window_sec=3600):
        raise herr(429, "Слишком много жалоб подряд. Подожди немного.",
                   "Артыҡ күп зар. Бер аҙ көт.")
    report = Report(
        reporter_id=user.id, target_user_id=target_id, reason=body.reason,
        category=body.category, order_id=body.order_id, booking_id=body.booking_id,
        parcel_id=body.parcel_id,          # привязка к доставке (волна 191)
    )
    session.add(report)
    session.commit()
    session.refresh(report)
    # ⛔ Тяжёлая — железно и сразу: пауза такси цели до разбора + Telegram админу (синхронно
    # ставим паузу, уведомления — как есть; notify внутри не роняет запрос).
    quality.escalate_severe(session, report, user)
    # 🧼 «Грязная машина» разбирается не словами, а фотографией: водителю уходит требование
    # прислать снимок салона за сутки. Прислал чистое — жалоба закрыта без последствий; не
    # прислал или грязно — обычная лестница. Работу требование не ограничивает (решение 30.08).
    _maybe_ask_for_salon_photo(session, report)
    # Пуш цели — анонимный (категория БЕЗ автора). send_push без Firebase — мгновенный no-op.
    quality.notify_target_new_report(session, report)
    return ReportCreatedOut(id=report.id, category=report.category,
                            status=report.status, created_at=report.created_at)


class ResolveIn(BaseModel):
    resolution: str = Field("", max_length=1000)
    # Тяжёлая жалоба держит паузу «до разбора»: resolve решает — снять или оставить
    # (оставить = перевести в честную таймерную паузу quality_pause_hours).
    keep_pause: bool = False


@router.post("/admin/reports/{report_id}/resolve", response_model=ReportOut)
def admin_resolve_report(report_id: int, body: ResolveIn,
                         user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Разбор жалобы человеком: подтверждена (resolved). Дальше лестница §9: ≥N resolved за
    окно → авто-пауза такси цели. Тяжёлая: keep_pause=False снимает паузу разбора,
    True — оставляет (таймерная пауза quality_pause_hours)."""
    # N8 (независимое ревью): блокируем строку ДО проверки статуса — на PostgreSQL второй
    # одновременный клик дождётся commit первого и увидит уже terminal-статус, а не повторит
    # побочки (повторный пуш, повторная пауза, повторный возврат комиссии). На SQLite
    # `with_for_update` — no-op, но последовательную идемпотентность это не портит.
    r = session.exec(select(Report).where(Report.id == report_id).with_for_update()).first()
    if not r:
        raise herr(404, "Жалоба не найдена", "Ялыу табылманы")
    if r.status in ("resolved", "rejected"):
        # Повторное «подтвердить/отклонить» — идемпотентно: решение уже принято, побочки
        # (пуши, паузы, списания/возвраты комиссии) не повторяем. Сменить resolved↔rejected
        # эта ручка больше не умеет — это отдельное осознанное действие, не повторный клик.
        return _admin_report_out(session, r)
    r.status = "resolved"
    r.resolution = body.resolution or r.resolution
    r.resolved_at = utcnow()
    session.add(r)
    session.commit()
    session.refresh(r)
    # След в журнале пишем СРАЗУ после решения, до побочных эффектов (списание комиссии,
    # паузы, письма). Так запись точно останется, даже если побочка упадёт, — и сторож
    # «каждое админское действие оставляет след» видит её рядом с ручкой (волна 191).
    admin_action(user.id, "report.resolve", report_id=report_id,
                 target_user=r.target_user_id, category=r.category)
    # 🔴 Лестница: накопленные resolved-жалобы за окно → авто-пауза (+пуш).
    #
    # Было (круг 1): лестница стояла ПОСЛЕ блока «оставить» ниже. На третьей подтверждённой
    # жалобе за 30 дней (`quality_pause_reports`) она сама зовёт `pause_taxi(72ч,
    # reason="reports")` своим, чуть более поздним `now` — `pause_taxi` видел это как «нужно
    # удлинить» и заодно переписывал причину на "reports". Курьерская дверь
    # (`under_severe_review`) смотрит только на reason=="review" — дверь открывалась в ТОМ ЖЕ
    # запросе, где админ её только что закрыл.
    #
    # Было (круг 2, Б2 повторного ревью): звать лестницу раньше + восстанавливать "review" в
    # блоке «оставить» помогало только когда лестницу толкает ЭТА ЖЕ (тяжёлая) жалоба. Лестница
    # считает ЛЮБЫЕ resolved-жалобы за окно — она может перевести reason на "reports" и в
    # СОВСЕМ ДРУГОМ, не тяжёлом запросе, если прежняя (уже укороченная до 72ч) review-пауза
    # давно стоит, а лестничные «+72ч от сейчас» успели её перегнать. Блок «оставить» в такой
    # запрос даже не заходит (категория не тяжёлая) — reason так и оставался "reports".
    #
    # Правка: reason="review" — залог того, что ТЕКУЩАЯ тяжёлая жалоба ещё разбирается или
    # только что подтверждена с «оставить». Лестница не должна его трогать НИКОГДА, независимо
    # от того, какую жалобу она считает и в каком запросе сработала — запоминаем reason ДО её
    # вызова и, если был "review", возвращаем обратно после: более строгая причина не слабее от
    # постороннего порога «3 жалобы за 30 дней».
    #
    # Было (круг 3, найдено ревью 12.10): лестница стояла ЗДЕСЬ, до блока «тяжёлая жалоба»
    # ниже. Подтверждение третьей тяжёлой жалобы обычной кнопкой (keep_pause=false) звало
    # maybe_release_review_pause ПОСЛЕ лестницы — и та стирала свежую 72-часовую паузу:
    # водитель получал «пауза 72 ч», а следом «Такси снова доступно». Лестница снова в конце
    # разбора, как до обхода, — после снятия паузы разбора; защита reason="review" осталась.
    if r.category in quality.SEVERE_CATEGORIES and r.target_user_id is not None:
        if body.keep_pause:
            # «Оставить»: подтверждённая тяжёлая жалоба не должна ОСЛАБИТЬ наказание (N1,
            # независимое ревью). Старый код звал unpause_taxi() + pause_taxi(72ч,
            # reason="reports") — тройная дыра:
            #   1) курьерская дверь (`quality.under_severe_review`) смотрит ТОЛЬКО на
            #      reason=="review" — смена причины на "reports" открывала платную доставку
            #      в ту же минуту, хотя опасное вождение только что подтвердили;
            #   2) unpause_taxi() стирает ЛЮБУЮ паузу безусловно — вторая, ещё не разобранная
            #      тяжёлая жалоба или более длинная ручная пауза админа слетали к 72 часам;
            #   3) unpause_taxi() сам шлёт «Такси снова доступно — пауза снята», хотя она
            #      остаётся — водитель читает «можно работать» и упирается в 403.
            # Правка: причину не меняем (reason="review" защищён от лестницы ниже), трогаем
            # только СВОЮ "review"-паузу, и только если других нерешённых тяжёлых жалоб на цель
            # нет. Ручную ПОСТОРОННЮЮ паузу админа (reason="admin") не трогаем — это не наша
            # дверь.
            prof = session.exec(select(DriverProfile).where(
                DriverProfile.user_id == r.target_user_id)).first()
            other_open_severe = session.exec(select(Report.id).where(
                Report.target_user_id == r.target_user_id,
                Report.id != r.id,
                Report.status.in_(["new", "reviewing"]),
                Report.category.in_(quality.SEVERE_CATEGORIES),
            )).first()
            if (prof is not None and other_open_severe is None
                    and prof.taxi_pause_reason == quality.PAUSE_REASON_REVIEW):
                short_until = utcnow() + timedelta(hours=quality.settings.quality_pause_hours)
                if prof.taxi_paused_until is None or prof.taxi_paused_until > short_until:
                    prof.taxi_paused_until = short_until
                    session.add(prof)
                    session.commit()
                    h = quality.settings.quality_pause_hours
                    push_notification(
                        session, r.target_user_id, "safety",
                        "Такси на паузе", "Такси паузала",
                        f"Жалоба подтверждена. Такси на паузе ещё {h} ч. "
                        "Попутка работает как обычно 💚",
                        f"Ялыу раҫланды. Такси тағы {h} сәғәт паузала. "
                        "Юлдаш ғәҙәттәгесә эшләй 💚",
                        ref_kind="debt", ref_id=r.target_user_id,
                    )
            # Иначе: пауза не наша (admin) или есть ещё одна открытая тяжёлая жалоба —
            # «оставить» и значит ничего не трогать.
        else:
            quality.maybe_release_review_pause(session, r.target_user_id)
    # 💸 «Пассажир не заплатил» подтверждена → снимаем с водителя комиссию за ЭТУ поездку.
    # Раньше жалоба ставила только пометку на заказе, а долг оставался: водителя кинули на
    # 300 ₽, и он ещё должен нам 24 ₽ сверху (аудит 2026-07-26). Одна такая история в
    # райцентре расходится по всей деревне и ломает доверие «между своими».
    if r.category == "unpaid" and r.order_id:
        from .. import debt as debt_mod
        try:
            исход = debt_mod.void_debt_for_order(session, r.order_id)
            if исход:
                session.commit()
                order = session.get(InstantOrder, r.order_id)
                if order and order.driver_id:
                    # Текст зависит от того, успел ли человек перевести деньги. «Списали»
                    # тому, кто уже заплатил, — неправда, из-за которой волна 215 и была.
                    if исход == "refunded":
                        push_notification(
                            session, order.driver_id, "money",
                            "Комиссия за поездку возвращена", "Сәфәр комиссияһы ҡайтарылды",
                            "Жалоба «пассажир не заплатил» подтверждена. Комиссию за эту "
                            "поездку ты уже перевёл — вернули её в кошелёк.",
                            "«Пассажир түләмәне» ялыуы раҫланды. Был сәфәр өсөн комиссияны "
                            "һин күсергәйнең — кошелекка ҡайтарҙыҡ.",
                            ref_kind="debt", ref_id=order.driver_id,
                        )
                    else:
                        push_notification(
                            session, order.driver_id, "money",
                            "Комиссия за поездку списана", "Сәфәр комиссияһы алып ташланды",
                            "Жалоба «пассажир не заплатил» подтверждена — комиссию за эту "
                            "поездку с тебя сняли.",
                            "«Пассажир түләмәне» ялыуы раҫланды — был сәфәр өсөн комиссия "
                            "һинән алып ташланды.",
                            ref_kind="debt", ref_id=order.driver_id,
                        )
        except Exception as e:  # noqa: BLE001 — разбор жалобы важнее, чем побочка со списанием
            log.warning(f"[DEBT] списание долга по заказу {r.order_id}: {type(e).__name__}: {scrub_exc(e)}")
    # 💸 То же для доставки (волна 191): подтвердили «не заплатили» → снимаем с курьера
    # комиссию за эту доставку и снимаем отметку «получатель рассчитался». Отметку ставит
    # вручение, а вручение — это код от получателя, а не деньги в руке.
    if r.category == "unpaid" and getattr(r, "parcel_id", None):
        from ..models import ParcelDelivery
        try:
            parcel = session.get(ParcelDelivery, r.parcel_id)
            if parcel is not None and parcel.courier_id:
                # Уже оплаченную комиссию обнулением поля не вернёшь: деньги у платформы
                # (волна 215). Возвращаем в кошелёк тем же путём, что и у такси.
                уже_платил = bool(parcel.commission_paid) and int(parcel.commission_kop or 0) > 0
                if уже_платил:
                    from .. import debt as debt_mod
                    debt_mod.refund_commission_to_wallet(
                        session, parcel.courier_id, int(parcel.commission_kop),
                        parcel_id=parcel.id)
                parcel.commission_kop = 0
                parcel.commission_paid = True      # в «к оплате» она попасть не должна
                parcel.settled = False             # получатель НЕ рассчитался
                session.add(parcel)
                session.commit()
                if уже_платил:
                    push_notification(
                        session, parcel.courier_id, "money",
                        "Комиссия за доставку возвращена", "Илтеү комиссияһы ҡайтарылды",
                        "Жалоба «не заплатили» подтверждена. Комиссию за эту доставку ты уже "
                        "перевёл — вернули её в кошелёк.",
                        "«Түләмәнеләр» ялыуы раҫланды. Был илтеү өсөн комиссияны һин "
                        "күсергәйнең — кошелекка ҡайтарҙыҡ.",
                        ref_kind="parcel", ref_id=parcel.id,
                    )
                else:
                    push_notification(
                        session, parcel.courier_id, "money",
                        "Комиссия за доставку списана", "Илтеү комиссияһы алып ташланды",
                        "Жалоба «не заплатили» подтверждена — комиссию за эту доставку с тебя сняли.",
                        "«Түләмәнеләр» ялыуы раҫланды — был илтеү өсөн комиссия һинән алып ташланды.",
                        ref_kind="parcel", ref_id=parcel.id,
                    )
        except Exception as e:  # noqa: BLE001 — разбор важнее побочки со списанием
            log.warning(f"[DEBT] списание комиссии по доставке {r.parcel_id}: {type(e).__name__}: {scrub_exc(e)}")
    # 🔴 Лестница: накопленные resolved-жалобы за окно → авто-пауза (+пуш). Строго ПОСЛЕ
    # снятия паузы разбора выше — иначе снятие стирает только что поставленные 72 ч.
    if r.target_user_id is not None:      # аккаунт обвиняемого удалён — наказывать некого
        prof_before = session.exec(select(DriverProfile).where(
            DriverProfile.user_id == r.target_user_id)).first()
        was_review = prof_before is not None and prof_before.taxi_pause_reason == quality.PAUSE_REASON_REVIEW
        quality.apply_ladder_after_resolve(session, r.target_user_id)
        if was_review:
            prof_after = session.exec(select(DriverProfile).where(
                DriverProfile.user_id == r.target_user_id)).first()
            if prof_after is not None and prof_after.taxi_pause_reason != quality.PAUSE_REASON_REVIEW:
                prof_after.taxi_pause_reason = quality.PAUSE_REASON_REVIEW
                session.add(prof_after)
                session.commit()
    quality.tell_report_decision(session, r, confirmed=True)   # автор узнаёт исход (волна 85)
    return _admin_report_out(session, r)


@router.post("/admin/reports/{report_id}/reject", response_model=ReportOut)
def admin_reject_report(report_id: int, body: ResolveIn | None = None,
                        user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Жалоба отклонена (не подтвердилась). Тяжёлая: если других открытых тяжёлых на цель
    нет — пауза разбора снимается (отклонили → не наказываем)."""
    # N8: тот же замок и та же идемпотентность, что у resolve — повторный «отклонить»
    # (включая отклонение уже подтверждённой жалобы) не повторяет побочки.
    r = session.exec(select(Report).where(Report.id == report_id).with_for_update()).first()
    if not r:
        raise herr(404, "Жалоба не найдена", "Ялыу табылманы")
    if r.status in ("resolved", "rejected"):
        return _admin_report_out(session, r)
    r.status = "rejected"
    if body is not None and body.resolution:
        r.resolution = body.resolution
    r.resolved_at = utcnow()
    session.add(r)
    session.commit()
    session.refresh(r)
    quality.maybe_release_review_pause(session, r.target_user_id)
    quality.tell_report_decision(session, r, confirmed=False)   # обе стороны узнают исход (волна 85)
    admin_action(user.id, "report.reject", report_id=report_id, target_user=r.target_user_id)
    return _admin_report_out(session, r)


def _admin_report_out(session: Session, r: Report) -> ReportOut:
    rep = session.get(User, r.reporter_id)
    tgt = session.get(User, r.target_user_id)
    return ReportOut(
        id=r.id,
        reporter_name=(rep.name if rep and rep.name else "—"),
        target_name=(tgt.name if tgt and tgt.name else "—"),
        target_phone=(tgt.phone if tgt else ""),
        reason=r.reason, created_at=r.created_at,
        category=r.category, status=r.status, resolution=r.resolution,
        order_id=r.order_id, booking_id=r.booking_id, target_user_id=r.target_user_id,
    )


class QualityPauseIn(BaseModel):
    hours: int = Field(72, ge=1, le=24 * 365)


@router.post("/admin/quality/{user_id}/pause")
def admin_quality_pause(user_id: int, body: QualityPauseIn,
                        user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Админ вручную ставит/продлевает паузу такси (попутка работает)."""
    prof = quality.pause_taxi(session, user_id, hours=body.hours, reason=quality.PAUSE_REASON_ADMIN)
    if prof is None:
        raise herr(404, "Профиль водителя не найден", "Водитель профиле табылманы")
    admin_action(user.id, "quality.pause", target_user=user_id, hours=body.hours)
    return {"ok": True, "taxi_paused_until": prof.taxi_paused_until.isoformat(),
            "reason": prof.taxi_pause_reason}


@router.post("/admin/quality/{user_id}/unpause")
def admin_quality_unpause(user_id: int,
                          user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Админ снимает паузу такси (разбор закончен / поставлено ошибочно)."""
    prof = quality.unpause_taxi(session, user_id)
    if prof is None:
        raise herr(404, "Профиль водителя не найден", "Водитель профиле табылманы")
    admin_action(user.id, "quality.unpause", target_user=user_id)
    return {"ok": True, "taxi_paused_until": None, "reason": None}


@router.get("/me/restrictions")
def my_restrictions(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Право объяснения (§9): свои активные ограничения — что, категория, до когда,
    «попутка работает», «напиши в поддержку». БЕЗ раскрытия автора жалобы."""
    return quality.restrictions_payload(session, user)


class BlockIn(BaseModel):
    blocked_user_id: int


@router.post("/blocks", response_model=Block)
def create_block(body: BlockIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    if body.blocked_user_id == user.id:
        raise herr(400, "Нельзя заблокировать себя", "Үҙеңде блоклап булмай")
    # Закрыться человек вправе от кого угодно — в том числе заранее, от соседа, с которым
    # ещё не ездил. Ограничивать это нельзя: кнопка «Заблокировать» и есть его защита.
    if not session.get(User, body.blocked_user_id):
        raise herr(404, "Пользователь не найден", "Ҡулланыусы табылманы")
    if settings.chat_receipts_since is not None:
        lock_receipt_pair(session, user.id, body.blocked_user_id)
    existing = session.exec(
        select(Block).where(Block.user_id == user.id, Block.blocked_user_id == body.blocked_user_id)
    ).first()
    if existing:
        return existing
    block = Block(user_id=user.id, **body.model_dump())
    session.add(block)
    session.commit()
    session.refresh(block)
    # Живые брони между ними: канал координат закрывается сразу (`location._Пора` сверяет
    # блокировку по толчку), а не через сторож — до 30 с точка ещё уходила бы тому, от кого
    # человек только что закрылся (приёмка PR157). Заблокировали уже «в пути» (после посадки) —
    # канал водителя не закрывается, а перестаёт пересылать: точка машины пишется дальше для
    # ссылки близким пассажирки и SOS (решение 17.10.2026, `location._пишем_без_пересылки`).
    a, b = user.id, body.blocked_user_id
    for bid in session.exec(select(Booking.id).join(Ride, Ride.id == Booking.ride_id).where(
        Booking.status.in_([BookingStatus.confirmed, BookingStatus.onboard]),
        or_(and_(Booking.passenger_id == a, Ride.driver_id == b),
            and_(Booking.passenger_id == b, Ride.driver_id == a)),
    )).all():
        trip_wake.poke(bid)
    return block


class BlockOut(BaseModel):
    blocked_user_id: int
    name: str


@router.get("/blocks", response_model=List[BlockOut])
def list_blocks(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Чёрный список текущего пользователя — кого он заблокировал (с именами)."""
    blocks = session.exec(select(Block).where(Block.user_id == user.id)).all()
    ids = {b.blocked_user_id for b in blocks}
    users = {u.id: u for u in session.exec(select(User).where(User.id.in_(ids))).all()} if ids else {}
    out = []
    for b in blocks:
        u = users.get(b.blocked_user_id)
        # Имя показываем ТОЛЬКО если эти двое действительно пересекались (волна 120).
        #
        # Раньше имя отдавалось всегда, а заблокировать можно любого по номеру. Значит цикл
        # «заблокировать 1, 2, 3…» плюс чтение своего же списка выгружал справочник
        # «номер → имя» всех, кто есть в приложении района. Незаметно: человек не узнаёт,
        # что его заблокировали (и это правильно, волна 107).
        #
        # Саму блокировку не ограничиваем: закрыться заранее — право человека. Отбираем
        # ровно то, ради чего перебор и затевался, — чужие имена.
        знакомы = u is not None and have_met(session, user.id, b.blocked_user_id)
        out.append(BlockOut(
            blocked_user_id=b.blocked_user_id,
            name=(u.name if (знакомы and u.name) else "Пользователь"),
        ))
    return out


@router.delete("/blocks/{blocked_user_id}")
def unblock(blocked_user_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Убрать пользователя из чёрного списка."""
    if settings.chat_receipts_since is not None:
        lock_receipt_pair(session, user.id, blocked_user_id)
    rows = session.exec(
        select(Block).where(Block.user_id == user.id, Block.blocked_user_id == blocked_user_id)
    ).all()
    for r in rows:
        session.delete(r)
    session.commit()
    return {"ok": True}


class ReportableUser(BaseModel):
    id: int
    name: str


@router.get("/reportable-users", response_model=List[ReportableUser])
def reportable_users(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Попутчики, на которых можно пожаловаться/заблокировать — с кем была поездка
    (как пассажир → водители; как водитель → пассажиры). Без глобального списка всех юзеров."""
    ids: set = set()
    # как пассажир → водители моих броней
    my_bookings = session.exec(select(Booking).where(Booking.passenger_id == user.id)).all()
    ride_ids = {b.ride_id for b in my_bookings}
    if ride_ids:
        for r in session.exec(select(Ride).where(Ride.id.in_(ride_ids))).all():
            if r.driver_id != user.id:
                ids.add(r.driver_id)
    # как водитель → пассажиры моих поездок
    my_ride_ids = {r.id for r in session.exec(select(Ride).where(Ride.driver_id == user.id)).all()}
    if my_ride_ids:
        for b in session.exec(select(Booking).where(Booking.ride_id.in_(my_ride_ids))).all():
            if b.passenger_id != user.id:
                ids.add(b.passenger_id)
    if not ids:
        return []
    users = session.exec(select(User).where(User.id.in_(ids))).all()
    return [ReportableUser(id=u.id, name=(u.name or "Пользователь")) for u in users]


# ============================ F12 «Зимний протокол безопасности» ============================
# РБ-фишка «между своими = заботимся»: зимой на трассе между сёлами связь рвётся, темнеет рано,
# мороз опасен. Две живые кнопки + авто-проверка «доехал?». Переиспользуем SosEvent/TripShare/
# TrustedContact/send_push/send_text — новых сущностей не плодим.

def _maps_link(lat: Optional[float], lng: Optional[float]) -> str:
    """Ссылка на точку в Яндекс.Картах для доверенного контакта (найти человека на трассе)."""
    if lat is None or lng is None:
        return ""
    # Один параметр вместо двух: `pt` и ставит метку, и центрирует карту (проверено —
    # открывается та же точка в том же масштабе). Экономия 16 знаков решает, уйдёт SOS
    # тремя SMS или четырьмя, а кириллица в SMS — это 67 знаков на часть.
    return f"https://yandex.ru/maps/?pt={lng},{lat}&z=16"


class StuckIn(BaseModel):
    # Координаты необязательны (GPS мог не схватиться) — тогда шлём хотя бы сигнал «нужна помощь».
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lng: Optional[float] = Field(None, ge=-180, le=180)
    note: str = Field("", max_length=500)


@router.post("/bookings/{booking_id}/stuck")
def roadside_help(
    booking_id: int,
    body: StuckIn,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    idempotency_key: str | None = Header(default=None),
):
    """«Я застрял / нужна помощь на трассе» — уровень мягче паники SOS, но реальный: координаты
    уходят доверенным контактам, событие пишется в SOS-ленту админа. Доступно только участнику поездки."""
    # В отпечатке — исходный путь и исходное тело, до диагностического дополнения note.
    intent_key, payload_hash = _sos_intent(body, idempotency_key, namespace="roadside-booking-v1",
                                         context={"booking_id": booking_id})
    saved = _saved_sos(session, user.id, intent_key)
    if saved is not None:
        if _is_retry_of(saved, payload_hash):
            return {**_sos_replay(saved), "delivery_unconfirmed": True}
        if saved.payload_hash == payload_hash:
            _hand_over_stale_key(session, saved)    # старое событие того же намерения: ключ новому
        else:
            intent_key = payload_hash = None        # повреждённый отпечаток: новый сигнал без ключа
    эфф_booking_id = booking_id
    try:
        booking_and_ride_for_user(session, booking_id, user)   # 403/404 если чужой/нет брони
    except HTTPException:
        # N5 (независимое ревью): чужая/несуществующая бронь не должна стоить человеку
        # сигнала «нужна помощь» — пишем его без привязки, а не молчим вовсе.
        эфф_booking_id = None
        body.note = (body.note + f" [бронь #{booking_id} не подошла]").strip()
    return _roadside(session, background, user, body, booking_id=эфф_booking_id,
                     intent_key=intent_key, payload_hash=payload_hash)


@router.post("/instant/orders/{order_id}/stuck")
def roadside_help_order(
    order_id: int,
    body: StuckIn,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """То же для ТАКСИ-заказа. Зимний протокол работал только для попуток, хотя именно в такси
    зимой четыре часа трассы Сибай–Уфа: застрявшему в такси идти было некуда, кроме красной
    кнопки SOS (аудит 2026-07-26). Доступно обеим сторонам заказа."""
    эфф_order_id = order_id
    try:
        order = _order_for_participant(session, order_id, user)
    except HTTPException:
        эфф_order_id = None   # N5: чужой/несуществующий заказ не топит сигнал
        body.note = (body.note + f" [заказ #{order_id} не подошёл]").strip()
    else:
        if _нажал_заказчик(order, user.id) and booked_for_guest(order):
            # Местоположение заказчика не указывает, где находится пассажир.
            body = body.model_copy(update={"lat": None, "lng": None})
    return _roadside(session, background, user, body, order_id=эфф_order_id)


@router.post("/parcels/{parcel_id}/stuck")
def roadside_help_parcel(
    parcel_id: int,
    body: StuckIn,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """То же для ДОСТАВКИ. Кнопка «застрял» была у попутки и у такси, а у курьера — нет,
    хотя он едет по той же зимней трассе и везёт чужую вещь (аудит 2026-08-06: та же
    забытая сторона, что и в других правилах — новое заводили для такси и не возвращались
    к доставке).

    Отправителю уходит уведомление: его посылка не движется, и он должен узнать это
    от нас, а не через неделю от получателя."""
    from ..models import ParcelDelivery
    parcel = session.get(ParcelDelivery, parcel_id)
    is_sender = bool(parcel) and user.id == parcel.sender_id
    is_courier = bool(parcel) and parcel.courier_id is not None and user.id == parcel.courier_id
    if not (is_sender or is_courier):
        # N5 (независимое ревью): чужая/несуществующая доставка не должна стоить человеку
        # сигнала. Раньше 403/404 здесь означали, что SosEvent вообще не создавался.
        body.note = (body.note + f" [доставка #{parcel_id} не подошла]").strip()
        return _roadside(session, background, user, body, parcel_id=None)

    event = _roadside(session, background, user, body, parcel_id=parcel_id)

    # Отправителю — отдельно и по-человечески (курьеру самому себе не пишем).
    if is_courier and parcel.sender_id:
        from ..services import push_notification
        push_notification(
            session, parcel.sender_id, "parcel",
            "Курьер застрял в дороге", "Курьер юлда ҡалған",
            f"Доставка {parcel.from_city or '?'} → {parcel.to_city or '?'} задерживается. "
            "Мы уже знаем и разбираемся.",
            f"{parcel.from_city or '?'} → {parcel.to_city or '?'} доставкаһы тотҡарлана. "
            "Беҙ беләбеҙ, хәл итәбеҙ.",
            ref_kind="parcel", ref_id=parcel.id,
        )
    return event


def _roadside(session: Session, background: BackgroundTasks, user: User, body: "StuckIn",
              booking_id: Optional[int] = None, order_id: Optional[int] = None,
              parcel_id: Optional[int] = None, *, intent_key: str | None = None,
              payload_hash: str | None = None) -> dict:
    """Общая механика «застрял»: событие в ленту админа + SMS доверенным + Telegram.
    Одна реализация на попутку, такси и доставку — иначе они разойдутся при первой же правке.

    Про доставку. У SosEvent нет колонки под посылку (есть под бронь и под заказ), поэтому
    её номер и маршрут кладём в ТЕКСТ события: админ видит, о чём речь, и находит доставку
    по номеру. Заводить колонку ради ссылки в админке — отдельное решение и миграция;
    человеческая часть (сигнал ушёл, отправитель предупреждён) работает и так."""
    link = _maps_link(body.lat, body.lng)
    where = f" Место: {link}" if link else ""
    parcel_line = ""
    if parcel_id is not None:
        from ..models import ParcelDelivery
        parcel = session.get(ParcelDelivery, parcel_id)
        if parcel is not None:
            parcel_line = (f" Доставка #{parcel.id}: "
                           f"{parcel.from_city or '?'} → {parcel.to_city or '?'}.")
    # Событие в SOS-ленту админа фиксируем СИНХРОННО (не теряем сигнал о помощи).
    note = (f"Застрял на трассе (зимний протокол). {body.note}".strip()
            + parcel_line + where).strip()
    event = SosEvent(user_id=user.id, booking_id=booking_id, order_id=order_id,
                     category="breakdown", note=note, idempotency_key=intent_key, payload_hash=payload_hash)
    session.add(event)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        saved = _saved_sos(session, user.id, intent_key)
        if _is_retry_of(saved, payload_hash):
            return {**_sos_replay(saved), "delivery_unconfirmed": True}
        raise
    session.refresh(event)
    # Телефоны доверенных собираем ПОКА сессия открыта; SMS/Telegram — в фон (не держим коннект,
    # не заставляем человека на морозе ждать sms.ru). Координаты в stdout НЕ пишем (152-ФЗ).
    # Кеп SMS — тот же, что у /sos (событие пишем всегда, глушим только рассылку): без него
    # мэш-кнопка «застрял» = безлимитный поток SMS доверенным за счёт платформы.
    recent = session.exec(
        select(SosEvent.id).where(
            SosEvent.user_id == user.id, SosEvent.created_at >= utcnow() - timedelta(hours=1),
        )
    ).all()
    contacts = session.exec(select(TrustedContact).where(TrustedContact.user_id == user.id)).all()
    phones_all = [c.phone for c in contacts if c.phone]
    phones = []
    if len(recent) <= SOS_SMS_PER_HOUR:   # <=: только что записанное событие уже в счёте
        phones = phones_all
        who = user.name or user.phone
        msg = _sos_text(
            session, user.id,
            f"Юлдаш: {who} застрял на трассе, нужна помощь.{where}",
            f"Юлдаш: {who} юлда ҡалған, ярҙам кәрәк.{where}",
        ).strip()
        background.add_task(_send_sos_sms, phones, msg)
    else:
        log.info(f"[ROADSIDE] user={user.id} SMS подавлены (кеп {SOS_SMS_PER_HOUR}/час), событие записано")
    background.add_task(
        notify_admin_telegram,
        f"🛟 Помощь на трассе (Юлдаш)\n"
        f"От: {user.name or '—'}\n"
        f"Тел: {user.phone or '—'}\n"
        f"Контактов уведомлено: {sms_will_reach(phones)}"
        f"{' — канал SMS молчит, близким никто не написал' if (phones and not sms_will_reach(phones)) else ''}\n"
        f"Детали: {body.note or '—'}{where}"
    )
    log.info(f"[ROADSIDE] user={user.id} booking={booking_id} order={order_id} "
             f"contacts_notified={sms_will_reach(phones)}")
    # Сколько человек реально предупреждено — это должен знать тот, кто нажал (волна 122).
    # Экран писал «близкие и поддержка получили твои координаты» ВСЕГДА, даже когда доверенных
    # контактов человек не заводил и SMS не ушло никому. Курьер на трассе в минус двадцать
    # читал это и переставал звонить сам.
    #
    # Волна 184. Число тут было длиной списка телефонов — то есть намерением. На проде канал
    # SMS выключен, и курьер на трассе в минус двадцать читал «близкие получили твои
    # координаты», хотя не ушло никому: обещание починили в волне 122, а считать продолжали
    # по-старому. Теперь считаем фактом, а `contacts_total` даёт экрану отличить «звать
    # некого» от «есть кого, но сообщение не уйдёт» — это разные подсказки человеку.
    payload = event.model_dump()
    payload["contacts_notified"] = sms_will_reach(phones)
    payload["contacts_total"] = len(phones_all)
    return payload



# ============================ ❄️ Зимний протокол ============================
# Что это для человека. Зимой трасса Сибай–Уфа — четыре часа. Если он не отметил, что доехал,
# приложение спрашивает «всё в порядке?». Не ответил полчаса — зовём тех, кого он сам выбрал:
# им уходит SMS «позвони, проверь». Это не слежка и не тревога по каждому поводу, а один
# вопрос и один звонок близкого, если ответа нет.
#
# Почему одна реализация на три сценария. Механика жила только у попутки, хотя дорога у всех
# одна: пассажир такси едет те же четыре часа, курьер — тоже и вдобавок один (аудит 2026-08-06).
# Три копии разошлись бы при первой же правке — как уже разошлись чат, кнопка «застрял»
# и показ суммы отмены. Поэтому логика здесь одна, а сценарии дают ей три вещи:
# кого спрашивать, когда спрашивать рано и кому звонить, если ответа нет.

WINTER_TITLE = "Юлдаш"
WINTER_ASK_RU = "Всё в порядке? Отметь, что доехал(а)."
WINTER_ASK_BA = "Бөтәһе лә яҡшымы? Барып еткәнеңде билдәлә."
# Заказ «для другого»: в машине мама, приложение у сына. Спрашивать его «ты доехал?»
# бессмысленно — он никуда не ехал, а его «да» гасит тревогу за человека, о котором он
# ничего не знает (волна 193). Поэтому вопрос называет ТОГО, КОГО ВЕЗУТ, и говорит,
# что сделать, прежде чем отвечать: позвонить.
WINTER_ASK_FOR_RU = "{кто} доехал(а)? Позвони и отметь."
WINTER_ASK_FOR_BA = "{кто} барып еттеме? Шылтырат та билдәлә."


def _winter_contacts_for(session: Session, user_id: int) -> list:
    """Телефоны доверенных контактов человека — кому звонить, если он молчит."""
    return [c.phone for c in session.exec(
        select(TrustedContact).where(TrustedContact.user_id == user_id)
    ).all() if c.phone]


def _winter_run(
    session: Session,
    background: BackgroundTasks,
    *,
    obj,                      # Booking / InstantOrder / ParcelDelivery — у всех три поля ниже
    kind: str,                # booking | order | parcel — для текстов и события
    obj_id: int,
    closed: bool,             # поездка/доставка уже закрыта — спрашивать нечего
    too_early: bool,          # ещё не выехали — спрашивать рано
    ask_user_ids: list,       # кого спрашиваем «всё в порядке?»
    ask_for_name: str = "",   # заказ «для другого»: имя того, КОГО ВЕЗУТ (иначе пусто)
    watch_user_id: int,       # чьи близкие получат звонок, если ответа нет
    contact_phones: list,     # уже собранные телефоны (пусто → эскалировать некому)
    also_notify_user_id=None,  # кого ещё предупредить в приложении (напр. отправителя посылки)
) -> dict:
    """Один шаг протокола. Идемпотентен: клиент зовёт его повторно, пока не получит ответ.

    Состояния: closed / too_early / ok (уже ответили) / check_sent (спросили) /
    waiting (ждём) / no_share (звать некого) / escalated (позвали близких)."""
    now = utcnow()
    if closed:
        return {"state": "closed"}
    if obj.winter_check_ack_at is not None:
        return {"state": "ok"}
    if obj.winter_check_sent_at is None:
        if too_early:
            return {"state": "too_early"}
        obj.winter_check_sent_at = now
        session.add(obj)
        session.commit()
        for uid in ask_user_ids:
            if not uid:
                continue
            # На языке человека. Перевод `WINTER_ASK_BA` был написан и лежал рядом, но
            # вызов слал только русский: башкироязычный получал вопрос безопасности
            # на чужом языке — ровно там, где правило двух языков важнее всего (волна 193).
            за_другого = bool(ask_for_name) and uid == watch_user_id
            body_ru = WINTER_ASK_FOR_RU.format(кто=ask_for_name) if за_другого else WINTER_ASK_RU
            body_ba = WINTER_ASK_FOR_BA.format(кто=ask_for_name) if за_другого else WINTER_ASK_BA
            push_bilingual(session, uid, WINTER_TITLE, WINTER_TITLE, body_ru, body_ba)
        return {"state": "check_sent"}

    waited_min = (now - obj.winter_check_sent_at).total_seconds() / 60.0
    if waited_min < WINTER_ESCALATE_AFTER_MIN:
        return {"state": "waiting", "waited_min": round(waited_min, 1)}
    if not contact_phones:
        # Звать некого: человек не добавил доверенных (или не расшарил поездку).
        # Молча выходим — придумывать за него, кому звонить, мы не вправе.
        return {"state": "no_share"}

    # Сам зов близких живёт в `winter_escalate` — ОДНОЙ точкой на всех (волна 114). Оттуда же
    # его зовёт ночной робот: раньше этот шаг делала только ручка из приложения, и человек,
    # у которого сел телефон, не получал помощи вовсе — а тому, кто цел и снова открыл
    # приложение, улетала тревога близким.
    from ..winter_escalate import escalate_now
    return escalate_now(
        session, kind=kind, obj_id=obj_id, watch_user_id=watch_user_id,
        contact_phones=contact_phones, also_notify_user_id=also_notify_user_id,
        background=background,
    )


def _winter_ack(session: Session, obj, *, kind: str, obj_id: int, watch_user_id: int) -> dict:
    """«Я доехал» — гасит эскалацию. Идемпотентно: повторный тап ничего не портит.

    N3 (независимое ревью). Тревога зимнего протокола — это тоже `SosEvent` (ставит
    `winter_escalate.escalate_now`), и этот метод раньше её не закрывал: человек отмечался
    сам через 5 минут после того, как близким уже ушла SMS, а дежурному в Telegram ещё час
    шёл повтор «SOS НЕ ПРИНЯТ» по случаю, который уже решился. В админке при этом не было
    видно, что человек на связи. Теперь «доехал(а)» закрывает именно ЭТО событие — по тому
    же префиксу note, которым `escalate_now` защищается от повторной отправки."""
    if obj.winter_check_ack_at is None:
        obj.winter_check_ack_at = utcnow()
        session.add(obj)
        session.commit()
    from ..winter_escalate import _winter_identity_pattern
    alarm = session.exec(select(SosEvent).where(
        SosEvent.user_id == watch_user_id,
        SosEvent.status == "open",
        SosEvent.note.like(_winter_identity_pattern(kind, obj_id)),
    ).limit(1)).first()
    if alarm is not None:
        alarm.status = "handled"
        alarm.handled_at = utcnow()
        alarm.handled_note = "Человек отметился сам («доехал(а)») — тревога больше не актуальна."
        session.add(alarm)
        session.commit()
    return {"ok": True}


@router.post("/bookings/{booking_id}/winter-check")
def winter_check(
    booking_id: int,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Зимний протокол по ПОПУТКЕ. Спрашиваем обе стороны; звоним близким пассажира,
    которым он сам расшарил поездку (шаринг — и есть сигнал «меня ждут»)."""
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    shares = session.exec(select(TripShare).where(TripShare.booking_id == booking_id)).all()
    contact_ids = [sh.contact_id for sh in shares if sh.contact_id]
    phones = [c.phone for c in session.exec(
        select(TrustedContact).where(TrustedContact.id.in_(contact_ids))
    ).all() if c.phone] if contact_ids else []
    return _winter_run(
        session, background,
        obj=booking, kind="booking", obj_id=booking_id,
        closed=booking.status in (BookingStatus.done, BookingStatus.cancelled),
        too_early=bool(ride.depart_at and utcnow() < ride.depart_at),
        ask_user_ids=[booking.passenger_id, ride.driver_id],
        watch_user_id=booking.passenger_id,
        contact_phones=phones,
    )


@router.post("/bookings/{booking_id}/winter-check/ok")
def winter_check_ack(
    booking_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Пассажир ответил «всё в порядке» — гасит эскалацию близким.

    Нажать может ТОЛЬКО тот, кого ждут дома (волна 160). Раньше кнопку жал любой участник —
    то есть и водитель, тот самый человек, от которого эта защита и стоит. Одним запросом,
    за пассажирку, навсегда: отметка ставится один раз, и ни ручка, ни ночной робот больше
    никогда не позовут её маму. У третьей двери того же протокола — доставки — проверка стояла;
    в двух, где человек едет один с незнакомцем, её не было.
    """
    booking, ride = booking_and_ride_for_user(session, booking_id, user)
    if user.id != booking.passenger_id:
        raise herr(403, "Отметить «я доехала» может только пассажир",
                   "«Мин барып еттем» тип тик юлсы ғына билдәләй ала")
    return _winter_ack(session, booking, kind="booking", obj_id=booking_id,
                       watch_user_id=booking.passenger_id)


@router.post("/instant/orders/{order_id}/winter-check")
def winter_check_order(
    order_id: int,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Зимний протокол по ТАКСИ-ЗАКАЗУ.

    Дорога та же: Сибай–Уфа зимой — четыре часа, и пассажир такси в этой машине один
    с незнакомым водителем. Спрашиваем обе стороны, звоним близким пассажира —
    тем, кому он расшарил поездку."""
    order = _order_for_participant(session, order_id, user)
    status = order.status.value if hasattr(order.status, "value") else order.status
    shares = session.exec(select(TripShare).where(TripShare.order_id == order_id)).all()
    contact_ids = [sh.contact_id for sh in shares if sh.contact_id]
    phones = [c.phone for c in session.exec(
        select(TrustedContact).where(TrustedContact.id.in_(contact_ids))
    ).all() if c.phone] if contact_ids else []
    return _winter_run(
        session, background,
        obj=order, kind="order", obj_id=order_id,
        closed=status in ("done", "cancelled", "expired"),
        # Рано, пока человек не сел в машину: до посадки «доехал?» бессмысленно.
        too_early=order.onboard_at is None,
        ask_user_ids=[order.passenger_id, order.driver_id],
        watch_user_id=order.passenger_id,
        contact_phones=phones,
        # Кого везём, если это заказ для другого человека (сын вызвал маме).
        ask_for_name=(order.for_name.strip() or "Пассажир") if booked_for_guest(order) else "",
    )


@router.post("/instant/orders/{order_id}/winter-check/ok")
def winter_check_order_ack(
    order_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Пассажир такси ответил «всё в порядке». Только он — см. пояснение у брони (волна 160)."""
    order = _order_for_participant(session, order_id, user)
    if user.id != order.passenger_id:
        raise herr(403, "Отметить «я доехал» может только пассажир",
                   "«Мин барып еттем» тип тик юлсы ғына билдәләй ала")
    return _winter_ack(session, order, kind="order", obj_id=order_id,
                       watch_user_id=order.passenger_id)


@router.post("/parcels/{parcel_id}/winter-check")
def winter_check_parcel(
    parcel_id: int,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Зимний протокол по ДОСТАВКЕ.

    Курьер едет по той же зимней трассе и, в отличие от поездки, едет ОДИН — рядом нет
    пассажира, который заметит, что что-то не так. Поэтому спрашиваем курьера, а звоним
    его собственным доверенным контактам: трекинг-ссылка по посылке принадлежит получателю,
    а не человеку, который ждёт курьера, — по ней звать некого.

    Отправителю сообщаем отдельно: его посылка не движется, и узнать это он должен от нас."""
    from ..models import ParcelDelivery
    parcel = session.get(ParcelDelivery, parcel_id)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    is_sender = user.id == parcel.sender_id
    is_courier = parcel.courier_id is not None and user.id == parcel.courier_id
    if not (is_sender or is_courier):
        raise herr(403, "Ты не участник этой доставки",
                   "Һин был доставканың ҡатнашыусыһы түгел")
    return _winter_run(
        session, background,
        obj=parcel, kind="parcel", obj_id=parcel_id,
        closed=parcel.status in ("delivered", "canceled", "returned"),
        # Рано, пока курьер не забрал посылку: он ещё никуда не выехал.
        too_early=parcel.courier_id is None or parcel.status == "created",
        ask_user_ids=[parcel.courier_id],
        watch_user_id=parcel.courier_id,
        contact_phones=_winter_contacts_for(session, parcel.courier_id) if parcel.courier_id else [],
        also_notify_user_id=parcel.sender_id,
    )


@router.post("/parcels/{parcel_id}/winter-check/ok")
def winter_check_parcel_ack(
    parcel_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    from ..models import ParcelDelivery
    parcel = session.get(ParcelDelivery, parcel_id)
    if not parcel:
        raise herr(404, "Посылка не найдена", "Бандероль табылманы")
    if parcel.courier_id is None or user.id != parcel.courier_id:
        raise herr(403, "Отметить может только курьер этой доставки",
                   "Тик был доставканың курьеры ғына билдәләй ала")
    return _winter_ack(session, parcel, kind="parcel", obj_id=parcel_id,
                       watch_user_id=parcel.courier_id)
