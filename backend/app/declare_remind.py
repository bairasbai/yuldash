"""💸 Водитель заплатил — и его отключали за то, что админ не нажал кнопку (волна 176).

Как устроена оплата комиссии. Перевод по СБП «на доверии»: водитель отправляет деньги
Александру и жмёт «Я оплатил». Долг уходит в `pending`, такси работает дальше — доверяем
слову. Александр видит перевод в банке и подтверждает. Если подтверждения нет три дня
(`DECLARE_TRUST_DAYS`), доверие кончается и такси закрывается.

Срок правильный: без него раз в неделю жать кнопку и не платить вовсе было бы выгодно
(этот угол закрыт аудитом 2026-08-07). Но у него оказался второй конец.

**Проба.** Водитель честно перевёл деньги в пятницу. Александр — один человек, четыре-пять
дней в неделю в командировках. Через три дня:

- такси у водителя закрыто (`declare_stale`);
- уведомлений он не получил ни одного — ни что срок идёт, ни что его отключили;
- в кабинете вместо правды написано «Оплати долг сервису, чтобы снова возить такси» —
  человеку, который уже заплатил;
- повторное «Я оплатил» не делает ничего: долг уже в `pending`, заявлять нечего.

Выхода нет ни одного. Честный водитель теряет рабочий день за чужое молчание и решает,
что его обманули, — а это ровно то доверие, на котором держится вся схема «на доверии».

Что делает этот модуль. За сутки до конца доверия предупреждает обе стороны: водителю —
что перевод пока не подтверждён и что делать, Александру — что заявки ждут и сколько
из них горят. Срок не двигается: лазейка не открывается, просто человек перестаёт узнавать
об отключении по факту отключения.

Живёт в общем ночном роботе (`taxi_worker.run_once`), рядом с эскалацией жалоб и SOS:
то, от чего зависит чужой заработок, не должно зависеть от того, открыл ли кто-то экран.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from sqlalchemy import func, or_, update
from sqlmodel import Session, select

from . import services
from .config import settings
from .debt import DECLARE_TRUST_DAYS
from .models import CommissionDebt, DebtStatus, User
from .timeutil import utcnow

log = logging.getLogger("yuldash")

#: За сколько часов до конца доверия предупреждаем. Сутки — человек успевает написать
#: в поддержку или переслать чек вечером, а не узнаёт об отключении утром за рулём.
WARN_BEFORE_HOURS = 24


def _горит(d: CommissionDebt, now) -> bool:
    """Доверие по этому долгу кончается меньше чем через сутки?"""
    if (d.declare_count or 0) > settings.debt_max_declares:
        return False
    заявлено = d.paid_declared_at or d.created_at
    if заявлено is None:
        return False
    конец = заявлено + timedelta(days=DECLARE_TRUST_DAYS)
    return now <= конец <= now + timedelta(hours=WARN_BEFORE_HOURS)


def remind_pending_declares(session: Session, dry_run: bool = False) -> list[int]:
    """Предупредить водителей и Александра о заявках, которые вот-вот протухнут.

    Возврат: id водителей, которых предупредили (для лога и тестов).
    """
    now = utcnow()
    ожидает = CommissionDebt.status == DebtStatus.pending
    без_напоминания = or_(
        CommissionDebt.declare_reminded_at.is_(None),
        CommissionDebt.declare_reminded_at < CommissionDebt.paid_declared_at,
    )
    новые = [
        d for d in session.exec(select(CommissionDebt).where(ожидает, без_напоминания)).all()
        if d.driver_id is not None and _горит(d, now)
    ]
    if not новые:
        return []
    if dry_run:
        return list(dict.fromkeys(d.driver_id for d in новые))

    try:
        всего = session.exec(select(func.count(CommissionDebt.id)).where(ожидает)).one()
        # Повторно читаем под блокировкой: соседний прогон мог уже предупредить водителя.
        условия = (CommissionDebt.id.in_([d.id for d in новые]), ожидает, без_напоминания)
        запрос = select(CommissionDebt).where(*условия).order_by(CommissionDebt.id)
        if session.get_bind().dialect.name == "sqlite":
            # SQLite игнорирует FOR UPDATE. Запись без изменения значения берёт блокировку до чтения.
            session.execute(update(CommissionDebt).where(*условия).values(
                declare_reminded_at=CommissionDebt.declare_reminded_at,
            ))
        else:
            запрос = запрос.with_for_update()
        горящие = session.exec(запрос.execution_options(populate_existing=True)).all()
        now = utcnow()
        по_водителям: dict[int, list[CommissionDebt]] = {}
        for d in горящие:
            if d.driver_id is not None and _горит(d, now):
                по_водителям.setdefault(d.driver_id, []).append(d)

        письма = []
        for driver_id, долги in по_водителям.items():
            rub = sum(d.amount_kop for d in долги) // 100
            ref_id = долги[0].id
            доставить = not services._notify_storm(session, driver_id, "debt", ref_id)
            for d in долги:
                d.declare_reminded_at = now
            письмо = services.stage_notification(
                session, driver_id, "money",
                "Перевод пока не подтверждён", "Күсереү әле раҫланмаған",
                f"Оплату {rub} ₽ ещё не подтвердили. Если ты перевёл — напиши в поддержку "
                "и приложи чек, так быстрее. Иначе завтра такси закроется до подтверждения.",
                f"{rub} һумлыҡ түләү әле раҫланмаған. Күсергән булһаң — ярҙам хеҙмәтенә яҙ "
                "һәм чекты ебәр, шулай тиҙерәк. Юҡһа иртәгә такси раҫлауға тиклем ябыла.",
                ref_kind="debt", ref_id=ref_id,
            )
            if доставить:
                письма.append(письмо)
        session.commit()
    except Exception as exc:  # noqa: BLE001 — следующий запуск повторит попытку
        session.rollback()
        log.warning("[declare_remind] не удалось записать напоминания: %s", type(exc).__name__)
        return []

    for письмо in письма:
        services.send_recorded_notification(session, письмо)

    предупреждены = list(по_водителям)
    if предупреждены:
        _напомнить_александру(session, по_водителям, всего)
        log.info("[declare_remind] предупреждено водителей: %s", len(предупреждены))
    return предупреждены


def _напомнить_александру(session: Session, по_водителям: dict, всего: int) -> None:
    """Вторая сторона: заявки ждут человека, а человек в командировке.

    Пишем в телеграм — там Александра застать проще всего. Молчание телеграма не ломает
    ничего: водитель уже предупреждён, срок идёт своим ходом.
    """
    try:
        from .services import notify_admin_telegram
        имена = []
        for driver_id, долги in list(по_водителям.items())[:5]:
            u: Optional[User] = session.get(User, driver_id)
            rub = sum(d.amount_kop for d in долги) // 100
            имена.append(f"• {(u.name if u else '') or f'#{driver_id}'} — {rub} ₽")
        хвост = "\n".join(имена)
        notify_admin_telegram(
            f"⏳ Завтра закроется такси у {len(по_водителям)} водителей: перевод заявлен, "
            f"подтверждения нет.\n{хвост}\n\nВсего заявок ждёт подтверждения: {всего}.\n"
            f"Реквизиты для сверки: {settings.owner_sbp_phone}"
        )
    except Exception as e:  # noqa: BLE001
        log.warning(f"[declare_remind] admin telegram failed: {e}")
