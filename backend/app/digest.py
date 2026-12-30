"""Дневная сводка админу (Александру) в Telegram (B9b-3).

Без внешнего cron — прагматично: первый HTTP-запрос ПОСЛЕ daily_digest_hour местного
времени (Уфа, UTC+local_tz_offset_hours) запускает отправку в фоновом потоке.
UNIQUE(day) допускает одну попытку в работе на все воркеры. Подтверждённую
отправку запоминаем в процессе, остальные проверки ограничиваем по частоте.

Выключается конфигом: DAILY_DIGEST_ENABLED=false. Час — DAILY_DIGEST_HOUR (местный).
Приватность: в сводке только агрегаты-счётчики, ни телефонов, ни имён, ни координат.
"""
import threading
from datetime import date, datetime, time as time_type, timedelta
from time import monotonic
from typing import Optional

from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .config import settings
from .db import engine
from .logs import log
from .models import (
    Booking, CommissionDebt, DailyDigestLog, InstantOrder, InstantOrderStatus,
    Report, Ride, TaxiWorkDay, User,
)
from .services import (
    AdminTelegramDelivery, AdminTelegramRetry, notify_admin_telegram, notify_admin_telegram_result,
)
from .timeutil import utcnow

_memo_sent_day: Optional[date] = None
# Пока исход попытки неизвестен, строка резервирует день. Обычные даты
# (включая строки, созданные прежним кодом) по-прежнему означают «пропустить».
_PENDING_SENT_AT = datetime.min
_CHECK_INTERVAL_SECONDS = 60
_check_lock = threading.Lock()
_check_in_progress = False
_last_check_day: Optional[date] = None
_next_check_at = 0.0


def _local_now(now: Optional[datetime] = None) -> datetime:
    """Местное время (Уфа = UTC + local_tz_offset_hours). Naive-UTC + сдвиг — как в workday."""
    return (now or utcnow()) + timedelta(hours=settings.local_tz_offset_hours)


def _day_window_utc(day: date) -> tuple[datetime, datetime]:
    """Границы МЕСТНОГО дня в UTC (created_at в БД — UTC)."""
    start = datetime.combine(day, time_type.min) - timedelta(hours=settings.local_tz_offset_hours)
    return start, start + timedelta(days=1)


def _count(session: Session, model, column, start: datetime, end: datetime, *extra) -> int:
    q = select(func.count(model.id)).where(column >= start, column < end, *extra)
    return int(session.exec(q).one() or 0)


def build_digest(session: Session, day: date) -> str:
    """Собрать текст сводки за местный день. Только агрегаты (счётчики за день)."""
    start, end = _day_window_utc(day)
    rides = _count(session, Ride, Ride.created_at, start, end)
    bookings = _count(session, Booking, Booking.created_at, start, end)
    orders = _count(session, InstantOrder, InstantOrder.created_at, start, end)
    orders_done = _count(session, InstantOrder, InstantOrder.done_at, start, end,
                         InstantOrder.status == InstantOrderStatus.done)
    orders_cancelled = _count(session, InstantOrder, InstantOrder.cancelled_at, start, end)
    new_users = _count(session, User, User.created_at, start, end)
    # «Водители на линии»: сколько РАЗНЫХ таксистов реально выходили на линию за день
    # (у TaxiWorkDay строка на (driver, day) появляется на первом presence-heartbeat).
    drivers_online = int(session.exec(
        select(func.count(TaxiWorkDay.id)).where(
            TaxiWorkDay.day == day, TaxiWorkDay.seconds_online > 0)
    ).one() or 0)
    fee_kop = int(session.exec(
        select(func.coalesce(func.sum(CommissionDebt.amount_kop), 0)).where(
            CommissionDebt.created_at >= start, CommissionDebt.created_at < end)
    ).one() or 0)
    reports = _count(session, Report, Report.created_at, start, end)
    from .waiting_on_us import waiting_digest_line
    waiting = waiting_digest_line(session)
    return (
        f"📊 Юлдаш за {day.strftime('%d.%m.%Y')}:\n"
        f"поездок попутки {rides} (брони {bookings}),\n"
        f"такси-заказов {orders} (done {orders_done}, отмен {orders_cancelled}),\n"
        f"новых пользователей {new_users},\n"
        f"водителей на линии {drivers_online},\n"
        f"комиссия начислена / комиссия иҫәпләнде ~{fee_kop // 100} ₽,\n"
        f"жалоб новых {reports},\n"
        f"{waiting}"
    )


def daily_digest(session: Session, day: Optional[date] = None) -> str:
    """Собрать сводку за день, вызвать отправку и вернуть текст."""
    day = day or _local_now().date()
    text = build_digest(session, day)
    notify_admin_telegram(text)
    return text


def maybe_send_daily_digest(session: Session, now: Optional[datetime] = None) -> bool:
    """После местного порога вернуть True при подтверждении отправки."""
    global _memo_sent_day
    if not settings.daily_digest_enabled:
        return False
    checked_at = now or utcnow()
    local = _local_now(checked_at)
    if local.hour < settings.daily_digest_hour:
        return False
    day = local.date()
    if _memo_sent_day == day:
        return False
    existing = session.exec(select(DailyDigestLog).where(DailyDigestLog.day == day)).first()
    retry_at = existing.retry_at if existing is not None else None
    if existing is not None:
        if existing.sent_at != _PENDING_SENT_AT:
            _memo_sent_day = day
            return False
        if retry_at is None or retry_at > checked_at:
            return False
    text = build_digest(session, day)
    claim = existing if existing is not None else DailyDigestLog(day=day, sent_at=_PENDING_SENT_AT)
    try:
        if existing is None:
            session.add(claim)
        else:
            changed = session.exec(
                update(DailyDigestLog)
                .where(
                    DailyDigestLog.id == existing.id,
                    DailyDigestLog.day == day,
                    DailyDigestLog.sent_at == _PENDING_SENT_AT,
                    DailyDigestLog.retry_at == retry_at,
                    DailyDigestLog.retry_at <= checked_at,
                )
                .values(retry_at=None)
            )
            if changed.rowcount != 1:
                session.rollback()
                return False
        session.commit()
    except IntegrityError:  # другой воркер первым зарезервировал день
        session.rollback()
        return False
    if _local_now(now).date() != day:
        return False
    # Telegram вызывается после коммита. При неизвестном исходе резерв
    # сохраняется: таймаут возможен и после принятия сообщения.
    delivery = notify_admin_telegram_result(text)
    if isinstance(delivery, AdminTelegramRetry):
        received_at = now or utcnow()
        _, end = _day_window_utc(day)
        if delivery.after_seconds < (end - received_at).total_seconds():
            claim.retry_at = received_at + timedelta(seconds=delivery.after_seconds)
            session.commit()
        return False
    if delivery is AdminTelegramDelivery.NOT_SENT:
        session.delete(claim)
        session.commit()
        return False
    if delivery is not AdminTelegramDelivery.ACCEPTED:
        log.warning("[DIGEST] unknown Telegram outcome for %s; daily claim retained", day)
        return False
    claim.sent_at = utcnow()
    session.commit()
    _memo_sent_day = day
    return True


def _run_check() -> None:
    """Фоновый поток: своя сессия БД, ошибки не роняют ничего (сводка — не критичный путь)."""
    try:
        with Session(engine) as s:
            maybe_send_daily_digest(s)
    except Exception as e:  # noqa: BLE001 — сводка никогда не должна ломать запросы
        log.warning(f"[DIGEST] error: {e}")
        from .observability import capture
        capture(e)   # H2: фоновый поток иначе тихо глох бы без алерта


def _run_scheduled_check() -> None:
    global _check_in_progress
    try:
        _run_check()
    finally:
        with _check_lock:
            _check_in_progress = False


def _schedule_check(day: date) -> None:
    global _check_in_progress, _last_check_day, _next_check_at
    with _check_lock:
        now = monotonic()
        if _check_in_progress or _memo_sent_day == day:
            return
        if _last_check_day == day and now < _next_check_at:
            return
        _check_in_progress = True
        _last_check_day = day
        _next_check_at = now + _CHECK_INTERVAL_SECONDS
    try:
        threading.Thread(target=_run_scheduled_check, daemon=True).start()
    except RuntimeError as e:
        with _check_lock:
            _check_in_progress = False
        log.warning("[DIGEST] cannot start worker: %s", type(e).__name__)


class DailyDigestMiddleware:
    """Проверка часа в HTTP-пути, работа с БД и Telegram в daemon-потоке."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and settings.daily_digest_enabled:
            local = _local_now()
            if local.hour >= settings.daily_digest_hour and _memo_sent_day != local.date():
                _schedule_check(local.date())
        await self.app(scope, receive, send)
