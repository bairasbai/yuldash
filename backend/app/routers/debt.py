"""Долг по комиссии за ТАКСИ (Модель А «на доверии», Фаза 3).

Водитель:
`GET  /driver/debt`        — сколько должен, до какой даты, реквизиты СБП Александра, блок.
`POST /driver/debt/paid`   — «Я оплатил» → долг в pending (ждёт подтверждения админом).

Админ (Александр):
`GET  /admin/debts`               — водители с долгом на подтверждении (pending), группировкой.
`POST /admin/debts/{id}/confirm`  — подтвердить перевод → paid, блок такси снят.
`POST /admin/debts/{id}/reject`   — деньги не пришли → долг обратно в unpaid.
`GET/POST /admin/debts/{id}/forgive-group` — показать и списать точный состав группы.

Права (анти-IDOR): свой долг водитель видит только по своему токену; админ-эндпоинты — только
для роли admin. Блокируется ТОЛЬКО такси (instant); ПОПУТКА (Ride/Booking) не трогается.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlmodel import Session, select

from .. import debt as debt_mod
from ..db import get_session
from ..errors import herr
from ..logs import admin_action
from ..models import CommissionDebt, DebtStatus, User
from ..security import current_user, require_telegram_admin
from ..services import notify_admin_telegram, push_notification
from ..timeutil import utcnow

router = APIRouter(tags=["debt"])


# ------------------------------ водитель ------------------------------
@router.get("/driver/debt")
def my_debt(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Долг водителя по комиссии за такси: сумма, срок, реквизиты СБП, блок. По СВОЕМУ токену."""
    # Сначала зачитываем кошелёк: деньги платформы, лежащие у водителя (компенсация промо-скидки),
    # гасят его долг платформе. Иначе экран показал бы «должен 18,60 ₽» человеку, у которого тут
    # же в кошельке лежит 281,40 ₽ (аудит 2026-08-08, волна 154).
    debt_mod.settle_debt_from_wallet(session, user.id)
    return debt_mod.debt_summary(session, user.id)


@router.post("/driver/debt/paid")
def declare_paid(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Оплата долга по комиссии за такси. По флажку payments_provider:
    yookassa → оплата картой (confirmation_url, авто-чек; вебхук/поллинг гасит начисления из счёта);
    иначе → «Я оплатил» по СБП «на доверии» (долг → pending, админ подтверждает в /admin/debts)."""
    from ..config import settings
    from ..models import Payment
    from ..payments import payments_closed
    from .payments import _activate_payment, _start_yookassa, _sync_provider_status

    # Прод на mock или неизвестный провайдер → «скоро», долг не трогаем (ни «оплачен», ни «ждёт админа»).
    if payments_closed():
        raise herr(503, "Оплата скоро будет доступна", "Түләү оҙаҡламай мөмкин буласаҡ")

    # Кошелёк гасит долг раньше карты: платить картой то, что уже покрыто своими деньгами,
    # человек не должен (волна 154).
    debt_mod.settle_debt_from_wallet(session, user.id)

    if settings.payments_provider == "yookassa":
        while True:
            # Тот же замок водителя, что при зачёте кошельком. Зачёт выше мог завершить
            # свою транзакцию. Удерживаем замок до сохранения одного локального счёта.
            session.exec(select(User).where(User.id == user.id).with_for_update(key_share=True)).one()
            payment = session.exec(
                select(Payment).where(
                    Payment.user_id == user.id, Payment.purpose == "taxi_debt", Payment.status == "pending",
                ).order_by(Payment.id.desc())
            ).first()
            if payment is not None and (payment.provider_id or payment.method == "yookassa"):
                # Прежний счёт мог покрывать заявленный перевод. Сохраняем прежний
                # порог возврата нуля, сумму и состав уже записанной попытки.
                open_kop, _ = debt_mod.taxi_debt_snapshot(session, user.id, include_pending=True)
                if open_kop <= 0:
                    return {"ok": True, "method": "yookassa", "status": "succeeded", "amount_kop": 0}
            else:
                # Сумма и состав нового счёта — из тех же заблокированных строк.
                owed_kop, snapshot_ids = debt_mod.taxi_debt_snapshot(session, user.id)
                if owed_kop <= 0:
                    return {"ok": True, "method": "yookassa", "status": "succeeded", "amount_kop": 0}
                payment = Payment(user_id=user.id, purpose="taxi_debt", amount_kop=owed_kop, method="yookassa",
                                  status="pending", tier=debt_mod.make_taxi_debt_snapshot_tier(snapshot_ids))
                session.add(payment)
            session.commit()
            if not payment.provider_id:
                # При потерянном ответе ключ всё так же строится из сохранённого Payment.id.
                break
            payment, info = _sync_provider_status(session, payment)
            if payment.status == "canceled":
                # Новый состав читаем после подтверждённой отмены.
                session.commit()
                continue
            result = {"ok": True, "method": "yookassa", "status": payment.status, "payment_id": payment.id}
            if payment.status == "pending":
                result.update(amount_kop=payment.amount_kop, confirmation_url=(info or {}).get("confirmation_url", ""))
            return result
        res = _start_yookassa(session, payment, "Юлдаш · комиссия такси", user.phone)
        payment.provider_id = res["provider_id"]
        session.add(payment)
        session.commit()
        if res["status"] == "succeeded":          # mock/dev — оплачено сразу
            _activate_payment(session, payment)
            return {"ok": True, "method": "yookassa", "status": "succeeded", "payment_id": payment.id}
        return {"ok": True, "method": "yookassa", "status": "pending", "payment_id": payment.id,
                "amount_kop": payment.amount_kop, "confirmation_url": res["confirmation_url"]}

    # СБП «на доверии» (по умолчанию): долг → pending, админ подтверждает.
    try:
        paid_kop = debt_mod.declare_paid(session, user.id)
    except debt_mod.DebtAlreadySettled:
        # Пока водитель жал кнопку, долг закрыли другим путём (карта, кошелёк, админ) —
        # заявлять нечего (leaf-1.2d). Но перевод по СБП он, скорее всего, уже отправил:
        # без этого сообщения лишние деньги никто бы не заметил (ревью Opus 1.2d, P2).
        # Поле `already` аддитивное; приложение водителя пока его не различает.
        notify_admin_telegram(
            f"⚠️ Водитель нажал «Я оплатил», но долг уже закрыт\n"
            f"Кто: {user.name or '—'} (id {user.id})\n"
            f"Если пришёл перевод по СБП — его надо вернуть водителю."
        )
        return {"ok": True, "method": "sbp_manual", "pending_kop": 0, "already": True}
    if paid_kop > 0:
        # Телефон сюда не кладём (найдено независимым ревью Opus, 2026-10-02): Telegram —
        # сторонний зарубежный сервис, а шапка модуля обещает «суммы не логируем с привязкой
        # к персоне — только id» (debt.py:18). Для сверки перевода админу хватит id и имени —
        # телефон он и так увидит в /admin/debts по тому же id.
        notify_admin_telegram(
            f"💸 Водитель заявил оплату долга по комиссии\n"
            f"Кто: {user.name or '—'} (id {user.id})\n"
            f"Сумма: {paid_kop // 100} ₽\n"
            f"Подтвердить: /admin/debts"
        )
    return {"ok": True, "method": "sbp_manual", "pending_kop": paid_kop}


# ------------------------------ админ ------------------------------
@router.get("/admin/debts")
def admin_debts(user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Долги на подтверждении (pending), сгруппированные по водителю. Для админа.
    У каждого водителя один representative debt_id — по нему confirm/reject подтверждает батч."""
    rows = session.exec(
        select(CommissionDebt).where(CommissionDebt.status == DebtStatus.pending)
        .order_by(CommissionDebt.id.desc())
    ).all()
    groups: dict[int, dict] = {}
    for d in rows:
        g = groups.get(d.driver_id)
        if g is None:
            drv = session.get(User, d.driver_id)
            g = groups[d.driver_id] = {
                "debt_id": d.id,                       # representative id для confirm/reject
                "driver_id": d.driver_id,
                "driver_name": (drv.name if drv else ""),
                "driver_phone": (drv.phone if drv else ""),
                "amount_kop": 0,
                "amount": 0,
                "weeks": [],
                "declared_at": d.paid_declared_at,
            }
        g["amount_kop"] += d.amount_kop
        g["amount"] = g["amount_kop"] // 100
        if d.week and d.week not in g["weeks"]:
            g["weeks"].append(d.week)
    return list(groups.values())


class DebtActionIn(BaseModel):
    """Сумма, которую админ ВИДИТ в строке списка. Сверяется перед закрытием батча."""
    amount_kop: int | None = None


def _debt_changed(e: debt_mod.DebtChanged):
    """Отказ «сумма изменилась». Не тупик: обновил список — и подтверждай дальше."""
    return herr(409,
                f"Сумма изменилась: было {e.expected_kop // 100} ₽, стало {e.actual_kop // 100} ₽. "
                "Водитель заявил оплату ещё раз — обнови список и сверь поступление.",
                f"Сумма үҙгәрҙе: {e.expected_kop // 100} һум ине, {e.actual_kop // 100} һум булды. "
                "Водитель яңынан түләү белдергән — исемлекте яңырт һәм килгән аҡсаны тикшер.")


@router.post("/admin/debts/{debt_id}/confirm")
def admin_confirm(debt_id: int, body: DebtActionIn | None = None,
                  user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Подтвердить перевод долга: весь pending этого водителя → paid, блок такси снят. Админ.

    Сумма из тела запроса — то, что админ видит на экране. Не сошлась с текущей → 409 и
    НИЧЕГО не меняется: пока он смотрел на строку, водитель мог заявить оплату по новым
    поездкам, и одно нажатие закрывало бы обе (волна 220)."""
    debt = session.get(CommissionDebt, debt_id)
    if not debt:
        raise herr(404, "Долг не найден", "Бурыс табылманы")
    driver_id = debt.driver_id
    try:
        paid_kop = debt_mod.admin_confirm(session, debt_id,
                                          body.amount_kop if body else None)
    except debt_mod.DebtChanged as e:
        raise _debt_changed(e)
    except debt_mod.DebtAlreadySettled:
        # Пока админ смотрел на строку, долг закрыла карта. Подтверждать нечего — а перевод по
        # СБП, если он пришёл, лишний. След в журнале обязателен: приложение админа этот ответ
        # пока не различает и показывает обычное «подтверждено» (leaf-1.2c, доработка клиента).
        admin_action(user.id, "debt.confirm", debt_id=debt_id, driver=driver_id, amount_kop=0,
                     outcome="already_settled")
        return {"ok": True, "status": "paid", "already": True, "paid_kop": 0}
    admin_action(user.id, "debt.confirm", debt_id=debt_id, driver=driver_id, amount_kop=paid_kop)
    if paid_kop:
        # Запись, а не голый пуш: это снятие блокировки — человек должен узнать о нём даже
        # если пуш не дошёл, иначе будет думать, что всё ещё не может работать
        # (аудит 2026-08-08, волна 20).
        push_notification(
            session, driver_id, "money",
            "Долг подтверждён", "Бурыс раҫланды",
            "Оплата долга по комиссии принята. Можно возить такси 🚕",
            "Комиссия бурысы түләүе ҡабул ителде. Такси йөрөтөргә була 🚕",
            ref_kind="debt", ref_id=debt_id,
        )
    return {"ok": True, "status": "paid", "paid_kop": paid_kop or 0}


@router.get("/driver/taxi-rides")
def my_taxi_rides(limit: int = 100, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мои завершённые ТАКСИ-заказы с расшифровкой: цена, комиссия, чистыми. Только СВОИ (по токену).
    Закрывает вопрос «почему сумма не сходится» — раньше водитель видел только итог за день.

    Путь именно taxi-rides: `/driver/rides` уже занят списком плановых поездок-попуток
    (rides.py) — одинаковый путь молча перехватывался бы первым зарегистрированным роутером."""
    return debt_mod.driver_rides(session, user.id, limit)


class ForgiveIn(BaseModel):
    reason: str = Field("", max_length=300)


class ForgiveGroupIn(BaseModel):
    debt_ids: list[Annotated[int, Field(gt=0, strict=True)]] = Field(min_length=1)
    amount_kop: int = Field(ge=0, strict=True)
    reason: str = Field(min_length=1, max_length=300)


def _forgiveness_group_changed():
    return herr(
        409, "Состав или сумма долгов изменились. Обнови список и подтверди списание снова.",
        "Бурыстарҙың составы йәки суммаһы үҙгәрҙе. Исемлекте яңырт та һүндереүҙе ҡабат раҫла.",
        code="debt_group_changed",
    )


@router.get("/admin/debts/{debt_id}/forgive-group")
def preview_admin_forgive_group(
    debt_id: int, response: Response,
    _user: User = Depends(require_telegram_admin), session: Session = Depends(get_session),
):
    try:
        _, batch = debt_mod.pending_forgiveness_group(session, debt_id)
    except debt_mod.DebtGroupChanged:
        raise _forgiveness_group_changed()
    response.headers["Cache-Control"] = "no-store"
    return {
        "debt_id": debt_id,
        "amount_kop": sum(debt.amount_kop for debt in batch),
        "debts": [
            {"debt_id": debt.id, "amount_kop": debt.amount_kop, "week": debt.week}
            for debt in batch
        ],
    }


@router.post("/admin/debts/{debt_id}/forgive-group")
def admin_forgive_group(
    debt_id: int, body: ForgiveGroupIn,
    user: User = Depends(require_telegram_admin), session: Session = Depends(get_session),
):
    reason = body.reason.strip()
    if not reason:
        raise herr(422, "Укажи причину списания.", "Бурысты һүндереүҙең сәбәбен күрһәт.")
    try:
        driver_id = debt_mod.admin_forgive_group(session, debt_id, body.debt_ids, body.amount_kop, reason)
    except debt_mod.DebtGroupChanged:
        raise _forgiveness_group_changed()
    ids = sorted(body.debt_ids)
    admin_action(
        user.id, "debt.forgive_group", debt_id=debt_id, driver=driver_id, debt_ids=ids, amount_kop=body.amount_kop,
    )
    push_notification(
        session, driver_id, "money",
        "Группа долгов списана", "Бурыстар төркөмө алып ташланды",
        f"Комиссия по подтверждённой группе списана. Причина: {reason}",
        f"Раҫланған төркөмдөң комиссияһы алып ташланды. Сәбәбе: {reason}",
        ref_kind="debt", ref_id=debt_id,
    )
    return {"ok": True, "status": "paid", "debt_ids": ids, "forgiven_kop": body.amount_kop}


def _forgive_already(user: User, debt: CommissionDebt) -> dict:
    """Долг уже закрыт (повторный клик или его успела закрыть карта) — прощать нечего.
    След в журнале — чтобы «простил, а комиссия осталась у платформы» было видно (leaf-1.2c)."""
    admin_action(user.id, "debt.forgive", debt_id=debt.id, driver=debt.driver_id,
                 amount_kop=0, outcome="already_settled")
    return {"ok": True, "status": "paid", "already": True}


@router.post("/admin/debts/{debt_id}/forgive")
def admin_forgive(debt_id: int, body: ForgiveIn | None = None,
                  user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Списать долг по-человечески: пассажир не заплатил, поездка сорвалась, спорная ситуация.

    Раньше у админа было только «подтвердить» и «отклонить» — простить было НЕЧЕМ, и водитель
    оставался должен комиссию за поездку, где ему не заплатили (аудит 2026-07-26). Технически
    можно было «подтвердить» оплату, которой не было, но это врало бы в отчётах о собранной
    комиссии. Здесь долг гасится честно и с причиной."""
    debt = session.get(CommissionDebt, debt_id)
    if not debt:
        raise herr(404, "Долг не найден", "Бурыс табылманы")
    if debt.status == DebtStatus.paid:
        return _forgive_already(user, debt)
    reason = ((body.reason if body else "") or "").strip()[:300]
    # Условие «ещё не оплачен» — прямо в UPDATE, а не проверкой выше (leaf-1.2c). Между чтением
    # и записью долг мог закрыть вебхук карты; слепая перезапись выдавала оплату картой за
    # «Списан админом», и деньги водителя пропадали: возврат по такой пометке уже не положен.
    if session.execute(
        update(CommissionDebt)
        .where(CommissionDebt.id == debt_id, CommissionDebt.status != DebtStatus.paid)
        .values(status=DebtStatus.paid, confirmed_at=utcnow(),
                note=(f"Списан админом: {reason}" if reason else "Списан админом")[:300])
    ).rowcount == 0:
        session.rollback()
        return _forgive_already(user, debt)
    session.commit()
    session.refresh(debt)
    admin_action(user.id, "debt.forgive", debt_id=debt_id, driver=debt.driver_id,
                 amount_kop=debt.amount_kop)
    push_notification(
        session, debt.driver_id, "money",
        "Долг списан", "Бурыс алып ташланды",
        (f"Комиссия списана: {reason}" if reason else "Комиссия по этой поездке списана."),
        (f"Комиссия алып ташланды: {reason}" if reason else "Был сәфәр өсөн комиссия алып ташланды."),
        ref_kind="debt", ref_id=debt_id,
    )
    return {"ok": True, "status": "paid", "forgiven_kop": debt.amount_kop, "reason": reason}


@router.post("/admin/debts/{debt_id}/reject")
def admin_reject(debt_id: int, body: DebtActionIn | None = None,
                 user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Отклонить (деньги не пришли): pending этого водителя → обратно unpaid. Админ.

    Сверка суммы обязательна и здесь: отказ возвращает в неоплаченные ВЕСЬ батч и тратит
    обещание. Честный водитель, чей первый перевод дошёл, а второй нет, терял бы оба."""
    debt = session.get(CommissionDebt, debt_id)
    if not debt:
        raise herr(404, "Долг не найден", "Бурыс табылманы")
    driver_id = debt.driver_id
    try:
        back_kop = debt_mod.admin_reject(session, debt_id,
                                         body.amount_kop if body else None)
    except debt_mod.DebtChanged as e:
        raise _debt_changed(e)
    except debt_mod.DebtAlreadySettled:
        # Долг закрыла карта, пока админ смотрел на строку. Возвращать его в неоплаченные
        # нельзя: водитель заплатил бы второй раз (leaf-1.2c).
        admin_action(user.id, "debt.reject", debt_id=debt_id, driver=driver_id, amount_kop=0,
                     outcome="already_settled")
        return {"ok": True, "status": "paid", "already": True, "unpaid_kop": 0}
    admin_action(user.id, "debt.reject", debt_id=debt_id, driver=driver_id, amount_kop=back_kop)
    if back_kop:
        # Самое важное из трёх: долг вернулся в неоплаченные, такси снова закрыто. Проверено
        # пробой — записей у водителя было НОЛЬ, он узнавал об этом, упершись в блокировку.
        push_notification(
            session, driver_id, "money",
            "Оплата не найдена", "Түләү табылманы",
            "Мы не увидели перевод долга. Долг снова числится неоплаченным — "
            "проверь платёж и заяви оплату ещё раз.",
            "Беҙ бурыс күсереүен күрмәнек. Бурыс тағы түләнмәгән булып тора — "
            "түләүҙе тикшер һәм яңынан белдер.",
            ref_kind="debt", ref_id=debt_id,
        )
    return {"ok": True, "status": "unpaid", "unpaid_kop": back_kop or 0}
