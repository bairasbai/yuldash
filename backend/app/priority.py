"""Приоритет исполнителя: кому заказ достаётся первым (решение Александра, 2026-08-28).

Зачем вообще. У Яндекса приоритет — главный рычаг мотивации: процент комиссии там один для
всех (22–25%), а кто работает много и хорошо, тому первому падают заказы. Мы повторяем идею,
но не повторяем её болезни.

Чем их приоритет плох и что мы делаем иначе:

  • **Непрозрачен.** Водитель не знает, почему ему не падают заказы.
    → У нас расклад показывается целиком: сколько баллов и за что.

  • **Наказывает за малый объём.** Меньше 25 заказов в неделю — минус четыре балла, человек
    падает в самый низ. Это выкидывает из приложения соседа, который подрабатывает вечерами
    после смены, — то есть ровно ту аудиторию, ради которой Юлдаш и сделан.
    → У нас за малый объём НЕТ минусов. Только плюс за большой.

  • **Считает долю принятых офферов.** Водитель боится отказаться от неудобного заказа.
    → У нас отказ не стоит ничего. Отказ — это право.

  • **Богатые богатеют.** Новичку не пробиться: нет заказов → нет активности → нет заказов.
    → У нас новичок получает баллы АВАНСОМ на первую неделю.

  • **Перебивает географию.** Едет тот, кто дальше: пассажир ждёт, водитель жжёт бензин,
    проигрывают оба.
    → У нас приоритет решает спорные случаи (разница ~500 м), дальше решает близость.

Кнут есть, но бьёт строго за вред ДРУГИМ: бросил уже принятый заказ — человек ждал машину
и потерял время. Мало возить — вред только своему кошельку, и это не наше дело.

Роли считаются РАЗДЕЛЬНО: человек может отлично возить людей и плохо обращаться с посылками.
Общий счёт дал бы ему фору в том, чего он ещё не умеет, за счёт того, кто именно это и делает.
"""
from collections.abc import Callable, Collection
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlmodel import Session, select

from .config import settings
from .models import (Block, CourierApplication, CourierProfile, InstantOrder,
                     InstantOrderStatus, ParcelDelivery, Rating, Settlement, TaxiApplication, TaxiApplicationStatus)
from .timeutil import utcnow

TAXI, COURIER = "taxi", "courier"

# Причины баллов — коды, чтобы клиенты показывали их на двух языках сами.
GOOD_RATING = "rating"          # рейтинг не ниже порога
ACTIVE_WEEK = "active"          # много выполненных заказов за неделю
HARD_TRIPS = "hard_trips"       # возит туда, куда не хотят: ночь, метель, село
NEWBIE = "newbie"               # аванс новичку на первую неделю
DROPPED = "dropped"             # бросил принятый заказ (минус)
PHOTO_LATE = "photo_late"       # машину давно не показывал: фотоконтроль просрочен (минус)


def _window_start(now):
    return now - timedelta(days=7)


def _newbie_bonus(approved_at, now) -> int:
    """Аванс новичку: баллы просто так на первую неделю.

    Без него в приоритет не пробиться никогда: нет заказов → нет активности и рейтинга →
    нет приоритета → нет заказов. Именно на этом у агрегаторов и застревают новые люди.
    """
    if approved_at is None:
        return 0
    if now - approved_at > timedelta(days=int(settings.priority_newbie_days)):
        return 0
    return int(settings.priority_newbie_points)


def _pack(parts: list, minus: int) -> dict:
    plus = sum(p["points"] for p in parts)
    return {
        "points": max(plus - minus, 0),      # ниже нуля не опускаем: это очередь, а не долг
        "plus": plus,
        "minus": minus,
        "parts": parts,
        "max_points": int(settings.priority_max_points),
    }


# ============================ Такси ============================
def _taxi_approved_at(session: Session, driver_id: int):
    app = session.exec(select(TaxiApplication).where(
        TaxiApplication.user_id == driver_id,
        TaxiApplication.status == TaxiApplicationStatus.approved,
    )).first()
    return (app.reviewed_at or app.created_at) if app else None


def _hard_trip_done(session: Session, driver_id: int, since, now) -> bool:
    """Возил ли он за неделю туда, куда не хотят: ночью, в метель или с подачей в селе.

    Это наш собственный балл, которого нет ни у одного агрегатора. Яндекс премирует объём
    в центре города, где и так очередь из машин. Мы премируем того, кто поехал в село
    в метель в шесть утра, — то есть закрываем ровно ту дыру, из-за которой человек
    в деревне не может уехать вообще.
    """
    from . import geo as geo_mod
    from .instant_service import in_night_window, local_hour

    rows = session.exec(
        select(InstantOrder).where(
            InstantOrder.driver_id == driver_id,
            InstantOrder.status == InstantOrderStatus.done,
            InstantOrder.done_at >= since,
        ).order_by(InstantOrder.done_at.desc(), InstantOrder.id.desc()).limit(100)
    ).all()
    for o in rows:
        if (getattr(o, "weather_kind", "") or "").strip():
            return True                                  # вёз в гололёд/метель
        когда = o.accepted_at or o.created_at or o.done_at
        if когда is not None and in_night_window(
            local_hour(когда), int(settings.night_from_hour_default),
            int(settings.night_to_hour_default),
        ):
            return True                                  # вёз ночью
        if o.from_lat is not None and o.from_lng is not None:
            место = geo_mod.nearest_settlement(session, o.from_lat, o.from_lng)
            if место is not None and (место.kind or "") == "village":
                return True                              # подача в селе
    return False


def _photo_late_penalty(session: Session, user_id: int, kind: str, now) -> int:
    """Минус за просроченный фотоконтроль машины — но только на средней ступени.

    Первые трое суток не стоят человеку ничего (там только напоминание), а после недели
    работает уже не приоритет, а пауза: отнимать баллы у того, кто и так не берёт заказы,
    бессмысленно. Считает одна функция `carphoto.slow` — та же, что рисует ступень на
    экране, чтобы правило и его объяснение не разъехались.
    """
    from . import carphoto as cp_mod
    return int(settings.priority_photo_late_penalty) if cp_mod.slow(session, user_id, kind, now) else 0


def taxi_points(session: Session, driver_id: int, now=None) -> dict:
    """Расклад приоритета таксиста. Показывается ему целиком — скрытый приоритет читается
    как «заказы раздают по блату», а это ровно та боль Яндекса, против которой мы строимся."""
    now = now or utcnow()
    since = _window_start(now)
    parts, minus = [], 0

    # Рейтинг считаем ЖИВЬЁМ и требуем хотя бы одну оценку — как у курьера ниже
    # (аудит 2026-08-08, волна 208).
    #
    # Читали `DriverProfile.rating`, а у него по умолчанию 5.0 — это заводской сид
    # «пока не оценивали», а не заслуга. Водитель без единой оценки получал балл
    # «рейтинг не ниже порога» и обгонял в очереди того, кто отвозил сотню человек
    # и заработал настоящие 4.7. Тот же сид кладётся в профиль после «щита рейтинга»,
    # когда разбор снял все оценки как месть.
    #
    # Половины одного правила разошлись молча: у курьера проверка `оценок > 0` была
    # с самого начала, у таксиста её не написали. Теперь обе половины зовут свой
    # ролевой расчёт и обе требуют настоящих оценок.
    from .services import driver_rating

    рейтинг, оценок = driver_rating(session, driver_id)
    if оценок > 0 and рейтинг >= float(settings.priority_rating_min):
        parts.append({"code": GOOD_RATING, "points": 1, "value": round(рейтинг, 2)})

    сделано = int(session.exec(
        select(func.count()).select_from(InstantOrder).where(
            InstantOrder.driver_id == driver_id,
            InstantOrder.status == InstantOrderStatus.done,
            InstantOrder.done_at >= since,
        )
    ).one() or 0)
    if сделано >= int(settings.priority_orders_week):
        parts.append({"code": ACTIVE_WEEK, "points": 1, "value": сделано})

    if _hard_trip_done(session, driver_id, since, now):
        parts.append({"code": HARD_TRIPS, "points": 1, "value": 1})

    аванс = _newbie_bonus(_taxi_approved_at(session, driver_id), now)
    if аванс > 0:
        parts.append({"code": NEWBIE, "points": аванс, "value": int(settings.priority_newbie_days)})

    # Кнут — только за вред другому человеку: он бросил заказ, который уже принял, и кто-то
    # остался стоять. Отказ от предложенного заказа не наказывается никогда.
    брошено = int(session.exec(
        select(func.count()).select_from(InstantOrder).where(
            InstantOrder.driver_id == driver_id,
            InstantOrder.status == InstantOrderStatus.cancelled,
            InstantOrder.cancel_by == "driver",
            InstantOrder.no_show == False,          # noqa: E712 — «не вышел» это не брошенный заказ
            InstantOrder.cancelled_at >= since,
        )
    ).one() or 0)
    if брошено > 0:
        minus = int(settings.priority_drop_penalty)
    # Средняя ступень фотоконтроля (4–7 дней просрочки): заказы идут, но первыми их видит
    # тот, кто машину показал. Это не про вред другому человеку, поэтому и минус мягче
    # брошенного заказа — и уходит сам, как только фото пришли.
    minus += _photo_late_penalty(session, driver_id, TAXI, now)
    return _pack(parts, minus)


def score_bonus(points: int) -> float:
    """Добавка к очереди офферов. Подобрана так, чтобы приоритет решал спорные случаи
    (разница около полукилометра), но не переписывал географию: когда один водитель явно
    ближе, едет он — и это честно перед пассажиром, который ждёт машину."""
    return max(int(points), 0) * float(settings.priority_weight)


# ============================ Курьер ============================
def courier_ratings(session: Session, courier_ids: Collection[int]) -> dict[int, tuple[float, int]]:
    """Рейтинг за доставки по тем же правилам, что в профиле курьера."""
    from .services import _rating_from_rows

    if not courier_ids:
        return {}
    rows_by_courier: dict[int, list] = {}
    rows = session.exec(
        select(Rating.ratee_id, Rating.rater_id, Rating.stars, Rating.created_at)
        .join(ParcelDelivery, Rating.parcel_id == ParcelDelivery.id)  # type: ignore[arg-type]
        .where(
            Rating.ratee_id.in_(courier_ids),
            Rating.excluded.is_(False),
            ParcelDelivery.courier_id == Rating.ratee_id,
        ).order_by(Rating.id)
    )
    for courier_id, rater_id, stars, at in rows:
        rows_by_courier.setdefault(courier_id, []).append((rater_id, stars, at))
    return {courier_id: _rating_from_rows(group) for courier_id, group in rows_by_courier.items()}


def _courier_points_for(
    session: Session, courier_ids: Collection[int], now: datetime, photo_stages: dict[int, str],
) -> dict[int, dict]:
    if not courier_ids:
        return {}

    ratings = courier_ratings(session, courier_ids)
    deliveries = {
        courier_id: (completed, hard)
        for courier_id, completed, hard in session.exec(
            select(
                ParcelDelivery.courier_id,
                func.count(),
                func.count().filter(ParcelDelivery.pickup_fee_kop > 0),
            ).where(
                ParcelDelivery.courier_id.in_(courier_ids),
                ParcelDelivery.status == "delivered",
                ParcelDelivery.delivered_at >= _window_start(now),
            ).group_by(ParcelDelivery.courier_id)
        )
    }
    # Первая сохранившаяся дата одобрения, независимо от порядка подачи заявок.
    approved = {
        user_id: first_approved_at
        for user_id, first_approved_at in session.exec(
            select(
                CourierApplication.user_id,
                func.min(func.coalesce(CourierApplication.reviewed_at, CourierApplication.created_at)),
            ).where(
                CourierApplication.user_id.in_(courier_ids),
                CourierApplication.status == "approved",
            ).group_by(CourierApplication.user_id)
        )
    }

    results = {}
    for courier_id in courier_ids:
        parts = []
        rating, count = ratings.get(courier_id, (0.0, 0))
        if count and rating >= float(settings.priority_rating_min):
            parts.append({"code": GOOD_RATING, "points": 1, "value": round(rating, 2)})
        completed, hard = deliveries.get(courier_id, (0, 0))
        if completed >= int(settings.priority_orders_week):
            parts.append({"code": ACTIVE_WEEK, "points": 1, "value": completed})
        if hard:
            parts.append({"code": HARD_TRIPS, "points": 1, "value": hard})
        bonus = _newbie_bonus(approved.get(courier_id), now)
        if bonus > 0:
            parts.append({"code": NEWBIE, "points": bonus, "value": int(settings.priority_newbie_days)})
        minus = int(settings.priority_photo_late_penalty) if photo_stages.get(courier_id) == "slow" else 0
        results[courier_id] = _pack(parts, minus)
    return results


def courier_points(session: Session, courier_id: int, now=None) -> dict:
    """Расклад приоритета одного курьера."""
    from . import carphoto

    now = now or utcnow()
    courier_ids = [courier_id]
    stages = carphoto.stages_for(session, courier_ids, COURIER, now)
    return _courier_points_for(session, courier_ids, now, stages)[courier_id]


def courier_feed_delay_sec(points: int) -> int:
    """Через сколько секунд заказ увидит НЕприоритетный курьер. 0 — видит сразу.

    Почему фора по времени, а не сортировка ленты: лента короткая, все заказы и так на экране,
    и выигрывает тот, кто быстрее нажал. Тридцати секунд хватает, чтобы фора была настоящей,
    и никто при этом заказа не теряет — через полминуты он у всех.
    """
    if int(points) >= int(settings.courier_priority_min_points):
        return 0
    return max(int(settings.courier_feed_delay_sec), 0)


def hidden_courier_order_ids(
    session: Session, rows: list[ParcelDelivery], viewer_id: int, now: datetime,
    matches_zone: Callable[[ParcelDelivery, CourierProfile, dict[int, Settlement]], bool],
    window_for_courier: Callable[[int], set[int]],
) -> set[int]:
    """Свежие заказы с форой у курьера, который видит карточку и может взять заказ."""
    delay = courier_feed_delay_sec(0)
    if not delay:
        return set()

    cutoff = now - timedelta(seconds=delay)
    fresh = [row for row in rows if row.created_at and row.created_at > cutoff]
    if not fresh or not courier_feed_delay_sec(courier_points(session, viewer_id, now)["points"]):
        return set()

    last_application_status = (
        select(CourierApplication.status)
        .where(CourierApplication.user_id == CourierProfile.user_id)
        .order_by(CourierApplication.id.desc()).limit(1).scalar_subquery()
    )
    candidates = session.exec(select(CourierProfile).where(
        CourierProfile.online.is_(True),
        CourierProfile.user_id != viewer_id,
        last_application_status == "approved",
        CourierProfile.paused_until.is_(None) | (CourierProfile.paused_until <= now),
    )).all()
    if not candidates:
        return set()

    from . import carphoto
    from .courier_eligibility import orders_with_eligible_competition
    from .geo import load_direction_targets
    from .safety_logic import suspended_user_ids

    suspended = suspended_user_ids(session)
    candidates = [profile for profile in candidates if profile.user_id not in suspended]
    directions = load_direction_targets(
        session, (profile.work_direction_id for profile in candidates if profile.zone and profile.work_intercity),
    )
    senders = {row.sender_id for row in fresh}
    blocked = set(session.exec(select(Block.user_id, Block.blocked_user_id).where(
        Block.user_id.in_(senders) | Block.blocked_user_id.in_(senders),
    )).all())
    visible_by_courier: dict[int, set[int]] = {}
    for profile in candidates:
        courier_id = profile.user_id
        visible = {
            row.id for row in fresh if row.sender_id != courier_id
            and (courier_id, row.sender_id) not in blocked
            and (row.sender_id, courier_id) not in blocked
            and matches_zone(row, profile, directions)
        }
        if visible:
            in_window = visible & window_for_courier(courier_id)
            if in_window:
                visible_by_courier[courier_id] = in_window

    stages = carphoto.stages_for(session, list(visible_by_courier), COURIER, now)
    eligible = [courier_id for courier_id in visible_by_courier if stages.get(courier_id) != "blocked"]
    scores = _courier_points_for(session, eligible, now, stages)
    minimum = int(settings.courier_priority_min_points)
    ranked_cards = {
        courier_id: visible_by_courier[courier_id]
        for courier_id, score in scores.items() if score["points"] >= minimum
    }
    return orders_with_eligible_competition(session, ranked_cards, now)


def points_of(session: Session, user_id: int, kind: str = TAXI, now=None) -> dict:
    return taxi_points(session, user_id, now) if kind == TAXI else courier_points(session, user_id, now)


def explain(kind: str = TAXI) -> list[dict]:
    """Из чего складывается приоритет — для экрана «почему у меня столько».

    Тексты клиент показывает сам на двух языках; сервер даёт коды и цифры, чтобы правило
    и его объяснение не разъехались (тот же урок, что с компенсациями в чеке).
    """
    сделано = int(settings.priority_orders_week)
    return [
        {"code": GOOD_RATING, "points": 1, "value": float(settings.priority_rating_min)},
        {"code": ACTIVE_WEEK, "points": 1, "value": сделано},
        {"code": HARD_TRIPS, "points": 1, "value": 1},
        {"code": NEWBIE, "points": int(settings.priority_newbie_points),
         "value": int(settings.priority_newbie_days)},
        {"code": DROPPED, "points": -int(settings.priority_drop_penalty), "value": 1},
        {"code": PHOTO_LATE, "points": -int(settings.priority_photo_late_penalty),
         "value": int(settings.car_photo_grace_days)},
    ]


def payload(session: Session, user_id: int, kind: str = TAXI, now=None) -> dict:
    """То, что уходит на экран: сколько баллов, за что и что их отнимает."""
    расклад = points_of(session, user_id, kind, now)
    расклад["kind"] = kind
    расклад["rules"] = explain(kind)
    if kind == COURIER:
        расклад["feed_delay_sec"] = courier_feed_delay_sec(расклад["points"])
    return расклад
