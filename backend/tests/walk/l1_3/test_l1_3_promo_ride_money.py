"""leaf-1.3 — деньги: скидка по промокоду на поездку в такси (app/promo_ride.py).

Фокус группы «Деньги» применительно к этому модулю:
  R7  — оценка цены ДО заказа обещает ТУ ЖЕ скидку, что спишет сам заказ (B-1, найдена при ревью);
  R8  — скидку нельзя применить к ЧУЖОЙ поездке (consume() обязан сверять владельца заказа);
  R9  — оплата пассажира никогда не уходит в минус, даже если скидка больше цены;
  R10 — потолок «доля от цены» считается в целых рублях и округляется ВНИЗ (в пользу платформы);
  R11 — скидка не списывается дважды даже под реальной гонкой на PostgreSQL;
  R12 — отменённая/просроченная поездка возвращает скидку, а не сжигает её;
  R13 — водитель никогда не получает «отрицательную» комиссию (остаток уходит компенсацией).

R7 (B-1) — НАЙДЕННАЯ при независимом ревью ошибка: `preview()` (оценка ДО «Заказать») считал
потолок доли от ПОЛНОЙ цены (с подачей, креслом, зимней дорогой), а `consume()` (сам заказ) —
от цены БЕЗ них (`discountable_rub`). На поездке с компенсацией и сработавшим потолком доли
человек видел одну скидку на экране оценки и другую, меньшую, в заказе. Исправление — общая
база через новую `discountable_rub_from_estimate(est)`, которую `preview()` принимает отдельным
параметром, а `routers/instant.py::estimate` теперь передаёт.

R8 — это НАЙДЕННАЯ ошибка этого листа: `promo_ride.consume(session, user_id, order)` принимал
ЛЮБОЙ `order`, не проверяя, что `order.passenger_id == user_id`. Оба текущих вызова (создание
обычного заказа и предзаказа в routers/instant.py) безопасны, потому что сами же сначала
создают заказ с `passenger_id=user.id` и тут же вызывают `consume(user.id, order)` — но сама
функция этого не гарантировала. Прямой тест ниже (`test_consume_refuses_foreign_order`)
воспроизводит дыру напрямую: чужой промокод применяется к заказу постороннего пассажира.
Исправление — одна строка (сверка владельца в начале функции).
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue

import fakeredis
import pytest
from sqlalchemy import event, text
from sqlmodel import Session, select

from app import instant_service as isv
from app import promo_ride
from app.config import settings
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, PromoCode, PromoRedemption, UserRole

ORIG = (52.591, 58.317)
DEST = (52.716, 58.664)


@pytest.fixture
def fake_redis():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


def _order_body(**extra):
    return {"from_lat": ORIG[0], "from_lng": ORIG[1], "to_lat": DEST[0], "to_lng": DEST[1],
            "from_text": "Баймак", "to_text": "Сибай", **extra}


def _driver_online(client, user_factory, name):
    d = user_factory(name, role=UserRole.driver)
    assert client.post("/driver/online", headers=d["auth"], json={"online": True}).status_code == 200
    assert client.post("/instant/presence", headers=d["auth"],
                       json={"lat": ORIG[0], "lng": ORIG[1]}).status_code == 200
    return d


def _order(**kw):
    kw.setdefault("from_lat", ORIG[0])
    kw.setdefault("from_lng", ORIG[1])
    kw.setdefault("to_lat", DEST[0])
    kw.setdefault("to_lng", DEST[1])
    return InstantOrder(**kw)


def _give_discount(session: Session, user_id: int, code: str, rub: int) -> PromoCode:
    promo = PromoCode(code=code, kind=promo_ride.KIND, perk_value=rub, active=True)
    session.add(promo)
    session.commit()
    session.refresh(promo)
    session.add(PromoRedemption(promo_id=promo.id, user_id=user_id, discount_kop=rub * 100))
    session.commit()
    return promo


# ============================ R8: нельзя применить к чужой поездке ============================
def test_consume_refuses_foreign_order(user_factory):
    """Скидка пассажира А не должна ложиться на заказ пассажира Б, даже если кто-то (баг в коде,
    не злоумышленник из HTTP — текущие эндпоинты так не делают) вызовет consume(A, заказ_Б)."""
    owner = user_factory("ЧужПромоВладелец")
    stranger = user_factory("ЧужПромоПассажир")
    with Session(engine) as s:
        _give_discount(s, owner["id"], "FOREIGNRIDE", 100)
        foreign_order = _order(passenger_id=stranger["id"], price_estimate=500)
        s.add(foreign_order)
        s.commit()
        s.refresh(foreign_order)

        got = promo_ride.consume(s, owner["id"], foreign_order)
        s.refresh(foreign_order)
        assert got == 0, "скидка чужого человека ушла на поездку постороннего пассажира"
        assert foreign_order.promo_discount_kop == 0

    with Session(engine) as s:
        red = s.exec(select(PromoRedemption).where(PromoRedemption.user_id == owner["id"])).first()
        assert red.used_order_id is None, "скидка владельца не должна считаться потраченной на чужую поездку"
        assert red.discount_kop == 10000, "сама скидка должна остаться цела для своей будущей поездки"


def test_consume_still_works_for_own_order(user_factory):
    """Соседний тест: сверка владельца не должна сломать обычный (свой) путь списания."""
    pax = user_factory("СвойПромоПас")
    with Session(engine) as s:
        _give_discount(s, pax["id"], "OWNRIDE", 100)
        own_order = _order(passenger_id=pax["id"], price_estimate=500)
        s.add(own_order)
        s.commit()
        s.refresh(own_order)

        got = promo_ride.consume(s, pax["id"], own_order)
        assert got == 10000


# ============================ R7 (B-1): оценка == заказ, с компенсацией ============================
def test_preview_matches_order_discount_with_compensation(client, user_factory, fake_redis):
    """Детское кресло (150 ₽) — компенсация водителю, не выручка. Скидка, которую человек
    видит в оценке ДО «Заказать», обязана совпасть с тем, что спишется в САМОМ заказе.

    До правки B-1 оценка считала потолок доли от цены С креслом, а заказ — без него: на
    любой недорогой поездке (где именно доля цены, а не абсолютный потолок в рублях,
    определяет размер скидки) человек видел на экране одну сумму, а в заказе — другую,
    меньшую. Опорные проверки ниже (`options_fee == 150`, потолок доли ниже абсолютного)
    гарантируют, что пример действительно показателен — иначе можно было бы «починить»
    тест, не чиня код (оба потолка молча совпали бы при других числах)."""
    admin = user_factory("B1Админ", role=UserRole.admin)
    pax = user_factory("B1Пассажир")
    _driver_online(client, user_factory, "B1Водитель")

    assert client.post("/admin/promo", headers=admin["auth"],
                       json={"code": "B1SEAT", "kind": "taxi_ride", "perk_value": 300}).status_code == 200
    assert client.post("/promo/apply", headers=pax["auth"], json={"code": "B1SEAT"}).status_code == 200

    # Короткая поездка почти в точке подачи водителя: цена садится на минимальный тариф
    # (100 ₽) + кресло (150 ₽) = 250 ₽ — дешёвая поездка, где решает именно потолок ДОЛИ,
    # а не абсолютный потолок в рублях (см. опору ниже).
    body = _order_body(from_lat=ORIG[0], from_lng=ORIG[1],
                       to_lat=ORIG[0] + 0.002, to_lng=ORIG[1] + 0.002,
                       options=["seat_1_4"])
    est = client.post("/instant/estimate", headers=pax["auth"], json=body).json()
    assert est["options_fee"] == 150, "опора: кресло должно стоить 150 ₽ — иначе пример не показателен"
    assert int(est["price"] * settings.promo_ride_max_price_share) < settings.promo_ride_max_discount_rub, (
        "опора: должен давить потолок ДОЛИ, а не абсолютный потолок в рублях — иначе оба пути "
        "молча совпадут по другой причине"
    )
    preview_discount = est["promo_discount_kop"]
    assert preview_discount > 0

    order = client.post("/instant/orders", headers=pax["auth"], json=body).json()
    order_discount = order["promo_discount_kop"]

    assert preview_discount == order_discount, (
        f"скидка в оценке ({preview_discount} коп.) разошлась со скидкой в заказе "
        f"({order_discount} коп.) — человек видел одну сумму до «Заказать» и другую после"
    )
    discountable = est["price"] - est["options_fee"]
    expected = int(discountable * settings.promo_ride_max_price_share) * 100
    assert order_discount == expected, "скидка должна считаться от цены БЕЗ компенсации водителю"


# ============================ R9: оплата никогда не уходит в минус ============================
def test_payable_never_negative():
    order = _order(passenger_id=1, price_estimate=100, promo_discount_kop=999_999)
    assert promo_ride.payable_kop(order) == 0


# ============================ R10: целые рубли, округление ВНИЗ ============================
def test_share_cap_rounds_down_in_favor_of_platform(monkeypatch):
    monkeypatch.setattr(settings, "promo_ride_max_price_share", 0.33)
    # 203 ₽ * 0.33 = 66.99 → должно уйти ВНИЗ, до 66 ₽ (6600 коп), не до 67.
    assert promo_ride.cap_for_price(999_999, 203) == 6600


# ============================ R11: не списывается дважды (гонка, PostgreSQL) ============================
@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires isolated PostgreSQL")
def test_concurrent_consume_only_one_order_gets_discount(user_factory, monkeypatch):
    """Под РЕАЛЬНОЙ гонкой на Postgres два параллельных заказа одного пассажира не могут оба
    забрать одну и ту же (одноразовую) скидку — именно ту гонку чинит row-lock + CAS в consume().

    Барьера перед вызовом мало: после него поток ещё должен реально ОКАЗАТЬСЯ внутри
    критического участка (после чтения брони, до её захвата) ОДНОВРЕМЕННО со вторым — а
    планировщик (особенно на Windows) может прогнать один поток целиком раньше, чем вообще
    переключится на другой. Поэтому дополнительно притормаживаем ОБА потока прямо перед
    захватом (единственная точка, которую вызывает consume() у обоих заказов) — это даёт
    гарантированное окно гонки независимо от того, как их распределит ОС."""
    original_cap_for_price = promo_ride.cap_for_price

    def delayed_cap_for_price(discount_kop, price_rub):
        time.sleep(0.2)
        return original_cap_for_price(discount_kop, price_rub)

    monkeypatch.setattr(promo_ride, "cap_for_price", delayed_cap_for_price)

    pax = user_factory("PgPromoRidePax")
    with Session(engine) as s:
        _give_discount(s, pax["id"], "PGRIDE1", 100)
        order_ids = []
        for _ in range(2):
            o = _order(passenger_id=pax["id"], price_estimate=500)
            s.add(o)
            s.commit()
            s.refresh(o)
            order_ids.append(o.id)

    barrier = threading.Barrier(2)
    got, lock = [], threading.Lock()

    def grab(order_id):
        with Session(engine) as s:
            s.execute(text("SET lock_timeout = '4s'"))
            s.execute(text("SET statement_timeout = '8s'"))
            o = s.get(InstantOrder, order_id)
            barrier.wait(timeout=10)
            value = promo_ride.consume(s, pax["id"], o)
        with lock:
            got.append(value)

    threads = [threading.Thread(target=grab, args=(oid,)) for oid in order_ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(got) == [0, 10000], got
    with Session(engine) as s:
        total = sum(int(s.get(InstantOrder, oid).promo_discount_kop or 0) for oid in order_ids)
    assert total == 10000, "в базе скидка должна быть ровно на одном заказе"


# ============================ R12: отмена возвращает скидку ============================
def test_release_returns_discount_on_cancel(user_factory):
    pax = user_factory("ОтменаПромоПас")
    with Session(engine) as s:
        _give_discount(s, pax["id"], "CANCELRIDE", 50)
        order = _order(passenger_id=pax["id"], price_estimate=500)
        s.add(order)
        s.commit()
        s.refresh(order)
        assert promo_ride.consume(s, pax["id"], order) == 5000

        order.status = S.cancelled
        s.add(order)
        s.commit()

        assert promo_ride.release(s, order) is True
        s.refresh(order)
        assert order.promo_discount_kop == 0

    with Session(engine) as s:
        red = s.exec(select(PromoRedemption).where(PromoRedemption.user_id == pax["id"])).first()
        assert red.used_order_id is None
        assert red.discount_kop == 5000, "скидка вернулась человеку, а не сгорела"


@pytest.mark.parametrize("initial_status", [S.created, S.scheduled])
def test_cancel_and_discount_return_roll_back_together(user_factory, monkeypatch, initial_status):
    pax = user_factory("АтомарнаяОтмена")
    pax_id = pax["id"]
    with Session(engine) as session:
        _give_discount(session, pax_id, f"ATOMICVOID{initial_status.value.upper()}", 50)
        order = _order(passenger_id=pax_id, status=initial_status, price_estimate=500)
        session.add(order)
        session.commit()
        order_id = order.id
        assert promo_ride.consume(session, pax_id, order) == 5000

    notifications = []
    monkeypatch.setattr(isv, "_cleanup_tried", lambda order_id: None)
    monkeypatch.setattr(isv, "_notify_cancel", lambda session, order, actor: notifications.append(order.id))

    def fail_redemption_update(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().lower().startswith("update promoredemption"):
            raise RuntimeError("discount return failed")

    reason = "scheduled_cancel" if initial_status == S.scheduled else ""
    options = {"reason": reason, "scheduled_only": initial_status == S.scheduled}
    event.listen(engine, "before_cursor_execute", fail_redemption_update)
    try:
        with Session(engine) as session, pytest.raises(RuntimeError, match="discount return failed"):
            isv.cancel_order(session, order_id, isv.Actor.passenger, pax_id, **options)
    finally:
        event.remove(engine, "before_cursor_execute", fail_redemption_update)

    with Session(engine) as session:
        saved = session.get(InstantOrder, order_id)
        redemption = session.exec(select(PromoRedemption).where(PromoRedemption.user_id == pax_id)).one()
        assert (saved.status, saved.promo_discount_kop, redemption.used_order_id) == (
            initial_status, 5000, order_id,
        )
    assert notifications == []

    with Session(engine) as session:
        saved = isv.cancel_order(session, order_id, isv.Actor.passenger, pax_id, **options)
        assert (saved.status, saved.promo_discount_kop) == (S.cancelled, 0)
    with Session(engine) as session:
        redemption = session.exec(select(PromoRedemption).where(PromoRedemption.user_id == pax_id)).one()
        assert (redemption.used_order_id, redemption.used_at) == (None, None)
    assert notifications == [order_id]


def test_retry_cancel_repairs_redemption_with_zero_discount(user_factory, monkeypatch):
    pax_id = user_factory("ОтменаСНулевойСуммой")["id"]
    when = isv.utcnow()
    with Session(engine) as session:
        _give_discount(session, pax_id, "ZERODISCOUNT", 50)
        order = _order(passenger_id=pax_id, status=S.cancelled, cancelled_at=when, price_estimate=500)
        session.add(order)
        session.commit()
        order_id = order.id
        redemption = session.exec(select(PromoRedemption).where(PromoRedemption.user_id == pax_id)).one()
        redemption.used_order_id = order_id
        redemption.used_at = when
        session.add(redemption)
        session.commit()

    def unexpected_notification(*args):
        pytest.fail("repeat cancellation sent a notification")

    monkeypatch.setattr(isv, "_notify_cancel", unexpected_notification)
    with Session(engine) as session:
        original_time = session.get(InstantOrder, order_id).cancelled_at
        for _ in range(2):
            order = isv.cancel_order(session, order_id, isv.Actor.passenger, pax_id)
            assert (order.status, order.cancelled_at, order.promo_discount_kop) == (
                S.cancelled, original_time, 0,
            )
    with Session(engine) as session:
        redemption = session.exec(select(PromoRedemption).where(PromoRedemption.user_id == pax_id)).one()
        assert (redemption.used_order_id, redemption.used_at) == (None, None)


@pytest.mark.parametrize(("current_status", "is_waiting", "allowed"), [
    (S.searching, False, True),
    (S.expired, True, True),
    (S.cancelled, False, False),
    (S.expired, False, False),
    (S.done, False, False),
])
def test_late_promo_application_respects_current_order_status(user_factory, current_status, is_waiting, allowed):
    pax_id = user_factory("ПоздняяСкидка")["id"]
    with Session(engine) as session:
        _give_discount(session, pax_id, f"LATEPROMO{current_status.value.upper()}{int(is_waiting)}", 50)
        order = _order(passenger_id=pax_id, status=S.scheduled, price_estimate=500)
        session.add(order)
        session.commit()
        session.refresh(order)
        session.expunge(order)

    with Session(engine) as session:
        current = session.get(InstantOrder, order.id)
        current.status = current_status
        current.wait_until = isv.utcnow() + timedelta(minutes=5) if is_waiting else None
        session.add(current)
        session.commit()

    try:
        with Session(engine) as session:
            assert promo_ride.consume(session, pax_id, order) == (5000 if allowed else 0)
        with Session(engine) as session:
            assert session.get(InstantOrder, order.id).promo_discount_kop == (5000 if allowed else 0)
            redemption = session.exec(select(PromoRedemption).where(PromoRedemption.user_id == pax_id)).one()
            assert redemption.used_order_id == (order.id if allowed else None)
    finally:
        if allowed:
            # Воркер соседних тестов не должен брать этот заказ из общей очереди.
            with Session(engine) as session:
                current = session.get(InstantOrder, order.id)
                current.status = S.cancelled
                current.wait_until = None
                session.add(current)
                session.commit()


def test_pg_cancel_serializes_promo_granted_during_cancellation(user_factory, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL transaction locks")

    pax_id = user_factory("СкидкаВоВремяОтмены")["id"]
    with Session(engine) as session:
        order = _order(passenger_id=pax_id, status=S.created, price_estimate=500)
        session.add(order)
        session.commit()
        order_id = order.id

    grant_checked = threading.Event()
    continue_cancel = threading.Event()
    applying_pid = Queue()
    original_lock = promo_ride.lock_for_order_change

    def pause_cancellation_after_missing_grant(session, passenger_id):
        redemption = original_lock(session, passenger_id)
        if redemption is None:
            grant_checked.set()
            assert continue_cancel.wait(timeout=15)
        return redemption

    def cancel():
        with Session(engine) as session:
            return isv.cancel_order(session, order_id, isv.Actor.passenger, pax_id).status

    def apply_discount():
        with Session(engine) as session:
            session.execute(text("SET lock_timeout = '10s'"))
            order = session.get(InstantOrder, order_id)
            assert order.status == S.created
            applying_pid.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return promo_ride.consume(session, pax_id, order)

    monkeypatch.setattr(promo_ride, "lock_for_order_change", pause_cancellation_after_missing_grant)
    monkeypatch.setattr(isv, "_cleanup_tried", lambda order_id: None)
    monkeypatch.setattr(isv, "_notify_cancel", lambda session, order, actor: None)

    with ThreadPoolExecutor(max_workers=2) as executor:
        cancellation = executor.submit(cancel)
        try:
            assert grant_checked.wait(timeout=5)
            with Session(engine) as session:
                _give_discount(session, pax_id, "DURINGCANCEL", 50)
            application = executor.submit(apply_discount)
            pid = applying_pid.get(timeout=5)
            with Session(engine) as observer:
                deadline = time.monotonic() + 5
                while not observer.execute(
                    text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid}
                ).scalar_one():
                    assert not application.done() and time.monotonic() < deadline
                    time.sleep(0.02)
        finally:
            continue_cancel.set()
        assert cancellation.result(timeout=8) == S.cancelled
        assert application.result(timeout=8) == 0

    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        redemption = session.exec(select(PromoRedemption).where(PromoRedemption.user_id == pax_id)).one()
        assert (order.status, order.promo_discount_kop, redemption.used_order_id) == (S.cancelled, 0, None)


# ============================ R13: комиссия водителя не уходит в минус ============================
def test_split_commission_never_goes_negative():
    # Скидка (100 ₽) БОЛЬШЕ комиссии (6 ₽) — комиссия гасится до нуля, остаток не «долг водителя».
    fee_due, comp = promo_ride.split_commission(600, 10000)
    assert fee_due == 0
    assert comp == 10000 - 600
    assert fee_due >= 0 and comp >= 0

    # Скидка МЕНЬШЕ комиссии — комиссия просто уменьшается, доплаты водителю нет.
    fee_due2, comp2 = promo_ride.split_commission(10000, 600)
    assert fee_due2 == 10000 - 600
    assert comp2 == 0
