# -*- coding: utf-8 -*-
"""Напоминание оценить поездку (двуязычный push тем, кто ещё не оценил).

После завершения поездки часть людей забывает поставить оценку — а рейтинги это
доверие «между своими» (весь смысл продукта). Фоновая задача раз в N минут находит
завершённые поездки, по которым напоминание ещё НЕ слали, и шлёт «оцени поездку»
тем участникам, кто ещё не оценил. Запись в Центре подтверждает результат для конкретного
получателя. Общий флаг `rate_reminded` завершает обработку поездки.

ТРИ СЕРВИСА, а не один (волна 197). Раньше задача читала только брони попутки: после
заказа такси и после доставки посылки не напоминали никому. Оценить поездку можно лишь
60 дней (`rating_service.RATING_WINDOW_DAYS`) — дальше звёзды потеряны навсегда. Для
таксиста это прямо деньги: с волны 194 его рабочий рейтинг, по которому matcher решает,
кому дать заказ, считается только по поездкам, где за рулём был он. Меньше оценок —
тоньше балл и дольше бейдж «Новичок» на карточке.

Запуск (systemd-таймер, см. deploy/yuldash-rate-reminder.*):
    python -m app.rate_reminder            # реально шлёт
    python -m app.rate_reminder --dry-run  # показать, кому бы ушло, ничего не меняя

Уведомление идёт через push_notification. При сбое доставки сохранённая строка
остаётся в Центре уведомлений (двуязычно).
"""
import sys
from dataclasses import dataclass
from datetime import timedelta, timezone
from typing import Callable

from sqlalchemy import event, update
from sqlmodel import Session, select

from .config import settings
from .db import engine
from .models import Booking, BookingStatus, InstantOrder, InstantOrderStatus, Notification, ParcelDelivery, Rating, Ride
from .logs import log
from .rating_service import RATING_WINDOW_DAYS, rating_allowed_fast
from .safety_logic import suspended_user_ids
from .services import _is_quiet_hour, push_notification
from .timeutil import utcnow

# Пол по возрасту поездки: бронь живёт от создания до поездки считанные дни → 30 дней
# покрывают любой честный цикл. Без пола скан шёл бы по ВСЕМ завершённым всех времён
# (рост навсегда), а поездку, закрытую задним числом через месяц, «напоминали» бы невпопад.
REMIND_MAX_AGE_DAYS = 30


@dataclass(frozen=True)
class Сервис:
    """Одна дверь напоминания: где искать поездки, кого спрашивать, какими словами.

    Вынесено в описание, а не в три копии цикла: у нас уже трижды расходились правила,
    написанные отдельно для попутки, такси и доставки (волны 185–188, 194–196). Здесь
    отличается ровно то, что обязано отличаться — таблица, стороны и текст.
    """
    ключ: str                       # ref_kind в Центре уведомлений
    заголовок: tuple                # (ru, ba)
    текст: tuple                    # (ru, ba)
    найти: Callable                 # session → список завершённых не-напомненных
    справочник: Callable            # session, объекты → что нужно ОДНИМ запросом на весь список
    стороны: Callable               # справочник, объект → (id одного, id второго)
    оценки: Callable                # session, объекты → множество (id поездки, кто оценил)


def _свежие(колонка):
    return колонка > utcnow() - timedelta(days=REMIND_MAX_AGE_DAYS)


# ------------------------------ попутка ------------------------------
def _брони(session: Session) -> list:
    return list(session.exec(
        select(Booking).where(
            Booking.status == BookingStatus.done,
            Booking.rate_reminded == False,   # noqa: E712 — SQL-сравнение, не Python is
            _свежие(Booking.created_at),
        )
    ).all())


def _рейсы(session: Session, items: list) -> dict:
    """Рейсы всех этих броней ОДНИМ запросом. Без этого шага проход делал поход в базу
    на каждую бронь, и стоимость росла вместе с числом поездок в городе за сутки —
    ровно то, что сторожит `tests/test_no_query_per_item.py`."""
    if not items:
        return {}
    return {
        r.id: r
        for r in session.exec(select(Ride).where(Ride.id.in_({b.ride_id for b in items}))).all()
    }


def _стороны_брони(рейсы: dict, b: Booking) -> tuple:
    ride = рейсы.get(b.ride_id)
    return (b.passenger_id, ride.driver_id if ride else None)


def _оценки_броней(session: Session, items: list) -> set:
    if not items:
        return set()
    return {
        (r.booking_id, r.rater_id)
        for r in session.exec(
            select(Rating).where(Rating.booking_id.in_([b.id for b in items]))
        ).all()
    }


# ------------------------------ такси ------------------------------
def _заказы(session: Session) -> list:
    return list(session.exec(
        select(InstantOrder).where(
            InstantOrder.status == InstantOrderStatus.done,
            InstantOrder.rate_reminded == False,   # noqa: E712
            _свежие(InstantOrder.created_at),
        )
    ).all())


def _стороны_заказа(_спр, order: InstantOrder) -> tuple:
    from .instant_service import booked_for_guest

    if order.driver_id is None:
        return ()
    if booked_for_guest(order):
        return (order.passenger_id,)
    return order.passenger_id, order.driver_id


def _оценки_заказов(session: Session, items: list) -> set:
    if not items:
        return set()
    return {
        (r.order_id, r.rater_id)
        for r in session.exec(
            select(Rating).where(Rating.order_id.in_([o.id for o in items]))
        ).all()
    }


# ------------------------------ доставка ------------------------------
def _посылки(session: Session) -> list:
    return list(session.exec(
        select(ParcelDelivery).where(
            ParcelDelivery.status == "delivered",
            ParcelDelivery.rate_reminded == False,   # noqa: E712
            _свежие(ParcelDelivery.created_at),
        )
    ).all())


def _оценки_посылок(session: Session, items: list) -> set:
    if not items:
        return set()
    return {
        (r.parcel_id, r.rater_id)
        for r in session.exec(
            select(Rating).where(Rating.parcel_id.in_([p.id for p in items]))
        ).all()
    }


# Тексты разные намеренно: «попутчик», «водитель» и «курьер» — разные люди и разные услуги,
# а общее «оцени поездку» после доставки посылки читается как ошибка приложения.
# Черновой башкирский для такси и доставки — в docs/tasks.md на проверку Александру.
СЕРВИСЫ = (
    Сервис(
        ключ="booking",
        заголовок=("Оцени поездку", "Сәфәрҙе баһала"),
        текст=("Поставь оценку попутчику — это помогает доверию между своими.",
               "Юлдашыңа баһа ҡуй — был үҙ-ара ышанысҡа ярҙам итә."),
        найти=_брони,
        справочник=_рейсы,
        стороны=_стороны_брони,
        оценки=_оценки_броней,
    ),
    Сервис(
        ключ="order",
        заголовок=("Оцени поездку", "Сәфәрҙе баһала"),
        текст=("Как доехали? Пара секунд на звёзды — и другим будет проще выбрать.",
               "Ничек барып еттегеҙ? Йондоҙҙарға бер нисә секунд — башҡаларға һайлау еңелерәк булыр."),
        найти=_заказы,
        справочник=lambda session, items: None,      # обе стороны лежат в самом заказе
        стороны=_стороны_заказа,
        оценки=_оценки_заказов,
    ),
    Сервис(
        ключ="parcel",
        заголовок=("Оцени доставку", "Илтеүҙе баһала"),
        текст=("Посылка дошла. Поставь оценку — по ней люди выбирают, кому доверить своё.",
               "Бандероль килеп етте. Баһа ҡуй — кешеләр шуның буйынса үҙ әйберен кемгә ышанырға һайлай."),
        найти=_посылки,
        справочник=lambda session, items: None,      # обе стороны лежат в самой посылке
        стороны=lambda _спр, p: (p.sender_id, p.courier_id),
        оценки=_оценки_посылок,
    ),
)


def rate_reminder_once(session: Session, dry_run: bool = False) -> list[tuple[int, int]]:
    """Один проход по всем трём сервисам: по каждой завершённой не-напомненной поездке —
    напомнить не оценившим сторонам.
    Возвращает пары (id поездки, id человека), сохранённые этим проходом и найденные в Центре.
    В сухом прогоне возвращает пары, у которых ещё нет напоминания.
    """
    if not settings.rate_reminder_enabled:
        return []
    reminded: list[tuple[int, int]] = []
    for сервис in СЕРВИСЫ:
        try:
            reminded += _по_сервису(session, сервис, dry_run)
        except Exception as e:  # noqa: BLE001 — один сервис не должен валить остальные
            # Три сервиса в одном цикле — это необъявленная цепочка: сбой на попутке молча
            # отменял бы напоминания и по такси, и по доставке (тот же приём, что у воркера
            # такси, волна 198). Откат обязателен — иначе сорванная транзакция остаётся
            # на сессии и следующий сервис падает на ней же.
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
            log.exception(f"[RATE-REMINDER] сервис {сервис.ключ} упал: {type(e).__name__}: {e}")
    return reminded


def _reminder_records(сервис: Сервис):
    return select(Notification.ref_id, Notification.user_id).where(
        Notification.type == "ride", Notification.ref_kind == сервис.ключ,
        Notification.title_ru == сервис.заголовок[0],
        Notification.body_ru == сервис.текст[0], _свежие(Notification.created_at),
    )


def _reserve_reminder(session: Session, *, сервис: Сервис, model, item_id: int,
                      status, user_id: int) -> bool:
    # Блокировка поездки действует до записи в Центр. UPDATE обеспечивает такой же
    # порядок в SQLite, как и блокировка строки в PostgreSQL.
    reserved = session.execute(update(model).where(
        model.id == item_id, model.status == status, model.rate_reminded.is_(False),
    ).values(rate_reminded=False).returning(model.id)).scalar_one_or_none()
    if reserved is None:
        return False
    return session.exec(_reminder_records(сервис).where(
        Notification.ref_id == item_id, Notification.user_id == user_id,
    )).first() is None


def _send_reminder(session: Session, *, сервис: Сервис, model, item_id: int,
                   status, user_id: int, options: dict) -> bool:
    committed = False

    def mark_committed(_session: Session) -> None:
        nonlocal committed
        committed = True

    def reserve(запись: Session) -> bool:
        if not _reserve_reminder(
            запись, сервис=сервис, model=model, item_id=item_id, status=status, user_id=user_id,
        ):
            return False
        # Допуск к записи ещё может закончиться откатом, даже если соседний проход успел записать пару.
        event.listen(запись, "after_commit", mark_committed, once=True)
        return True

    try:
        push_notification(
            session, user_id, "ride",
            *сервис.заголовок, *сервис.текст,
            ref_kind=сервис.ключ, ref_id=item_id, record_if=reserve, **options,
        )
    except Exception as exc:  # noqa: BLE001 — сбой доставки не прерывает проход
        session.rollback()
        log.warning("[RATE-REMINDER] %s push failed: %s", сервис.ключ, type(exc).__name__)
    return committed


def _по_сервису(session: Session, сервис: Сервис, dry_run: bool) -> list[tuple[int, int]]:
    """Один сервис: найти завершённые поездки без напоминания и написать не оценившим."""
    booking_service = сервис.ключ == "booking"
    now = utcnow()
    if booking_service and _is_quiet_hour(now):
        return []
    items = сервис.найти(session)
    if not items:
        return []
    # Уже поставленные оценки забираем ОДНИМ запросом на весь список, а не по одному
    # на каждого участника: за сутки таких поездок столько же, сколько поездок в городе.
    rated = сервис.оценки(session, items)
    справочник = сервис.справочник(session, items)
    paused = suspended_user_ids(session) if booking_service else set()
    # Все строки этого сервиса выбираются с одним завершённым статусом.
    model, completed_status = type(items[0]), items[0].status
    required: dict[int, set[tuple[int, int]]] = {item.id: set() for item in items}
    query = _reminder_records(сервис).where(Notification.ref_id.in_(list(required)))
    recorded = set(session.exec(query).all())
    pending: dict[tuple[int, int], dict] = {}
    for item in items:
        стороны = сервис.стороны(справочник, item)
        # Нет второй стороны — оценивать некого, молчим обоим. Так было и у попутки
        # (там проверяли `if ride`): заказ, который никто не взял, закрывается
        # без водителя, и «оцени поездку» человеку, который так и не уехал, — это насмешка.
        if any(uid is None for uid in стороны):
            стороны = ()
        for index, uid in enumerate(стороны):
            pair = (item.id, uid)
            if pair in rated:
                continue              # уже оценил эту поездку → не напоминаем
            options = {}
            if booking_service:
                depart = справочник[item.ride_id].depart_at
                if depart is None or not rating_allowed_fast(uid, depart, paused, now):
                    continue
                until = depart + timedelta(days=RATING_WINDOW_DAYS)
                # Quiet hours are already checked for this pass; avoid a second decision at the boundary.
                options = {
                    "urgent": True,
                    "data": {
                        "type": "booking_done", "id": str(item.id), "rate": "1", "private": "1",
                        "rate_role": "passenger" if index == 0 else "driver",
                        "rate_until": str(int(until.replace(tzinfo=timezone.utc).timestamp())),
                    },
                }
            required[item.id].add(pair)
            if pair not in recorded:
                pending[pair] = options

    if dry_run:
        return list(pending)

    committed = []
    for (item_id, uid), options in pending.items():
        if _send_reminder(
            session, сервис=сервис, model=model, item_id=item_id,
            status=completed_status, user_id=uid, options=options,
        ):
            committed.append((item_id, uid))

    if pending:
        recorded = set(session.exec(query).all())
    finished = [item_id for item_id, expected in required.items() if expected <= recorded]
    if finished:
        session.execute(update(model).where(
            model.id.in_(finished), model.status == completed_status, model.rate_reminded.is_(False),
        ).values(rate_reminded=True))
        session.commit()
    return [pair for pair in committed if pair in recorded]


def main():
    dry = "--dry-run" in sys.argv
    mode = "СУХОЙ ПРОГОН (ничего не меняется)" if dry else "РЕАЛЬНАЯ рассылка"
    print(f"=== Напоминание оценить поездку · {mode} · {utcnow().isoformat()} ===")
    if not settings.rate_reminder_enabled:
        print("  выключено (rate_reminder_enabled=false) — пропуск")
        return
    with Session(engine) as session:
        reminded = rate_reminder_once(session, dry_run=dry)
    verb = "напомнилось бы" if dry else "напомнено"
    print(f"=== Итог: {verb} — {len(reminded)} ===")


if __name__ == "__main__":
    main()
