"""Воронка такси: «посмотрел цену → заказал».

Зачем. Мы правим цену вслепую. Видно, сколько заказов сделано, но не видно, сколько людей
посмотрели цену и передумали — а это и есть главный сигнал: цена отпугивает или нет. Одна
поднятая надбавка может убить половину заказов, и без этой цифры мы узнаем об этом только по
пустой выручке через месяц.

Как считаем.
  • **Просмотр** — вызов `/instant/estimate`. Но клиент дёргает оценку на КАЖДОЕ движение
    пальца по карте, поэтому один и тот же маршрут одного человека внутри окна
    `funnel_view_dedupe_min` считается за ОДИН просмотр. Иначе метрика мерила бы не интерес
    людей, а нервность пальца.
  • **Заказ** погашает один ещё не использованный просмотр того же человека и вида услуги
    в пределах окна атрибуции. Заказ зачисляется в день просмотра. Если подходящего
    просмотра нет, заказ в конверсию не входит.

Где живёт. Только Redis, только счётчики: два числа на день плюс короткие метки. Ни строки
в БД, ни таблицы, которая растёт вечно. Redis нет или упал — метрика молча нулевая, заказ и
оценка работают как работали (деньги важнее статистики).

Приватность. Координаты в ключи не попадают: маршрут сворачивается в короткий хэш от
округлённых до ~100 м точек — по нему нельзя восстановить, откуда и куда человек ехал.
"""
import hashlib
import logging
from datetime import timedelta, timezone
from typing import Optional
from uuid import uuid4

from redis.exceptions import WatchError

from .config import settings
from .timeutil import client_dt_to_utc, local_date, utcnow

log = logging.getLogger("uvicorn.error")

# Счётчики дня живут месяц: этого хватает, чтобы увидеть тренд и последствия правки цены,
# и при этом Redis не превращается в архив.
_DAY_TTL_SEC = 86400 * 31
_REDIS_WRITE_ATTEMPTS = 4
_ATTRIBUTION_RECEIPT_TTL = 120


def _day(now=None) -> str:
    """Ключ дня — по МЕСТНОМУ времени (Уфа). По UTC день переворачивался бы в 5 утра,
    и вечерние просмотры падали бы в завтрашний столбец (урок `lessons.md`)."""
    return local_date(now or utcnow()).isoformat()


# Режимы считаем РАЗДЕЛЬНО: у такси и у доставки разные люди, разные цены и разные причины
# передумать. Одна общая цифра усреднила бы их в число, по которому нельзя принять решение.
TAXI, COURIER = "taxi", "courier"


def _views_key(day: str, kind: str = TAXI) -> str:
    return f"funnel:view:{day}" if kind == TAXI else f"funnel:{kind}:view:{day}"


def _orders_key(day: str, kind: str = TAXI) -> str:
    return f"funnel:order:{day}" if kind == TAXI else f"funnel:{kind}:order:{day}"


def _route_token(frm: tuple, to: tuple) -> str:
    """Короткий хэш маршрута — чтобы отличать «двигает пин по тому же маршруту» от «смотрит
    другой». Точки округлены до ~100 м (как в кэше маршрутов), сам хэш необратим."""
    raw = f"{frm[0]:.3f},{frm[1]:.3f}->{to[0]:.3f},{to[1]:.3f}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _pending_views_key(user_id: int, kind: str) -> str:
    # Старая метка не содержит дня просмотра. Она истечёт по прежнему TTL.
    return f"funnel:eye:v2:{kind}:{user_id}"


def note_price_view(r, user_id: int, frm: tuple, to: tuple, now=None, kind: str = TAXI) -> bool:
    """Учесть новый просмотр вместе с меткой, которую сможет погасить заказ."""
    if r is None:
        return False
    now = client_dt_to_utc(now, naive_means="utc") or utcnow()
    try:
        seen = f"funnel:seen:{kind}:{user_id}:{_route_token(frm, to)}"
        dedupe_seconds = max(int(settings.funnel_view_dedupe_min), 1) * 60
        attribution_seconds = max(int(settings.funnel_attribution_min), 1) * 60
        timestamp = now.replace(tzinfo=timezone.utc).timestamp()
        day = _day(now)
        views = _views_key(day, kind)
        pending = _pending_views_key(user_id, kind)
        credit = f"{day}:{timestamp}:{uuid4().hex}"
        for attempt in range(_REDIS_WRITE_ATTEMPTS):
            try:
                with r.pipeline() as pipe:
                    pipe.watch(seen, pending)
                    if attempt and pipe.zscore(pending, credit) is not None:
                        return True
                    if pipe.exists(seen):
                        return False
                    pending_ttl = max(attribution_seconds, pipe.ttl(pending))
                    pipe.multi()
                    pipe.set(seen, "1", ex=dedupe_seconds)
                    pipe.incr(views)
                    pipe.expire(views, _DAY_TTL_SEC)
                    pipe.zremrangebyscore(pending, "-inf", timestamp)
                    pipe.zadd(pending, {credit: timestamp + attribution_seconds})
                    pipe.expire(pending, pending_ttl)
                    pipe.execute()
                    return True
            except WatchError:
                continue
    except Exception:  # noqa: BLE001 — метрика не важнее заказа
        log.warning("[FUNNEL] не удалось записать просмотр цены")
    return False


def note_order(r, user_id: int, now=None, kind: str = TAXI) -> bool:
    """Засчитать за день просмотра с ближайшим сроком окончания."""
    if r is None:
        return False
    now = client_dt_to_utc(now, naive_means="utc") or utcnow()
    try:
        timestamp = now.replace(tzinfo=timezone.utc).timestamp()
        pending = _pending_views_key(user_id, kind)
        # При потере ответа Redis повтор той же операции не погасит второй просмотр.
        receipt = f"funnel:attributed:v2:{uuid4().hex}"
        for attempt in range(_REDIS_WRITE_ATTEMPTS):
            try:
                with r.pipeline() as pipe:
                    pipe.watch(pending)
                    if attempt and pipe.exists(receipt):
                        return True
                    for credit in pipe.zrangebyscore(pending, f"({timestamp}", "+inf"):
                        key = credit.decode("ascii") if isinstance(credit, bytes) else credit
                        day, viewed_at, _ = key.split(":", 2)
                        if float(viewed_at) <= timestamp:
                            break
                    else:
                        return False
                    orders = _orders_key(day, kind)
                    pipe.multi()
                    pipe.zrem(pending, credit)
                    pipe.incr(orders)
                    pipe.expire(orders, _DAY_TTL_SEC)
                    pipe.set(receipt, "1", ex=_ATTRIBUTION_RECEIPT_TTL)
                    pipe.execute()
                    return True
            except WatchError:
                continue
    except Exception:  # noqa: BLE001
        log.warning("[FUNNEL] не удалось записать заказ в воронку")
    return False


def _percent(orders: int, views: int) -> Optional[float]:
    """Конверсия в процентах. Нет просмотров — None (а не 0%): «никто не смотрел» и
    «смотрели, но никто не заказал» — разные новости, и путать их нельзя."""
    if views <= 0:
        return None
    return round(orders * 100 / views, 1)


def stats(r, days: Optional[int] = None, now=None, kind: str = TAXI) -> dict:
    """Сводка для админ-пульса: сегодня, за период и разбивка по дням (свежие первыми)."""
    days = max(int(days if days is not None else settings.funnel_window_days), 1)
    now = now or utcnow()
    today = local_date(now)
    empty = [{"day": (today - timedelta(days=i)).isoformat(), "views": 0, "orders": 0} for i in range(days)]
    if r is None:
        return _pack(empty, days)
    rows = []
    try:
        keys = [key for row in empty for key in (_views_key(row["day"], kind), _orders_key(row["day"], kind))]
        values = r.mget(keys)
        for row, views_raw, orders_raw in zip(empty, values[::2], values[1::2], strict=True):
            views = max(0, int(views_raw or 0))
            # Исторические агрегаты не показывают, какому просмотру принадлежал лишний заказ.
            orders = min(views, max(0, int(orders_raw or 0)))
            rows.append({"day": row["day"], "views": views, "orders": orders})
    except Exception:  # noqa: BLE001 — панель админа не должна падать из-за Redis
        return _pack(empty, days)
    return _pack(rows, days)


def _pack(rows: list, days: int) -> dict:
    today = rows[0] if rows else {"views": 0, "orders": 0}
    views = sum(x["views"] for x in rows)
    orders = sum(x["orders"] for x in rows)
    return {
        "window_days": days,
        "views_today": today["views"],
        "orders_today": today["orders"],
        "percent_today": _percent(today["orders"], today["views"]),
        "views_period": views,
        "orders_period": orders,
        "percent_period": _percent(orders, views),
        "by_day": rows,
    }
