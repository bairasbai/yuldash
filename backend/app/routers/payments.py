"""Платежи за свои услуги платформы (самозанятый): Boost поездки, платная реклама.

`GET  /boost/plans`              — тарифы поднятия (цены с бэкенда, не хардкод клиента).
`POST /boost/create`            — оплатить поднятие своей поездки → confirmation_url ЮKassa.
`POST /payments/yookassa/webhook` — уведомление ЮKassa: перепроверяем платёж и активируем.
"""
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import func, or_, update
from sqlalchemy.sql.expression import ColumnElement
from sqlmodel import Session, select
from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..db import get_session
from ..errors import herr
from ..features import guard_rideshare
from ..logs import admin_action, log
from ..models import Ad, Payment, Ride, RideStatus, User
from ..payments import BOOST_PLANS, BOOST_WEIGHT as _BOOST_WEIGHT
from ..payments import create_payment, fetch_payment, fetch_yookassa_payment, matches_yookassa_payment, payments_closed
from ..security import current_user, require_telegram_admin
from ..services import notify_admin_telegram
from ..timeutil import utcnow

# Из каких состояний оплата вправе поднять рекламу в эфир. Всё, что снято человеком
# (`rejected` — отклонено, `paused` — снято по жалобе, `archived` — убрано владельцем),
# оплата не воскрешает: это решение модерации, а не вопрос денег (волна 145).
_AD_PAYMENT_CAN_PUBLISH = ("pending_review", "draft", "active", "expired")

router = APIRouter(tags=["payments"])

# Сколько минут неоплаченный счёт на поднятие считается «тем же самым». Окно короткое: человек
# либо платит по QR сразу, либо передумал. Дольше держать нельзя — цена тарифа может смениться.
BOOST_PENDING_REUSE_MIN = 30
_SERVICE_INVOICE_LOCK = 0x5955494E  # YUIN, reserved for first service invoice creation.
_SERVICE_INVOICE_PURPOSES = ("boost", "donate", "support")

# Деньги пришли, а применить их не к чему: наш платёж к этому моменту уже отменён (человек
# заплатил наличными / админ отклонил), а ссылка ЮKassa жила и по ней заплатили. Отменить
# неоплаченный платёж их API не умеет, так что случай реальный, а не выдуманный.
# Статус нужен, чтобы деньги не растворились: по нему видно, кому мы должны вернуть.
REFUND_DUE = "refund_due"


def _handle_unclaimed_payment(session: Session, payment: Payment) -> None:
    """Пришли деньги, которые не к чему применить → возврат, и об этом узнают все стороны.

    Раньше здесь был молчаливый выход. Для человека это выглядело так: заплатил наличными
    водителю, потом случайно открыл старую ссылку и заплатил ещё раз картой — деньги списались,
    в приложении ничего, спросить не у кого. Деньги оставались у платформы, и о долге не знал
    никто, включая нас самих (аудит 2026-08-12, волна 26).

    Что делаем: помечаем платёж как «нужен возврат» (это запись в базе, а не сигнал в воздух),
    открываем человеку обращение в поддержку — оно и есть его нить для разговора — и даём знать
    админу в Telegram. Идемпотентно: повторный вебхук по тому же платежу второго тикета
    не заведёт (гейт по статусу в самом вебхуке).
    """
    from ..models import SupportMessage, SupportSender, SupportTicket
    from ..services import push_notification

    payment.status = REFUND_DUE
    session.add(payment)
    session.commit()

    rub = payment.amount_kop // 100
    payer = session.get(User, payment.user_id)
    lang = (getattr(payer, "language", "") or "ru").lower()
    # Тред поддержки пишем НА ЯЗЫКЕ ЧЕЛОВЕКА: тело сообщения одно, выбрать язык можно только так.
    body_ru = (f"Мы получили от тебя оплату {rub} ₽, которую не к чему применить — эта поездка "
               "уже была оплачена другим способом. Деньги вернём на ту же карту. "
               "Напиши сюда, если возврат не придёт в течение 3 рабочих дней.")
    body_ba = (f"Беҙ һинән {rub} һум түләү алдыҡ, ләкин уны ҡулланырға урын юҡ — был сәфәр "
               "башҡа юл менән түләнгән инде. Аҡсаны шул уҡ картаға ҡайтарабыҙ. "
               "3 эш көнө эсендә ҡайтмаһа, бында яҙ.")
    subject = "Возврат лишней оплаты"
    push_title = ("Вернём лишнюю оплату", "Артыҡ түләүҙе ҡайтарабыҙ")
    push_body = (
        f"Оплата {rub} ₽ пришла, когда поездка уже была оплачена. Деньги вернём на карту.",
        f"{rub} һумлыҡ түләү сәфәр түләнгәндән һуң килде. Аҡсаны картаға ҡайтарабыҙ.",
    )
    admin_reason = "Заказ уже оплачен."
    if payment.purpose == "boost":
        subject = "Күтәртеү өсөн аҡсаны ҡайтарыу" if lang == "ba" else "Возврат за поднятие поездки"
        push_title = ("Возврат за поднятие поездки", "Сәфәрҙе күтәртеү өсөн аҡсаны ҡайтарыу")
        push_body = (
            "Оплата пришла, когда поездку уже нельзя поднять. Поддержка проверит возврат.",
            "Түләү килгәндә сәфәрҙе күтәртеп булмай ине. Ярҙәм хеҙмәте аҡса ҡайтарыуҙы тикшерер.",
        )
        body_ru, body_ba = push_body
        admin_reason = "Оплату за поднятие нельзя применить к поездке."

    try:
        ticket = SupportTicket(user_id=payment.user_id, subject=subject)
        session.add(ticket)
        session.commit()
        session.refresh(ticket)
        session.add(SupportMessage(ticket_id=ticket.id, sender=SupportSender.admin,
                                   body=(body_ba if lang == "ba" else body_ru)))
        session.commit()
        ref_id = ticket.id
    except Exception as e:  # noqa: BLE001 — тред вторичен, отметку о возврате не теряем
        ref_id = None
        log.warning(f"[REFUND] не удалось открыть тред по платежу {payment.id}: {e}")

    push_notification(
        session, payment.user_id, "system",
        *push_title, *push_body,
        ref_kind=("support" if ref_id else ""), ref_id=ref_id,
    )
    refund_action = (
        "Проверь перевод и ответь человеку в поддержке."
        if payment.method == "sbp_manual"
        else "Верни в кабинете ЮKassa, потом ответь человеку в поддержке."
    )
    try:    # админу — best-effort; телефон не шлём (несрочное уведомление, волна 12)
        notify_admin_telegram(
            f"💸 Нужен ВОЗВРАТ: платёж #{payment.id} на {rub} ₽\n"
            f"{admin_reason}\n"
            f"Плательщик: {(payer.name if payer else '—')} (id {payment.user_id})\n"
            + refund_action
        )
    except Exception:  # noqa: BLE001
        pass


@router.get("/boost/plans")
def boost_plans():
    """Тарифы Boost (цена ₽ + длительность). Источник истины — бэкенд."""
    return [
        {"tier": t, "title": title, "price": kop // 100, "hours": hours}
        for t, (title, kop, hours) in BOOST_PLANS.items()
    ]


def _reuse_fresh_pending(
    session: Session, method: str, amount_kop: int, *identity: ColumnElement[bool]
) -> Payment | None:
    """Reuse only fresh, compatible invoices. Any pending invoice may still settle."""
    incompatible = Payment.method != method
    if method == "sbp_manual":
        incompatible = or_(incompatible, Payment.provider_id != "")
    fresh_since = utcnow() - timedelta(minutes=BOOST_PENDING_REUSE_MIN)
    needs_review = or_(incompatible, Payment.amount_kop != amount_kop, Payment.created_at < fresh_since)
    entry = session.exec(
        select(Payment, needs_review.label("needs_review")).where(
            *identity, Payment.status == "pending",
        ).order_by(needs_review.desc(), Payment.id.desc()).limit(1)
    ).first()
    if entry is None:
        return None
    payment, review_required = entry
    if review_required:
        raise herr(
            409,
            f"Платёж №{payment.id} ещё не подтверждён. Проверь его в банке или обратись в поддержку.",
            f"№{payment.id} түләүе әле раҫланмаған. Уны банкта тикшер йәки ярҙам хеҙмәтенә мөрәжәғәт ит.",
            code="prior_invoice_pending",
        )
    return payment


def _reserve_service_invoice(
    session: Session, draft: Payment, *identity: ColumnElement[bool]
) -> tuple[Payment, bool]:
    """Serialize the check and write. Release the reservation before contacting any provider."""
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        session.execute(select(func.pg_advisory_xact_lock(_SERVICE_INVOICE_LOCK, draft.user_id)))
    elif dialect == "sqlite":
        _begin_sqlite_invoice_write(session)
    else:
        raise RuntimeError("Unsupported service invoice database")

    existing = _reuse_fresh_pending(
        session, draft.method, draft.amount_kop,
        Payment.user_id == draft.user_id, Payment.purpose == draft.purpose, *identity,
    )
    if existing is None:
        session.add(draft)
    session.commit()
    return (draft, False) if existing is None else (existing, True)


def _begin_sqlite_invoice_write(session: Session) -> None:
    # Authentication may already have opened a read transaction.
    session.rollback()
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def _lock_service_payment(session: Session, payment_id: int) -> Payment | None:
    if session.get_bind().dialect.name == "sqlite":
        _begin_sqlite_invoice_write(session)
    return session.exec(
        select(Payment).where(Payment.id == payment_id).with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


def _is_service_yookassa(payment: Payment) -> bool:
    return payment.method == "yookassa" and payment.purpose in _SERVICE_INVOICE_PURPOSES


def _start_yookassa(session: Session, payment: Payment, description: str, phone: str) -> dict:
    """Создать платёж в ЮKassa с постоянным ключом нашей строки.

    Таймаут не означает, что провайдер отклонил запрос: он мог создать платёж, а мы потеряли
    только ответ. Поэтому локальную строку нельзя удалять. Помечаем способ ДО похода наружу:
    такая строка не попадёт в ручную СБП-очередь, а повтор использует тот же Payment.id и,
    следовательно, тот же Idempotence-Key у ЮKassa.
    """
    payment.method = "yookassa"
    session.add(payment)
    session.commit()
    try:
        return create_payment(
            payment.amount_kop, description, {"payment_id": str(payment.id)}, customer_phone=phone,
            # Ключ от НАШЕЙ строки платежа: повтор запроса после обрыва сети попадёт
            # в тот же платёж ЮKassa, а не создаст второй на тот же счёт.
            idempotence_key=f"yuldash-payment-{payment.id}",
        )
    except Exception:  # noqa: BLE001 — исход неизвестен: строку/ключ сохраняем для безопасного повтора
        raise herr(503, "Оплата временно недоступна. Попробуй ещё раз.", "Түләү ваҡытлыса эшләмәй. Тағы ҡабатла.")


def _mark_succeeded(payment: Payment) -> None:
    """Платёж применён: ставим статус И МОМЕНТ применения.

    `created_at` — когда человек НАЖАЛ «оплатить», а не когда деньги дошли. Сверка
    (`ledger.reconcile`) сравнивала начисления с оплатами по этой дате, и обычная ночная
    оплата (нажал в 23:58, деньги пришли в 00:03) давала −1000 ₽ вчера и +1000 ₽ сегодня
    при полном порядке с деньгами. Прибор, который краснеет сам по себе, перестают читать —
    и настоящую поломку он уже никому не покажет (аудит 2026-08-12, волна 27).
    """
    payment.status = "succeeded"
    payment.settled_at = utcnow()


def _activate_payment(session: Session, payment: Payment) -> None:
    """Применить оплаченный платёж (идемпотентно, только из pending).

    M3: блокируем строку платежа (FOR UPDATE) — webhook/поллинг/админ могут прийти параллельно.
    C1: для ДЕНЕЖНЫХ/идемпотентных эффектов (начисление водителю, гашение комиссии/долга)
    эффект и succeeded сохраняются одной транзакцией. Внутренний commit эффекта снял бы
    Payment lock раньше статуса и позволил бы отклонить уже применённый платёж.
    Для АДДИТИВНЫХ эффектов (boost/ad/подписка) succeeded задаётся первым в памяти;
    эффект и статус также сохраняются под тем же lock одним commit."""
    locked = session.exec(
        select(Payment).where(Payment.id == payment.id).with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if locked is None:
        return
    payment = locked
    # Применяем ТОЛЬКО из pending. Раньше гейт стоял лишь на succeeded, и ОТМЕНЁННЫЙ платёж
    # спокойно оживал (аудит 2026-08-07): пассажир создал безнал, передумал и заплатил налом
    # → у нас платёж canceled, но ссылка ЮKassa жива (отменить неоплаченный pending их API не
    # умеет). Оплата по старой ссылке приходила вебхуком, платёж становился succeeded, а
    # начисление уже не срабатывало (заказ оплачен налом) — деньги у платформы, водителю ноль.
    # Тот же путь у админа: /admin/payments/{id}/reject, а потом /confirm.
    if payment.status != "pending":
        return
    # Эффект и статус — одна транзакция; Payment → заказ/бронь — общий порядок lock.
    if payment.purpose == "ride" and payment.order_id is not None:
        from .. import ledger
        result = ledger.settle_instant_order(session, payment.order_id, payment.method or "yookassa", payment.amount_kop,
                                            commit=False)
        if result != "settled":
            # "already" (заказ оплачен ДРУГИМ платежом/налом, пока этот шёл к провайдеру) или
            # "skip" (заказ пропал/без водителя) — деньги пришли, а применить их уже некуда.
            # Раньше здесь всё равно ставился succeeded: пассажир платил, провайдер подтверждал,
            # а водителю ничего не начислялось и никто — ни человек, ни админ — об этом не узнавал
            # (след оставался только в ledger.reconcile как молчаливое расхождение). Это ровно тот
            # случай, ради которого написан _handle_unclaimed_payment.
            _handle_unclaimed_payment(session, payment)
            return
        _mark_succeeded(payment); session.add(payment); session.commit()
        return
    if payment.purpose == "booking" and payment.booking_id is not None:
        from .. import ledger
        result = ledger.settle_booking(session, payment.booking_id, payment.method or "yookassa", payment.amount_kop,
                                      commit=False)
        if result != "settled":
            _handle_unclaimed_payment(session, payment)
            return
        _mark_succeeded(payment); session.add(payment); session.commit()
        return
    if payment.purpose == "courier_commission":
        # Курьер оплатил накопленную комиссию → помечаем paid его доставленные неоплаченные заказы,
        # но ТОЛЬКО те, что вошли в причинный ID-снимок суммы (время — fallback старых строк). Иначе
        # доставки, сделанные в окне между «жму оплатить» и подтверждением, погасились бы бесплатно.
        # Идемпотентно (только ещё неоплаченные). Новые доставки останутся к оплате следующим платежом.
        # Тип доставки обязателен: сумма к оплате считается ТОЛЬКО по курьерским заказам
        # (_commission_owed_kop), а гасились раньше все подряд — вместе с попутными. Курьер
        # платил 50 ₽ своего долга, и заодно списывалась комиссия по попутной доставке на 300 ₽,
        # которую платформа не получала никогда (аудит 2026-08-08, волна 157). Список типов —
        # тот же, что у расчёта долга, не копия: две копии одного списка разъедутся.
        from ..models import ParcelDelivery
        from .courier import _COURIER_TYPES, _courier_snapshot_ids
        snapshot_ids = _courier_snapshot_ids(payment)
        if snapshot_ids:
            snapshot_condition = ParcelDelivery.id.in_(snapshot_ids)
        elif snapshot_ids == ():
            # Повреждение постоянного снимка — ошибка целостности. Не ставим succeeded и не
            # прощаем произвольные доставки: провайдер/webhook сможет повторить после ремонта.
            raise RuntimeError("invalid courier payment snapshot marker")
        else:
            snapshot_condition = ParcelDelivery.delivered_at <= payment.created_at
        rows = session.exec(
            select(ParcelDelivery).where(
                ParcelDelivery.courier_id == payment.user_id,
                ParcelDelivery.status == "delivered",
                ParcelDelivery.delivery_type.in_(_COURIER_TYPES),
                ParcelDelivery.commission_paid == False,  # noqa: E712
                snapshot_condition,
            )
        ).all()
        for pd in rows:
            pd.commission_paid = True
            session.add(pd)
        _mark_succeeded(payment); session.add(payment); session.commit()
        return
    if payment.purpose == "taxi_debt":
        # Таксист оплатил недельную комиссию картой → гасим долг СТРОГО по причинному ID-снимку
        # состава счёта (Payment.tier, taxi_debt_snapshot_ids — лист 1.1), тем же приёмом, что
        # courier_commission выше (_courier_snapshot_ids). Долг, начисленный ПОСЛЕ выставления
        # счёта, в снимок не входит — и так не трогается (`id.in_(snapshot_ids)` его не видит).
        # Платёж без снимка (исторический формат, до этой правки) — как раньше, по времени.
        from .. import debt as debt_mod
        from ..models import CommissionDebt, DebtStatus
        snapshot_ids = debt_mod.taxi_debt_snapshot_ids(payment)
        if snapshot_ids == ():
            # Маркер нашего формата, но повреждён — состав счёта неизвестен. Fail-closed, как
            # у курьера: не гасим и не возвращаем вслепую, платёж остаётся pending — webhook/
            # поллинг повторят попытку после ремонта данных.
            raise RuntimeError("invalid taxi debt payment snapshot marker")
        if snapshot_ids is None:
            # Платёж без маркера (создан до листа 1.1): состав — по времени создания платежа,
            # читаем его ОДИН раз и дальше идём тем же путём, что снимок (лист 1.2d). Раньше
            # отдельная `mark_all_paid` писала «оплачено» вслепую: долг, прощённый или закрытый
            # кошельком между её чтением и записью, карта оплачивала второй раз без возврата.
            snapshot_ids = debt_mod.legacy_taxi_debt_bill_ids(session, payment.user_id, payment.created_at)
        if snapshot_ids:
            now = utcnow()
            # Атомарный UPDATE с условием ПРЯМО в WHERE — ядро защиты от гонки с
            # /admin/debts/{id}/forgive (routers/debt.py, чужой файл): ни тот путь, ни этот
            # не берут общий лок на строку долга, оба решают «ещё не paid?» в своей транзакции.
            # WHERE status != paid атомарен на уровне СУБД: если форгив успел закоммититься
            # раньше нас, долг сюда уже не попадёт — мы не перезатираем его отметку прощения
            # своим «оплачено картой», и не выдаём эту поездку за реально собранную комиссию.
            # RETURNING(id) говорит РОВНО какие долги закрыли МЫ — остальные ID снимка (там,
            # где статус уже был paid ДО этого UPDATE — простили, подтвердили СБП и т.п., пока
            # счёт висел у банка) идут на возврат ниже: деньги за них списаны картой ВТОРОЙ раз.
            closed_ids = set(session.execute(
                update(CommissionDebt)
                .where(CommissionDebt.driver_id == payment.user_id,
                      CommissionDebt.id.in_(snapshot_ids),
                      CommissionDebt.status != DebtStatus.paid)
                .values(status=DebtStatus.paid, confirmed_at=now)
                .returning(CommissionDebt.id)
            ).scalars().all())
            already_paid_ids = [i for i in snapshot_ids if i not in closed_ids]
            if already_paid_ids:
                for d in session.exec(
                    # Только долги ЭТОГО водителя: чужой ID в снимке (повреждённые данные) не
                    # должен превращаться в возврат чужой суммы (leaf-1.2c).
                    select(CommissionDebt).where(CommissionDebt.id.in_(already_paid_ids),
                                                 CommissionDebt.driver_id == payment.user_id)
                ).all():
                    # Ключ — платёж и долг, НЕ заказ (leaf-1.2c): у долга без заказа (пассажир
                    # удалил аккаунт) ключ по заказу был общим на всех водителей, а
                    # `refund:order:N` занят возвратом по жалобе «не заплатили» — это другой
                    # платёж водителя. Идемпотентно (SAVEPOINT внутри), не коммитит сам —
                    # безопасно в ЭТОЙ же транзакции успеха платежа.
                    debt_mod.refund_commission_to_wallet(
                        session, payment.user_id, d.amount_kop, order_id=d.order_id,
                        ext_id=debt_mod.taxi_debt_refund_ext_id(payment.id, d.id),
                        note=debt_mod.TAXI_DEBT_REFUND_NOTE,
                    )
        _mark_succeeded(payment); session.add(payment); session.commit()
        return
    if payment.purpose == "boost" and not _apply_boost_to_active_ride(session, payment):
        _handle_unclaimed_payment(session, payment)
        return
    # Сервис и статус сохраняем одной транзакцией. Донат и поддержка меняют только статус.
    _mark_succeeded(payment)
    session.add(payment)
    if payment.purpose == "ad" and payment.ad_id is not None:
        ad = session.get(Ad, payment.ad_id)
        if ad:
            # Оплата ВОЗВРАЩАЕТ в эфир только то, что оттуда не выгоняли (волна 125).
            # Раньше подтверждение старого платежа воскрешало объявление, снятое модерацией
            # за обман: случайный тап «✅ Подтвердить» по вчерашнему счёту — и снятая реклама
            # снова в ленте района.
            #
            # Волна 125 запретила воскрешать только `rejected`. А снимают рекламу по жалобе
            # ДРУГОЙ кнопкой — «приостановить» (`paused`), и её оплата спокойно возвращала
            # в ленту (аудит 2026-08-08, волна 145). Список «откуда можно поднять» теперь явный:
            # всё остальное оплата продлевает по сроку, но статуса не трогает.
            # A partner who resubmitted edited content still needs a moderation decision.
            publishable = _AD_PAYMENT_CAN_PUBLISH if ad.owner_id is None else ("active", "expired")
            if ad.status in publishable:
                ad.status = "active"
            # Срок показа отсчитываем от ОПЛАТЫ (go-live), а не от одобрения модерацией:
            # партнёр получает полный оплаченный период, даже если оплатил не сразу
            # (и если окно от одобрения успело истечь — оплата даёт свежий период).
            if ad.period_days > 0:
                now = utcnow()
                # Продление (волна 116) добавляет период К ОСТАТКУ — как у подписки бизнеса.
                # Иначе человек, оплативший заранее, терял бы недоиспользованные дни: заплатил
                # за месяц, продлил за неделю до конца — и остаток сгорел.
                if payment.tier == "renew" and ad.ends_at and ad.ends_at > now:
                    ad.ends_at = ad.ends_at + timedelta(days=ad.period_days)
                else:
                    ad.starts_at = now
                    ad.ends_at = now + timedelta(days=ad.period_days)
            session.add(ad)
    elif payment.purpose == "partner_sub" and payment.partner_id is not None:
        # Подписка бизнеса «Скидки по пути» (M1). Продление добавляет период к остатку
        # (как реклама даёт полный оплаченный период): если подписка ещё активна —
        # считаем от её конца, иначе от now. Тариф зафиксирован в payment.tier.
        from ..models import Partner
        from .coupons import PARTNER_PLANS
        partner = session.get(Partner, payment.partner_id)
        plan = PARTNER_PLANS.get(payment.tier)
        if partner and plan:
            now = utcnow()
            активна = bool(partner.subscription_until and partner.subscription_until > now)
            base = partner.subscription_until if активна else now
            partner.subscription_until = base + timedelta(days=plan["period_days"])
            # Докупка не понижает тариф, пока действует более дорогой (аудит 2026-08-08,
            # волна 164). Бизнес на «Премиуме» покупал месяц «Базового» — и терял премиум-место
            # на витрине немедленно, заплатив за это ещё 990 ₽. То же самое чинили у поднятия
            # поездки (волна 151): человек доплачивает, чтобы получить больше, а не меньше.
            # Срок при этом складывается как раньше — оплаченные дни не сгорают.
            текущий = PARTNER_PLANS.get(partner.subscription_plan or "")
            дешевле = bool(активна and текущий
                           and int(plan["amount_kop"]) < int(текущий["amount_kop"]))
            if not дешевле:
                partner.subscription_plan = payment.tier
            # Оплата не понижает статус одобренного бизнеса, но и НЕ реанимирует отклонённого,
            # и НЕ публикует непрочитанное (волна 145). Правка текста карточки снимает её
            # с витрины обратно в `pending` — это и есть защита от подмены после проверки.
            # А подтверждение старого счёта делало `active` из любого статуса, кроме
            # `rejected`: бизнес нажимал «продлить», потом переписывал текст на «БЫСТРЫЕ ДЕНЬГИ
            # ПОД 0%, пиши 8 917…», и админ, подтверждая ПОСТУПЛЕНИЕ ДЕНЕГ, одним тапом
            # публиковал текст, которого никто не читал.
            #
            # Деньги и модерация — разные решения. Оплата продлевает срок всегда; в витрину
            # возвращает только то, что оттуда не убирали.
            if partner.status == "active":
                partner.status = "active"
            else:
                # Деньги пришли, а бизнеса в витрине нет — так и задумано (отклонён модерацией
                # или ждёт перепроверки текста), но молча оставлять оплату нельзя: об этом
                # не узнавал никто (аудит 2026-09-02). Админ решает: вернуть деньги,
                # пересмотреть отказ или добить проверку.
                notify_admin_telegram(
                    "⚠️ Оплата есть, а бизнеса в витрине нет" + chr(10)
                    + f"Бизнес: «{partner.name}» (id {partner.id}), статус {partner.status}" + chr(10)
                    + f"Платёж: {payment.id} на {payment.amount_kop // 100} ₽, тариф {payment.tier}" + chr(10)
                    + f"Срок подписки продлён до {partner.subscription_until:%d.%m.%Y}" + chr(10) * 2
                    + "Реши: вернуть деньги, пересмотреть отказ или закончить проверку."
                )
            session.add(partner)
    session.commit()
    _tell_about_payment(session, payment, ok=True)


def _apply_boost_to_active_ride(session: Session, payment: Payment) -> bool:
    ride = session.exec(
        select(Ride).where(Ride.id == payment.ride_id).with_for_update().execution_options(populate_existing=True)
    ).one_or_none()
    plan = BOOST_PLANS.get(payment.tier)
    if ride is None or ride.status != RideStatus.active or ride.driver_id != payment.user_id or plan is None:
        return False

    now = utcnow()
    # Докупка добавляет время к остатку и сохраняет более заметный действующий тариф.
    starts_at = max(ride.boosted_until, now) if ride.boosted_until else now
    ride.boosted_until = starts_at + timedelta(hours=plan[2])
    if _BOOST_WEIGHT.get(payment.tier, 0) >= _BOOST_WEIGHT.get(ride.boost_tier or "", 0):
        ride.boost_tier = payment.tier
    session.add(ride)
    return True


def _sync_provider_status(
    session: Session, payment: Payment, *, refresh_pending: bool = False,
) -> tuple[Payment, dict | None]:
    """Сверить локальный платёж с достоверным статусом ЮKassa под блокировкой строки.

    Только два ответа провайдера меняют наши деньги: succeeded применяет платёж, canceled
    окончательно закрывает ещё pending-счёт. Pending и ошибка сети ничего локально не меняют.
    Внешний HTTP выполняем без DB-lock; строку блокируем и принудительно обновляем только перед
    terminal-переходом, чтобы polling и webhook не применили stale-состояние из identity map.
    """
    provider_id = payment.provider_id
    after_sbp_switch = settings.payments_provider == "sbp_manual"
    needs_evidence = _is_service_yookassa(payment) and (after_sbp_switch or settings.is_prod)
    if (
        payment.status in ("succeeded", REFUND_DUE)
        or not provider_id
        or (after_sbp_switch and not _is_service_yookassa(payment))
    ):
        return payment, None
    try:
        fetch = fetch_yookassa_payment if needs_evidence else fetch_payment
        info = fetch(provider_id)
    except Exception:  # noqa: BLE001 — неизвестный исход: локальный статус сохраняем для ретрая
        return payment, None

    if needs_evidence and (
        not isinstance(info, dict)
        or not matches_yookassa_payment(info, provider_id, payment.id, payment.amount_kop)
    ):
        return payment, None

    provider_status = (info or {}).get("status")
    terminal = provider_status in ("succeeded", "canceled")
    if not terminal and not (refresh_pending and provider_status == "pending"):
        return payment, info

    if _is_service_yookassa(payment):
        locked = _lock_service_payment(session, payment.id)
    else:
        locked = session.exec(
            select(Payment).where(Payment.id == payment.id).with_for_update()
            .execution_options(populate_existing=True)
        ).one_or_none()
    if locked is None:
        if refresh_pending:
            raise _provider_payment_conflict()
        return payment, None
    if locked.status in ("succeeded", REFUND_DUE):
        return locked, info
    if locked.provider_id != provider_id or (
        needs_evidence and (
            not _is_service_yookassa(locked)
            or not matches_yookassa_payment(info, provider_id, locked.id, locked.amount_kop)
        )
    ):
        return locked, None
    if terminal:
        _apply_provider_terminal(session, locked, provider_status)
    return locked, info


def _apply_provider_terminal(session: Session, payment: Payment, provider_status: str) -> None:
    if provider_status == "succeeded":
        if payment.status == "pending":
            _activate_payment(session, payment)
        else:
            _handle_unclaimed_payment(session, payment)
    elif provider_status == "canceled" and payment.status == "pending":
        payment.status = "canceled"
        session.add(payment)
        session.commit()


def _finish_service_payment_start(session: Session, payment_id: int, result: dict) -> dict:
    payment = _lock_service_payment(session, payment_id)
    provider_id = result["provider_id"]
    if payment is None or not provider_id or payment.provider_id not in ("", provider_id):
        raise _provider_payment_conflict()
    if payment.status == "pending":
        payment.provider_id = provider_id
        session.add(payment)
        if result["status"] in ("succeeded", "canceled"):
            _apply_provider_terminal(session, payment, result["status"])
        else:
            session.commit()
    return _service_payment_response(payment, result)


def _service_payment_response(payment: Payment, provider_result: dict | None) -> dict:
    if payment.status == "canceled":
        raise herr(409, "ЮKassa отменила счёт. Можно оплатить заново.",
                   "ЮKassa иҫәпте ғәмәлдән сығарҙы. Яңынан түләп була.", code="provider_invoice_canceled")
    if payment.status == REFUND_DUE:
        raise herr(409, "Оплата пришла. Поддержка проверит возврат.",
                   "Түләү килде. Ярҙәм хеҙмәте аҡса ҡайтарыуҙы тикшерер.", code="provider_refund_due")
    response = {"status": payment.status, "method": "yookassa", "payment_id": payment.id}
    if payment.status == "pending":
        confirmation_url = _service_confirmation_url((provider_result or {}).get("confirmation_url"))
        if not confirmation_url:
            raise herr(409, "Счёт ещё проверяется. Попробуй чуть позже.",
                       "Иҫәп әле тикшерелә. Бер аҙҙан ҡабатлап ҡара.", code="prior_invoice_pending")
        response["confirmation_url"] = confirmation_url
    return response


def _service_confirmation_url(value: object) -> str | None:
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 or char == "\\" for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and parsed.username is None and parsed.password is None:
            return value
    except ValueError:
        return None
    return None


def _start_or_resume_service_payment(session: Session, payment: Payment, description: str, phone: str) -> dict:
    if payment.provider_id:
        payment, info = _sync_provider_status(session, payment, refresh_pending=True)
        return _service_payment_response(payment, info)
    result = _start_yookassa(session, payment, description, phone)
    return _finish_service_payment_start(session, payment.id, result)


def _provider_payment_conflict():
    return herr(
        409,
        "Состояние платежа изменилось или его не удалось подтвердить. Обнови данные.",
        "Түләү торошо үҙгәрҙе йәки уны раҫлап булманы. Мәғлүмәтте яңырт.",
        code="provider_payment_conflict",
    )


# Что человек получает за деньги — своими словами, для уведомления.
_PAID_TEXT = {
    "boost": ("Оплата получена — объявление поднято в ленте 💚",
              "Түләү ҡабул ителде — иғлан таҫмала өҫкә күтәрелде 💚"),
    "ad": ("Оплата получена — реклама опубликована 💚",
           "Түләү ҡабул ителде — реклама баҫылды 💚"),
    "partner_sub": ("Оплата получена — подписка продлена 💚",
                    "Түләү ҡабул ителде — яҙылыу оҙайтылды 💚"),
    "donate": ("Спасибо за поддержку 💚 Перевод получен.",
               "Ярҙамың өсөн рәхмәт 💚 Күсереү ҡабул ителде."),
    "taxi_debt": ("Комиссия закрыта — такси снова доступно 💚",
                  "Комиссия ябылды — такси кире асыҡ 💚"),
    "courier_commission": ("Комиссия курьера закрыта 💚",
                           "Курьер комиссияһы ябылды 💚"),
}


def _tell_about_payment(session: Session, payment: Payment, ok: bool) -> None:   # noqa: D401
    """Сказать человеку, чем кончился его перевод.

    Переводы у нас «на доверии»: человек отправляет деньги по СБП и ждёт, пока админ увидит
    поступление и нажмёт кнопку. Ни подтверждение, ни отказ не доходили до него никак —
    ни одного уведомления на всём пути (аудит 2026-08-08, волна 84).

    Для человека это выглядит так: заплатил и смотришь в приложение, пытаясь понять, сработало
    или нет. А если админ отклонил («перевод не нашли»), не происходит вообще ничего: человек
    уверен, что оплатил, и ждёт неделю. Деньги — то место, где тишина обходится дороже всего.

    Карточные платежи включаются вебхуком, без участия админа, — поэтому текст живёт здесь,
    в общей точке успеха, а не в админской ручке.
    """
    from ..services import push_notification   # локальный импорт: services тянет роутеры на старте
    ru_ba = _PAID_TEXT.get(payment.purpose or "")
    if ok and ru_ba is None:
        return   # служебные (ride/booking) человек и так видит по состоянию поездки
    if ok:
        title = ("Оплата получена", "Түләү ҡабул ителде")
        body = ru_ba
    else:
        title = ("Перевод не нашли", "Күсереү табылманы")
        body = ("Мы не увидели перевод. Если ты платил — напиши в поддержку, разберёмся 💚",
                "Күсереүҙе күрмәнек. Түләгән булһаң — ярҙам хеҙмәтенә яҙ, асыҡлайбыҙ 💚")
    # Уведомление должно ВЕСТИ туда, где человек увидит результат своих денег: поднятие —
    # в его поездку, реклама — в кабинет объявлений, подписка — в «Мой бизнес», комиссия —
    # в кабинет водителя. Донат никуда не ведёт: там нечего смотреть, это просто спасибо.
    # Вида «payment» приложение не знает — тапнув по такому пушу, человек упёрся бы в пустоту
    # (поймал сторож `test_notifications_lead_somewhere`).
    ref_kind, ref_id = {
        "boost": ("ride", payment.ride_id),
        "ad": ("ad", payment.ad_id),
        "partner_sub": ("partner", payment.partner_id),
        "taxi_debt": ("debt", payment.user_id),
        "courier_commission": ("debt", payment.user_id),
    }.get(payment.purpose or "", ("", None))
    push_notification(
        session, payment.user_id, "system",
        title[0], title[1], body[0], body[1],
        ref_kind=ref_kind, ref_id=ref_id,
    )


def _notify_new_payment(session: Session, payment: Payment) -> None:
    """Telegram админу о новой заявке на оплату (СБП): сверь карту → подтверди в кабинете."""
    payer = session.get(User, payment.user_id)
    who = (payer.name if payer and payer.name else "—") + (f" · {payer.phone}" if payer and payer.phone else "")
    label = {"boost": "Буст", "donate": "Донат", "support": "Поддержка", "ad": "Реклама",
             "courier_commission": "Комиссия курьера"}.get(payment.purpose, payment.purpose)
    notify_admin_telegram(
        (
            f"💳 Новая оплата СБП\n"
            f"ID: {payment.id}\n"
            f"Тип: {label}\n"
            f"Сумма: {payment.amount_kop // 100} ₽\n"
            f"От: {who}\n\n"
            "Сначала проверь поступление в банке, потом подтверди здесь."
        ),
        reply_markup={
            "inline_keyboard": [[
                {"text": "✅ Подтвердить", "callback_data": f"pay:ok:{payment.id}"},
                {"text": "❌ Отклонить", "callback_data": f"pay:no:{payment.id}"},
            ]]
        },
    )


class BoostFreeIn(BaseModel):
    ride_id: int


@router.post("/boost/free")
def boost_free(body: BoostFreeIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Поднять СВОЮ поездку бесплатно за реферальный бонус (1 бонус = 24ч поднятия)."""
    # Порядок замков Ride → User — как у «Снять поездку» (`rides.cancel_ride`: Ride → Booking → User,
    # проверка плана 24.10.2026). Раньше здесь сначала запиралась строка водителя, а поездка писалась
    # без замка: встречная отмена давала взаимную блокировку на PostgreSQL, а подъём ложился поверх
    # только что снятой поездки — бонус сгорал. Теперь поездку перечитываем под замком и проверяем, что
    # она ещё живая.
    ride = session.exec(select(Ride).where(Ride.id == body.ride_id).with_for_update()
                        .execution_options(populate_existing=True)).first()
    if not ride or ride.driver_id != user.id:
        raise herr(403, "Это не твоя поездка", "Был һинең сәфәрең түгел")
    guard_rideshare(ride.category)
    # Поднимать можно только живую поездку (аудит 2026-08-08, волна 153). Платный путь это
    # проверял, бесплатный — нет: бонус (по прайсу 50 ₽) сгорал на отменённой поездке, которую
    # всё равно никто не увидит. Человек тратил награду за приведённого друга в пустоту.
    if ride.status != RideStatus.active:
        raise herr(400, "Поездка неактивна", "Сәфәр әүҙем түгел")
    # Списание бонуса под row-lock (как book()): два параллельных free-boost не потратят
    # один и тот же бонус дважды (иначе гонка read-modify-write → 2 бесплатных подъёма, кредиты в минус).
    locked = session.exec(select(User).where(User.id == user.id).with_for_update()
                          .execution_options(populate_existing=True)).one()
    if locked.referral_credits < 1:
        raise herr(400, "Нет бонусов", "Бонус юҡ")
    locked.referral_credits -= 1
    # Как и у платного поднятия — добавляем к остатку, а не обрезаем (волна 151).
    сейчас = utcnow()
    основа = (ride.boosted_until
              if (ride.boosted_until and ride.boosted_until > сейчас) else сейчас)
    ride.boosted_until = основа + timedelta(hours=24)
    if not ride.boost_tier:
        ride.boost_tier = "free"
    session.add(ride)
    session.add(locked)
    session.commit()
    return {"ok": True, "credits": locked.referral_credits}


class BoostIn(BaseModel):
    ride_id: int
    tier: str


@router.post("/boost/create")
def boost_create(body: BoostIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Создать платёж за поднятие СВОЕЙ поездки. dev/mock → активируем сразу;
    yookassa → возвращаем confirmation_url (оплата → вебхук активирует)."""
    plan = BOOST_PLANS.get(body.tier)
    if not plan:
        raise herr(400, "Неизвестный тариф", "Билдәһеҙ тариф")
    ride = session.get(Ride, body.ride_id)
    if not ride:
        raise herr(404, "Поездка не найдена", "Сәфәр табылманы")
    if ride.driver_id != user.id:
        raise herr(403, "Поднять можно только свою поездку", "Тик үҙ сәфәреңде күтәреп була")
    guard_rideshare(ride.category)
    if ride.status != RideStatus.active:
        raise herr(400, "Поездка неактивна", "Сәфәр актив түгел")
    # В проде mock = «оплата» без денег, неизвестный провайдер — тоже → не выдаём бесплатный boost.
    if payments_closed():
        raise herr(503, "Оплата скоро будет доступна", "Түләү оҙаҡламай мөмкин буласаҡ")

    method = "sbp_manual" if settings.payments_provider == "sbp_manual" else "yookassa"
    title, amount_kop, _hours = plan
    draft = Payment(user_id=user.id, purpose="boost", ride_id=ride.id, tier=body.tier,
                    amount_kop=amount_kop, method=method)
    payment, reused = _reserve_service_invoice(
        session, draft, Payment.ride_id == draft.ride_id, Payment.tier == draft.tier,
    )

    # СБП-перевод по номеру: платёж висит pending, активирует админ после получения денег.
    if method == "sbp_manual":
        if not reused:      # админа зовём один раз на счёт, а не на каждый тап
            _notify_new_payment(session, payment)
        return {
            "status": "pending", "method": "sbp_manual", "payment_id": payment.id,
            "amount": amount_kop // 100,
            "payee": {"phone": settings.sbp_phone, "bank": settings.sbp_bank, "name": settings.sbp_name},
        }

    # mock/yookassa. user.phone реальный (current_user не пускает плейсхолдер) → на него ЮKassa шлёт чек.
    response = _start_or_resume_service_payment(session, payment, f"Юлдаш · {title}", user.phone)
    if response["status"] == "succeeded":
        session.refresh(ride)
        response["boosted_until"] = ride.boosted_until
    return response


class DonateIn(BaseModel):
    amount: int   # сумма доната, ₽


@router.post("/donate")
def donate_create(body: DonateIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Донат на платформу. Интерим (до ЮKassa): СБП-перевод вручную → заявка админу на подтверждение.
    Подтверждённые донаты идут в счётчик (/admin/payments/summary)."""
    amount = body.amount
    if amount < 10 or amount > 100000:
        raise herr(400, "Сумма доната — от 10 до 100000 ₽", "Ярҙам суммаһы — 10-дан 100000 ₽-ға тиклем")
    if payments_closed():
        raise herr(503, "Оплата скоро будет доступна", "Түләү оҙаҡламай мөмкин буласаҡ")

    method = "sbp_manual" if settings.payments_provider == "sbp_manual" else "yookassa"
    draft = Payment(user_id=user.id, purpose="donate", amount_kop=amount * 100, method=method)
    payment, reused = _reserve_service_invoice(session, draft, Payment.amount_kop == draft.amount_kop)

    if method == "sbp_manual":
        if not reused:      # админа зовём один раз на счёт, а не на каждый тап
            _notify_new_payment(session, payment)
        return {
            "status": "pending", "method": "sbp_manual", "payment_id": payment.id,
            "amount": amount,
            "payee": {"phone": settings.sbp_phone, "bank": settings.sbp_bank, "name": settings.sbp_name},
        }

    return _start_or_resume_service_payment(session, payment, "Юлдаш · донат", user.phone)


# ----------------------------- «Поддержать Юлдаш» (добровольная поддержка платформы) -----------------------------
# Пресеты берёт клиент (кнопки 20/50/100 ₽), но границы валидирует СЕРВЕР — клиенту не верим.
SUPPORT_MIN_KOP = 1000        # 10 ₽ — нижняя граница (символическая поддержка)
SUPPORT_MAX_KOP = 500_000     # 5000 ₽ — верхняя граница (защита от опечатки/фрода)


class SupportDonateIn(BaseModel):
    amount_kop: int   # сумма поддержки, целые копейки (деньги — только int)


@router.post("/support/donate")
def support_donate(body: SupportDonateIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """«Поддержать Юлдаш» — ДОБРОВОЛЬНАЯ поддержка платформы (не обязательная, не за проезд).

    Это доход платформы, а НЕ водителю: ledger НЕ трогаем (purpose=support → _activate_payment
    только помечает succeeded). Оплата через ту же ЮKassa-инфру, что boost/донат; без ключей —
    СБП-перевод по номеру (подтверждает админ). Идемпотентно на уровне денег: повторный webhook
    по тому же provider_id → no-op (payment уже succeeded), задвоения нет."""
    amount_kop = body.amount_kop
    if amount_kop < SUPPORT_MIN_KOP or amount_kop > SUPPORT_MAX_KOP:
        raise herr(400,
                   f"Сумма поддержки — от {SUPPORT_MIN_KOP // 100} до {SUPPORT_MAX_KOP // 100} ₽",
                   f"Ярҙам суммаһы — {SUPPORT_MIN_KOP // 100} һумдан {SUPPORT_MAX_KOP // 100} һумға тиклем")
    if payments_closed():
        raise herr(503, "Оплата скоро будет доступна", "Түләү оҙаҡламай мөмкин буласаҡ")

    method = "sbp_manual" if settings.payments_provider == "sbp_manual" else "yookassa"
    draft = Payment(user_id=user.id, purpose="support", amount_kop=amount_kop, method=method)
    payment, reused = _reserve_service_invoice(session, draft, Payment.amount_kop == draft.amount_kop)

    # СБП-перевод по номеру: платёж висит pending, подтверждает админ после получения денег.
    if method == "sbp_manual":
        if not reused:      # админа зовём один раз на счёт, а не на каждый тап
            _notify_new_payment(session, payment)
        return {
            "status": "pending", "method": "sbp_manual", "payment_id": payment.id,
            "amount": amount_kop // 100,
            "payee": {"phone": settings.sbp_phone, "bank": settings.sbp_bank, "name": settings.sbp_name},
        }

    return _start_or_resume_service_payment(session, payment, "Юлдаш · поддержка платформы", user.phone)
@router.get("/payments/{payment_id}/status")
def payment_status(payment_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Статус СВОЕГО платежа — клиент поллит после возврата из браузера ЮKassa (ON_RESUME экрана).

    Подтверждение go-live не должно зависеть только от вебхука (он может задержаться/не дойти):
    перепроверяем статус по сохранённому provider_id. Для сервисных счетов сверка
    доступна и после перехода на ручной СБП.
    Владелец — только сам плательщик (чужой платёж → 404, не раскрываем существование)."""
    payment = session.get(Payment, payment_id)
    if not payment or payment.user_id != user.id:
        raise herr(404, "Платёж не найден", "Түләү табылманы")
    # Дверей к «деньги пришли» две: вебхук и вот эта перепроверка. Отменённый платёж раньше
    # сюда не заходил вовсе — то есть если вебхук не дошёл (а он может), поздняя оплата
    # оставалась незамеченной и по второму пути тоже (аудит 2026-08-12, волна 26).
    can_sync = settings.payments_provider == "yookassa" or (
        settings.payments_provider == "sbp_manual" and _is_service_yookassa(payment)
    )
    if can_sync:
        payment, _ = _sync_provider_status(session, payment)
    boosted_until = None
    if payment.purpose == "boost" and payment.ride_id is not None:
        ride = session.get(Ride, payment.ride_id)
        boosted_until = ride.boosted_until if ride else None
    return {"payment_id": payment.id, "status": payment.status, "purpose": payment.purpose, "boosted_until": boosted_until}


# ----------------------------- Админ: подтверждение СБП-переводов -----------------------------
@router.get("/admin/payments/pending")
def admin_pending_payments(user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Список ожидающих подтверждения платежей (СБП). Для админа.

    Платежи, созданные у провайдера (provider_id != ''), сюда НЕ попадают: их судьбу знает только
    вебхук/перепроверка ЮKassa. Иначе после флипа на yookassa в списке висели бы карточные pending,
    и случайный тап «подтвердить» начислил бы водителю деньги, которых не было.

    Поездка/бронь сюда тоже не должны попадать (для них СБП-«на доверии» не предусмотрен — только
    ЮKassa), и фильтр method != 'yookassa' это уже обеспечивает: Payment(purpose=ride/booking)
    получает method='yookassa' СРАЗУ при создании строки (см. _pay_cashless), ни на миг не
    становясь «сиротой» с method='card'/'sbp'. Строго историческое исключение: до этой правки
    существовали непомеченные ручные строки за бронь (см. test_manual_payment_terminal_confirmation.py
    ::legacy_booking) — их сюда по-прежнему пускаем намеренно, не задним числом."""
    rows = session.exec(select(Payment).where(
        Payment.status == "pending", Payment.provider_id == "", Payment.method != "yookassa",
    ).order_by(Payment.id.desc())).all()
    out = []
    for p in rows:
        payer = session.get(User, p.user_id)
        name = (payer.name if payer else "")
        note = ""
        if p.purpose == "ad" and p.ad_id is not None:
            ad = session.get(Ad, p.ad_id)
            if ad:
                name = ad.partner_name or name      # для рекламы в очереди показываем партнёра
                note = ad.title
        elif p.purpose == "boost" and p.ride_id is not None:
            note = f"Поездка #{p.ride_id}"
        out.append({
            "payment_id": p.id, "purpose": p.purpose, "tier": p.tier,
            "amount": p.amount_kop // 100, "ride_id": p.ride_id, "note": note,
            "payer_name": name, "payer_phone": (payer.phone if payer else ""),
            "created_at": p.created_at,
        })
    return out


def confirm_manual_payment(session: Session, payment_id: int) -> tuple[str, Payment | None]:
    """Ядро ручного подтверждения перевода — одно на обе двери: админку и кнопку ✅ в Telegram.

    Кнопка в Telegram жила своей копией: без блокировки строки и без проверки статуса. Админ
    жал ✅ по уже отменённому платежу и получал «Подтверждена оплата #N», хотя ничего не
    применилось (ревью 2026-10-12, P2); админка в том же случае честно отвечала 409.

    Исход: not_found | already | closed | provider | ad_invoice_conflict | failed | confirmed.
    """
    payment = session.get(Payment, payment_id, with_for_update=True, populate_existing=True)
    if not payment:
        return "not_found", None
    if payment.status == "succeeded":
        return "already", payment
    if payment.status != "pending":
        return "closed", payment
    # Карточный платёж (создан у провайдера) вручную не подтверждаем — его подтверждает вебхук
    # после реального списания. Ручной confirm здесь = начисление без денег (фантом в ledger).
    if payment.provider_id or payment.method == "yookassa":
        return "provider", payment
    if payment.purpose == "ad":
        from .ads import can_confirm_ad_invoice

        if payment.ad_id is None or not can_confirm_ad_invoice(session, payment):
            return "ad_invoice_conflict", payment
    _activate_payment(session, payment)
    if payment.status != "succeeded":
        return "failed", payment
    return "confirmed", payment


def reject_manual_payment(session: Session, payment_id: int) -> tuple[str, Payment | None]:
    """Ядро отклонения перевода — одно на админку и кнопку ❌ в Telegram.

    Кнопка в Telegram читала статус без блокировки: в узком окне она могла «отклонить» платёж,
    который в ту же секунду провёл вебхук, и отвечала «Отклонена оплата» по проведённым деньгам.
    И плательщику ничего не сообщала — в отличие от админки (волна 84).

    Исход: not_found | closed | already | provider | rejected.
    """
    payment = session.get(Payment, payment_id, with_for_update=True, populate_existing=True)
    if not payment:
        return "not_found", None
    if payment.status not in ("pending", "canceled"):
        return "closed", payment
    if payment.status == "canceled":
        return "already", payment
    # Карточный платёж руками не отменяем — так же, как не подтверждаем (ревью #123). Его судьбу
    # знает только банк: человек мог уже оплатить по ссылке, а вебхук применяет платёж лишь из
    # pending — отменённый руками остался бы отменённым, деньги у платформы, человеку ничего.
    if payment.provider_id or payment.method == "yookassa":
        return "provider", payment
    payment.status = "canceled"
    session.add(payment)
    session.commit()
    _tell_about_payment(session, payment, ok=False)   # молчащий отказ = человек ждёт вечно (волна 84)
    return "rejected", payment


@router.post("/admin/payments/{payment_id}/confirm")
def admin_confirm_payment(payment_id: int, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Подтвердить получение СБП-перевода → активировать (boost). Для админа."""
    outcome, payment = confirm_manual_payment(session, payment_id)
    if outcome == "not_found":
        raise herr(404, "Платёж не найден", "Түләү табылманы")
    if outcome == "already":
        return {"payment_id": payment.id, "status": "succeeded"}
    if outcome == "closed":
        raise herr(409, "Этот платёж уже закрыт. Обнови список.",
                   "Был түләү инде ябылған. Исемлекте яңырт.")
    if outcome == "provider":
        raise herr(409, "Платёж у провайдера — подтвердится автоматически после оплаты", "Түләү провайдерҙа — түләгәс үҙе раҫлана")
    if outcome == "ad_invoice_conflict":
        raise herr(409, "Счёт рекламы расходится с условиями. Сверь перевод и заявки перед подтверждением.",
                   "Реклама иҫәбе шарттарға тура килмәй. Раҫлар алдынан күсермәне һәм ғаризаларҙы тикшер.",
                   code="ad_invoice_conflict")
    if outcome == "failed":
        raise herr(409, "Не удалось подтвердить платёж. Обнови список.",
                   "Түләүҙе раҫлап булманы. Исемлекте яңырт.")
    admin_action(user.id, "payment.confirm", payment_id=payment.id, user=payment.user_id,
                 amount_kop=getattr(payment, "amount_kop", None))
    return {"payment_id": payment.id, "status": "succeeded"}


@router.post("/admin/payments/{payment_id}/reject")
def admin_reject_payment(payment_id: int, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Отклонить платёж (деньги не пришли). Для админа."""
    outcome, payment = reject_manual_payment(session, payment_id)
    if outcome == "not_found":
        raise herr(404, "Платёж не найден", "Түләү табылманы")
    if outcome == "closed":
        raise herr(409, "Этот платёж уже закрыт. Обнови список.",
                   "Был түләү инде ябылған. Исемлекте яңырт.")
    if outcome == "provider":
        raise herr(409, "Платёж картой вручную не отклоняется — проверь его в ЮKassa",
                   "Карта менән түләү ҡул менән кире ҡағылмай — уны ЮKassa-ла тикшер")
    admin_action(user.id, "payment.reject", payment_id=payment.id, user=payment.user_id)
    return {"payment_id": payment.id, "status": payment.status}


class YooKassaReconciliationIn(BaseModel):
    provider_id: UUID


def _can_reconcile_service_payment(payment: Payment, provider_id: str) -> bool:
    return (
        _is_service_yookassa(payment)
        and payment.status == "pending"
        and payment.provider_id in ("", provider_id)
        and payment.created_at < utcnow() - timedelta(minutes=BOOST_PENDING_REUSE_MIN)
    )


def _recovered_status(payment: Payment, provider_id: str) -> bool:
    return (
        _is_service_yookassa(payment)
        and payment.provider_id == provider_id
        and payment.status in ("succeeded", "canceled", REFUND_DUE)
    )


@router.post("/admin/payments/{payment_id}/reconcile-yookassa")
def admin_reconcile_yookassa(
    payment_id: int, body: YooKassaReconciliationIn,
    user: User = Depends(require_telegram_admin), session: Session = Depends(get_session),
):
    """Restore the link only from an authenticated, matching terminal provider response."""
    payment = session.get(Payment, payment_id)
    if payment is None:
        raise herr(404, "Платёж не найден", "Түләү табылманы")
    provider_id = str(body.provider_id)
    if _recovered_status(payment, provider_id):
        return {"payment_id": payment.id, "status": payment.status}
    if not _can_reconcile_service_payment(payment, provider_id):
        raise _provider_payment_conflict()
    try:
        info = fetch_yookassa_payment(provider_id)
    except Exception:  # noqa: BLE001 — отсутствие подтверждения сохраняет исходную запись
        raise herr(503, "Сверка с ЮKassa недоступна.", "ЮKassa менән сағыштырып тикшереп булмай.") from None
    provider_status = info.get("status") if isinstance(info, dict) else None
    if provider_status not in ("succeeded", "canceled"):
        raise _provider_payment_conflict()

    locked = _lock_service_payment(session, payment_id)
    if locked is not None and _recovered_status(locked, provider_id):
        return {"payment_id": locked.id, "status": locked.status}
    if (
        locked is None
        or not _can_reconcile_service_payment(locked, provider_id)
        or not matches_yookassa_payment(info, provider_id, payment_id, locked.amount_kop)
        or session.exec(
            select(Payment.id).where(Payment.provider_id == provider_id, Payment.id != payment_id)
        ).first() is not None
    ):
        raise _provider_payment_conflict()

    locked.provider_id = provider_id
    session.add(locked)
    _apply_provider_terminal(session, locked, provider_status)
    admin_action(user.id, "payment.reconcile_yookassa", payment_id=locked.id, status=locked.status)
    return {"payment_id": locked.id, "status": locked.status}


@router.get("/admin/payments/summary")
def admin_payments_summary(user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Сводка подтверждённых платежей (счётчик донатов/буста). Для админа."""

    def agg(purpose: str) -> dict:
        # Агрегируем в SQL (func.count/sum), не тянем все строки в Python — растущая таблица.
        cnt, total = session.exec(
            select(func.count(), func.coalesce(func.sum(Payment.amount_kop), 0))
            .where(Payment.purpose == purpose, Payment.status == "succeeded")
        ).one()
        return {"count": int(cnt), "sum_rub": int(total) // 100}

    return {"donate": agg("donate"), "boost": agg("boost"), "support": agg("support")}


@router.post("/payments/yookassa/webhook")
async def yookassa_webhook(request: Request, session: Session = Depends(get_session)):
    """Уведомление ЮKassa. Телу НЕ доверяем — по id перепроверяем статус через API ЮKassa."""
    # При ручном СБП синхронная часть сверяет только уже связанный сервисный счёт.
    if settings.payments_provider not in {"yookassa", "sbp_manual"}:
        return {"ok": True}
    try:
        body = await request.json()
    except Exception:
        return {"ok": True}
    # Валидный JSON неожиданной формы ([], число, {"object": "строка"}, числовой id) — такое же
    # «тело, которому не доверяем», как и битый JSON: это не повод падать 500 (независимая
    # проверка, Opus 5.5, 2026-10-02), только повод молча выйти.
    object_ = body.get("object") if isinstance(body, dict) else None
    provider_id = object_.get("id") if isinstance(object_, dict) else None
    if not isinstance(provider_id, str) or not provider_id:
        return {"ok": True}
    # Поиск своей строки и возможная сверка (_sync_provider_status) — синхронные БД-запросы и,
    # внутри нашего `fetch_payment`, синхронный HTTP к ЮKassa (httpx.get, до 15 с) — переносим
    # в threadpool. async def тут только ради await request.json() (битый JSON — всё ещё 200,
    # не 422, в отличие от объявления тела через Body). Без переноса этот код выполнялся бы
    # ПРЯМО на потоке event loop: на --workers 2 один медленный ответ ЮKassa держит весь воркер,
    # а с блокировкой заказа (with_for_update в pay_instant_order/pay_booking) другой запрос на
    # ТОМ ЖЕ воркере может ждать снятия этой блокировки прямо в loop — взаимное зависание без
    # таймаута (lock_timeout в db.py не задан). Независимая проверка, Opus 5.5, 2026-10-02.
    await run_in_threadpool(_process_yookassa_webhook, session, provider_id)
    return {"ok": True}


def _process_yookassa_webhook(session: Session, provider_id: str) -> None:
    """Синхронная часть вебхука: поиск СВОЕЙ строки и сверка статуса. Вызывается через
    run_in_threadpool из yookassa_webhook — не исполняется на потоке event loop (см. выше)."""
    # Сначала ищем СВОЙ платёж по id (параметризованный запрос). Нет совпадения / уже
    # оплачен → тихо выходим БЕЗ исходящего запроса к ЮKassa. Иначе любой мог бы флудить
    # вебхук случайными id и заставлять сервер ходить наружу (амплификация/DoS), а чужой id
    # уходил бы в URL-путь ЮKassa. Наружу ходим только за id, что сами выпустили.
    payment = session.exec(select(Payment).where(Payment.provider_id == provider_id)).first()
    if not payment or payment.status in ("succeeded", REFUND_DUE):
        return
    _sync_provider_status(session, payment)
