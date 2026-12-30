"""Качество: жалобы + лестница наказаний (волна 2, §9 «Качество, рейтинги, наказания»).

Принципы (утверждены): честно / прозрачно / анонимно; человек в контуре (разбор у админа,
право объяснения); попутка мягче такси; SOS/безопасность — железно. Цель жалобы НИКОГДА
не видит автора: reporter_id отдаётся ТОЛЬКО админу, пуш цели — без имени/деталей.

Лестница (авто + человек):
  🟡 rating < quality_advice_rating (4.8)  → мягкий пуш-совет (дедуп: не чаще 1/нед).
  🟠 rating < matcher_low_rating (4.6)     → штраф к score в matcher (реже получает заказы).
  🔴 ≥ quality_pause_reports resolved-жалоб за quality_window_days → авто-пауза ТАКСИ
     quality_pause_hours (72ч) + пуш. Гейт как долговой: presence/offer/accept; ПОПУТКА работает.
  ⛔ Тяжёлая категория (safety_threat/kicked_out/dangerous_driving) при создании жалобы →
     немедленный Telegram админу + авто-пауза такси до разбора (reason=review).
     Разбор: /admin/reports/{id}/resolve|reject — resolve снимает/оставляет паузу (keep_pause).

Пассажирская сторона: resolved-жалобы категорий no_show/unpaid/damage → страйк пассажиру
(переиспользует механику B3: то же окно/лимит/пауза такси-заказов; попутка не затрагивается).

Право объяснения: GET /me/restrictions — цель видит свои активные ограничения (что, до когда,
«попутка работает», «напиши в поддержку») БЕЗ раскрытия автора.
"""
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import update
from sqlmodel import Session, select

from .taxi_quality_pause_models import TaxiQualityPause
from .config import settings
from .errors import herr
from .models import DriverProfile, Report, User
from .services import push_bilingual, push_notification
from .timeutil import utcnow

# ------------------------------ перечень категорий ------------------------------
# Закрытый список (Literal в схеме ручки). Названия RU + черновой BA (финал — за Александром).
REPORT_CATEGORIES = (
    "rude",               # нахамил
    "kicked_out",         # высадил (тяжёлая)
    "dangerous_driving",  # опасное вождение (тяжёлая)
    "price_fraud",        # обман с ценой
    "dirty_car",          # грязная машина
    "late",               # опоздал
    "safety_threat",      # угроза безопасности (тяжёлая)
    "no_show",            # не пришёл (пассажирский страйк)
    "damage",             # испортил машину (пассажирский страйк)
    "unpaid",             # не заплатил (пассажирский страйк)
    "other",              # другое (свободный текст)
)

# ⛔ Тяжёлые: мгновенный Telegram админу + авто-пауза такси до разбора.
SEVERE_CATEGORIES = frozenset({"safety_threat", "kicked_out", "dangerous_driving"})
# Пассажирские: resolved-жалоба = страйк пассажиру (механика B3, пауза такси-заказов).
PASSENGER_STRIKE_CATEGORIES = frozenset({"no_show", "unpaid", "damage"})

# Человеческие названия категорий (RU, черновой BA) — для пуша цели и админки.
CATEGORY_LABELS = {
    "rude": ("грубость", "тупаҫлыҡ"),
    "kicked_out": ("высадил в пути", "юлда төшөрөп ҡалдырған"),
    "dangerous_driving": ("опасное вождение", "хәүефле йөрөтөү"),
    "price_fraud": ("обман с ценой", "хаҡ менән алдау"),
    "dirty_car": ("грязная машина", "бысраҡ машина"),
    "late": ("опоздание", "һуңлау"),
    "safety_threat": ("угроза безопасности", "хәүефһеҙлеккә янау"),
    "no_show": ("не пришёл к машине", "машинаға килмәгән"),
    "damage": ("испортил машину", "машинаны боҙған"),
    "unpaid": ("не заплатил", "түләмәгән"),
    "other": ("другое", "башҡа"),
}

# Причины паузы такси (DriverProfile.taxi_pause_reason).
PAUSE_REASON_REPORTS = "reports"   # 🔴 накопленные resolved-жалобы (авто, 72ч)
PAUSE_REASON_REVIEW = "review"     # ⛔ тяжёлая жалоба — до разбора у админа
PAUSE_REASON_ADMIN = "admin"       # вручную админом (/admin/quality/{id}/pause)
PAUSE_REASON_LEGACY = "legacy"     # прежний срок без известной причины
_PAUSE_PRIORITY = {
    PAUSE_REASON_LEGACY: 0,
    PAUSE_REASON_REPORTS: 1,
    PAUSE_REASON_ADMIN: 2,
    PAUSE_REASON_REVIEW: 3,
}

# «Далеко» для паузы до разбора: разбор снимает/оставляет, само не истекает.
REVIEW_PAUSE_DAYS = 3650


def category_label(cat: str) -> tuple[str, str]:
    return CATEGORY_LABELS.get(cat, CATEGORY_LABELS["other"])


# ------------------------------ пауза такси (водитель) ------------------------------
def _profile(session: Session, user_id: int) -> Optional[DriverProfile]:
    return session.exec(
        select(DriverProfile).where(DriverProfile.user_id == user_id).execution_options(populate_existing=True)
    ).first()


def _legacy_deadline(profile: DriverProfile, reason: str) -> Optional[datetime]:
    return profile.taxi_paused_until if profile.taxi_pause_reason == reason else None


def _clear_legacy_deadline(profile: DriverProfile, reason: str) -> None:
    if profile.taxi_pause_reason == reason:
        profile.taxi_paused_until = None
        profile.taxi_pause_reason = None


def _active_taxi_pauses(session: Session, user_id: int, now: datetime) -> dict[str, datetime]:
    rows = session.exec(
        select(DriverProfile.taxi_paused_until, DriverProfile.taxi_pause_reason,
               TaxiQualityPause.reason, TaxiQualityPause.until)
        .outerjoin(TaxiQualityPause, (TaxiQualityPause.profile_id == DriverProfile.id)
                   & (TaxiQualityPause.until > now))
        .where(DriverProfile.user_id == user_id)
    ).all()
    if not rows:
        return {}
    active = {reason: until for _, _, reason, until in rows if reason is not None}
    legacy_until, legacy_reason, _, _ = rows[0]
    if legacy_until is not None and legacy_until > now:
        reason = legacy_reason if legacy_reason in _PAUSE_PRIORITY else PAUSE_REASON_LEGACY
        active[reason] = max(legacy_until, active.get(reason, legacy_until))
    return active


def _effective_pause(active: dict[str, datetime]) -> tuple[Optional[str], Optional[datetime]]:
    return max(active.items(), key=lambda item: (item[1], _PAUSE_PRIORITY[item[0]]), default=(None, None))


def taxi_pause_state(session: Session, user_id: int,
                     now: Optional[datetime] = None) -> tuple[Optional[str], Optional[datetime]]:
    """Return the reason and deadline of the restriction that lasts longest."""
    return _effective_pause(_active_taxi_pauses(session, user_id, now or utcnow()))


def taxi_pause_until(session: Session, user_id: int, now: Optional[datetime] = None) -> Optional[datetime]:
    """Дата, после которой перестанут действовать все текущие паузы такси."""
    return taxi_pause_state(session, user_id, now)[1]

def taxi_pause_message(reason: Optional[str] = None) -> tuple[str, str]:
    """Текст гейта на русском и башкирском по сохранённой причине паузы."""
    if reason == PAUSE_REASON_REVIEW:
        ru = "Пауза такси связана с серьёзной жалобой."
        ba = "Такси паузаһы етди ялыу менән бәйле."
    elif reason == PAUSE_REASON_REPORTS:
        ru = "Такси на паузе из-за нескольких подтверждённых жалоб."
        ba = "Бер нисә раҫланған ялыу арҡаһында такси паузала."
    elif reason == PAUSE_REASON_ADMIN:
        ru = "Поддержка поставила такси на паузу."
        ba = "Ярдам хеҙмәте таксины паузаға ҡуйҙы."
    else:
        ru = "Такси на паузе."
        ba = "Такси паузала."
    return (f"{ru} Попутка работает как обычно 💚 Детали — в кабинете, вопросы — в поддержку.",
            f"{ba} Юлдаш ғәҙәттәгесә эшләй 💚 Ентеклеләр — кабинетта, һорауҙар — ярҙам хеҙмәтенә.")


def guard_taxi_quality(session: Session, driver_id: int, now: Optional[datetime] = None) -> None:
    """Гейт такси по качеству (в стиле долгового/отдыха): presence/offer/accept.
    Активный заказ НЕ рубим (переходы arrived/onboard/done через гейт не ходят)."""
    reason, until = taxi_pause_state(session, driver_id, now)
    if until is not None:
        raise herr(403, *taxi_pause_message(reason))


def under_severe_review(session: Session, user_id: int,
                        now: Optional[datetime] = None) -> bool:
    """Действует ли ограничение платной работы из-за тяжёлой жалобы.

    Тяжёлая — это `SEVERE_CATEGORIES`: угроза безопасности, высадил в пути, опасное вождение.
    По ним сервис не ждёт накопления, а снимает человека с работы немедленно и зовёт живого
    админа. Отличается от обычной паузы по накопленным жалобам (`reports`) и от ручной
    админской (`admin`) — те про качество ТАКСИ-сервиса, эта про руль и чужую жизнь.
    """
    return PAUSE_REASON_REVIEW in _active_taxi_pauses(session, user_id, now or utcnow())


def severe_review_message() -> tuple:
    """Двуязычное объяснение активного ограничения платной работы.

    Пришёл из волны 214 одной склеенной строкой «RU · BA». Такую строку клиент показать не
    умеет и подменяет общим «нет доступа»: башкироязычный водитель видел «Был эшкә рөхсәт
    юҡ» вместо объяснения — ровно то, что чинилось у отдыха и паузы по качеству
    (аудит сценариев 30.08). Правило одно на все отказы: пара, а не склейка.
    """
    return ("Платные рейсы на паузе из-за серьёзной жалобы. Попутка работает как обычно 💚",
            "Етди ялыу арҡаһында түләүле рейстар паузала. Юлдаш ғәҙәттәгесә эшләй 💚")


def guard_not_under_severe_review(session: Session, user_id: int,
                                  now: Optional[datetime] = None) -> None:
    """Гейт платной работы при действующей паузе из-за тяжёлой жалобы.

    Стоит на такси (через `guard_taxi_quality`, где перекрыто более широкой паузой) И на
    курьерской двери. Раньше пауза жила только в такси-гейте: на человека жаловались
    за опасное вождение, сервис в ту же минуту снимал его с такси и звал админа — а он
    открывал вкладку доставки и брал платный рейс Акъяр — Сибай. Тот же руль, та же трасса,
    тот же неразобранный случай.

    ПОПУТКУ не трогает намеренно, и «по пути» с коробкой тоже: «попутка мягче такси» —
    записанный принцип, и текст паузы прямо обещает человеку «Попутка работает как обычно».
    Сосед, который и так едет в Сибай, — не профессиональный рейс.

    Накопленные жалобы (`reports`) и ручную паузу админа (`admin`) сюда НЕ тянем: они про
    качество такси-сервиса, а у курьера своя лестница по своим оценкам (волна 186). Если
    админу нужно остановить человека везде — для этого есть пауза «Справедливости», она
    доходит до всех дверей.
    """
    if under_severe_review(session, user_id, now):
        raise herr(403, *severe_review_message())


def pause_taxi(session: Session, user_id: int, hours: Optional[int] = None,
               reason: str = PAUSE_REASON_ADMIN, now: Optional[datetime] = None) -> Optional[DriverProfile]:
    """Поставить такси на паузу (пауза только УДЛИНЯЕТСЯ — короткая не съедает длинную).
    hours=None → «до разбора» (REVIEW_PAUSE_DAYS). Нет профиля водителя → None (пассажир)."""
    started_at = now or utcnow()
    profile, applied = _extend_taxi_pause(session, user_id, hours, reason, started_at)
    if applied is not None:
        _tell_about_pause(session, user_id, applied, hours, _new_pause_until(hours, started_at))
    return profile


def _new_pause_until(hours: Optional[int], now: datetime) -> datetime:
    return now + (timedelta(hours=hours) if hours is not None else timedelta(days=REVIEW_PAUSE_DAYS))


def _extend_taxi_pause(session: Session, user_id: int, hours: Optional[int], reason: str,
                       now: datetime, *, defer_commit: bool = False) -> tuple[Optional[DriverProfile], Optional[str]]:
    _lock_review_profile(session, user_id)
    profile = _profile(session, user_id)
    until = _new_pause_until(hours, now)
    applied = None
    if profile is not None:
        pause = session.get(TaxiQualityPause, (profile.id, reason), populate_existing=True)
        legacy = _legacy_deadline(profile, reason)
        if (legacy is None or legacy < until) and (pause is None or pause.until < until):
            if pause is None:
                pause = TaxiQualityPause(profile_id=profile.id, reason=reason, until=until)
            else:
                pause.until = until
            _clear_legacy_deadline(profile, reason)
            session.add(pause)
            applied = reason
    if not defer_commit:
        session.commit()
    return profile, applied

def taxi_pause_notice_if(user_id: int, expected: tuple[str, datetime] | None = None) -> Callable[[Session], bool]:
    """Keep the decision and the notification record in the same locked session."""
    def record(session: Session) -> bool:
        _lock_review_profile(session, user_id)
        active = _active_taxi_pauses(session, user_id, utcnow())
        if expected is None:
            return not active
        reason, until = expected
        return active.get(reason) == until
    return record


def _tell_about_pause(session: Session, user_id: int, reason: str, hours: Optional[int],
                      until: datetime) -> None:
    """Сказать водителю, что такси на паузе и почему.

    Уведомление стояло только на одном пути — когда паузу выдаёт автомат по накопленным
    жалобам. Ручная пауза от админа и пауза «до разбора» уходили молча: у человека просто
    переставали приходить заказы (аудит 2026-08-08, волна 83). Он думает, что приложение
    сломалось, пишет в поддержку, теряет смену. Наказание без объяснения — это не наказание,
    а поломка в его глазах.

    Теперь текст живёт в одном месте: кто бы ни поставил паузу, человек узнаёт причину.
    Попутка при этом работает — это важно сказать сразу, иначе водитель решит, что закрыто всё.
    """
    if reason == PAUSE_REASON_REVIEW:
        ru = ("Такси на паузе, пока разбираем жалобу. Попутка работает как обычно 💚 "
              "Своя версия — напиши в поддержку.")
        ba = ("Ялыуҙы тикшергәнсе такси паузала. Юлдаш ғәҙәттәгесә эшләй 💚 "
              "Үҙ һүҙең булһа — ярҙам хеҙмәтенә яҙ.")
    elif reason == PAUSE_REASON_ADMIN:
        h = hours if hours is not None else REVIEW_PAUSE_DAYS * 24
        ru = (f"Поддержка поставила такси на паузу — {h} ч. Попутка работает как обычно 💚 "
              f"Вопросы — напиши в поддержку.")
        ba = (f"Ярҙам хеҙмәте таксины {h} сәғәткә паузаға ҡуйҙы. Юлдаш ғәҙәттәгесә эшләй 💚 "
              f"Һорауҙар — ярҙам хеҙмәтенә яҙ.")
    else:
        return   # лестница жалоб рассказывает про паузу своим текстом (apply_ladder_after_resolve)
    push_notification(
        session, user_id, "safety",
        "Такси на паузе", "Такси паузала",
        ru, ba, ref_kind="debt", ref_id=user_id,
        record_if=taxi_pause_notice_if(user_id, (reason, until)),
    )


def _remove_taxi_pause(session: Session, profile: DriverProfile, reason: str, now: datetime) -> bool:
    pause = session.get(TaxiQualityPause, (profile.id, reason), populate_existing=True)
    legacy = _legacy_deadline(profile, reason)
    if pause is not None:
        session.delete(pause)
    _clear_legacy_deadline(profile, reason)
    return (pause is not None and pause.until > now) or (legacy is not None and legacy > now)


def unpause_taxi(session: Session, user_id: int) -> Optional[DriverProfile]:
    now = utcnow()
    _lock_review_profile(session, user_id)
    profile = _profile(session, user_id)
    if profile is None:
        return None
    released = _remove_taxi_pause(session, profile, PAUSE_REASON_ADMIN, now)
    available = released and taxi_pause_until(session, user_id, now) is None
    session.commit()
    if available:
        tell_taxi_available(session, user_id)
    return profile


def tell_taxi_available(session: Session, user_id: int) -> None:
    push_notification(
        session, user_id, "safety",
        "Такси снова доступно", "Такси кире асыҡ",
        "Пауза снята — можно принимать заказы 💚",
        "Пауза алынды — заказдарҙы ала алаһың 💚",
        ref_kind="debt", ref_id=user_id,
        record_if=taxi_pause_notice_if(user_id),
    )

# ------------------------------ жалобы: создание / разбор ------------------------------
def notify_target_new_report(session: Session, report: Report) -> None:
    """Пуш цели о жалобе — БЕЗ имени/деталей автора (анонимность = продукт).
    Только категория + спокойный тон + путь (кабинет/поддержка)."""
    ru, ba = category_label(report.category)
    push_notification(
        session, report.target_user_id, "safety",
        "Поступила жалоба", "Ялыу килде",
        f"Категория: {ru}. Мы разберёмся спокойно — детали в кабинете, "
        f"своя версия — через поддержку.",
        f"Категория: {ba}. Тыныс ҡына тикшерәбеҙ — ентеклеләр кабинетта, "
        f"үҙ һүҙең — ярҙам хеҙмәте аша.",
    )


def tell_report_decision(session: Session, report: Report, confirmed: bool) -> None:
    """Сказать обеим сторонам, чем кончился разбор жалобы.

    Раньше разбор заканчивался молча (аудит 2026-08-08, волна 85). Это било по обоим:

    * **Тот, кто пожаловался**, писал после неприятной поездки и больше не слышал ничего.
      Человек не понимает, посмотрели его жалобу или она утонула, — и в следующий раз
      просто не пишет. Тишина учит молчать, а на молчании безопасность не строится.
    * **Тот, на кого пожаловались**, получал «поступила жалоба, разбираемся» — и всё.
      Если жалоба не подтвердилась, он об этом не узнавал и оставался с ощущением висящего
      обвинения.

    Приватность обеих сторон не трогаем: автору не пишем, что именно сделали с человеком
    (это чужое наказание), цели не пишем, кто пожаловался (анонимность — продукт).
    """
    ru_cat, ba_cat = category_label(report.category)
    if report.reporter_id is not None:
        if confirmed:
            body_ru = (f"Твоё обращение ({ru_cat}) подтвердилось — мы приняли меры. "
                       f"Спасибо, что рассказал: так безопаснее всем 💚")
            body_ba = (f"Мөрәжәғәтең ({ba_cat}) раҫланды — саралар күрҙек. "
                       f"Әйткәнең өсөн рәхмәт: шулай бөтәһенә лә именерәк 💚")
        else:
            body_ru = (f"Мы разобрали твоё обращение ({ru_cat}). В этот раз нарушения не нашли, "
                       f"но сигнал сохранили. Если повторится — пиши сразу 💚")
            body_ba = (f"Мөрәжәғәтеңде ({ba_cat}) тикшерҙек. Был юлы боҙоу табылманы, "
                       f"әммә сигналды һаҡлап ҡуйҙыҡ. Ҡабатланһа — шунда уҡ яҙ 💚")
        push_notification(
            session, report.reporter_id, "safety",
            "Разбор закончен", "Тикшереү тамамланды",
            body_ru, body_ba,
        )
    # Цели пишем ТОЛЬКО про снятое обвинение: про подтверждённое она узнаёт вместе
    # с наказанием, и второе сообщение подряд про то же — это уже добивание.
    if not confirmed and report.target_user_id is not None:
        push_notification(
            session, report.target_user_id, "safety",
            "Жалоба не подтвердилась", "Ялыу раҫланманы",
            "Разбор этой жалобы закончен, нарушения не нашли. Статус ограничений — в кабинете.",
            "Был ялыуҙы тикшереү тамамланды, боҙоу табылманы. Сикләүҙәр тураһында — кабинетта.",
        )


def escalate_severe(session: Session, report: Report, reporter: User) -> None:
    """⛔ Тяжёлая категория: немедленный Telegram админу (личности видит ТОЛЬКО модератор)
    + авто-пауза такси цели до разбора (попутка работает). SOS/безопасность — железно.

    Пауза ставится ТОЛЬКО по жалобе, привязанной к общей поездке, заказу или доставке
    (аудит 2026-08-07). Раньше привязки не требовалось: жалоба без поездки берёт цель прямо
    из `target_user_id`, участие никто не проверяет — и любой вошедший одним запросом
    выключал такси любому водителю на REVIEW_PAUSE_DAYS, то есть до ручного разбора. Для
    водителя это потерянный заработок, для конкурента — кнопка «убрать соседа с линии».

    Замысел был правильный и записан в самой модели: «привязка к поездке доказывает, что
    стороны реально ехали вместе» (models.py, Report). Не хватало, чтобы авто-пауза этой
    привязки требовала. Пожаловаться на постороннего по-прежнему можно, и админ такую жалобу
    увидит — нет только автоматического наказания без доказательства встречи.
    """
    from .services import notify_admin_telegram   # локальный импорт: тесты патчат services
    if report.category not in SEVERE_CATEGORIES:
        return
    # Не «есть номер поездки», а «встреча реально состоялась»: номер брони ставится одним тапом
    # постороннего, и этого хватало, чтобы выключить честному водителю работу (волна 158).
    from .safety_logic import trip_really_happened
    tied_to_trip = trip_really_happened(
        session, booking_id=report.booking_id, order_id=report.order_id,
        parcel_id=report.parcel_id,
    )
    if tied_to_trip:
        _lock_review_profile(session, report.target_user_id)
        started_at = utcnow()
        profile, applied = _extend_taxi_pause(session, report.target_user_id, None, PAUSE_REASON_REVIEW, started_at)
        if applied is not None:
            _tell_about_pause(session, report.target_user_id, applied, None, _new_pause_until(None, started_at))
            pause_info = "Такси цели на паузе до разбора."
        elif profile is None:
            pause_info = "Пауза такси не поставлена, профиля водителя нет. / Йөрөтөүсе профиле юҡ."
        else:
            pause_info = "Действует прежняя пауза такси. / Таксиҙың элекке паузаһы ғәмәлдә."
    else:
        session.commit()
        pause_info = (
            "⚠️ Жалоба БЕЗ общей поездки — паузу автоматически не ставим (иначе так можно "
            "выключить любого водителя). Реши вручную."
        )
    target = session.get(User, report.target_user_id)
    ru, _ = category_label(report.category)
    notify_admin_telegram(
        f"⛔ Тяжёлая жалоба (Юлдаш) #{report.id}\n"
        f"Категория: {ru} ({report.category})\n"
        f"На: {(target.name if target else '')} (id {report.target_user_id}, "
        f"{target.phone if target else '—'})\n"
        f"От: {reporter.name or '—'} (id {reporter.id})\n"
        f"Детали: {report.reason or '—'}\n"
        f"{pause_info} Разбор: /admin/reports"
    )


def resolved_report_times(session: Session, target_id: int, since: datetime,
                          categories: Optional[frozenset] = None) -> list[datetime]:
    """Метки времени resolved-жалоб на target за окно (для лестницы и страйков)."""
    rows = session.exec(
        select(Report).where(
            Report.target_user_id == target_id,
            Report.status == "resolved",
            Report.created_at >= since,
        )
    ).all()
    return [r.resolved_at or r.created_at for r in rows
            if categories is None or r.category in categories]


def apply_ladder_after_resolve(session: Session, target_id: int, now: Optional[datetime] = None,
                               *, defer_commit: bool = False) -> bool:
    """🔴 ≥ quality_pause_reports resolved-жалоб за quality_window_days → авто-пауза такси
    quality_pause_hours + пуш. Возврат: поставили ли паузу этим вызовом."""
    now = now or utcnow()
    since = now - timedelta(days=settings.quality_window_days)
    # Wait for other decisions for this driver before counting their committed reports.
    _lock_review_profile(session, target_id)
    times = resolved_report_times(session, target_id, since)
    if len(times) < settings.quality_pause_reports:
        if not defer_commit:
            session.commit()
        return False
    h = settings.quality_pause_hours
    _, applied = _extend_taxi_pause(session, target_id, h, PAUSE_REASON_REPORTS, now, defer_commit=defer_commit)
    if applied is not None and not defer_commit:
        tell_ladder_pause(session, target_id, now)
    return applied is not None


def tell_ladder_pause(session: Session, target_id: int, started_at: datetime) -> None:
    # Это наказание: человека отключили от заработка. Проверено пробой — записей у него было
    # НОЛЬ, он узнавал о паузе, упершись в закрытые заказы (аудит 2026-08-08, волна 20).
    # Заодно тексты разъехались по языкам: раньше в одном пуше шли оба через « · ».
    h = settings.quality_pause_hours
    push_notification(
        session, target_id, "safety",
        "Такси на паузе", "Такси паузала",
        f"За месяц накопилось несколько подтверждённых жалоб — такси на паузе {h} ч. "
        f"Попутка работает как обычно 💚 Своя версия — напиши в поддержку.",
        f"Айҙа бер нисә раҫланған ялыу йыйылды — такси {h} сәғәткә паузала. "
        f"Юлдаш ғәҙәттәгесә эшләй 💚 Үҙ һүҙең булһа — ярҙам хеҙмәтенә яҙ.",
        ref_kind="debt", ref_id=target_id,
        record_if=taxi_pause_notice_if(target_id, (PAUSE_REASON_REPORTS, _new_pause_until(h, started_at))),
    )


def _lock_review_profile(session: Session, target_id: int) -> None:
    # Сериализуем запись сроков и разбор жалоб одного водителя.
    if session.get_bind().dialect.name == "sqlite":
        session.execute(update(DriverProfile).where(DriverProfile.user_id == target_id)
                        .values(taxi_paused_until=DriverProfile.taxi_paused_until)
                        .execution_options(synchronize_session=False))
    else:
        session.exec(select(DriverProfile.id).where(DriverProfile.user_id == target_id).with_for_update()).first()


def _open_severe_reports(target_id: int):
    return select(Report.id).where(
        Report.target_user_id == target_id,
        Report.status.in_(["new", "reviewing"]),
        Report.category.in_(SEVERE_CATEGORIES),
    ).exists()


def keep_review_pause(session: Session, target_id: int, resolved_at: datetime) -> bool:
    """Установить срок только для уже действующего ограничения по тяжёлой жалобе."""
    _lock_review_profile(session, target_id)
    profile = _profile(session, target_id)
    if profile is None or session.exec(select(_open_severe_reports(target_id))).one():
        return False
    pause = session.get(TaxiQualityPause, (profile.id, PAUSE_REASON_REVIEW), populate_existing=True)
    legacy = _legacy_deadline(profile, PAUSE_REASON_REVIEW)
    current = max((value for value in (pause.until if pause else None, legacy) if value is not None),
                  default=None)
    until = resolved_at + timedelta(hours=settings.quality_pause_hours)
    if current is None or current <= until:
        return False
    if pause is None:
        pause = TaxiQualityPause(profile_id=profile.id, reason=PAUSE_REASON_REVIEW, until=until)
    else:
        pause.until = until
    _clear_legacy_deadline(profile, PAUSE_REASON_REVIEW)
    session.add(pause)
    return True


def maybe_release_review_pause(session: Session, target_id: int, *,
                               now: Optional[datetime] = None, defer_commit: bool = False) -> bool:
    """Снять ограничение разбора. Вернуть, можно ли сообщить о доступности такси."""
    now = now or utcnow()
    _lock_review_profile(session, target_id)
    profile = _profile(session, target_id)
    available = False
    if profile is not None and not session.exec(select(_open_severe_reports(target_id))).one():
        released = _remove_taxi_pause(session, profile, PAUSE_REASON_REVIEW, now)
        available = released and taxi_pause_until(session, target_id, now) is None
    if not defer_commit:
        session.commit()
        if available:
            tell_taxi_available(session, target_id)
    return available

# ------------------------------ пассажирские страйки (механика B3) ------------------------------
def unpaid_tap_strike_times(session: Session, target_id: int, since: datetime) -> list[datetime]:
    """B8-7 «Пассажир не заплатил» одним тапом: страйк действует сразу (не ждём разбора),
    ПОКА жалобу не отклонил админ (rejected → страйк исчезает; честность в контуре человека).
    Считаем только unpaid-жалобы С ПРИВЯЗКОЙ к заказу/брони (стороны реально ехали вместе)
    и только в статусах new/reviewing — resolved уже считает resolved_report_times (не двоим)."""
    rows = session.exec(
        select(Report).where(
            Report.target_user_id == target_id,
            Report.category == "unpaid",
            Report.status.in_(["new", "reviewing"]),
            Report.created_at >= since,
        )
    ).all()
    return [r.created_at for r in rows if r.order_id is not None or r.booking_id is not None]


def passenger_pause_until(session: Session, passenger_id: int, now: Optional[datetime] = None) -> Optional[datetime]:
    """Пауза такси-ЗАКАЗОВ пассажира: страйки B3 (платные отмены/no-show заказов) +
    resolved-жалобы категорий no_show/unpaid/damage + свежие «не заплатил» одним тапом (B8-7).
    Общий счётчик, те же лимит/окно/длительность (strike_limit / strike_window_days /
    strike_pause_hours). Попутка работает."""
    from . import instant_service as isv   # локальный импорт: без циклов на старте
    now = now or utcnow()
    since = now - timedelta(days=settings.strike_window_days)
    times = list(isv.order_strike_times(session, passenger_id, since))
    times += resolved_report_times(session, passenger_id, since, PASSENGER_STRIKE_CATEGORIES)
    times += unpaid_tap_strike_times(session, passenger_id, since)
    if len(times) < settings.strike_limit:
        return None
    until = max(times) + timedelta(hours=settings.strike_pause_hours)
    return until if until > now else None


# ------------------------------ 🟡 мягкий совет при просевшем рейтинге ------------------------------
def maybe_low_rating_advice(session: Session, ratee_id: int, avg: float,
                            now: Optional[datetime] = None) -> None:
    """rating < quality_advice_rating → тёплый пуш-совет (без наказания).
    Дедуп: не чаще раза в quality_advice_interval_days (метка на DriverProfile)."""
    if avg <= 0 or avg >= settings.quality_advice_rating:
        return
    prof = _profile(session, ratee_id)
    if prof is None:
        return
    now = now or utcnow()
    if (prof.low_rating_advice_at is not None
            and now - prof.low_rating_advice_at < timedelta(days=settings.quality_advice_interval_days)):
        return
    prof.low_rating_advice_at = now
    session.add(prof)
    session.commit()
    push_bilingual(
        session, ratee_id,
        "Совет от Юлдаша", "Юлдаштан кәңәш",
        "Рейтинг немного просел. Чистая машина, спокойная езда и доброе слово быстро "
        "возвращают звёзды 💚",
        "Рейтинг бер аҙ төштө. Таҙа машина, тыныс йөрөү һәм йылы һүҙ "
        "йондоҙҙарҙы тиҙ кире ҡайтара 💚",
    )


# ------------------------------ право объяснения: /me/restrictions ------------------------------
def restrictions_payload(session: Session, user: User, now: Optional[datetime] = None) -> dict:
    """Активные ограничения пользователя — что, почему и до когда.
    Пусто → items=[]. Попутка не ограничивается никогда — это прямо написано в тексте."""
    now = now or utcnow()
    items: list[dict] = []
    active = _active_taxi_pauses(session, user.id, now)
    if active:
        reason, until = _effective_pause(active)
        review_pending = PAUSE_REASON_REVIEW in active and session.exec(
            select(_open_severe_reports(user.id))
        ).one()
        if review_pending:
            reason = PAUSE_REASON_REVIEW
        note_ru, note_ba = "Попутка работает как обычно.", "Юлдаш ғәҙәттәгесә эшләй."
        if review_pending:
            note_ru = f"Пауза связана с разбором жалобы. {note_ru}"
            note_ba = f"Пауза ялыуҙы тикшереү менән бәйле. {note_ba}"
        elif reason == PAUSE_REASON_REVIEW:
            note_ru = f"Пауза связана с серьёзной жалобой. {note_ru}"
            note_ba = f"Пауза етди ялыу менән бәйле. {note_ba}"
        elif reason == PAUSE_REASON_REPORTS:
            note_ru = f"Пауза из-за нескольких подтверждённых жалоб. {note_ru}"
            note_ba = f"Пауза бер нисә раҫланған ялыу арҡаһында. {note_ba}"
        elif reason == PAUSE_REASON_LEGACY:
            note_ru = f"Действует ранее установленная пауза. {note_ru}"
            note_ba = f"Элек ҡуйылған пауза ғәмәлдә. {note_ba}"
        items.append({
            "kind": "taxi_pause",
            "reason": reason,
            # У профиля нет связи с жалобой, вызвавшей эту паузу.
            "category": None, "category_ru": "", "category_ba": "",
            "until": None if review_pending else until.isoformat(),
            "title_ru": "Такси на паузе", "title_ba": "Такси паузала",
            "note_ru": note_ru, "note_ba": note_ba,
        })
    # Пауза офферов за брошенные ПРИНЯТЫЕ заказы (разбор №2). Без этой строки водитель стоял бы
    # на линии с зелёным тумблером три часа тишины и не понял бы, что это не сбой связи:
    # предупреждение перед отменой есть, а самой паузы не видно нигде.
    from .instant_service import driver_pause_until      # локальный импорт: избегаем цикла
    d_until = driver_pause_until(session, user.id, now)
    if d_until is not None:
        items.append({
            "kind": "driver_offers_pause",
            "reason": "driver_cancels",
            "category": None, "category_ru": "", "category_ba": "",
            "until": d_until.isoformat(),
            "title_ru": "Заказы приходят с паузой", "title_ba": "Заказдар паузанан һуң килә",
            "note_ru": ("Несколько принятых заказов подряд были отменены. Пассажир после такой "
                        "отмены ищет машину заново. Попутка работает как обычно."),
            "note_ba": ("Ҡабул ителгән заказдар бер нисә тапҡыр кире алынды. Пассажир ундай кире "
                        "алыуҙан һуң машинаны яңынан эҙләй. Юлдаш ғәҙәттәгесә эшләй."),
        })
    p_until = passenger_pause_until(session, user.id, now)
    if p_until is not None:
        items.append({
            "kind": "orders_pause",
            "reason": "strikes",
            "category": None, "category_ru": "", "category_ba": "",
            "until": p_until.isoformat(),
            "title_ru": "Заказы такси на паузе", "title_ba": "Такси заказдары паузала",
            "note_ru": "Накопились страйки (отмены/жалобы). Попутка работает как обычно.",
            "note_ba": "Страйктар йыйылды (кире алыуҙар/ялыуҙар). Юлдаш ғәҙәттәгесә эшләй.",
        })
    return {
        "items": items,
        "support_ru": "Не согласен или хочешь объяснить — напиши в поддержку, разберёмся по-человечески.",
        "support_ba": "Риза түгелһең йәки аңлатырға теләйһең — ярҙам хеҙмәтенә яҙ, кешеләрсә хәл итербеҙ.",
    }
