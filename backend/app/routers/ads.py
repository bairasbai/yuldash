"""Рекламная система: публичная выдача (active + в периоде), события, статистика, админ-CRUD.

Слоты: founder — лимит 10, место навсегда (ends_at=null). standard/premium — по сроку.
Видимость в приложении: status==active И starts_at<=now И (ends_at null ИЛИ ends_at>now).
Маркировка (РФ закон): поле erid обязательно, в выдаче есть partner_name → «Реклама · …».
"""
import re
from datetime import datetime, timedelta
from typing import List, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_
from sqlmodel import Session, select

from ..antifraud import safe_link
from ..config import settings
from ..db import get_session
from ..errors import herr
from ..features import guard_ads
from ..logs import admin_action
from ..middleware import user_over_limit
from ..models import Ad, AdEvent, Payment, User, UserRole
from ..safety_logic import ensure_active
from ..security import current_user, require_telegram_admin
from ..services import guard_own_media_url, notify_admin_telegram, push_notification
from ..timeutil import client_dt_to_utc, utcnow

router = APIRouter(tags=["ads"])


def notify_ad_expired(session, ad) -> None:
    """Сказать владельцу, что оплаченный срок вышел (волна 125).

    Раньше показы просто прекращались, а в кабинете горело «Оплачено · показывается».
    Человек видел, что рекламы в приложении нет, и шёл в поддержку с обвинением — по-своему
    справедливо: ему никто ничего не сказал. Теперь говорим и сразу подсказываем путь:
    продлить размещение (волна 116 сделала это возможным).
    """
    from ..services import push_notification
    if not ad.owner_id:
        return
    push_notification(
        session, ad.owner_id, "ads",
        "Размещение закончилось", "Урынлаштырыу тамамланды",
        f"«{ad.title}»: оплаченный срок вышел, показы остановлены. Продли размещение, "
        "чтобы объявление снова увидели.",
        f"«{ad.title}»: түләнгән ваҡыт бөттө, күрһәтеү туҡтаны. Иғлан яңынан күренһен "
        "өсөн урынлаштырыуҙы оҙайт.",
        ref_kind="ad", ref_id=ad.id,
    )


def notify_ad_decision(session, ad, *, approved: bool) -> None:
    """Сказать владельцу рекламы, что решили по его объявлению. Одна точка на два входа:
    решение приходит и из админки, и кнопкой в Telegram (`routers/auth.py`), а раньше в каждом
    месте стоял свой голый пуш — на одном языке и без следа.

    Почему запись, а не только пуш: человек заплатил за размещение и ждёт ответа. Пуш живёт
    секунды и не доходит при выключенном телефоне или устаревшем токене — «мне ничего
    не сказали» здесь означает потраченные деньги (аудит 2026-08-12, волна 24).
    """
    if not ad.owner_id:
        return
    if approved:
        push_notification(
            session, ad.owner_id, "ads",
            "Реклама одобрена", "Реклама раҫланды",
            f"«{ad.title}» прошла модерацию. Осталось оплатить размещение.",
            f"«{ad.title}» тикшереүҙе үтте. Урынлаштырыуҙы түләргә генә ҡала.",
            ref_kind="ad", ref_id=ad.id,
        )
    else:
        push_notification(
            session, ad.owner_id, "ads",
            "Реклама отклонена", "Реклама кире ҡағылды",
            (ad.reject_reason or "Проверь и отправь снова")[:120],
            (ad.reject_reason or "Тикшереп, яңынан ебәр")[:120],
            ref_kind="ad", ref_id=ad.id,
        )


FOUNDER_LIMIT = 10
PLAN_PRIORITY = {"premium": 30, "standard": 20, "founder": 10}

# Тарифы размещения рекламы (self-serve кабинет партнёра). Цены — стартовая гипотеза,
# меняются ЗДЕСЬ без пересборки клиента. amount_kop — стоимость за period_days.
# placements — куда крутится объявление (CSV, см. Ad.placements). Порядок = порядок показа в кабинете.
AD_PACKAGES = {
    "city":  {"title": "Город",           "title_ba": "Ҡала",        "amount_kop": 100_000, "period_days": 30, "placements": "nearby,profile"},
    "route": {"title": "Маршрут",         "title_ba": "Маршрут",     "amount_kop": 300_000, "period_days": 30, "placements": "route,ridesList"},
    "main":  {"title": "Главный партнёр", "title_ba": "Төп партнёр", "amount_kop": 800_000, "period_days": 30, "placements": "route,ridesList,nearby,tripDetails"},
}
# Статусы объявления, которые партнёр может редактировать (черновик / после отказа).
AD_EDITABLE_STATUSES = ("draft", "rejected")
# Анти-спам: не даём одному владельцу плодить бесконечно объявлений.
MAX_ADS_PER_OWNER = 20
# Сколько событий рекламы засчитываем одному человеку в час. С запасом на обычную жизнь
# (реклама мелькает в ленте, на карте, в профиле), но не на скрипт «5 000 показов за минуту».
AD_EVENTS_PER_HOUR = 200


def _csv(s: str) -> List[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def _erid_grace_active(now: datetime) -> bool:
    """Идёт ли переходный период для объявлений без маркировки.

    Закон требует erid у каждого рекламного показа, но гасить в день выкатки объявления
    партнёров, которые честно заплатили, нечестно — виноват наш процесс, а не они.
    Дата окончания периода задаётся в .env (ERID_GRACE_UNTIL). Пусто = периода нет.
    """
    raw = (settings.erid_grace_until or "").strip()
    if not raw:
        return False
    try:
        until = datetime.fromisoformat(raw)
    except ValueError:      # кривая дата в .env не должна ронять выдачу рекламы
        return False
    if until.tzinfo is not None:
        until = until.replace(tzinfo=None)
    return now < until


# Настоящий идентификатор из ОРД — латиница и цифры, обычно 10-30 символов («2VtzqwH7uMn»).
# Проверка формата нужна затем, что «непусто» не значит «присвоен»: в демо-данных жила
# заглушка «ожидает присвоения», и объявление честно уходило в эфир с ней вместо номера.
# Юридически это тот же показ без маркировки (ст. 14.3 КоАП — до 500 000 ₽ юрлицу),
# только выглядит аккуратнее. Кириллица, пробелы и обрывки проверку не проходят.
_ERID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


def erid_ok(erid: str) -> bool:
    """Присвоен ли объявлению настоящий erid из ОРД (а не пусто/заглушка/мусор)."""
    return bool(_ERID_RE.match((erid or "").strip()))


def _is_live(ad: Ad, now: datetime) -> bool:
    if ad.status != "active":
        return False
    # Реклама без маркировки в эфир не идёт: показ без erid — нарушение закона о рекламе.
    # Исключение только на время переходного периода (см. _erid_grace_active).
    if not erid_ok(ad.erid) and not _erid_grace_active(now):
        return False
    if ad.starts_at and ad.starts_at > now:
        return False
    if ad.ends_at is not None and ad.ends_at <= now:
        return False
    return True


def _ad_public(ad: Ad) -> dict:
    placements = _csv(ad.placements)
    cities = _csv(ad.cities)
    return {
        "id": str(ad.id),
        "partner": ad.partner_name,
        "title": ad.title,
        "text": ad.text,
        "button": ad.button,
        "target": ad.target,
        "contact": ad.partner_contact,  # реальный телефон/контакт партнёра (клик по рекламе → звонок именно сюда, не на демо-номер)
        "image": ad.image_url,
        "erid": ad.erid,
        "plan": ad.plan,
        "placements": placements,
        "placement": placements[0] if placements else "",  # совместимость со старым клиентом
        "cities": cities,
        "city": cities[0] if cities else "",  # первый город таргета (фильтр карточки «Партнёр рядом»)
    }


# ---------- Публично ----------

@router.get("/ads")
def ads(city: Optional[str] = None, placement: Optional[str] = None, session: Session = Depends(get_session)):
    """Активные объявления в периоде. Фильтр по городу/месту опционален. Сортировка по приоритету (premium выше).

    Реклама выключена (запуск волнами, 13.10.2026) → пустой список, а не ошибка: витрину
    рисуют карта и профиль, и отказ там был бы красной плашкой посреди главного экрана."""
    if not settings.ads_enabled:
        return []
    now = utcnow()
    rows = session.exec(select(Ad).where(Ad.status == "active")).all()
    live = [a for a in rows if _is_live(a, now)]
    # Гейт оплаты для партнёрских (self-serve) объявлений: показываем только оплаченные.
    # Админские (owner_id=None) — как раньше (публикуются админом/подтверждением оплаты).
    partner_ids = [a.id for a in live if a.owner_id is not None]
    if partner_ids:
        paid = _paid_ad_ids(session, partner_ids)
        live = [a for a in live if a.owner_id is None or a.id in paid]
    if city:
        live = [a for a in live if not _csv(a.cities) or city in _csv(a.cities)]
    if placement:
        live = [a for a in live if placement in _csv(a.placements)]
    live.sort(key=lambda a: (a.priority, PLAN_PRIORITY.get(a.plan, 0)), reverse=True)
    return [_ad_public(a) for a in live]


class AdEventIn(BaseModel):
    type: str


@router.post("/ads/{ad_id}/event")
def ad_event(ad_id: int, body: AdEventIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Записать показ/клик (реальная статистика кабинета). Требует входа — иначе
    любой неавторизованный накручивал бы статистику и засорял таблицу AdEvent.

    Два фильтра (аудит 2026-08-07). Денег накрутка не двигает — цена размещения фиксирована
    пакетом, не CPM. Но показами без кликов конкурент роняет CTR в кабинете партнёра, а таблица
    событий пухнет на каждый запрос от любого вошедшего.
      • объявление, которого публика не видела ни разу (черновик / отклонённое) или у которого
        срок показа истёк, — «показать» нельзя физически, такое событие просто мусор;
      • персональный потолок в час — против скрипта.
    Приостановленное (paused) по-прежнему считаем: оно было на экране секунду назад, и событие
    вполне могло уйти уже после паузы.

    Отказ считать — не ошибка: реклама не должна ломать экран, поэтому 200 и counted=false."""
    ad = session.get(Ad, ad_id)
    if not ad:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    now = utcnow()
    if ad.status in AD_EDITABLE_STATUSES or (ad.ends_at is not None and ad.ends_at <= now):
        return {"ok": True, "counted": False}
    if user_over_limit("ad_event", user.id, AD_EVENTS_PER_HOUR, window_sec=3600):
        return {"ok": True, "counted": False}
    t = "click" if body.type == "click" else "impression"
    session.add(AdEvent(ad_id=ad_id, event_type=t))
    session.commit()
    return {"ok": True, "counted": True}


@router.get("/ads/stats")
def ad_stats(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Сводка показов/кликов по каждому объявлению (кабинет — только админ)."""
    if user.role != UserRole.admin:
        raise HTTPException(403, "Только для админа")
    # Агрегат считаем в SQL (GROUP BY), а не тянем всю таблицу AdEvent в память — она растёт на каждый показ/клик.
    rows = session.exec(
        select(AdEvent.ad_id, AdEvent.event_type, func.count()).group_by(AdEvent.ad_id, AdEvent.event_type)
    ).all()
    imp: dict = {}
    clk: dict = {}
    for ad_id, etype, cnt in rows:
        (clk if etype == "click" else imp)[ad_id] = cnt
    return {aid: {"impressions": imp.get(aid, 0), "clicks": clk.get(aid, 0)} for aid in (set(imp) | set(clk))}


# ---------- Партнёр (self-serve кабинет) ----------

def _ad_mine(ad: Ad, paid: bool) -> dict:
    """Сериализация СВОЕГО объявления для кабинета партнёра (в отличие от _ad_public —
    здесь статус, причина отказа, тариф, оплата: то, что видит владелец, но не публика)."""
    pkg = AD_PACKAGES.get(ad.package)
    return {
        "id": str(ad.id),
        "title": ad.title,
        "text": ad.text,
        "button": ad.button,
        "target": ad.target,
        "erid": ad.erid,
        "status": ad.status,
        "reject_reason": ad.reject_reason,
        "package": ad.package,
        "package_title": pkg["title"] if pkg else "",
        "budget_kop": ad.budget_kop,
        "period_days": ad.period_days,
        "placements": _csv(ad.placements),
        "cities": _csv(ad.cities),
        "paid": paid,
        "created_at": ad.created_at.isoformat() if ad.created_at else None,
        "submitted_at": ad.submitted_at.isoformat() if ad.submitted_at else None,
        "starts_at": ad.starts_at.isoformat() if ad.starts_at else None,
        "ends_at": ad.ends_at.isoformat() if ad.ends_at else None,
    }


@router.get("/ad-packages")
def ad_packages():
    """Тарифы размещения (из конфига AD_PACKAGES) — для кабинета/витрины. Без авторизации: это просто прайс."""
    return [
        {"code": code, "title": p["title"], "title_ba": p["title_ba"],
         "amount_kop": p["amount_kop"], "period_days": p["period_days"]}
        for code, p in AD_PACKAGES.items()
    ]


@router.get("/ads/mine")
def ads_mine(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Мои объявления (владелец = я), ВСЕ статусы + причина отказа + оплачено/нет.
    Приватность: строго owner_id == я (чужие объявления недоступны — IDOR закрыт)."""
    rows = session.exec(
        select(Ad).where(Ad.owner_id == user.id).order_by(Ad.created_at.desc())
    ).all()
    paid_ids = _paid_ad_ids(session, [a.id for a in rows])
    return [_ad_mine(a, a.id in paid_ids) for a in rows]


def _events_by_ad(session: Session, ad_ids: list) -> dict:
    """Батч-агрегат показов/кликов по объявлениям (GROUP BY в SQL, не тянем всю AdEvent в память).
    Возвращает {ad_id: {"impressions": n, "clicks": m}} для КАЖДОГО запрошенного id (нули если событий нет)."""
    out = {aid: {"impressions": 0, "clicks": 0} for aid in ad_ids}
    if not ad_ids:
        return out
    rows = session.exec(
        select(AdEvent.ad_id, AdEvent.event_type, func.count())
        .where(AdEvent.ad_id.in_(ad_ids))
        .group_by(AdEvent.ad_id, AdEvent.event_type)
    ).all()
    for ad_id, etype, cnt in rows:
        key = "clicks" if etype == "click" else "impressions"
        out.setdefault(ad_id, {"impressions": 0, "clicks": 0})[key] = cnt
    return out


def _ad_stat_payload(ad: Ad, imp: int, clk: int, now: datetime) -> dict:
    """Статистика ОДНОГО объявления для кабинета партнёра: показы/клики/CTR + срок размещения.
    CTR = клики / показы * 100 (%), 1 знак; при 0 показов — 0.0 (без деления на ноль)."""
    ctr = round(clk / imp * 100, 1) if imp > 0 else 0.0
    days_left = None
    if ad.ends_at is not None:
        days_left = max(0, (ad.ends_at - now).days)
    return {
        "ad_id": str(ad.id),
        "title": ad.title,
        "status": ad.status,
        "impressions": imp,
        "clicks": clk,
        "ctr": ctr,
        "starts_at": ad.starts_at.isoformat() if ad.starts_at else None,
        "ends_at": ad.ends_at.isoformat() if ad.ends_at else None,
        "days_left": days_left,        # сколько дней размещения осталось (null = бессрочно/не запущено)
    }


def _ad_stats_for_rows(session: Session, ads: Sequence[Ad]) -> list[dict]:
    now = utcnow()
    events = _events_by_ad(session, [ad.id for ad in ads])
    return [
        _ad_stat_payload(ad, events[ad.id]["impressions"], events[ad.id]["clicks"], now)
        for ad in ads
    ]


@router.get("/ads/mine/page")
def ads_mine_page(
    before_id: int | None = Query(None, gt=0),
    limit: int = Query(8, ge=1, le=20),
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    """Одна страница объявлений владельца со статистикой по этим же записям."""
    query = select(Ad).where(Ad.owner_id == user.id)
    if before_id is not None:
        # Даже SQLite не хранит целые идентификаторы больше знакового int64.
        cursor = None
        if before_id <= 2**63 - 1:
            cursor = session.exec(query.where(Ad.id == before_id)).first()
        if cursor is None:
            raise herr(404, "Объявление не найдено", "Иғлан табылманы")
        query = query.where(or_(
            Ad.created_at < cursor.created_at,
            and_(Ad.created_at == cursor.created_at, Ad.id < cursor.id),
        ))

    rows = session.exec(query.order_by(Ad.created_at.desc(), Ad.id.desc()).limit(limit + 1)).all()
    page = rows[:limit]
    paid_ids = _paid_ad_ids(session, [ad.id for ad in page])
    return {
        "items": [_ad_mine(ad, ad.id in paid_ids) for ad in page],
        "stats": _ad_stats_for_rows(session, page),
        "next_before_id": page[-1].id if len(rows) > limit else None,
    }


@router.get("/ads/mine/stats")
def ads_mine_stats(user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Статистика по ВСЕМ моим объявлениям (показы/клики/CTR/срок) — для кабинета рекламодателя.
    Приватность: строго owner_id == я. Чужую статистику не отдаём (IDOR закрыт)."""
    rows = session.exec(
        select(Ad).where(Ad.owner_id == user.id).order_by(Ad.created_at.desc())
    ).all()
    return _ad_stats_for_rows(session, rows)


@router.get("/ads/{ad_id}/stats")
def ad_mine_stats_one(ad_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Статистика одного объявления. Только владелец — чужое отдаёт 404 (не раскрываем существование, IDOR-защита)."""
    ad = session.get(Ad, ad_id)
    if not ad or ad.owner_id != user.id:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    ev = _events_by_ad(session, [ad.id])[ad.id]
    return _ad_stat_payload(ad, ev["impressions"], ev["clicks"], utcnow())


def _is_paid(session: Session, ad_id: int) -> bool:
    row = session.exec(
        select(Payment.id).where(
            Payment.purpose == "ad", Payment.ad_id == ad_id, Payment.status == "succeeded"
        )
    ).first()
    return row is not None


def _paid_ad_ids(session: Session, ad_ids: list) -> set:
    """Множество ad_id с подтверждённой оплатой рекламы (батч, чтобы не дёргать БД по одному)."""
    if not ad_ids:
        return set()
    return set(session.exec(
        select(Payment.ad_id).where(
            Payment.purpose == "ad", Payment.ad_id.in_(ad_ids), Payment.status == "succeeded"
        )
    ).all())


def _pending_ad_invoices(session: Session, ad_id: int) -> Sequence[Payment]:
    # The caller holds the Ad lock. A plain read avoids a second Payment lock during confirmation.
    return session.exec(select(Payment).where(
        Payment.purpose == "ad", Payment.ad_id == ad_id, Payment.status == "pending",
    ).limit(2)).all()


def _matches_ad_invoice(payment: Payment, ad: Ad, tier: str) -> bool:
    return (
        payment.user_id == ad.owner_id
        and not payment.provider_id
        and payment.method != "yookassa"
        and payment.tier == tier
        and payment.amount_kop == ad.budget_kop > 0
    )


def can_confirm_ad_invoice(session: Session, payment: Payment) -> bool:
    # confirm_manual_payment already holds this Payment lock. Never take another here.
    ad = session.get(Ad, payment.ad_id, with_for_update=True, populate_existing=True)
    if ad is None:
        return False
    if ad.owner_id is None:
        return True
    pending = _pending_ad_invoices(session, ad.id)
    tier = "renew" if _is_paid(session, ad.id) else ""
    return len(pending) == 1 and pending[0].id == payment.id and _matches_ad_invoice(payment, ad, tier)


_AD_QUOTE_FIELDS = (
    "package", "budget_kop", "period_days", "placements", "cities",
    "plan", "founder_lock", "priority", "starts_at", "ends_at",
)


def _ad_quote(ad: Ad) -> dict:
    return {field: getattr(ad, field) for field in _AD_QUOTE_FIELDS}


def _check_pending_ad_quote(ad: Ad, quote: dict) -> None:
    # The old forms serialize the same target lists with different comma spacing.
    for field in ("cities", "placements"):
        if _csv(getattr(ad, field)) == _csv(quote[field]):
            setattr(ad, field, quote[field])
    if _ad_quote(ad) != quote:
        raise _ad_invoice_pending()


def _ad_invoice_pending() -> HTTPException:
    return herr(409, "По объявлению есть ожидающий счёт. Сначала обратись в поддержку для сверки.",
                "Иғлан буйынса ябылмаған иҫәп бар. Тәүҙә ярҙам хеҙмәтенә мөрәжәғәт ит.",
                code="ad_invoice_pending")


def _existing_ad_invoice(session: Session, ad: Ad, tier: str) -> dict | None:
    pending = _pending_ad_invoices(session, ad.id)
    if not pending:
        return None
    if len(pending) != 1 or not _matches_ad_invoice(pending[0], ad, tier):
        raise _ad_invoice_pending()
    invoice = pending[0]
    return {"payment_id": invoice.id, "amount_kop": invoice.amount_kop, "status": "pending"}


def mark_ad_approved(session: Session, ad: Ad) -> None:
    now = utcnow()
    ad.status = "active"
    ad.reject_reason = ""
    ad.reviewed_at = now
    if ad.period_days <= 0:
        return
    if ad.owner_id is not None and session.exec(select(Payment.id).where(
        Payment.purpose == "ad", Payment.ad_id == ad.id, Payment.status.in_(("pending", "succeeded")),
    ).limit(1)).first() is not None:
        return
    # An unpaid ad without an invoice has only a provisional window.
    ad.starts_at = now
    ad.ends_at = now + timedelta(days=ad.period_days)


def _apply_package(ad: Ad, code: str) -> None:
    """Проставить тариф из конфига (места показа/цена/срок фиксируются при выборе пакета)."""
    pkg = AD_PACKAGES.get(code)
    if not pkg:
        return
    ad.package = code
    ad.placements = pkg["placements"]
    ad.budget_kop = pkg["amount_kop"]
    ad.period_days = pkg["period_days"]


class AdCreateIn(BaseModel):
    title: str = Field("", max_length=120)
    text: str = Field("", max_length=2000)
    button: str = Field("", max_length=60)
    target: str = Field("", max_length=300)
    package: str = Field("", max_length=40)       # код тарифа из AD_PACKAGES
    cities: str = Field("", max_length=500)        # CSV городов таргета; пусто = все


@router.post("/ads")
def ad_create(body: AdCreateIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Партнёр создаёт своё объявление (черновик). Анти-спам: лимит на владельца."""
    guard_ads()                       # запуск волнами: реклама включается своим флагом
    ensure_active(session, user.id)   # отстранённый разбором рекламу не заводит (волна 62)
    count = session.exec(select(func.count()).select_from(Ad).where(Ad.owner_id == user.id)).one()
    if count >= MAX_ADS_PER_OWNER:
        raise herr(429, "Слишком много объявлений — удали лишние", "Иғландар артыҡ күп — артығын бетер")
    title = body.title.strip()
    if not title:
        raise herr(422, "Заголовок обязателен", "Башлыҡ мотлаҡ")
    ad = Ad(
        owner_id=user.id, created_by=user.id, status="draft",
        title=title, text=body.text.strip(), button=body.button.strip(),
        target=safe_link(body.target, "ссылку"), cities=body.cities.strip(),
    )
    _apply_package(ad, body.package)
    session.add(ad)
    if not user.is_advertiser:            # первый созданный объявлением делает юзера рекламодателем
        user.is_advertiser = True
        session.add(user)
    session.commit()
    session.refresh(ad)
    return _ad_mine(ad, False)


def _own_editable_ad(ad_id: int, user: User, session: Session) -> Ad:
    """Достать СВОЁ редактируемое объявление или бросить понятную ошибку.
    404 (а не 403) на чужое — чтобы не раскрывать существование чужих объявлений.

    Отстранённый разбором (§2) объявление не правит и не сдаёт на модерацию: реклама — такое
    же активное действие, как публикация поездки (волна 62). Просмотр своей статистики
    при этом остаётся: свои цифры человек вправе видеть и на паузе."""
    ensure_active(session, user.id)
    ad = _lock_own_ad(session, ad_id, user.id)
    if ad.status not in AD_EDITABLE_STATUSES:
        raise herr(409, "Редактировать можно только черновик или отклонённое", "Тик ҡараламаны йәки кире ҡағылғанды үҙгәртеп була")
    return ad


@router.post("/ads/{ad_id}")   # POST (не PATCH): единообразно с admin/ads и без сюрпризов HttpURLConnection
def ad_update(ad_id: int, body: AdCreateIn, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Партнёр правит СВОЙ черновик/отклонённое."""
    ad = _own_editable_ad(ad_id, user, session)
    pending = _pending_ad_invoices(session, ad.id)
    quote = _ad_quote(ad)
    if body.title.strip():
        ad.title = body.title.strip()
    ad.text = body.text.strip()
    ad.button = body.button.strip()
    ad.target = safe_link(body.target, "ссылку")
    if not pending or "cities" in body.model_fields_set:
        ad.cities = body.cities.strip()
    if not pending or ("package" in body.model_fields_set and body.package != ad.package):
        _apply_package(ad, body.package)
    if pending:
        _check_pending_ad_quote(ad, quote)
    session.add(ad)
    session.commit()
    session.refresh(ad)
    return _ad_mine(ad, _is_paid(session, ad.id))


@router.post("/ads/{ad_id}/submit")
def ad_submit(ad_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Отправить своё объявление на модерацию (draft/rejected → pending_review)."""
    guard_ads()
    ad = _own_editable_ad(ad_id, user, session)
    if not ad.title.strip() or ad.package not in AD_PACKAGES:
        raise herr(422, "Заполни заголовок и выбери тариф", "Башлыҡты тултыр һәм тариф һайла")
    ad.status = "pending_review"
    ad.reject_reason = ""
    ad.submitted_at = utcnow()
    session.add(ad)
    session.commit()
    session.refresh(ad)
    try:  # уведомление админа — best-effort, не роняем сабмит если Telegram недоступен
        notify_admin_telegram(
            f"🆕 Реклама на модерации\n"
            f"ID: {ad.id}\n"
            f"Название: «{ad.title}»\n"
            f"От: {user.name or 'партнёр'}\n"
            f"Тариф: {ad.package or 'не указан'} · {format_ad_amount(ad.budget_kop)}\n\n"
            f"Одобрить или отклонить можно прямо тут:",
            reply_markup={
                "inline_keyboard": [[
                    {"text": "✅ Одобрить", "callback_data": f"ad:ok:{ad.id}"},
                    {"text": "❌ Отклонить", "callback_data": f"ad:no:{ad.id}"},
                ]]
            },
        )
    except Exception:
        pass
    return _ad_mine(ad, _is_paid(session, ad.id))


def _lock_own_ad(session: Session, ad_id: int, user_id: int) -> Ad:
    """Serialize the owner's quote edits and invoice requests for this listing."""
    ad = session.exec(
        select(Ad).where(Ad.id == ad_id, Ad.owner_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if ad is None:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    return ad


def format_ad_amount(amount_kop: int) -> str:
    rubles, kopecks = divmod(amount_kop, 100)
    return f"{rubles},{kopecks:02d} ₽" if kopecks else f"{rubles} ₽"


@router.post("/ads/{ad_id}/pay")
def ad_pay(ad_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Партнёр создаёт заявку на оплату СВОЕГО размещения (СБП «на доверии», подтверждает админ).
    Доступно после одобрения модерацией. В эфир объявление пойдёт, когда админ подтвердит оплату.

    Реклама выключена → «скоро»: брать деньги за показы, которых не будет, нельзя."""
    guard_ads()
    ad = _lock_own_ad(session, ad_id, user.id)
    if ad.status != "active":
        raise herr(409, "Оплата доступна после одобрения модерацией", "Түләү модерация раҫлағандан һуң мөмкин")
    if ad.budget_kop <= 0:
        raise herr(422, "У объявления не выбран тариф", "Иғландың тарифы һайланмаған")
    if _is_paid(session, ad.id):
        raise herr(409, "Уже оплачено", "Түләнгән инде")
    existing = _existing_ad_invoice(session, ad, "")
    if existing is not None:
        return existing
    payment = Payment(user_id=user.id, purpose="ad", ad_id=ad.id, amount_kop=ad.budget_kop, status="pending")
    session.add(payment)
    session.commit()
    session.refresh(payment)
    try:
        notify_admin_telegram(
            (
                f"💳 Оплата рекламы СБП\n"
                f"ID платежа: {payment.id}\n"
                f"Реклама: «{ad.title}»\n"
                f"Сумма: {format_ad_amount(payment.amount_kop)}\n"
                f"От: {user.name or 'партнёра'}\n\n"
                "Сначала проверь поступление в банке, потом подтверди здесь."
            ),
            reply_markup={
                "inline_keyboard": [[
                    {"text": "✅ Подтвердить", "callback_data": f"pay:ok:{payment.id}"},
                    {"text": "❌ Отклонить", "callback_data": f"pay:no:{payment.id}"},
                ]]
            },
        )
    except Exception:
        pass
    return {"payment_id": payment.id, "amount_kop": payment.amount_kop, "status": "pending"}


@router.post("/ads/{ad_id}/renew")
def ad_renew(ad_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)):
    """Продлить размещение своей рекламы ещё на один период (аудит 2026-08-08, волна 116).

    Чего тут не было. Кнопка «Продлить размещение» в приложении сразу показывала QR для СБП,
    НЕ сказав серверу ни слова. Человек переводил деньги, жал «Я перевёл» — и на сервере
    не появлялось ничего: ни заявки, ни сообщения Александру. Через несколько дней реклама
    гасла по сроку, а человек был уверен, что заплатил и его обманули.

    Обычная оплата для этого не годилась: она отвечает «Уже оплачено» (и правильно —
    иначе повторное нажатие плодило бы заявки на первую же оплату).

    Помечаем платёж `tier="renew"`: по этой метке подтверждение оплаты добавляет период
    К ОСТАТКУ, а не отсчитывает срок заново — иначе продление «про запас» съедало бы
    оплаченные дни.

    Реклама выключена → «скоро», по той же причине, что и оплата.
    """
    guard_ads()
    ad = _lock_own_ad(session, ad_id, user.id)
    if ad.status != "active":
        raise herr(409, "Продлить можно только показывающееся объявление",
                   "Тик күрһәтелгән иғланды оҙайтырға мөмкин")
    if ad.budget_kop <= 0:
        raise herr(422, "У объявления не выбран тариф", "Иғландың тарифы һайланмаған")
    if not _is_paid(session, ad.id):
        raise herr(409, "Сначала оплати размещение", "Тәүҙә урынлаштырыуҙы түлә")
    existing = _existing_ad_invoice(session, ad, "renew")
    if existing is not None:
        return existing
    payment = Payment(user_id=user.id, purpose="ad", ad_id=ad.id,
                      amount_kop=ad.budget_kop, status="pending", tier="renew")
    session.add(payment)
    session.commit()
    session.refresh(payment)
    try:
        notify_admin_telegram(
            (
                f"🔁 Продление рекламы СБП\n"
                f"ID платежа: {payment.id}\n"
                f"Реклама: «{ad.title}»\n"
                f"Сумма: {format_ad_amount(payment.amount_kop)}\n"
                f"От: {user.name or 'партнёра'}\n\n"
                "Сначала проверь поступление в банке, потом подтверди здесь."
            ),
            reply_markup={
                "inline_keyboard": [[
                    {"text": "✅ Подтвердить", "callback_data": f"pay:ok:{payment.id}"},
                    {"text": "❌ Отклонить", "callback_data": f"pay:no:{payment.id}"},
                ]]
            },
        )
    except Exception:
        pass
    return {"payment_id": payment.id, "amount_kop": payment.amount_kop, "status": "pending"}


# ---------- Админ ----------

class AdIn(BaseModel):
    partner_name: str = Field("", max_length=120)
    partner_contact: str = Field("", max_length=200)
    title: str = Field("", max_length=120)
    text: str = Field("", max_length=600)
    button: str = Field("", max_length=40)
    target: str = Field("", max_length=500)
    image_url: str = Field("", max_length=500)
    erid: str = Field("", max_length=60)
    plan: str = Field("standard", max_length=20)                   # founder/standard/premium
    placements: str = Field("", max_length=200)                     # CSV
    cities: str = Field("", max_length=500)                         # CSV
    priority: int = 0
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None       # null = бессрочно (founder)
    price: int = 0                           # ₽: если >0 → заявка на оплату админу (purpose=ad), реклама публикуется после подтверждения


class AdStatusIn(BaseModel):
    status: str                              # draft/active/paused/expired/archived


def _founder_slots_used(session: Session) -> int:
    rows = session.exec(select(Ad).where(Ad.plan == "founder", Ad.status != "archived")).all()
    return len(rows)


def _admin_view(ad: Ad, now: datetime, paid: bool = False) -> dict:
    d = _ad_public(ad)
    # партнёрское объявление живо только оплаченным; админское (owner_id=None) — как раньше
    live = _is_live(ad, now) and (ad.owner_id is None or paid)
    d.update({
        "partner_contact": ad.partner_contact,
        "founder_lock": ad.founder_lock,
        "priority": ad.priority,
        "status": ad.status,
        "reject_reason": ad.reject_reason,      # для админ-UI (что писали при отказе)
        "owner_id": ad.owner_id,                # чьё объявление (партнёр-самосервис или админское null)
        "package": ad.package,
        "paid": paid,
        "live": live,
        "expired": ad.ends_at is not None and ad.ends_at <= now,
        # Нет маркировки: объявление или уже скрыто из выдачи, или скроется в конце
        # переходного периода. Админ должен видеть такие раньше, чем закон.
        "erid_missing": not erid_ok(ad.erid),
        "erid_grace": _erid_grace_active(now),
        "starts_at": ad.starts_at.isoformat() if ad.starts_at else None,
        "ends_at": ad.ends_at.isoformat() if ad.ends_at else None,
        "created_at": ad.created_at.isoformat() if ad.created_at else None,
    })
    return d


@router.get("/admin/ads")
def admin_ads(limit: int = 200, offset: int = 0,
              user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Все объявления (кроме архива) + сколько founder-слотов занято."""
    now = utcnow()
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    rows = session.exec(
        select(Ad).where(Ad.status != "archived")
        .order_by(Ad.created_at.desc()).offset(offset).limit(limit)
    ).all()
    rows.sort(key=lambda a: a.created_at or now, reverse=True)
    paid = _paid_ad_ids(session, [a.id for a in rows])
    return {
        "founder_used": _founder_slots_used(session),
        "founder_limit": FOUNDER_LIMIT,
        "items": [_admin_view(a, now, a.id in paid) for a in rows],
    }


# ---------- Модерация партнёрских объявлений (self-serve) ----------

class AdApproveIn(BaseModel):
    erid: str = Field("", max_length=60)       # маркировка из ОРД (РФ закон): админ вставляет реальный erid при одобрении


class AdRejectIn(BaseModel):
    reason: str = Field("", max_length=500)


@router.post("/admin/ads/{ad_id}/approve", response_model=Ad)
def admin_approve_ad(ad_id: int, body: AdApproveIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Одобрить объявление (pending_review → active). В эфир пойдёт после оплаты (см. _is_live)."""
    ad = session.get(Ad, ad_id, with_for_update=True, populate_existing=True)
    if not ad:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    if body.erid.strip():
        ad.erid = body.erid.strip()
    # Без маркировки в эфир нельзя: закон о рекламе, штраф на юрлицо до 500 000 ₽.
    # Проверяем ЗДЕСЬ, а не только в форме админки: форму можно обойти прямым запросом.
    if not (ad.erid or "").strip():
        raise herr(
            422,
            "Нужен erid — реклама без маркировки запрещена. Получи номер в ОРД и вставь его.",
            "erid кәрәк — билдәләмәһеҙ реклама тыйыла. Номерҙы ОРД-та ал да индер.",
        )
    mark_ad_approved(session, ad)
    session.add(ad)
    session.commit()
    session.refresh(ad)
    notify_ad_decision(session, ad, approved=True)
    admin_action(user.id, "ads.approve", ad_id=ad_id)
    return ad


@router.post("/admin/ads/{ad_id}/reject", response_model=Ad)
def admin_reject_ad(ad_id: int, body: AdRejectIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Отклонить объявление (→ rejected) с причиной. Партнёр увидит причину и сможет исправить."""
    ad = session.get(Ad, ad_id, with_for_update=True, populate_existing=True)
    if not ad:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    ad.status = "rejected"
    ad.reject_reason = body.reason.strip()[:500]
    ad.reviewed_at = utcnow()
    session.add(ad)
    session.commit()
    session.refresh(ad)
    notify_ad_decision(session, ad, approved=False)
    admin_action(user.id, "ads.reject", ad_id=ad_id)
    return ad


@router.post("/admin/ads", response_model=Ad)
def admin_create_ad(body: AdIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Создать объявление. founder ограничен лимитом 10."""
    plan = body.plan if body.plan in ("founder", "standard", "premium") else "standard"
    if plan == "founder" and _founder_slots_used(session) >= FOUNDER_LIMIT:
        raise HTTPException(400, f"Слоты основателей заняты ({FOUNDER_LIMIT}/{FOUNDER_LIMIT})")
    ad = Ad(
        partner_name=body.partner_name.strip(),
        partner_contact=body.partner_contact.strip(),
        title=body.title.strip(),
        text=body.text.strip(),
        button=body.button.strip(),
        target=safe_link(body.target, "ссылку"),
        image_url=guard_own_media_url(body.image_url),   # чужой хост = слежка за всеми зрителями
        erid=body.erid.strip(),
        plan=plan,
        placements=body.placements.strip(),
        cities=body.cities.strip(),
        founder_lock=(plan == "founder"),
        priority=body.priority,
        starts_at=client_dt_to_utc(body.starts_at) or utcnow(),
        ends_at=None if plan == "founder" else client_dt_to_utc(body.ends_at),
        status="draft",
        created_by=user.id,
    )
    session.add(ad)
    session.commit()
    session.refresh(ad)
    # Платная реклама (price>0): заявка на оплату попадёт в /admin/payments/pending.
    # Реклама опубликуется автоматически, когда админ подтвердит платёж (purpose=ad).
    if body.price > 0:
        session.add(Payment(user_id=user.id, purpose="ad", ad_id=ad.id, amount_kop=body.price * 100))
        session.commit()
    admin_action(user.id, "ads.create", ad_id=ad.id)
    return ad


@router.post("/admin/ads/{ad_id}", response_model=Ad)
def admin_update_ad(ad_id: int, body: AdIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Обновить контент/таргет/срок объявления."""
    ad = session.get(Ad, ad_id, with_for_update=True, populate_existing=True)
    if not ad:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    pending = ad.owner_id is not None and bool(_pending_ad_invoices(session, ad.id))
    quote = _ad_quote(ad)
    fields = body.model_fields_set
    for field in ("partner_name", "partner_contact", "title", "text", "button", "erid", "placements", "cities"):
        if not pending or field in fields:
            setattr(ad, field, (getattr(body, field) or "").strip())
    # Ссылка перехода — через ту же проверку, что и при создании (волна 145). Раньше этот
    # цикл переписывал её как обычную строку, и админская правка возвращала любой адрес.
    if not pending or "target" in fields:
        ad.target = safe_link(body.target, "ссылку")
    # Картинку — через проверку хоста: она грузится у каждого, кто увидит объявление (волна 39).
    if not pending or "image_url" in fields:
        ad.image_url = guard_own_media_url(body.image_url)
    if not pending or "priority" in fields:
        ad.priority = body.priority
    if (not pending or "plan" in fields) and body.plan in ("founder", "standard", "premium"):
        ad.plan = body.plan
        ad.founder_lock = body.plan == "founder"
    if body.starts_at:
        ad.starts_at = client_dt_to_utc(body.starts_at)
    if not pending or "ends_at" in fields:
        ad.ends_at = None if ad.plan == "founder" else client_dt_to_utc(body.ends_at)
    if pending:
        _check_pending_ad_quote(ad, quote)
    session.add(ad)
    session.commit()
    session.refresh(ad)
    # След обязателен (аудит 2026-08-08, волна 166). Эта ручка переписывает ВСЁ содержимое
    # чужого оплаченного объявления: заголовок, текст, ссылку перехода, картинку, тариф и срок.
    # Соседняя кнопка «снять с эфира» след оставляла, а подмена содержимого молчала — то есть
    # потом нечем ответить на вопрос, кто поменял «Обеды по-домашнему» на «Займы под 0%»
    # и когда именно у объявления сменился тариф. Пишем идентификаторы, не содержимое (§8).
    admin_action(user.id, "ads.update", ad_id=ad_id, plan=ad.plan, status=ad.status)
    return ad


@router.post("/admin/ads/{ad_id}/status", response_model=Ad)
def admin_set_status(ad_id: int, body: AdStatusIn, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Опубликовать / поставить на паузу / архивировать."""
    if body.status not in ("draft", "active", "paused", "expired", "archived"):
        raise herr(400, "Недопустимый статус", "Ярамаған статус")
    ad = session.get(Ad, ad_id, with_for_update=True, populate_existing=True)
    if not ad:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    # При публикации founder — снова проверяем лимит (если был архивный)
    if body.status == "active" and ad.plan == "founder" and ad.status == "archived" and _founder_slots_used(session) >= FOUNDER_LIMIT:
        raise HTTPException(400, f"Слоты основателей заняты ({FOUNDER_LIMIT}/{FOUNDER_LIMIT})")
    was = ad.status
    ad.status = body.status
    session.add(ad)
    session.commit()
    session.refresh(ad)
    notify_ad_status_change(session, ad, was)
    admin_action(user.id, "ads.status", ad_id=ad_id, status=body.status)
    return ad


def notify_ad_status_change(session, ad, was: str) -> None:
    """Сказать владельцу платной рекламы, что её сняли с эфира или вернули.

    Про одобрение и отказ человеку говорили с самой волны 24, а про снятие руками — нет
    (аудит 2026-08-08, волна 86). Для партнёра это выглядит так: он заплатил, реклама шла,
    а потом перестала показываться. Ни письма, ни пуша — только догадки, что сломалось.
    Деньги при этом уплачены вперёд, и молчание тут читается как «нас обманули».

    Админские объявления (без владельца) молчат: адресата нет. Смена статуса «ни туда
    ни сюда» (draft → archived у неопубликованного) тоже молчит — человек ещё ничего
    не видел в эфире и ничего не потерял.
    """
    if not ad.owner_id:
        return
    live_before, live_after = was == "active", ad.status == "active"
    if live_before == live_after:
        return
    if live_after:
        push_notification(
            session, ad.owner_id, "ads",
            "Реклама снова в эфире", "Реклама кире эфирҙа",
            f"«{ad.title}» опять показывается людям 💚",
            f"«{ad.title}» кире кешеләргә күренә 💚",
            ref_kind="ad", ref_id=ad.id,
        )
    else:
        push_notification(
            session, ad.owner_id, "ads",
            "Реклама снята с показа", "Реклама күрһәтеүҙән алынды",
            f"«{ad.title}» сейчас не показывается. Вопросы — напиши в поддержку 💚",
            f"«{ad.title}» хәҙер күренмәй. Һорауҙар — ярҙам хеҙмәтенә яҙ 💚",
            ref_kind="ad", ref_id=ad.id,
        )


@router.delete("/admin/ads/{ad_id}")
def admin_delete_ad(ad_id: int, user: User = Depends(require_telegram_admin), session: Session = Depends(get_session)):
    """Мягкое удаление — в архив (статистика сохраняется)."""
    ad = session.get(Ad, ad_id, with_for_update=True, populate_existing=True)
    if not ad:
        raise herr(404, "Объявление не найдено", "Иғлан табылманы")
    ad.status = "archived"
    session.add(ad)
    session.commit()
    admin_action(user.id, "ads.delete", ad_id=ad_id)
    return {"ok": True}
