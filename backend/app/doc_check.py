# -*- coding: utf-8 -*-
"""Контроль сроков документов таксиста: напоминаем заранее, снимаем допуск после срока.

Зачем (аудит 2026-07-26, юридический блокер):
Проверка документов была РАЗОВОЙ. Одобрили заявку в июле — человек считался годным вечно:
в декабре он возил с просроченным ОСАГО и без техосмотра, а Юлдаш называл его «проверенным
водителем». Для пассажира это прямой риск (при ДТП без ОСАГО платить некому), для платформы —
ответственность по 580-ФЗ.

Что делает эта задача (раз в сутки, systemd-таймер):
1. За `docs_warn_days` и ещё раз за `docs_warn_again_days` до истечения любого документа —
   тёплое двуязычное напоминание. Дедуп по `docs_warned_at`: не чаще раза в сутки.
2. Срок прошёл → `docs_expired = True`: допуск к ТАКСИ снят (см. `taxi.is_approved_taxi_driver`),
   водитель снимается с линии (`DriverProfile.online = False`), приходит честное объяснение.
   **ПОПУТКА продолжает работать** — она не требует разрешения на такси, и лишать человека
   попуток за просроченную диагностическую карту было бы несправедливо.
3. Документ обновили (дата снова в будущем) → `docs_expired = False` автоматически, без админа.
   Человек не должен ждать, пока кто-то вручную вернёт ему работу.
4. Одобренные без заполненных сроков (одобрены до появления этих полей) — мягкая просьба
   дозаполнить раз в `docs_remind_missing_days`. Допуск при этом НЕ снимаем: мы сами не
   спросили даты, наказывать за это человека нечестно.

Активный заказ не трогаем: снятие допуска блокирует новые (presence/offer/accept), а того,
кого уже везут, водитель довезёт.

Запуск (см. deploy/yuldash-doc-check.*):
    python -m app.doc_check            # реальный прогон
    python -m app.doc_check --dry-run  # показать, что сделал бы, ничего не меняя
"""
import sys
from datetime import date as date_type, timedelta

from sqlalchemy import or_
from sqlmodel import Session, select

from .config import settings
from .db import engine
from .logs import log
from .models import (
    DriverProfile, TaxiApplication, TaxiApplicationStatus,
)
from .timeutil import local_date, utcnow

# Человеческие названия документов для текста напоминания (RU/BA).
_DOC_NAMES = {
    "osago_until": ("ОСАГО", "ОСАГО"),
    "permit_until": ("разрешение на такси", "такси рөхсәте"),
    "inspection_until": ("диагностическая карта", "диагностика картаһы"),
    # ОСГОП — страховка ответственности перевозчика, обязательна с 01.09.2024 всем, включая
    # самозанятых. Поле в базе было с самого начала, а в контроле сроков его не было: она
    # нигде не показывалась и никогда не истекала (аудит сценариев 30.08). Это единственная
    # находка того аудита про закон и деньги, а не про удобство: штраф ИП — 25 000 ₽.
    "osgop_until": ("ОСГОП", "ОСГОП"),
}


def _push(session: Session, user_id: int, title_ru: str, title_ba: str, body_ru: str, body_ba: str) -> None:
    """Уведомление водителю. Вторично — падение пуша не должно валить обход документов."""
    try:
        from .services import push_notification
        push_notification(session, user_id, "docs", title_ru, title_ba, body_ru, body_ba)
    except Exception as e:  # noqa: BLE001
        log.warning(f"[doc_check] push failed user={user_id}: {e}")


def _dates(app: TaxiApplication) -> dict:
    """Заполненные сроки заявки: {поле: дата}. Пустые не участвуют ни в чём."""
    out = {}
    for field in _DOC_NAMES:
        v = getattr(app, field, None)
        if isinstance(v, date_type):
            out[field] = v
    return out


def overdue_docs(app: TaxiApplication, today: "date_type | None" = None) -> dict:
    """Какие сроки просрочены ПРЯМО СЕЙЧАС — по датам, а не по флагу `docs_expired`.

    Флаг ставит фоновая задача, и до её прихода водитель с ОСАГО, истёкшим вчера, спокойно
    выходил на линию: гейт смотрел только на флаг (проверено запросом — 200; аудит 2026-08-14,
    волна 66). Между истечением документа и запуском задачи — окно, а если таймер на сервере
    не настроен или упал, окно бесконечное.

    Теперь решение принимается по фактам, а флаг остаётся тем, чем и был: быстрым индексом
    для выборок и поводом отправить человеку уведомление. Обе стороны считают ОДНОЙ функцией —
    иначе гейт и задача разъедутся (урок волны 60).

    Незаполненный срок (None) не блокирует НИЧЕГО: поля появились позже живого приложения,
    и жёсткое требование выбило бы всех, кто ещё не обновился. Про пропуски напоминает
    `remind_missing`, а модератор видит их в очереди заявок.
    """
    # День — МЕСТНЫЙ, башкирский. По мировому времени полночь наступает на пять часов позже,
    # и страховка, кончившаяся вчера, ещё пять часов считалась действующей: таксист спокойно
    # работал ночью без ОСАГО, а при аварии выплаты не получил бы никто (аудит 2026-08-08,
    # волна 80). Ночь — как раз то время, когда цена ошибки самая высокая.
    today = today or local_date(utcnow())
    return {f: d for f, d in _dates(app).items() if d < today}


def _plural_days(n: int) -> str:
    """«3 дня» / «14 дней» — иначе текст читается как машинный перевод."""
    if 11 <= n % 100 <= 14:
        return f"{n} дней"
    last = n % 10
    if last == 1:
        return f"{n} день"
    if last in (2, 3, 4):
        return f"{n} дня"
    return f"{n} дней"


def _warned_today(app: TaxiApplication, now) -> bool:
    return bool(app.docs_warned_at and (now - app.docs_warned_at) < timedelta(hours=20))


def photo_overdue(app: TaxiApplication, now=None) -> bool:
    """Прошедший срок остаётся основанием для паузы до загрузки нового полиса."""
    due = getattr(app, "docs_photo_due_at", None)
    return due is not None and due <= (now or utcnow())


def _current_applications(session: Session, dry_run: bool, *conditions):
    # Задача коммитит по одной заявке. Сначала отбираем только кандидатов,
    # затем повторяем условия под блокировкой каждой строки, не всех водителей.
    filters = (TaxiApplication.status == TaxiApplicationStatus.approved, *conditions)
    query = select(TaxiApplication).where(*filters)
    if dry_run:
        yield from session.exec(query)
        return
    ids = session.exec(select(TaxiApplication.id).where(*filters)).all()
    for app_id in ids:
        current = query.where(TaxiApplication.id == app_id).with_for_update()
        app = session.exec(current.execution_options(populate_existing=True)).first()
        if app is not None:
            yield app


def expire_unconfirmed_docs(session: Session, dry_run: bool = False) -> list:
    """Слово не подтвердили бумагой — снимаем допуск обратно (волна 170).

    Водитель, у которого кончился документ, может вписать новую дату сам и работать сразу:
    ждать модератора ради продлённого полиса никто не должен, это решено давно. Но если фото
    так и не пришло за отпущенный срок, обещание остаётся словом. Раньше такой водитель ездил
    дальше бессрочно: ночной робот смотрит на даты, а даты он поправил своей рукой.

    Снимаем так же, как за просроченный документ: допуск, линия, понятное объяснение человеку.
    Возврат: id заявок, которых коснулись.
    """
    now = utcnow()
    apps = _current_applications(
        session, dry_run,
        TaxiApplication.docs_expired.is_(False),
        TaxiApplication.docs_photo_due_at <= now,
    )
    touched = []
    for app in apps:
        touched.append(app.id)
        if dry_run:
            continue
        app.docs_expired = True
        session.add(app)
        dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == app.user_id)).first()
        if dp and dp.online:
            from .instant_service import driver_go_offline
            driver_go_offline(session, dp)
        session.commit()
        _push(
            session, app.user_id,
            "Нужно фото документа", "Документ фотоһы кәрәк",
            "Ты обновил срок документа, но фото так и не пришло. Допуск к такси приостановлен: "
            "пришли фото — и вернём сразу.",
            "Һин документ ваҡытын яңырттың, әммә фото килмәне. Такси допуск туҡтатылды: "
            "фотоны ебәр — шунда уҡ кире ҡайтарабыҙ.",
        )
    return touched


def expire_overdue(session: Session, dry_run: bool = False) -> list:
    """Срок прошёл → снять допуск к такси и с линии. Возврат: id заявок."""
    today = local_date(utcnow())   # местный день (волна 80)
    apps = _current_applications(
        session, dry_run,
        TaxiApplication.docs_expired.is_(False),
        or_(*(getattr(TaxiApplication, name) < today for name in _DOC_NAMES)),
    )
    touched = []
    for app in apps:
        overdue = overdue_docs(app, today)      # то же решение, что у гейта (волна 66)
        if not overdue:
            continue
        touched.append(app.id)
        if dry_run:
            continue
        app.docs_expired = True
        session.add(app)
        # Снимаем с линии: иначе он остаётся «онлайн» и получает офферы, которые тут же
        # отбиваются гейтом — выглядит как поломка приложения, а не как честный запрет.
        dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == app.user_id)).first()
        if dp and dp.online:
            # Через общую дверь: она же убирает координаты из Redis. Раньше здесь стоял
            # голый флаг, и точка снятого за документы водителя лежала в GEO вечно.
            from .instant_service import driver_go_offline
            driver_go_offline(session, dp)
        session.commit()
        names_ru = ", ".join(_DOC_NAMES[f][0] for f in overdue)
        names_ba = ", ".join(_DOC_NAMES[f][1] for f in overdue)
        _push(
            session, app.user_id,
            "Такси на паузе: документы просрочены", "Такси паузала: документтар ваҡыты үткән",
            f"Истёк срок: {names_ru}. Обнови документы в профиле. Для ОСАГО приложи новое фото. "
            f"Попутки работают как обычно.",
            f"Ваҡыты үткән: {names_ba}. Документтарҙы профилдә яңырт. ОСАГО өсөн яңы фото беркет. "
            f"Юлдаш сәфәрҙәре ғәҙәттәгесә эшләй.",
        )
    return touched


def restore_renewed(session: Session, dry_run: bool = False) -> list:
    """Документы обновлены (все даты снова в будущем) → вернуть допуск. Возврат: id заявок."""
    today = local_date(utcnow())   # местный день (волна 80)
    apps = _current_applications(
        session, dry_run,
        TaxiApplication.docs_expired.is_(True),
        or_(TaxiApplication.docs_photo_due_at.is_(None), TaxiApplication.docs_photo_due_at > utcnow()),
        *(or_(getattr(TaxiApplication, key).is_(None), getattr(TaxiApplication, key) >= today)
          for key in _DOC_NAMES),
    )
    touched = []
    for app in apps:
        dates = _dates(app)
        # Ни одной просроченной даты. Пустые поля не блокируют возврат: их отсутствие
        # само по себе допуск не снимало (см. модуль-docstring, п.4).
        if photo_overdue(app) or any(d < today for d in dates.values()):
            continue
        touched.append(app.id)
        if dry_run:
            continue
        app.docs_expired = False
        app.docs_warned_at = None      # цикл напоминаний начинается заново
        session.add(app)
        session.commit()
        _push(
            session, app.user_id,
            "Документы приняты — можно на линию", "Документтар ҡабул ителде — линияға сығырға була",
            "Спасибо, что обновил. Такси снова доступно.",
            "Яңыртҡаның өсөн рәхмәт. Такси яңынан асыҡ.",
        )
    return touched


def warn_soon(session: Session, dry_run: bool = False) -> list:
    """Скоро истекает (за docs_warn_days и ещё раз за docs_warn_again_days) → напомнить."""
    today = local_date(utcnow())   # местный день (волна 80)
    now = utcnow()
    apps = session.exec(
        select(TaxiApplication).where(
            TaxiApplication.status == TaxiApplicationStatus.approved,
            TaxiApplication.docs_expired == False,      # noqa: E712
        )
    ).all()
    touched = []
    for app in apps:
        if _warned_today(app, now):
            continue
        soon = {}
        for field, d in _dates(app).items():
            left = (d - today).days
            if 0 <= left <= settings.docs_warn_days:
                soon[field] = left
        if not soon:
            continue
        touched.append(app.id)
        if dry_run:
            continue
        app.docs_warned_at = now
        session.add(app)
        session.commit()
        field, left = min(soon.items(), key=lambda kv: kv[1])   # пишем про самый срочный
        ru, ba = _DOC_NAMES[field]
        when_ru = "сегодня последний день" if left == 0 else f"осталось {_plural_days(left)}"
        when_ba = "бөгөн һуңғы көн" if left == 0 else f"{left} көн ҡалды"
        _push(
            session, app.user_id,
            "Скоро истекает документ", "Документ ваҡыты бөтә",
            f"{ru.capitalize()}: {when_ru}. Обнови заранее — иначе такси встанет на паузу, "
            f"а заказы уйдут другим.",
            f"{ba.capitalize()}: {when_ba}. Алдан яңырт — юғиһә такси паузаға китә, "
            f"заказдар башҡаларға китәсәк.",
        )
    return touched


def remind_missing(session: Session, dry_run: bool = False) -> list:
    """Одобрен, но сроки не заполнены → мягко попросить. Допуск НЕ снимаем."""
    now = utcnow()
    remind_before = now - timedelta(days=settings.docs_remind_missing_days)
    filters = (
        TaxiApplication.docs_expired.is_(False),
        *(getattr(TaxiApplication, field).is_(None) for field in _DOC_NAMES),
        or_(TaxiApplication.docs_warned_at.is_(None),
            TaxiApplication.docs_warned_at <= remind_before),
    )
    if dry_run:
        return list(session.exec(select(TaxiApplication.id).where(
            TaxiApplication.status == TaxiApplicationStatus.approved, *filters,
        )))

    touched = []
    for app in _current_applications(session, False, *filters):
        app_id = app.id
        user_id = app.user_id
        app.docs_warned_at = now
        session.add(app)
        session.commit()
        touched.append(app_id)
        _push(
            session, user_id,
            "Укажи сроки документов", "Документтар ваҡытын күрһәт",
            "Добавь даты ОСАГО, разрешения и диагностической карты в профиле — "
            "мы напомним заранее, чтобы такси не встало неожиданно.",
            "Профилдә ОСАГО, рөхсәт һәм диагностика картаһы ваҡытын өҫтә — "
            "такси көтмәгәндә туҡтамаһын өсөн алдан иҫкә төшөрөрбөҙ.",
        )
    return touched


def recheck_registry(session: Session, dry_run: bool = False) -> list:
    """Переспросить государственный реестр про машины одобренных водителей (580-ФЗ).

    Закон требует от службы заказа проверять наличие разрешения, а не верить один раз при
    регистрации. Разрешение может кончиться, его могут аннулировать — и узнать об этом на
    месте ДТП будет поздно и дорого.

    Спрашиваем только про тех, кто реально работает: одобрен и не снят по документам. Сам
    запрос ограничен по частоте внутри `refresh_permit_from_registry` — каждый стоит денег,
    а разрешение не меняется по десять раз в сутки.

    Реестр промолчал — не страшно: прежний ответ остаётся в силе, а на допуск это не влияет
    (см. `taxi.permit_missing`). Ошибка по одному водителю не должна ронять обход остальных.
    """
    from . import fgis
    from . import taxi as taxi_mod
    if not fgis.enabled():
        return []
    rows = session.exec(select(TaxiApplication).where(
        TaxiApplication.status == TaxiApplicationStatus.approved,
        TaxiApplication.docs_expired == False,      # noqa: E712 — SQL, не Python
    )).all()
    тронули = []
    for app in rows:
        было = bool(app.fgis_permit_ok)
        if dry_run:
            тронули.append(app.user_id)
            continue
        try:
            if not taxi_mod.refresh_permit_from_registry(session, app):
                continue
        except Exception as e:  # noqa: BLE001 — один водитель не валит обход остальных
            log.warning(f"[FGIS] перепроверка user={app.user_id}: {type(e).__name__}: {e}")
            continue
        # Разрешение пропало — говорим человеку сразу, а не в момент отказа на линии.
        if было and not app.fgis_permit_ok:
            тронули.append(app.user_id)
            _push(session, app.user_id,
                  "Разрешение такси больше не действует", "Такси рөхсәте гәмәлдә түгел",
                  "В реестре нет действующего разрешения на твою машину. Получи новое через "
                  "Госуслуги — это бесплатно. Попутка работает как обычно.",
                  "Реестрҙа машинаңа ғәмәлдәге рөхсәт юҡ. Госуслуги аша яңыһын ал — бушлай. "
                  "Юлдаш ғәҙәттәгесә эшләй.")
    return тронули


def car_photos(session: Session, dry_run: bool = False) -> list:
    """Фотоконтроль машины (580-ФЗ, 30.08): завести первые контроли и напомнить, кому пора.

    Живёт в ночном обходе документов, а не в своём таймере, по одной причине: это тот же
    самый вопрос — «в порядке ли то, на чём человек возит людей», — и лишний таймер на
    сервере это лишняя вещь, которую придётся не забыть настроить при переезде.

    Саму блокировку здесь НЕ проставляем: она считается по сроку в момент запроса
    (`carphoto.blocked`). Гейт, зависящий от того, отработал ли ночью робот, — та самая
    мина, на которой мы уже подорвались с документами (волна 66).

    Сюда же попадает добивание требований по жалобе «грязная машина»: сутки прошли, фото
    не пришло — жалоба считается подтверждённой (`carphoto.expire_demands`).

    Возврат: id людей, которых коснулись (завели контроль или написали).
    """
    from . import carphoto as cp
    итог = cp.run_once(session, dry_run)
    тронули = set()
    for значение in итог.values():
        if isinstance(значение, dict):          # режим: {"created": […], "reminded": […]}
            тронули.update(значение.get("created", []))
            тронули.update(значение.get("reminded", []))
        else:                                    # требования по жалобам: просто список людей
            тронули.update(значение)
    return sorted(тронули)


def run_once(session: Session, dry_run: bool = False) -> dict:
    """Один полный обход. Порядок важен: сперва вернуть допуск обновившимся, потом снимать."""
    result = {}
    for name, fn in (
        ("restored", restore_renewed),
        ("expired", expire_overdue),
        # Слово, не подтверждённое бумагой, тоже снимает допуск (волна 170) — после того,
        # как обновившимся вернули, и рядом с обычным «срок вышел».
        ("unconfirmed", expire_unconfirmed_docs),
        ("warned", warn_soon),
        ("reminded", remind_missing),
        # Реестр спрашиваем ПОСЛЕДНИМ: он ходит в сеть, и его медлительность не должна
        # задерживать напоминания, которые считаются по локальным датам.
        ("registry", recheck_registry),
        ("carphoto", car_photos),
    ):
        try:
            result[name] = fn(session, dry_run)
        except Exception as e:  # noqa: BLE001 — одна задача не должна валить остальные
            log.exception(f"[doc_check] {name} failed: {e}")
            result[name] = []
    return result


def main() -> None:
    dry = "--dry-run" in sys.argv
    with Session(engine) as session:
        res = run_once(session, dry_run=dry)
    total = sum(len(v) for v in res.values())
    prefix = "[doc_check][dry-run]" if dry else "[doc_check]"
    if total:
        log.info(f"{prefix} " + ", ".join(f"{k}={len(v)}" for k, v in res.items() if v))


if __name__ == "__main__":
    main()
