# -*- coding: utf-8 -*-
"""Полное удаление аккаунта пользователя и всех его персональных данных (необратимо).

Вызывается из POST /me/delete (auth.py). Удаляет строки во ВСЕХ таблицах, где есть
данные пользователя, в порядке, безопасном по внешним ключам (дети → родители),
затем best-effort стирает его медиа-файлы.

Почему отдельный модуль: логика объёмная и с чётким порядком удаления — держим её
в одном месте (как cleanup.py для ретеншена), auth.py остаётся тонким.

Что удаляется полностью: аккаунт, профиль водителя, его поездки/заявки/брони (и брони
других на ЕГО поездках — поездка исчезает), чат-сообщения, рейтинги (поставленные и
полученные), доверенные контакты, шеринги поездок, SOS, жалобы, блокировки, платежи,
события/объявления рекламы, FCM-токены, refresh-токены, коды входа, telegram-сессии,
события загрузок, отзывы о приложении, обращения в поддержку (тикеты + весь тред),
профиль безопасности (страйки/паузы).

Что ОТВЯЗЫВАЕТСЯ (не удаляем чужое, лишь убираем ссылку на юзера): у тех, кого он
пригласил, `User.referred_by` → NULL; объявления, созданные им как админом для других
(`Ad.created_by`) → NULL; жалобы НА него (3.5) и споры «Справедливости», где жива вторая
сторона (3.7-bis), — ОБЕЗЛИЧИВАЮТСЯ: ссылка на него и его текст стираются, сам разбор,
решение админа и улики второй стороны живут дальше.

Медиа: аватар + документы водителя (их ретеншен-чистка НЕ трогает) + его голосовые
стираем здесь. Чат-фото/голос и так подметает ретеншен по возрасту.
"""
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, update
from sqlmodel import Session, select

from .chat_receipt_models import ChatMessageReceipt
from .config import settings
from .errors import herr
from .timeutil import utcnow
from .route_watch_models import RouteWatchEvent, RouteWatchNotice, RouteWatchOneShot
from .models import (
    Ad, AdEvent, AppReview, AppSetting, AppSettingChange, Block, Booking, BookingStatus,
    ChatMediaUpload, CommandReceipt, CommissionDebt, Consent, Coupon,
    DriverCancel, OfferDecline, PriceComplaint,
    CouponRedemption, CouponReport, CourierApplication, CourierProfile, DebtStatus, DeviceBan, DeviceToken,
    DriverPaySettings, DriverProfile, DriverSchedule, FamilySmsLog, Incident, InstantOrder, InstantOrderStatus, InviteCode,
    LedgerEntry, Message,
    Notification, OtpCode, ParcelDelivery, Partner, Payment, PromoCode, PromoRedemption,
    AuthSession, Rating, RecentPlace, ReferralBonus, RefreshToken, Report, RequestResponse, Ride, RideRequest,
    RideStatus,
    RouteWatch, SafetyProfile, SavedPlace, SosEvent, SupportMessage, SupportTicket,
    CarPhotoCheck, PreTripCheck, TaxiApplication, TaxiWorkDay, TextFlag, TgAuth, Trust, TripShare, TrustedContact,
    UploadEvent, User,
    WaitlistEntry,
    WebPushSubscription,
)
from .rideshare_codriver_models import RideCodriverInvitation
from .rideshare_detour_duty import clear_assignment_for_user
from .rideshare_detour_owner_models import DetourOwnerResponse
from .rideshare_participation import active_codriver_commitments
from .storage import get_storage

# Заказ такси ещё «живой»: он либо ищет машину, либо кто-то уже едет.
_LIVE_ORDER_STATUSES = (
    InstantOrderStatus.created, InstantOrderStatus.scheduled, InstantOrderStatus.searching,
    InstantOrderStatus.offered, InstantOrderStatus.accepted, InstantOrderStatus.arriving,
    InstantOrderStatus.onboard,
)
# Посылка физически в работе: курьер её взял и ещё не закрыл (везёт туда или обратно).
_LIVE_PARCEL_STATUSES = ("accepted", "in_transit", "returning")
# Договорённость по попутке ещё в силе: люди рассчитывают друг на друга.
_LIVE_BOOKING_STATUSES = (BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard)


def _заброшено(момент, now=None) -> bool:
    """Дело давно не двигалось и больше не должно запирать человека в сервисе (волна 174).

    Проба: посылка сорок дней висит в статусе «курьер везёт обратно». Отправитель отменить
    её не может (она уже в возврате), а курьер просто пропал — заболел, уехал, удалил
    приложение. Итог: человек не может уйти из Юлдаша вообще никогда, и всё, что ему говорят, —
    «дождись доставки».

    Право забрать свои данные и уйти — закон, а не любезность (152-ФЗ). Оно не может зависеть
    от того, нажмёт ли другой человек кнопку. Живому делу мы даём срок с запасом — две недели,
    доставка «по пути» живёт дни, — а дальше перестаём держать.

    Момент неизвестен (старые записи без даты) → считаем заброшенным: держать человека
    на основании пустого поля тем более нельзя.
    """
    if момент is None:
        return True
    now = now or utcnow()
    return (now - момент) > timedelta(days=settings.account_delete_stale_days)


def guard_can_delete(session: Session, user: User) -> None:
    """Честные условия удаления аккаунта. Нарушено — 409 с объяснением на двух языках.

    Зачем (аудит 2026-08-03): у `/me/delete` не было ни одной проверки, а каскад ниже
    сносит долги и активные заказы. На практике это три дыры:
      • водитель с неоплаченной комиссией жал «удалить» — долг исчезал вместе с ним;
      • пассажир удалялся посреди поездки — заказ пропадал у водителя прямо в дороге;
      • курьер удалялся с чужой посылкой в руках — у посылки обнулялся курьер, и не
        оставалось даже следа, кто её вёз.
    Мы не отказываем «навсегда»: текст говорит, что именно закрыть, чтобы удалиться.
    """
    # 1) Комиссия такси (Модель А, «на доверии»). paid — закрыто; unpaid/pending — нет.
    owed_taxi = int(session.exec(
        select(func.coalesce(func.sum(CommissionDebt.amount_kop), 0)).where(
            CommissionDebt.driver_id == user.id,
            CommissionDebt.status != DebtStatus.paid,
        )
    ).one() or 0)
    if owed_taxi > 0:
        rub = owed_taxi // 100
        raise herr(409,
                   f"Сначала закрой комиссию — {rub} ₽. Оплати её в разделе «Деньги», "
                   "и аккаунт можно будет удалить.",
                   f"Башта комиссияны яп — {rub} һум. «Аҡса» бүлегендә түлә, "
                   "шунан аккаунтты юйып була.")

    # 2) Комиссия курьера — та же логика, только считается по доставленным заказам.
    # Формулу не дублируем: берём единственный источник из кабинета курьера (ленивый импорт —
    # courier.py тянет parcels.py, на уровне модуля это был бы цикл).
    from .routers.courier import _commission_owed_kop
    owed_courier = _commission_owed_kop(session, user.id)
    if owed_courier > 0:
        rub = owed_courier // 100
        raise herr(409,
                   f"Сначала оплати комиссию курьера — {rub} ₽. Она в кабинете курьера, "
                   "после оплаты аккаунт можно удалить.",
                   f"Башта курьер комиссияһын түлә — {rub} һум. Ул курьер кабинетында, "
                   "түләгәс аккаунтты юйып була.")

    # 3) Живой такси-заказ — хоть пассажиром, хоть водителем.
    живые_заказы = session.exec(
        select(InstantOrder.id, InstantOrder.accepted_at, InstantOrder.created_at).where(
            or_(InstantOrder.passenger_id == user.id, InstantOrder.driver_id == user.id),
            InstantOrder.status.in_(_LIVE_ORDER_STATUSES),
        )
    ).all()
    live_order = next((i for i, взят, создан in живые_заказы
                       if not _заброшено(взят or создан)), None)
    if live_order is not None:
        raise herr(409,
                   "У тебя есть активный заказ такси (или предзаказ). Заверши или отмени его — "
                   "и возвращайся к удалению аккаунта.",
                   "Һинең әүҙем такси заказың (йәки алдан заказың) бар. Уны тамамла йәки кире ал — "
                   "шунан аккаунтты юйырға ҡайт.")

    # 4) Посылка в работе: моя (я отправитель) или чужая, которую везу я.
    живые_посылки = session.exec(
        select(ParcelDelivery.sender_id, ParcelDelivery.courier_id,
               ParcelDelivery.accepted_at, ParcelDelivery.created_at).where(
            or_(ParcelDelivery.sender_id == user.id, ParcelDelivery.courier_id == user.id),
            ParcelDelivery.status.in_(_LIVE_PARCEL_STATUSES),
        )
    ).all()
    # Заброшенные дела не запирают: см. `_заброшено` (волна 174).
    live_parcel = next(((s_, c_) for s_, c_, взято, создано in живые_посылки
                        if not _заброшено(взято or создано)), None)
    if live_parcel is not None:
        if live_parcel[1] == user.id:
            raise herr(409,
                       "Ты везёшь посылку. Доставь её или сними себя с доставки — "
                       "и возвращайся к удалению аккаунта.",
                       "Һин бандероль алып бараһың. Уны еткер йәки доставканан баш тарт — "
                       "шунан аккаунтты юйырға ҡайт.")
        raise herr(409,
                   "Твоя посылка сейчас у курьера. Дождись доставки или отмени заявку — "
                   "и возвращайся к удалению аккаунта.",
                   "Һинең бандеролең хәҙер курьерҙа. Еткереүен көт йәки заявканы кире ал — "
                   "шунан аккаунтты юйырға ҡайт.")

    # 5) Живая договорённость по ПОПУТКЕ. Аудит 2026-08-06: у такси и доставки исчезнуть посреди
    # дела было нельзя, а у попутки — можно, хотя это самый старый сценарий. Каскад ниже сносит
    # поездку водителя ВМЕСТЕ с чужими бронями на ней («Брони: … чужие на МОИХ поездках»), и
    # никто никого не предупреждает. Человек приходит к назначенному времени на трассу, машины
    # нет, а в приложении нет и самой поездки — как будто её не было. Позвонить тоже некому:
    # телефон второй стороны виден только внутри брони.
    # Отказ не «навсегда»: отмена брони и отмена рейса уже шлют уведомление второй стороне —
    # текст ведёт ровно туда.
    live_booking = session.exec(
        select(Booking.id).where(
            Booking.passenger_id == user.id,
            Booking.status.in_(_LIVE_BOOKING_STATUSES),
        ).limit(1)
    ).first()
    if live_booking is not None:
        raise herr(409,
                   "У тебя есть бронь в попутке. Отмени её — водитель получит уведомление, "
                   "и возвращайся к удалению аккаунта.",
                   "Һинең юлдаш сәфәрендә бронең бар. Уны кире ал — йөрөтөүсегә хәбәр китә, "
                   "шунан аккаунтты юйырға ҡайт.")

    recent = utcnow() - timedelta(days=settings.account_delete_stale_days)
    commitments = active_codriver_commitments().where(RideCodriverInvitation.invitee_id == user.id,
                                                       Ride.depart_at >= recent)
    if session.exec(commitments.limit(1)).first() is not None:
        raise herr(409, "Ты второй водитель в активном рейсе. Заверши рейс вместе с водителем или обратись в поддержку.",
                   "Һин әүҙем рейста икенсе йөрөтөүсе. Рейсты йөрөтөүсе менән тамамла йәки ярҙамға мөрәжәғәт ит.",
                   code="codriver_account_active")

    my_ride_ids = list(session.exec(select(Ride.id).where(Ride.driver_id == user.id)).all())
    if my_ride_ids:
        passengers_waiting = session.exec(
            select(Booking.id).where(
                Booking.ride_id.in_(my_ride_ids),
                Booking.status.in_(_LIVE_BOOKING_STATUSES),
            ).limit(1)
        ).first()
        if passengers_waiting is not None:
            raise herr(409,
                       "На твою поездку рассчитывают пассажиры. Отмени рейс — они получат "
                       "уведомление и успеют найти другую машину, — и возвращайся к удалению.",
                       "Һинең сәфәреңә юлаусылар өмөт итә. Рейсты кире ал — улар хәбәр алыр һәм "
                       "башҡа машина табып өлгөрөр, — шунан юйыуға ҡайт.")

        # 6) Поездку отменили, когда пассажир был в машине (решение Александра 24.10.2026). Каскад ниже
        # стёр бы бронь, ссылку близких и привязку SOS — а человек, возможно, ещё стоит на трассе или
        # только собирается «Сообщить о проблеме». Держим: не меньше 6 ч от отмены, при открытом разборе —
        # до его закрытия, но не дольше 30 дней от отмены (второе решение Александра 24.10). Ничего не
        # трогаем — только отказ с объяснением, когда можно. Дежурный узнаёт о разборе, который держит
        # удаление, и о том, что истёк 30-дневный предел и удаление пройдёт при открытом разборе.
        hold = transit_cancel_hold(session, my_ride_ids)
        if hold is not None:
            if hold.review_open:
                _ping_duty(user.id, "held", hold.booking_ids,
                           f"просит удалить данные, а по брони {{брони}} (отменили в пути) открыт разбор. Закрой "
                           f"разбор — удаление пройдёт; держим не дольше 30 дней от отмены, до {hold.until_local()} (Уфа).")
            if hold.blocks:
                raise hold.refusal()
            # Удаление проходит, хотя разбор открыт: предел 30 дней истёк. Весть — только когда правда
            # удаляем (итоговая приёмка 24.10: при отказе «удаляет данные» было бы неправдой).
            if hold.past_cap_ids:
                _ping_duty(user.id, "past-cap", hold.past_cap_ids,
                           "удаляет данные: разбор по брони {брони} (отменили в пути) открыт дольше 30 дней от "
                           "отмены и удаление больше не держит. Бронь уйдёт вместе с аккаунтом; останется факт "
                           "разбора без ссылки на аккаунт (в споре — ещё и материалы второй стороны).")


# Предел удержания удаления открытым разбором (решение Александра 24.10.2026): от отмены в пути. Дальше
# держать весь аккаунт нельзя — по 152-ФЗ после отзыва согласия оставляют только нужное для разбора, а
# страница удаления обещает «не более 30 дней»; факт разбора (а в споре — и материалы второй стороны)
# и так переживает удаление, обезличенным.
TRANSIT_REVIEW_HOLD_MAX = timedelta(days=30)


@dataclass
class TransitCancelHold:
    """Что держит удаление водителя: открытый разбор (не дольше `TRANSIT_REVIEW_HOLD_MAX` от отмены) или
    окно «Сообщить о проблеме» (6 ч). `past_cap_ids` — брони с разбором, открытым дольше предела: они
    удаление уже не держат, но дежурному о них скажем."""
    review_open: bool
    booking_ids: list
    until: Optional[datetime] = None   # UTC: конец окна 6 ч или предел 30 дней при открытом разборе
    past_cap_ids: list = field(default_factory=list)

    @property
    def blocks(self) -> bool:
        return self.review_open or self.until is not None

    def until_local(self) -> str:
        if self.until is None:
            return ""
        return (self.until + timedelta(hours=settings.local_tz_offset_hours)).strftime("%d.%m %H:%M")

    def refusal(self) -> HTTPException:
        when_ru = self.until_local()
        if self.review_open:
            # Главное — первым: Android показывает отказ всплывающей строкой (итоговая приёмка 24.10).
            return HTTPException(status_code=409, detail={
                "ru": f"Удалить аккаунт можно будет, когда закроют разбор, и не позже {when_ru} по времени Уфы — "
                      "через 30 дней после отмены. По поездке, которую отменили, когда пассажир был в машине, "
                      "идёт разбор: данные поездки нужны, чтобы честно разобраться за обе стороны. "
                      "Вопросы — в поддержку.",
                "ba": f"Аккаунтты тикшереү ябылғас юйып була, иң һуңы — {when_ru} (Өфө ваҡыты буйынса), "
                      "кире алыуҙан 30 көн үткәс. Пассажир машинала саҡта кире алынған сәфәр буйынса тикшереү "
                      "бара: ике яҡ өсөн дә ғәҙел аңлашыу өсөн сәфәр мәғлүмәттәре кәрәк. "
                      "Һорауҙар булһа — ярҙам хеҙмәтенә яҙ.",
                "code": "transit_cancel_review_open",
                "delete_no_later_than": self.until.isoformat(),
            })
        return HTTPException(status_code=409, detail={
            # «Не раньше»: за эти часы может открыться разбор — тогда ждём уже его (проверка плана 24.10).
            # Срок — первым: Android показывает отказ всплывающей строкой, и длинный хвост там обрезается
            # (итоговая приёмка 24.10).
            "ru": f"Удалить аккаунт можно будет не раньше {when_ru} по времени Уфы. Недавно поездку "
                  "отменили, когда пассажир был в машине: 6 часов после отмены он может сообщить о проблеме, "
                  "и данные поездки нужны для разбора.",
            "ba": f"Аккаунтты юйыу — иң иртә {when_ru} (Өфө ваҡыты буйынса). Яҡында пассажир машинала саҡта "
                  "сәфәр кире алынды: кире алғандан һуң 6 сәғәт эсендә ул проблема тураһында хәбәр итә ала, "
                  "һәм сәфәр мәғлүмәттәре тикшереү өсөн кәрәк.",
            "code": "transit_cancel_hold",
            "delete_after": self.until.isoformat(),
        })


# Открытый разбор: спор «Справедливости» (`safety_logic.ACTIVE_INCIDENT_STATUSES`), жалоба (new /
# reviewing) или сигнал SOS / «Застрял на трассе» (SosEvent open), пока дежурный его не принял.
_OPEN_REPORT_STATUSES = ("new", "reviewing")


def transit_cancel_hold(session: Session, my_ride_ids: list, now=None) -> Optional[TransitCancelHold]:
    """Брони на поездках водителя, отменённые в пути (то же правило, что `visibility.cancelled_in_transit`:
    отменена, посадка отмечена и не снята, отменил не пассажир), и что по ним держит удаление.

    Без момента отмены (`cancelled_at` пуст — старые записи) не держим: как в `_заброшено`, держать
    человека по пустому полю нельзя. SOS без привязки к брони — тоже разбор этой поездки, если его нажал
    этот пассажир от посадки до конца окна 6 ч после отмены (экран SOS открывают и без брони — и в машине,
    и уже на трассе; итоговая приёмка 24.10). При открытом разборе `booking_ids` — брони именно с ним
    (их номера уходят дежурному), иначе — все отменённые в пути."""
    from .safety_logic import ACTIVE_INCIDENT_STATUSES
    from .visibility import PROBLEM_REPORT_WINDOW

    if not my_ride_ids:
        return None
    now = now or utcnow()
    rows = session.exec(select(Booking.id, Booking.passenger_id, Booking.onboard_at, Booking.cancelled_at).where(
        Booking.ride_id.in_(my_ride_ids),
        Booking.status == BookingStatus.cancelled,
        Booking.onboard_at.is_not(None),
        Booking.cancelled_at.is_not(None),
        or_(Booking.cancelled_by.is_(None), Booking.cancelled_by != Booking.passenger_id),
    )).all()
    if not rows:
        return None
    ids = [bid for bid, _pid, _on, _at in rows]
    reviewed = set(session.exec(select(Incident.booking_id).where(
        Incident.booking_id.in_(ids), Incident.status.in_(ACTIVE_INCIDENT_STATUSES))).all())
    reviewed |= set(session.exec(select(Report.booking_id).where(
        Report.booking_id.in_(ids), Report.status.in_(_OPEN_REPORT_STATUSES))).all())
    reviewed |= set(session.exec(select(SosEvent.booking_id).where(
        SosEvent.status == "open", SosEvent.booking_id.in_(ids))).all())
    # SOS без брони: чей и когда — сверяем с окном каждой брони этого пассажира.
    loose = session.exec(select(SosEvent.user_id, SosEvent.created_at).where(
        SosEvent.status == "open", SosEvent.booking_id.is_(None),
        SosEvent.user_id.in_({pid for _bid, pid, _on, _at in rows}),
    )).all()
    for bid, pid, on, at in rows:
        if any(uid == pid and on <= created <= at + PROBLEM_REPORT_WINDOW for uid, created in loose):
            reviewed.add(bid)
    reviewed.discard(None)
    # Предел 30 дней от отмены: открытый дольше разбор удаление больше не держит (решение 24.10).
    cap = {bid: at + TRANSIT_REVIEW_HOLD_MAX for bid, _pid, _on, at in rows}
    blocking = sorted((b for b in reviewed if now <= cap[b]), reverse=True)
    past_cap = sorted((b for b in reviewed if now > cap[b]), reverse=True)
    if blocking:
        # «Не позже» — по всем отменам в пути, чей предел ещё не наступил: по свежей брони без разбора
        # жалобу могут подать позже, и тогда держит уже она (итоговая приёмка 24.10). Одна бронь — то же число.
        latest = max(c for c in cap.values() if c >= now)
        return TransitCancelHold(review_open=True, booking_ids=blocking, until=latest, past_cap_ids=past_cap)
    until = max(at + PROBLEM_REPORT_WINDOW for _bid, _pid, _on, at in rows)
    if until > now:
        return TransitCancelHold(review_open=False, booking_ids=ids, until=until, past_cap_ids=past_cap)
    if past_cap:
        return TransitCancelHold(review_open=False, booking_ids=[], past_cap_ids=past_cap)
    return None


# Дежурному — один раз в 6 ч на человека и на повод: «удаление ждёт открытого разбора» или «предел
# 30 дней истёк, удаление пройдёт при открытом разборе». Только номера броней и аккаунта, без имён и
# телефонов (проверка плана 24.10.2026).
_DUTY_PING_SEC = 6 * 3600
_duty_pinged: dict = {}


def _run_in_background(fn) -> None:
    threading.Thread(target=fn, daemon=True).start()


def _ping_duty(user_id: int, kind: str, booking_ids: list, what: str) -> None:
    """`what` — продолжение фразы «🗑 Аккаунт #N …», `{брони}` подставляется номерами броней."""
    from . import services

    now = utcnow()
    key = f"delete-{kind}:{user_id}"
    seen = _duty_pinged.get(key)
    if (seen is not None and (now - seen).total_seconds() < _DUTY_PING_SEC) or services.cache_get_json(key):
        return
    _duty_pinged[key] = now
    services.cache_set_json(key, 1, _DUTY_PING_SEC)
    брони = ", ".join(f"#{b}" for b in booking_ids[:5])
    text = f"🗑 Аккаунт #{user_id} " + what.replace("{брони}", брони)
    _run_in_background(lambda: services.notify_admin_telegram(text))


def _safe_unlink_media(url: str) -> None:
    """Best-effort удаление медиа по его URL. Берём только basename (анти path-traversal)
    и пробуем во всех областях хранилища (диск или S3). Ошибки глотаем — файла может уже
    не быть (ретеншен) или это внешний URL."""
    if not url:
        return
    name = os.path.basename(urlparse(url).path)
    if not name or name in (".", ".."):
        return
    storage = get_storage()
    # Не знаем область по URL — чистим во всех (лишние вызовы безвредны, delete идемпотентен).
    for area in ("docs", "chat", "voice", "evidence", "carphoto"):
        storage.delete(f"{area}/{name}")
    storage.delete(name)   # legacy: файлы прямо в корне MEDIA_DIR


def delete_user_account(session: Session, user: User) -> None:
    """Удалить аккаунт `user` и все его данные. Коммитит сам. После вызова
    объект `user` протухает (строка удалена) — не используй его дальше."""
    uid = user.id
    phone = user.phone
    tg = user.telegram_id

    # 1) Медиа-URL пользователя собираем ДО удаления строк.
    media_urls = [user.avatar_url]
    dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == uid)).first()
    if dp:
        media_urls += [dp.license_url, dp.car_photo_url]
    ca = session.exec(select(CourierApplication).where(CourierApplication.user_id == uid)).first()
    if ca:
        media_urls.append(ca.selfie_url)   # селфи с документом — чувствительное, стираем
    ta = session.exec(select(TaxiApplication).where(TaxiApplication.user_id == uid)).first()
    if ta:
        # Документы таксиста в /secure/docs (ретеншен их НЕ трогает) — самые чувствительные ПДн:
        # селфи с правами, справка о несудимости, ОСАГО, разрешение. Строка удаляется на 3.16 —
        # без этого файлы оставались бы навсегда (нарушение «необратимого удаления», 152-ФЗ).
        media_urls += [ta.selfie_url, ta.permit_photo_url, ta.osago_url, ta.criminal_record_url]
    media_urls += list(session.exec(select(Message.voice_url).where(Message.sender_id == uid)).all())
    media_urls += list(session.exec(select(RideRequest.voice_url).where(RideRequest.passenger_id == uid)).all())
    # Фото границ ответственности по МОИМ посылкам («взял целой» / «отдал целой»). Сама
    # посылка удаляется на 3.12, а снимки лежат в приватной области — без этой строки они
    # оставались бы на диске навсегда, хотя запись о них исчезла (аудит 2026-08-08, волна 11:
    # проверено — файл переживал удаление аккаунта). Та же мина, что чинили для документов
    # таксиста, только в новых полях.
    #
    # Только там, где отправитель Я: эти посылки и удаляются. Снимки, которые я делал КУРЬЕРОМ
    # на чужих посылках, остаются — это доказательства второй стороны в возможном споре,
    # тот же принцип, что с чужими фото в спорах ниже.
    for a, b in session.exec(
        select(ParcelDelivery.pickup_photo_url, ParcelDelivery.delivery_photo_url)
        .where(ParcelDelivery.sender_id == uid)
    ).all():
        media_urls += [u for u in (a, b) if u]
    # Картинки моих рекламных объявлений — сами объявления удаляются на 3.19.
    media_urls += [u for u in session.exec(select(Ad.image_url).where(Ad.owner_id == uid)).all() if u]
    # Фото-доказательства МОИХ споров (лица/номера/травмы — чувствительное): мои как заявителя
    # и мои как обвинённого. Чужие фото в тех же спорах не трогаем (не наши данные).
    for csv_ in session.exec(select(Incident.evidence_urls).where(Incident.reporter_id == uid)).all():
        media_urls += [u for u in (csv_ or "").split(",") if u]
    for csv_ in session.exec(select(Incident.respondent_evidence_urls).where(Incident.respondent_id == uid)).all():
        media_urls += [u for u in (csv_ or "").split(",") if u]

    # 2) id связанных сущностей — для FK-безопасного каскада.
    ride_ids = list(session.exec(select(Ride.id).where(Ride.driver_id == uid)).all())
    request_ids = list(session.exec(select(RideRequest.id).where(RideRequest.passenger_id == uid)).all())
    ad_ids = list(session.exec(select(Ad.id).where(Ad.owner_id == uid)).all())
    contact_ids = list(session.exec(select(TrustedContact.id).where(TrustedContact.user_id == uid)).all())
    # Такси-заказы (как пассажир ИЛИ водитель) и посылки (как отправитель) — их удаляем целиком.
    order_ids = list(session.exec(select(InstantOrder.id).where(
        or_(InstantOrder.passenger_id == uid, InstantOrder.driver_id == uid))).all())
    parcel_ids = list(session.exec(select(ParcelDelivery.id).where(ParcelDelivery.sender_id == uid)).all())
    # Обращения в поддержку (152-ФЗ: весь тред — персональные данные) — с сообщениями.
    ticket_ids = list(session.exec(select(SupportTicket.id).where(SupportTicket.user_id == uid)).all())
    # Бизнес пользователя («Скидки по пути») и его промокампании — с детьми.
    partner_ids = list(session.exec(select(Partner.id).where(Partner.owner_id == uid)).all())
    partner_coupon_ids = (list(session.exec(select(Coupon.id).where(Coupon.partner_id.in_(partner_ids))).all())
                          if partner_ids else [])
    promo_ids = list(session.exec(select(PromoCode.id).where(PromoCode.owner_id == uid)).all())
    # Брони: мои (как пассажир) + чужие на МОИХ поездках (их удаляем — поездка исчезает).
    booking_conds = [Booking.passenger_id == uid]
    if ride_ids:
        booking_conds.append(Booking.ride_id.in_(ride_ids))
    booking_ids = list(session.exec(select(Booking.id).where(or_(*booking_conds))).all())
    # RS-02 А5: живые брони удаляемого пассажира на ЧУЖИХ активных рейсах — после удаления броней
    # (шаг 3.9) эти рейсы пересчитают снимок мест в той же транзакции, иначе освободившиеся
    # места так и числились бы занятыми («свободно = всего − занято» расходилось с правдой).
    foreign_conds = [
        Booking.passenger_id == uid,
        Booking.status.in_((BookingStatus.pending, BookingStatus.confirmed, BookingStatus.onboard)),
    ]
    if ride_ids:
        foreign_conds.append(~Booking.ride_id.in_(ride_ids))
    foreign_active_ride_ids = list(session.exec(
        select(Booking.ride_id).where(
            and_(*foreign_conds),
            Booking.ride_id.in_(select(Ride.id).where(Ride.status == RideStatus.active)),
        )
    ).all())

    def dele(model, *conds) -> None:
        session.execute(delete(model).where(or_(*conds)))

    # 3) Удаляем строго дети → родители (порядок важен: Postgres проверяет внешние ключи).
    # 3.1 Сообщения: мои + в удаляемых бронях + в удаляемых такси-заказах + в удаляемых посылках
    # (чат отправитель ↔ курьер: сообщения ВТОРОЙ стороны тоже держат FK на посылку — без этой
    # строки delete(ParcelDelivery) на шаге 3.12 падал бы по внешнему ключу на Postgres,
    # и аккаунт становился неудаляемым, а это 152-ФЗ).
    msg = [Message.sender_id == uid]
    if booking_ids:
        msg.append(Message.booking_id.in_(booking_ids))
    if order_ids:
        msg.append(Message.order_id.in_(order_ids))
    if parcel_ids:
        msg.append(Message.parcel_id.in_(parcel_ids))
    dele(ChatMessageReceipt, ChatMessageReceipt.user_id == uid,
         ChatMessageReceipt.message_id.in_(select(Message.id).where(or_(*msg))))
    dele(Message, *msg)
    # 3.2 Рейтинги: мной поставленные/полученные + по удаляемым броням/заказам/посылкам.
    rating = [Rating.rater_id == uid, Rating.ratee_id == uid]
    if booking_ids:
        rating.append(Rating.booking_id.in_(booking_ids))
    if order_ids:
        rating.append(Rating.order_id.in_(order_ids))
    if parcel_ids:
        rating.append(Rating.parcel_id.in_(parcel_ids))
    dele(Rating, *rating)
    # 3.3 Шеринги поездок: по удаляемым броням + моим контактам + удаляемым заказам + моим посылкам
    # (G1: трекинг-ссылка получателя живёт с contact_id=NULL — ловится только по parcel_id).
    shares = []
    if booking_ids:
        shares.append(TripShare.booking_id.in_(booking_ids))
    if contact_ids:
        shares.append(TripShare.contact_id.in_(contact_ids))
    if order_ids:
        shares.append(TripShare.order_id.in_(order_ids))
    if parcel_ids:
        shares.append(TripShare.parcel_id.in_(parcel_ids))
    if shares:
        dele(TripShare, *shares)
    # 3.4 SOS: мои события удаляем (это МОИ данные), но ОБЕЗЛИЧИВАЕМ те, где я фигурант
    # чужого происшествия по общей поездке — см. пояснение к 3.5.
    sos = [SosEvent.user_id == uid]
    dele(SosEvent, *sos)
    sos_unlink = []
    if booking_ids:
        sos_unlink.append(SosEvent.booking_id.in_(booking_ids))
    if order_ids:
        sos_unlink.append(SosEvent.order_id.in_(order_ids))
    if sos_unlink:
        session.execute(update(SosEvent).where(or_(*sos_unlink))
                        .values(booking_id=None, order_id=None, note=""))
    # `handled_by` — админ, принявший сигнал. Ссылку надо снять отдельно: она не про поездку,
    # а про человека, поэтому под условия выше не попадала. Без разрыва удаление АДМИНА
    # падало по внешнему ключу на Postgres, то есть аккаунт становился неудаляемым.
    # На SQLite без `PRAGMA foreign_keys=ON` это было не видно — ровно та ловушка, ради
    # которой проверку ключей включили в тестах (аудит 2026-08-07).
    session.execute(update(SosEvent).where(SosEvent.handled_by == uid).values(handled_by=None))
    # 3.5 Жалобы. МОИ (я автор) — удаляем целиком: это мои персональные данные.
    # Жалобы НА МЕНЯ — НЕ удаляем, а обезличиваем (обнуляем ссылку на меня и стираем текст).
    #
    # Почему так (аудит 2026-07-26): раньше удалялись и те, где человек — обвиняемый, и
    # нарушитель одним тапом стирал доказательства против себя: три жалобы за поведение →
    # «удалить аккаунт» → чисто. При этом факт разбора нужен платформе для защиты законного
    # интереса (ст. 6 152-ФЗ) и на случай запроса полиции/суда. Ровно тот же приём уже
    # применён к бану устройства (3.22): строка живёт, персональная ссылка снимается.
    # Обезличенная строка не содержит ни ссылки на пользователя, ни его текста — только факт,
    # дату и категорию, поэтому generic-инвариант «ноль ссылок на user.id» по-прежнему держится.
    dele(Report, Report.reporter_id == uid)
    session.execute(update(Report).where(Report.target_user_id == uid)
                    .values(target_user_id=None, reason=""))
    rep_ctx = []
    if order_ids:
        rep_ctx.append(Report.order_id.in_(order_ids))
    if parcel_ids:
        rep_ctx.append(Report.parcel_id.in_(parcel_ids))
    if rep_ctx:
        session.execute(update(Report).where(or_(*rep_ctx))
                        .values(order_id=None, parcel_id=None))
    # Жалоба может быть привязана и к БРОНИ (safety.py передаёт booking_id) — эту ссылку тоже
    # снимаем, иначе выжившая обезличенная жалоба держит FK на удаляемую бронь и delete(Booking)
    # падает на Postgres (аудит 2026-08-03: шаг закрывал только order_id/parcel_id).
    if booking_ids:
        session.execute(update(Report).where(Report.booking_id.in_(booking_ids))
                        .values(booking_id=None))
    # 3.6 Платежи: мои + по моим поездкам/объявлениям/броням/заказам/подпискам бизнеса.
    pay = [Payment.user_id == uid]
    if ride_ids:
        pay.append(Payment.ride_id.in_(ride_ids))
    if ad_ids:
        pay.append(Payment.ad_id.in_(ad_ids))
    if booking_ids:
        pay.append(Payment.booking_id.in_(booking_ids))
    if order_ids:
        pay.append(Payment.order_id.in_(order_ids))
    if partner_ids:
        pay.append(Payment.partner_id.in_(partner_ids))
    dele(Payment, *pay)
    # 3.7 Финансы такси: МОИ долг по комиссии и записи кошелька — удаляем, это мои данные.
    #
    # А вот по удаляемым заказам удалять нельзя (аудит 2026-08-07). `order_ids` собран по
    # «я пассажир ИЛИ я водитель», и раньше удаление шло по этому списку: пассажир, удаляя
    # свой аккаунт, стирал долг ВОДИТЕЛЯ за уже сделанную поездку и его запись заработка.
    # Это и бесплатный способ обнулить комиссию (договориться, чтобы пассажир удалился),
    # и нарушение собственного правила ledger — «только append, историю денег не удаляем»
    # (models.py: LedgerEntry). Поэтому у чужих записей снимаем ТОЛЬКО ссылку на заказ:
    # деньги остаются, персональных данных удаляемого в них нет.
    dele(CommissionDebt, CommissionDebt.driver_id == uid)
    dele(LedgerEntry, LedgerEntry.driver_id == uid)
    if order_ids:
        session.execute(update(CommissionDebt).where(CommissionDebt.order_id.in_(order_ids))
                        .values(order_id=None))
        session.execute(update(LedgerEntry).where(LedgerEntry.order_id.in_(order_ids))
                        .values(order_id=None))
    # То же самое ключом на бронь: без разрыва delete(Booking) падает по внешнему ключу
    # на Postgres, а это уже неудаляемый аккаунт (152-ФЗ даёт право на удаление).
    if booking_ids:
        session.execute(update(LedgerEntry).where(LedgerEntry.booking_id.in_(booking_ids))
                        .values(booking_id=None))
    # 3.7-bis «Справедливость»: споры, где я сторона.
    #
    # Почему НЕ удаляем (аудит 2026-08-03): раньше стиралась любая строка, где человек —
    # заявитель ИЛИ обвинённый. Обвинённый одним тапом «удалить аккаунт» уничтожал заявление
    # жертвы, её фото-улики и уже вынесенное решение админа — ровно та дыра, которую для жалоб
    # (Report) закрыли на шаге 3.5. Переносим тот же приём:
    #   • обе стороны — это я (второй уже нет) → спор бессмыслен, удаляем;
    #   • вторая сторона жива → ОБЕЗЛИЧИВАЕМ мою сторону: ссылка на меня → NULL, мой свободный
    #     текст и список МОИХ фото — пусто. Суть спора (тип, статус, решение, объяснение админа,
    #     компенсация) и улики второй стороны остаются: это её данные и её защита.
    # Мои файлы-улики стираются с диска отдельно (см. п.1) — ссылок на них больше нет; файлы
    # второй стороны, наоборот, перестают быть сиротами (раньше строка исчезала, а фото жило).
    # Обезличенная строка не содержит ни ссылки на пользователя, ни его текста, поэтому
    # generic-инвариант «ноль ссылок на user.id» по-прежнему держится.
    # appeal_text не трогаем: апелляцию подаёт любая из сторон, автор в модели не хранится —
    # это часть решения по спору (как объяснение админа), а не текст конкретной стороны.
    clear_assignment_for_user(session, uid)
    dele(Incident,
         and_(Incident.reporter_id == uid, Incident.respondent_id.is_(None)),
         and_(Incident.respondent_id == uid, Incident.reporter_id.is_(None)))
    session.execute(update(Incident).where(Incident.reporter_id == uid)
                    .values(reporter_id=None, description="", evidence_urls="", reporter_role=""))
    session.execute(update(Incident).where(Incident.respondent_id == uid)
                    .values(respondent_id=None, respondent_statement="", respondent_evidence_urls="",
                            overbooking_rank_at=None, overbooking_rank_ride_id=None))
    # Контекст спора (бронь/такси-заказ/посылка) уходит вместе с аккаунтом — на выживших строках
    # ссылку снимаем, иначе внешний ключ повиснет и delete(Booking)/delete(InstantOrder) упадёт.
    inc_ctx = []
    if booking_ids:
        inc_ctx.append(Incident.booking_id.in_(booking_ids))
    if order_ids:
        inc_ctx.append(Incident.order_id.in_(order_ids))
    if parcel_ids:
        inc_ctx.append(Incident.parcel_id.in_(parcel_ids))
    if inc_ctx:
        session.execute(update(Incident).where(or_(*inc_ctx))
                        .values(booking_id=None, order_id=None, parcel_id=None))
    # В чужих спорах, решённых мной как админом, само решение не трогаем — только отвязываем
    # ссылку (FK resolved_by). Профиль безопасности (страйки/паузы) удаляем целиком.
    session.execute(update(Incident).where(Incident.resolved_by == uid).values(resolved_by=None))
    session.execute(delete(SafetyProfile).where(SafetyProfile.user_id == uid))
    # 3.8 Отклики на заявки: мои (как водитель) + на мои заявки. Идут РАНЬШЕ броней и поездок:
    # принятый отклик «водитель предложил свой рейс» держит внешние ключи на бронь
    # (`requestresponse.booking_id`) и на рейс (`requestresponse.ride_id`) — миграция
    # ca_booking_segments_20261018. Раньше отклики шли после броней, и удаление аккаунта падало
    # по внешнему ключу (ревью PR190, 23.10.2026): человек не мог стереть свои данные (152-ФЗ).
    # Чужих откликов на наши брони/рейсы не бывает: отклик со своим рейсом даёт сам водитель
    # рейса, а бронь из него — на пассажира заявки. Обе стороны сделки — это «мои» условия ниже.
    resp = [RequestResponse.driver_id == uid]
    if request_ids:
        resp.append(RequestResponse.request_id.in_(request_ids))
    dele(RequestResponse, *resp)
    # 3.9 Брони (после всех детей, что на них ссылаются).
    if booking_ids:
        session.execute(delete(DetourOwnerResponse).where(
            DetourOwnerResponse.booking_id.in_(booking_ids), DetourOwnerResponse.incident_id.is_(None),
        ))
        session.execute(delete(Booking).where(Booking.id.in_(booking_ids)))
    # RS-02 А5: освободившиеся места живых броней пассажира на чужих активных рейсах —
    # пересчёт снимка в той же транзакции (до удаления самих рейсов удаляемого водителя на 3.10:
    # сюда попали только ЧУЖИЕ рейсы, они остаются жить).
    if foreign_active_ride_ids:
        from . import ride_seats
        for rid in foreign_active_ride_ids:
            ride = session.get(Ride, rid)
            if ride is not None:
                ride_seats.recompute(session, ride)
    # 3.10 Заявки + поездки.
    session.execute(delete(RideRequest).where(RideRequest.passenger_id == uid))
    session.execute(update(RideCodriverInvitation).where(RideCodriverInvitation.invitee_id == uid)
                    .values(invitee_id=None))
    if ride_ids:
        session.execute(delete(RideCodriverInvitation).where(RideCodriverInvitation.ride_id.in_(ride_ids)))
        session.execute(delete(RouteWatchEvent).where(RouteWatchEvent.ride_id.in_(ride_ids)))
        session.execute(delete(RouteWatchNotice).where(RouteWatchNotice.ride_id.in_(ride_ids)))
    session.execute(delete(Ride).where(Ride.driver_id == uid))
    # 3.11 Такси-заказы: отвязать себя как «висящий оффер» на ЧУЖИХ заказах, затем удалить свои.
    session.execute(update(InstantOrder).where(InstantOrder.current_offer_driver_id == uid)
                    .values(current_offer_driver_id=None))
    # Промо-скидка, потраченная на удаляемом заказе, держит на него внешний ключ: без снятия
    # ссылки delete(InstantOrder) падает на Postgres, а это неудаляемый аккаунт (152-ФЗ).
    # Снимаем ТОЛЬКО ссылку: отметку used_at оставляем, иначе чужая скидка (пассажира, которого
    # вёз удаляющийся водитель) стала бы «не потраченной» и человек получил бы её второй раз.
    # Сама PromoRedemption удаляется ниже, на 3.14 (порядок дети → родители там свой).
    if order_ids:
        session.execute(update(PromoRedemption).where(PromoRedemption.used_order_id.in_(order_ids))
                        .values(used_order_id=None))
    # Журнал причин отказа ссылается на ЗАКАЗ. Чужие водители отказывались от заказов этого
    # человека — их строки нужно убрать ДО удаления самих заказов, иначе внешний ключ на боевом
    # Postgres не даст удалить аккаунт вообще (152-ФЗ: удаление обязано работать). На SQLite
    # проверки ключей выключены, поэтому тесты этого не показывали — ровно тот случай, что уже
    # записан правилом в docs/lessons.md.
    if order_ids:
        session.execute(delete(OfferDecline).where(OfferDecline.order_id.in_(order_ids)))
    session.execute(delete(OfferDecline).where(OfferDecline.driver_id == uid))
    # События «водитель бросил принятый заказ» (2026-08-29). Хранятся отдельно от заказа,
    # потому что заказ после отмены уходит другому водителю и след первого затёрся бы. Здесь
    # они удаляются по обеим сторонам: и как поступки этого человека (`driver_id`), и как
    # чужие поступки по ЕГО заказам — иначе внешний ключ на боевом Postgres не даст удалить
    # аккаунт вообще (152-ФЗ: удаление обязано работать). Наказывать после ухода некого,
    # держать эти строки незачем.
    if order_ids:
        session.execute(delete(DriverCancel).where(DriverCancel.order_id.in_(order_ids)))
    session.execute(delete(DriverCancel).where(DriverCancel.driver_id == uid))
    # Жалобы на цену. Уходят вместе с человеком: это его слова о его деньгах, а не общий
    # журнал. Тариф мы к этому моменту уже поправили — ценность жалобы в сумме, а не в том,
    # чтобы держать её после того, как человек ушёл. Чужие заказы тут не пострадают: жалоба
    # ссылается только на свой (см. routers/instant.price_complaint).
    if order_ids:
        session.execute(delete(PriceComplaint).where(PriceComplaint.order_id.in_(order_ids)))
    session.execute(delete(PriceComplaint).where(PriceComplaint.user_id == uid))
    session.execute(delete(InstantOrder).where(
        or_(InstantOrder.passenger_id == uid, InstantOrder.driver_id == uid)))
    # 3.12 Посылки: отвязать себя как курьера на ЧУЖИХ, удалить свои (как отправитель).
    session.execute(update(ParcelDelivery).where(ParcelDelivery.courier_id == uid)
                    .values(courier_id=None))
    session.execute(delete(ParcelDelivery).where(ParcelDelivery.sender_id == uid))
    # 3.13 Бизнес «Скидки по пути»: жалобы → погашения → купоны → сам партнёр.
    # Порядок важен: жалоба держит FK на купон, и без её удаления снос купонов падает
    # с нарушением внешнего ключа — то есть человек НЕ МОГ БЫ удалить аккаунт вовсе
    # (на Postgres это 500 на /me/delete). Таблица появилась 2026-08-08 вместе с
    # модерацией витрины, и в каскад её тогда не внесли (аудит того же дня).
    kr = [CouponReport.user_id == uid]
    if partner_coupon_ids:
        kr.append(CouponReport.coupon_id.in_(partner_coupon_ids))
    dele(CouponReport, *kr)
    cr = [CouponRedemption.user_id == uid]
    if partner_coupon_ids:
        cr.append(CouponRedemption.coupon_id.in_(partner_coupon_ids))
    dele(CouponRedemption, *cr)
    session.execute(update(CouponRedemption).where(CouponRedemption.redeemed_by == uid)
                    .values(redeemed_by=None))
    if partner_ids:
        session.execute(delete(Coupon).where(Coupon.partner_id.in_(partner_ids)))
        session.execute(delete(Partner).where(Partner.id.in_(partner_ids)))
    # 3.14 Промокампании: погашения (мои + по моим кодам) → сами коды.
    pr = [PromoRedemption.user_id == uid]
    if promo_ids:
        pr.append(PromoRedemption.promo_id.in_(promo_ids))
    dele(PromoRedemption, *pr)
    session.execute(delete(PromoCode).where(PromoCode.owner_id == uid))
    # 3.15 Реферальные бонусы (как пригласивший и как приглашённый).
    dele(ReferralBonus, ReferralBonus.referrer_id == uid, ReferralBonus.invited_user_id == uid)
    # 3.16 Курьер/таксист: заявки (там ИНН/паспортные — стираем), профили, расписание, рабочие дни.
    session.execute(delete(CourierApplication).where(CourierApplication.user_id == uid))
    session.execute(update(CourierApplication).where(CourierApplication.invited_by == uid)
                    .values(invited_by=None))
    session.execute(delete(CourierProfile).where(CourierProfile.user_id == uid))
    session.execute(delete(TaxiApplication).where(TaxiApplication.user_id == uid))
    session.execute(delete(DriverSchedule).where(DriverSchedule.driver_id == uid))
    session.execute(delete(TaxiWorkDay).where(TaxiWorkDay.driver_id == uid))
    # Предрейсовые подтверждения — заявления человека О САМОМ СЕБЕ. Третьей стороне они вреда
    # не наносят и уликами против кого-то не являются, поэтому стираем вместе с аккаунтом
    # (в отличие от жалоб, где мы обезличиваем, но сохраняем — там есть пострадавший).
    session.execute(delete(PreTripCheck).where(PreTripCheck.driver_id == uid))
    # Фотоконтроль машины — по той же причине: это снимки ЕГО машины и записи о нём самом.
    # Пострадавшей второй стороны здесь нет, обезличивать нечего и незачем. Сами файлы
    # стираются ниже вместе с остальными приватными областями.
    session.execute(delete(CarPhotoCheck).where(CarPhotoCheck.user_id == uid))
    # 3.17 Уведомления, подписки на маршрут, сохранённые/недавние адреса (личные данные).
    session.execute(delete(Notification).where(Notification.user_id == uid))
    # Журнал помеченных текстов: «этот человек писал телефон в открытом поле» — запись о
    # ПОВЕДЕНИИ конкретного человека, а не улика в чью-то защиту (в отличие от жалоб, где есть
    # пострадавший и мы обезличиваем). Уходит вместе с аккаунтом, иначе после удаления в
    # админке остаётся строка с его id и ссылкой на снесённую заявку.
    session.execute(delete(TextFlag).where(TextFlag.user_id == uid))
    # Поддержка: сначала сообщения тредов (FK на тикет), затем сами тикеты (152-ФЗ — стираем всё).
    if ticket_ids:
        session.execute(delete(SupportMessage).where(SupportMessage.ticket_id.in_(ticket_ids)))
    session.execute(delete(SupportTicket).where(SupportTicket.user_id == uid))
    watch_ids = select(RouteWatch.id).where(RouteWatch.user_id == uid)
    session.execute(delete(RouteWatchNotice).where(RouteWatchNotice.watch_id.in_(watch_ids)))
    session.execute(delete(RouteWatchOneShot).where(RouteWatchOneShot.watch_id.in_(watch_ids)))
    session.execute(delete(RouteWatch).where(RouteWatch.user_id == uid))
    session.execute(delete(SavedPlace).where(SavedPlace.user_id == uid))
    session.execute(delete(RecentPlace).where(RecentPlace.user_id == uid))
    # 3.18 Реклама: события + мои объявления; чужие, созданные мной как админом → отвязать.
    if ad_ids:
        session.execute(delete(AdEvent).where(AdEvent.ad_id.in_(ad_ids)))
        session.execute(delete(Ad).where(Ad.id.in_(ad_ids)))
    session.execute(update(Ad).where(Ad.created_by == uid).values(created_by=None))
    # 3.19 Контакты, блокировки.
    # Журнал SMS близким (счётчик суточного потолка). Уходит вместе с аккаунтом: номеров
    # получателей там нет, а «кто и сколько отправлял» — след поведения конкретного человека.
    # Потолок от этого не дырявится: новый аккаунт — это и новый телефон при регистрации.
    session.execute(delete(FamilySmsLog).where(FamilySmsLog.user_id == uid))
    session.execute(delete(TrustedContact).where(TrustedContact.user_id == uid))
    dele(Block, Block.user_id == uid, Block.blocked_user_id == uid)
    # 3.20 Токены/коды/сессии/загрузки/отзывы/профиль водителя/лист ожидания.
    session.execute(delete(DeviceToken).where(DeviceToken.user_id == uid))
    # Подписка браузера на уведомления — то же самое, что FCM-токен, только для веб-версии.
    # Без этой строки человек удалял аккаунт, а пуши на его телефон продолжали приходить.
    session.execute(delete(WebPushSubscription).where(WebPushSubscription.user_id == uid))
    session.execute(delete(RefreshToken).where(RefreshToken.user_id == uid))
    session.execute(delete(AuthSession).where(AuthSession.user_id == uid))
    if phone:
        session.execute(delete(OtpCode).where(OtpCode.phone == phone))
        session.execute(delete(WaitlistEntry).where(WaitlistEntry.phone == phone))
    if tg:
        session.execute(delete(TgAuth).where(TgAuth.telegram_id == tg))
    session.execute(delete(UploadEvent).where(UploadEvent.user_id == uid))
    session.execute(delete(AppReview).where(AppReview.user_id == uid))
    # Помеченные модерацией тексты этого человека (журнал для админа). Сам текст там не
    # хранится — только ссылка на запись, но записи уже удалены выше, и пометка осталась бы
    # висеть указателем в никуда с именем удалённого пользователя. Найдено при слиянии веток
    # 2026-08-12: таблица пришла из ветки модерации, а сторож «после удаления не остаётся
    # следов» — из ветки аудита безопасности, и врозь они друг о друге не знали.
    session.execute(delete(TextFlag).where(TextFlag.user_id == uid))
    session.execute(delete(DriverProfile).where(DriverProfile.user_id == uid))
    session.execute(delete(DriverPaySettings).where(DriverPaySettings.user_id == uid))
    # 3.21 Доверие: мой уровень «свой», мои инвайт-коды, мои согласия (152-ФЗ — стираем всё).
    session.execute(delete(Consent).where(Consent.user_id == uid))
    session.execute(delete(InviteCode).where(InviteCode.owner_id == uid))
    session.execute(delete(Trust).where(Trust.user_id == uid))
    # Отвязать цепочку: те, кого я пригласил в круг своих, остаются «своими», но ссылку на меня убираем (FK).
    session.execute(update(Trust).where(Trust.invited_by == uid).values(invited_by=None))
    # 3.22 Бан устройства НЕ удаляем (защита от обхода бана — законное исключение 152-ФЗ),
    #      но отвязываем персональную ссылку на юзера.
    session.execute(update(DeviceBan).where(DeviceBan.user_id == uid).values(user_id=None))
    # 3.23 Отвязать рефералов, кто указал меня пригласившим (FK referred_by → user.id).
    session.execute(update(User).where(User.referred_by == uid).values(referred_by=None))
    # Настройки владельца и их история остаются после удаления аккаунта.
    session.execute(update(AppSetting).where(AppSetting.updated_by == uid).values(updated_by=None))
    session.execute(update(AppSettingChange).where(AppSettingChange.admin_id == uid).values(admin_id=None))
    # 3.24 Наконец — сам аккаунт.
    session.execute(delete(CommandReceipt).where(CommandReceipt.user_id == uid))
    session.execute(delete(ChatMediaUpload).where(ChatMediaUpload.user_id == uid))
    session.execute(delete(User).where(User.id == uid))
    session.commit()

    # 4) Best-effort стираем медиа-файлы (после успешного удаления строк).
    for url in media_urls:
        _safe_unlink_media(url)

    # 4b) И ВСЕ файлы, которые загрузил этот человек, — даже те, ссылки на которые нигде нет.
    # Список выше собран по БД: он находит снимки, на которые где-то сохранена ссылка
    # (документы, споры, доставки). А файл, который человек загрузил и передумал прикладывать,
    # не значится нигде — и переживал удаление аккаунта, уходя лишь ночной чисткой через месяц
    # (аудит 2026-08-08, волна 15: нашёл сводный тест обещаний). Имя файла даёт сервер и
    # начинает его с id владельца, поэтому найти их можно по одному префиксу.
    try:
        storage = get_storage()
        for key in list(storage.iter_owned(["docs", "evidence", "carphoto", "chat", "voice"], uid)):
            storage.delete(key)
    except Exception:  # noqa: BLE001 — уборка не вправе отменить уже выполненное удаление
        pass

    # 5) И следы в Redis. У базы и диска есть каскад, а третье хранилище про удаление аккаунта
    # не знало вовсе: точка водителя лежит в GEO-множестве БЕЗ срока жизни, то есть последнее
    # местоположение удалённого человека осталось бы там навсегда (аудит 2026-08-08, волна 12).
    # Остальные ключи (heartbeat, livepos, кэши) живут по TTL и уходят сами.
    try:
        from .instant_service import presence_offline
        presence_offline(uid)
    except Exception:  # noqa: BLE001 — Redis недоступен: аккаунт уже удалён, это не повод падать
        pass
