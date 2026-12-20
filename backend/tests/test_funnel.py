"""Воронка такси «посмотрел цену → заказал» (app/funnel.py).

Цифра нужна, чтобы правку цены можно было проверить, а не угадать: если после надбавки
заказов стало меньше, воронка отличает «людей мало» от «цена отпугнула».

Поэтому здесь проверяем ровно то, что делает её честной:
  • бурст оценок при перетаскивании пина — ОДИН просмотр, а не двадцать;
  • заказ засчитан только тому, кто перед этим цену видел (конверсия не может быть > 100%);
  • сбой Redis гасит метрику, но не роняет ни оценку, ни заказ — деньги важнее статистики;
  • координаты человека в ключи не утекают.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier

import fakeredis
import pytest
from redis.exceptions import WatchError

from app import funnel
from app import instant_service as isv
from app.config import settings
from app.models import UserRole
from app.timeutil import local_date, local_day_bounds_utc, utcnow

from test_instant import _order_body, fake_redis  # noqa: F401 — фикстура реэкспортом

ORIG = (52.591, 58.317)     # Баймак
DEST = (52.716, 58.664)     # Сибай


@pytest.fixture
def rds():
    """Redis без подмены глобального клиента — для юнит-проверок самой воронки."""
    return fakeredis.FakeStrictRedis(decode_responses=True)


class _BrokenRedis:
    """Redis, который на всё отвечает падением — так выглядит сбой в проде."""

    def __getattr__(self, _name):
        def boom(*_a, **_kw):
            raise RuntimeError("redis down")
        return boom


# ============================ 1. Склейка бурста ============================
def test_dragging_the_pin_is_one_price_view(rds):
    """Двадцать оценок одного маршрута подряд — один просмотр.

    Клиент пересчитывает цену на каждое движение пальца. Без склейки воронка мерила бы
    нервность пальца, а не интерес людей, и любая конверсия выглядела бы ничтожной.
    """
    for _ in range(20):
        funnel.note_price_view(rds, 1, ORIG, DEST)
    assert funnel.stats(rds)["views_today"] == 1


def test_another_route_is_another_view(rds):
    """Посмотрел цену на другой маршрут — это другой интерес, считаем отдельно."""
    funnel.note_price_view(rds, 1, ORIG, DEST)
    funnel.note_price_view(rds, 1, ORIG, (53.9, 58.9))
    assert funnel.stats(rds)["views_today"] == 2


def test_each_person_counted_separately(rds):
    """Склейка — по человеку: два пассажира на одном маршруте это два просмотра."""
    funnel.note_price_view(rds, 1, ORIG, DEST)
    funnel.note_price_view(rds, 2, ORIG, DEST)
    assert funnel.stats(rds)["views_today"] == 2


def test_the_same_route_counts_again_after_the_window(rds):
    """Окно склейки кончилось — человек вернулся к тому же маршруту, это новый интерес."""
    assert funnel.note_price_view(rds, 1, ORIG, DEST) is True
    key = f"funnel:seen:{funnel.TAXI}:1:{funnel._route_token(ORIG, DEST)}"
    assert rds.ttl(key) == settings.funnel_view_dedupe_min * 60, "окно склейки берётся из конфига"
    rds.delete(key)                                  # так выглядит истёкшее окно
    assert funnel.note_price_view(rds, 1, ORIG, DEST) is True
    assert funnel.stats(rds)["views_today"] == 2


# ============================ 2. Вторая половина воронки ============================
def test_order_after_a_price_view_is_counted(rds):
    funnel.note_price_view(rds, 1, ORIG, DEST)
    assert funnel.note_order(rds, 1) is True
    s = funnel.stats(rds)
    assert (s["views_today"], s["orders_today"], s["percent_today"]) == (1, 1, 100.0)


def test_order_without_a_price_view_is_not_counted(rds):
    """Заказал, не глядя на цену (повтор из истории) — это не наша воронка.

    Иначе конверсия могла бы перевалить за 100% и перестала бы что-либо значить.
    """
    assert funnel.note_order(rds, 1) is False
    assert funnel.stats(rds)["orders_today"] == 0


def test_attribution_window_is_longer_than_the_dedupe_window(rds):
    """Человек посмотрел цену, дошёл до подъезда и заказал через полчаса — это конверсия.

    Метка «видел цену» обязана жить дольше окна склейки, иначе воронка теряла бы именно тех,
    кто думал перед заказом, — и показывала бы, что цену смотрят одни, а заказывают другие.
    """
    assert settings.funnel_attribution_min > settings.funnel_view_dedupe_min
    funnel.note_price_view(rds, 7, ORIG, DEST)
    assert rds.ttl(funnel._pending_views_key(7, funnel.TAXI)) == settings.funnel_attribution_min * 60


def test_conversion_is_none_when_nobody_looked(rds):
    """Ни одного просмотра — конверсия не 0%, а «неизвестно».

    «Никто не смотрел» и «смотрели, но никто не заказал» — разные новости: первая про то,
    что людей нет, вторая про то, что цена отпугнула. Показать 0% в обоих случаях значит
    соврать в половине.
    """
    s = funnel.stats(rds)
    assert s["views_today"] == 0 and s["percent_today"] is None


def test_two_orders_from_one_price_view_count_only_once(rds):
    now, _ = local_day_bounds_utc(date(2026, 11, 17))
    assert funnel.note_price_view(rds, 1, ORIG, DEST, now=now)
    assert not funnel.note_price_view(rds, 1, ORIG, DEST, now=now)
    assert funnel.note_order(rds, 1, now=now + timedelta(minutes=1))
    assert not funnel.note_order(rds, 1, now=now + timedelta(minutes=2))
    actual = funnel.stats(rds, now=now)
    assert (actual["views_today"], actual["orders_today"], actual["percent_today"]) == (1, 1, 100.0)


@pytest.mark.parametrize("view_count", [1, 2])
def test_simultaneous_orders_can_only_use_the_available_views(rds, view_count):
    now, _ = local_day_bounds_utc(date(2026, 11, 17))
    for destination in [DEST, (53.9, 58.9)][:view_count]:
        assert funnel.note_price_view(rds, 1, ORIG, destination, now=now)
    start = Barrier(2, timeout=5)

    def place_order(_):
        start.wait()
        return funnel.note_order(rds, 1, now=now + timedelta(minutes=1))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(place_order, range(2))) == view_count
    assert not funnel.note_order(rds, 1, now=now + timedelta(minutes=2))
    assert funnel.stats(rds, now=now)["orders_today"] == view_count


def test_order_after_local_midnight_counts_on_the_day_of_the_view(rds):
    _, midnight = local_day_bounds_utc(date(2026, 11, 17))
    assert funnel.note_price_view(rds, 1, ORIG, DEST, now=midnight - timedelta(minutes=1))
    assert funnel.note_price_view(rds, 1, ORIG, (53.9, 58.9), now=midnight + timedelta(minutes=1))
    assert funnel.note_order(rds, 1, now=midnight + timedelta(minutes=2))
    assert funnel.stats(rds, days=2, now=midnight)["by_day"] == [
        {"day": "2026-11-18", "views": 1, "orders": 0},
        {"day": "2026-11-17", "views": 1, "orders": 1},
    ]
    assert funnel.note_order(rds, 1, now=midnight + timedelta(minutes=3))
    assert not funnel.note_order(rds, 1, now=midnight + timedelta(minutes=4))
    assert funnel.stats(rds, days=2, now=midnight)["percent_period"] == 100.0


def test_attribution_keeps_only_unexpired_views_of_the_same_user_and_service(rds, monkeypatch):
    monkeypatch.setattr(settings, "funnel_attribution_min", 30)
    t, _ = local_day_bounds_utc(date(2026, 11, 17))
    assert funnel.note_price_view(rds, 1, ORIG, DEST, now=t)
    assert funnel.note_price_view(rds, 1, ORIG, (53.9, 58.9), now=t + timedelta(minutes=10))
    assert not funnel.note_order(rds, 2, now=t + timedelta(minutes=15))
    assert not funnel.note_order(rds, 1, now=t + timedelta(minutes=15), kind=funnel.COURIER)
    assert funnel.note_order(rds, 1, now=t + timedelta(minutes=30))
    assert not funnel.note_order(rds, 1, now=t + timedelta(minutes=31))
    assert funnel.stats(rds, now=t)["orders_today"] == 1


def test_view_after_the_order_does_not_supply_its_credit(rds):
    t, _ = local_day_bounds_utc(date(2026, 11, 17))
    assert funnel.note_price_view(rds, 1, ORIG, DEST, now=t + timedelta(seconds=1))
    assert not funnel.note_order(rds, 1, now=t)
    assert funnel.note_order(rds, 1, now=t + timedelta(seconds=2))
    assert funnel.stats(rds, now=t)["orders_today"] == 1


def test_retry_after_lost_redis_receipt_does_not_consume_second_credit(rds, monkeypatch):
    t, _ = local_day_bounds_utc(date(2026, 11, 17))
    assert funnel.note_price_view(rds, 1, ORIG, DEST, now=t)
    assert funnel.note_price_view(rds, 1, ORIG, (53.9, 58.9), now=t)
    original_pipeline = rds.pipeline
    lost = False

    def lose_one_receipt(*args, **kwargs):
        pipe = original_pipeline(*args, **kwargs)
        execute = pipe.execute

        def execute_then_drop(*exec_args, **exec_kwargs):
            nonlocal lost
            result = execute(*exec_args, **exec_kwargs)
            if not lost:
                lost = True
                raise WatchError("synthetic lost EXEC reply")
            return result

        pipe.execute = execute_then_drop
        return pipe

    monkeypatch.setattr(rds, "pipeline", lose_one_receipt)
    assert funnel.note_order(rds, 1, now=t + timedelta(seconds=1))
    assert lost
    assert funnel.stats(rds, now=t)["orders_today"] == 1
    assert funnel.note_order(rds, 1, now=t + timedelta(seconds=2))
    assert funnel.stats(rds, now=t)["orders_today"] == 2


def test_legacy_views_do_not_supply_credits_and_legacy_totals_are_displayed_within_bounds(rds):
    t, _ = local_day_bounds_utc(date(2026, 11, 17))
    rds.set("funnel:eye:taxi:1", "1", ex=60)
    rds.set("funnel:view:2026-11-17", 1)
    rds.set("funnel:order:2026-11-17", 3)
    rds.set("funnel:view:2026-11-16", 2)
    assert not funnel.note_order(rds, 1, now=t)
    stats = funnel.stats(rds, days=2, now=t)
    assert stats["by_day"] == [
        {"day": "2026-11-17", "views": 1, "orders": 1},
        {"day": "2026-11-16", "views": 2, "orders": 0},
    ]
    assert stats["percent_today"] == 100
    assert stats["percent_period"] == 33.3
    assert rds.get("funnel:order:2026-11-17") == "3"


# ============================ 3. Сбои не роняют деньги ============================
def test_no_redis_is_quiet(rds):
    """Redis не настроен — метрика молчит, вызовы не падают."""
    assert funnel.note_price_view(None, 1, ORIG, DEST) is False
    assert funnel.note_order(None, 1) is False
    s = funnel.stats(None)
    assert s["views_today"] == 0 and s["percent_today"] is None
    assert len(s["by_day"]) == settings.funnel_window_days


def test_broken_redis_does_not_raise(rds):
    """Redis упал посреди дня — оценка и заказ обязаны пройти, метрика просто нулевая."""
    broken = _BrokenRedis()
    assert funnel.note_price_view(broken, 1, ORIG, DEST) is False
    assert funnel.note_order(broken, 1) is False
    assert funnel.stats(broken)["views_today"] == 0


# ============================ 4. Приватность и календарь ============================
def test_route_is_hashed_not_stored(rds):
    """В ключах Redis нет координат человека — только необратимый хэш маршрута."""
    funnel.note_price_view(rds, 1, ORIG, DEST)
    keys = "|".join(rds.keys("*"))
    for coord in (ORIG[0], ORIG[1], DEST[0], DEST[1]):
        assert f"{coord:.3f}" not in keys, "координаты пассажира утекли в ключ Redis"
        assert str(coord) not in keys


def test_day_bucket_is_local_not_utc(rds):
    """День считается по Уфе. По UTC он переворачивался бы в 5 утра, и вечерние просмотры
    падали бы в завтрашний столбец — график врал бы каждый вечер (урок в lessons.md)."""
    funnel.note_price_view(rds, 1, ORIG, DEST)
    assert rds.get(f"funnel:view:{local_date(utcnow()).isoformat()}") == "1"


def test_stats_gives_a_row_per_day_newest_first(rds):
    funnel.note_price_view(rds, 1, ORIG, DEST)
    s = funnel.stats(rds, days=3)
    days = [row["day"] for row in s["by_day"]]
    today = local_date(utcnow())
    assert days == [(today - timedelta(days=i)).isoformat() for i in range(3)]
    assert s["views_period"] == 1 and s["window_days"] == 3


def test_counters_expire_so_redis_is_not_an_archive(rds):
    """Счётчики дня живут месяц и уходят сами: метрика не должна расти вечно."""
    funnel.note_price_view(rds, 1, ORIG, DEST)
    ttl = rds.ttl(f"funnel:view:{local_date(utcnow()).isoformat()}")
    assert 0 < ttl <= 86400 * 31


# ============================ 5. Живьём: оценка → заказ → пульс ============================
def _admin(user_factory):
    return user_factory("ВоронкаАдмин", role=UserRole.admin)


def test_estimate_then_order_shows_up_in_admin_pulse(client, user_factory, fake_redis):
    """Полный путь: три оценки одного маршрута + заказ → в пульсе 1 просмотр и 1 заказ."""
    admin = _admin(user_factory)
    pax = user_factory("ВоронкаПас")
    body = _order_body()
    for _ in range(3):
        assert client.post("/instant/estimate", headers=pax["auth"], json=body).status_code == 200
    assert client.post("/instant/orders", headers=pax["auth"], json=body).status_code == 200

    f = client.get("/admin/taxi/pulse", headers=admin["auth"]).json()["funnel"]
    assert f["views_today"] == 1, "три оценки одного маршрута — один просмотр"
    assert f["orders_today"] == 1
    assert f["percent_today"] == 100.0


def test_pulse_funnel_is_admin_only(client, user_factory, fake_redis):
    """Воронка — часть админ-пульса, обычному пользователю его не отдают."""
    someone = user_factory("ВоронкаЧужак")
    assert client.get("/admin/taxi/pulse", headers=someone["auth"]).status_code == 403


def test_price_view_survives_broken_redis_in_the_endpoint(client, user_factory, monkeypatch):
    """Redis лёг — оценка цены обязана работать: человек всё ещё должен узнать цену."""
    pax = user_factory("ВоронкаБезРедиса")
    monkeypatch.setattr(isv, "_redis_override", _BrokenRedis())
    r = client.post("/instant/estimate", headers=pax["auth"], json=_order_body())
    assert r.status_code == 200, r.text
    assert r.json()["price"] > 0
