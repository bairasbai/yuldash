"""Работает ли блокировка человека во ВСЕХ сценариях, а не только в попутках.

Зачем это важнее обычной проверки. Кнопка «заблокировать» — обещание безопасности:
женщина заблокировала водителя, который вёл себя плохо, и рассчитывает больше с ним
не встретиться. Если блокировка действует в попутках, но не действует в такси, обещание
ложное — а человек об этом не знает и чувствует себя защищённым.

Приложение к моменту проверки умело три сценария: попутки, быстрый заказ такси и доставку
посылок. Блокировка изначально писалась под попутки. Здесь проверяется, дотянулась ли она
до остальных двух.

Правило: если между двумя людьми есть блокировка — они не должны сводиться НИГДЕ:
ни в поездке, ни в такси-заказе, ни в доставке, ни в чате.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import timedelta
from time import monotonic

import fakeredis
import pytest
from sqlalchemy import text, update
from sqlmodel import Session

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus, UserRole
from app.timeutil import utcnow
from app.routers import instant, safety

from test_api import _ride

ORIG = (52.5911, 58.3178)   # Баймак
DEST = (52.9128, 58.6689)   # Сибай


@pytest.fixture
def taxi_on(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "taxi_enabled", True, raising=False)
    yield


@pytest.fixture
def fake_redis():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


def _block(client, who, whom_id: int):
    r = client.post("/blocks", headers=who["auth"], json={"blocked_user_id": whom_id})
    assert r.status_code in (200, 201), f"не удалось заблокировать: {r.status_code} {r.text[:200]}"


# ---------- Попутки: тут блокировка работала изначально ----------

def test_заблокированный_не_бронирует_поездку(client, user_factory):
    driver = user_factory("BlockRideDriver", role=UserRole.driver)
    ride_id = _ride(client, driver, seats=3)
    passenger = user_factory("BlockRidePassenger")
    _block(client, passenger, driver["id"])

    r = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 1})
    assert r.status_code != 200, "заблокированный водитель всё равно повёз пассажира"


def test_заблокированный_не_откликается_на_заявку(client, user_factory):
    passenger = user_factory("BlockReqPassenger")
    rid = client.post("/requests", headers=passenger["auth"], json={
        "from_city": "Сибай", "to_city": "Уфа", "seats": 1,
    }).json()["id"]
    driver = user_factory("BlockReqDriver", role=UserRole.driver)
    _block(client, passenger, driver["id"])

    r = client.post(f"/requests/{rid}/respond", headers=driver["auth"], json={"price": 500})
    assert r.status_code != 200, "заблокированный водитель откликнулся на заявку"


def test_блокировка_работает_в_обе_стороны(client, user_factory):
    """Неважно, кто кого заблокировал — сводить их нельзя в любом случае."""
    driver = user_factory("BlockBothDriver", role=UserRole.driver)
    ride_id = _ride(client, driver, seats=3)
    passenger = user_factory("BlockBothPassenger")
    _block(client, driver, passenger["id"])   # блокирует ВОДИТЕЛЬ

    r = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 1})
    assert r.status_code != 200, "блокировка сработала только в одну сторону"


# ---------- Такси ----------

def _taxi_people(client, user_factory):
    passenger = user_factory("BlockTaxiPassenger")
    driver = user_factory("BlockTaxiDriver", role=UserRole.driver)
    assert client.post("/driver/online", headers=driver["auth"], json={"online": True}).status_code == 200
    assert client.post("/instant/presence", headers=driver["auth"],
                       json={"lat": ORIG[0], "lng": ORIG[1]}).status_code == 200
    return passenger, driver


def _taxi_order(client, passenger):
    response = client.post("/instant/orders", headers=passenger["auth"], json={
        "from_lat": ORIG[0], "from_lng": ORIG[1], "to_lat": DEST[0], "to_lng": DEST[1],
        "from_text": "Баймак", "to_text": "Сибай",
    })
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _taxi_offer(client, driver):
    response = client.get("/instant/driver/offer", headers=driver["auth"])
    assert response.status_code == 200, response.text
    return response.json()


def _assigned_driver(client, passenger, order_id):
    response = client.get(f"/instant/orders/{order_id}", headers=passenger["auth"])
    assert response.status_code == 200, response.text
    return response.json()["driver_id"]


def test_заблокированный_водитель_не_получает_заказ_такси(client, user_factory, taxi_on, fake_redis):
    passenger, driver = _taxi_people(client, user_factory)
    _block(client, passenger, driver["id"])
    order_id = _taxi_order(client, passenger)

    assert _taxi_offer(client, driver) == {"offer": None}
    response = client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])
    assert response.status_code == 409, response.text
    assert _assigned_driver(client, passenger, order_id) is None


@pytest.mark.parametrize("passenger_blocks", [False, True])
def test_блокировка_отзывает_доступ_к_полученному_предложению(
    client, user_factory, taxi_on, fake_redis, monkeypatch, passenger_blocks,
):
    monkeypatch.setattr(settings, "chat_receipts_since", None)
    passenger, driver = _taxi_people(client, user_factory)
    order_id = _taxi_order(client, passenger)
    assert _taxi_offer(client, driver)["offer"]["id"] == order_id

    actor, peer = (passenger, driver) if passenger_blocks else (driver, passenger)
    _block(client, actor, peer["id"])

    assert _taxi_offer(client, driver) == {"offer": None}
    detail = client.get(f"/instant/orders/{order_id}", headers=driver["auth"])
    assert detail.status_code == 403, detail.text
    response = client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])
    assert response.status_code == 409, response.text
    assert _assigned_driver(client, passenger, order_id) is None


def test_block_after_accept_keeps_active_taxi_order(client, user_factory, taxi_on, fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "chat_receipts_since", None)
    passenger, driver = _taxi_people(client, user_factory)
    order_id = _taxi_order(client, passenger)
    assert _taxi_offer(client, driver)["offer"]["id"] == order_id
    accepted = client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])
    assert accepted.status_code == 200, accepted.text

    _block(client, passenger, driver["id"])

    detail = client.get(f"/instant/orders/{order_id}", headers=driver["auth"])
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "accepted"
    assert _assigned_driver(client, passenger, order_id) == driver["id"]


def test_accept_waits_for_a_fresh_offer_when_no_pair_was_locked(
    client, user_factory, taxi_on, fake_redis, monkeypatch,
):
    passenger, driver = _taxi_people(client, user_factory)
    order_id = _taxi_order(client, passenger)
    try:
        assert _taxi_offer(client, driver)["offer"]["id"] == order_id
        searching = {
            "status": InstantOrderStatus.searching,
            "current_offer_driver_id": None,
            "offer_expires_at": None,
        }
        with Session(engine) as session:
            session.execute(update(InstantOrder).where(InstantOrder.id == order_id).values(**searching))
            session.commit()
        guard = instant._guard_taxi_driver
        checks = []

        def simulate_later_offer(session, *args, **kwargs):
            guard(session, *args, **kwargs)
            session.execute(update(InstantOrder).where(InstantOrder.id == order_id).values(
                status=InstantOrderStatus.offered, current_offer_driver_id=driver["id"],
                offer_expires_at=utcnow() + timedelta(seconds=20),
            ).execution_options(synchronize_session="fetch"))
            checks.append(order_id)

        monkeypatch.setattr(instant, "_guard_taxi_driver", simulate_later_offer)
        response = client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])
        assert checks == [order_id]
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["ru"] == "Условия заказа больше не подходят. Дождись следующего предложения."
        assert _assigned_driver(client, passenger, order_id) is None
    finally:
        # Общая БД тестов использует активные поиски для расчёта спроса.
        with Session(engine) as session:
            session.execute(update(InstantOrder).where(InstantOrder.id == order_id).values(
                status=InstantOrderStatus.expired,
                current_offer_driver_id=None,
                offer_expires_at=None,
            ))
            session.commit()


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires isolated PostgreSQL")
@pytest.mark.parametrize("first_action", ["block", "accept"])
def test_блокировка_и_принятие_сохраняют_порядок_записей(
    client, user_factory, taxi_on, fake_redis, monkeypatch, first_action,
):
    monkeypatch.setattr(settings, "chat_receipts_since", None)
    passenger, driver = _taxi_people(client, user_factory)
    order_id = _taxi_order(client, passenger)
    assert _taxi_offer(client, driver)["offer"]["id"] == order_id

    lock = safety.lock_receipt_pair
    first_holds_lock = Event()
    second_started = Event()
    release_first = Event()
    backend_pids = {}
    pair = {passenger["id"], driver["id"]}

    def observe_lock(action):
        def acquire(session, actor, peer):
            assert {actor, peer} == pair
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            backend_pids[action] = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            if action == first_action:
                lock(session, actor, peer)
                first_holds_lock.set()
                assert release_first.wait(7), "test did not release the first transaction"
            else:
                second_started.set()
                lock(session, actor, peer)

        return acquire

    monkeypatch.setattr(safety, "lock_receipt_pair", observe_lock("block"))
    monkeypatch.setattr(instant, "lock_receipt_pair", observe_lock("accept"))

    def block():
        return client.post("/blocks", headers=passenger["auth"], json={"blocked_user_id": driver["id"]})

    def accept():
        return client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])

    actions = {"block": block, "accept": accept}
    second_action = "accept" if first_action == "block" else "block"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(actions[first_action])
        try:
            assert first_holds_lock.wait(5)
            second = pool.submit(actions[second_action])
            assert second_started.wait(5)
            assert backend_pids[first_action] != backend_pids[second_action]
            deadline = monotonic() + 4
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                while monotonic() < deadline:
                    blockers = observer.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": backend_pids[second_action]},
                    ).scalar_one()
                    if backend_pids[first_action] in blockers:
                        break
                    assert not second.done(), "the second request finished without waiting on the pair"
                    release_first.wait(0.025)
                else:
                    pytest.fail("PostgreSQL did not confirm the pair lock wait")
        finally:
            release_first.set()
        results = {first_action: first.result(10), second_action: second.result(10)}

    assert results["block"].status_code == 200, results["block"].text
    accepted = results["accept"]
    if first_action == "block":
        assert accepted.status_code == 409, accepted.text
        assert _assigned_driver(client, passenger, order_id) is None
    else:
        assert accepted.status_code == 200, accepted.text
        assert _assigned_driver(client, passenger, order_id) == driver["id"]
        detail = client.get(f"/instant/orders/{order_id}", headers=driver["auth"])
        assert detail.status_code == 200, detail.text
        assert detail.json()["status"] == "accepted"


# ---------- Доставка ----------

def test_заблокированный_курьер_не_берёт_посылку(client, user_factory, taxi_on, fake_redis, monkeypatch):
    """То же самое в доставке: посылка отправителя не должна достаться тому, кого он заблокировал."""
    from app.config import settings
    monkeypatch.setattr(settings, "courier_enabled", True, raising=False)

    sender = user_factory("BlockParcelSender")
    courier = user_factory("BlockParcelCourier", role=UserRole.driver)
    _block(client, sender, courier["id"])

    created = client.post("/parcels", headers=sender["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай", "size": "medium",
        "description": "гостинцы", "receiver_name": "Гөлнара",
        "receiver_phone": "+79990009901", "rules_accepted": True,
    })
    # Не skip: пропущенный тест показывает зелёный и ничего не сторожит.
    assert created.status_code == 200, f"посылка не создалась: {created.status_code} {created.text[:200]}"
    pid = created.json()["id"]

    taken = client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
    assert taken.status_code != 200, (
        "заблокированный курьер забрал посылку человека, который его заблокировал"
    )


# ---------- Чат ----------

def test_заблокированный_не_пишет_в_чат(client, user_factory):
    driver = user_factory("BlockChatDriver", role=UserRole.driver)
    ride_id = _ride(client, driver, seats=2)
    passenger = user_factory("BlockChatPassenger")
    bid = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 1}).json()["id"]
    client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    _block(client, passenger, driver["id"])

    r = client.post(f"/bookings/{bid}/messages", headers=driver["auth"], json={"text": "ответь мне"})
    assert r.status_code != 200, "заблокированный продолжает писать в чат"


def test_контроль_без_блокировки_водитель_заказ_получает(client, user_factory, taxi_on, fake_redis):
    passenger, driver = _taxi_people(client, user_factory)
    order_id = _taxi_order(client, passenger)
    assert _taxi_offer(client, driver)["offer"]["id"] == order_id

    response = client.post(f"/instant/orders/{order_id}/accept", headers=driver["auth"])
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"
    assert _assigned_driver(client, passenger, order_id) == driver["id"]


def test_заблокированный_не_видит_посылку_в_ленте(client, user_factory, monkeypatch):
    """Мало отказать при попытке взять — незачем и показывать. Иначе человек жмёт «Взять»
    и получает необъяснимый отказ."""
    from app.config import settings
    monkeypatch.setattr(settings, "courier_enabled", True, raising=False)

    sender = user_factory("FeedBlockSender")
    courier = user_factory("FeedBlockCourier", role=UserRole.driver)
    created = client.post("/parcels", headers=sender["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай", "size": "medium",
        "description": "гостинцы", "receiver_name": "Гөлнара",
        "receiver_phone": "+79990009902", "rules_accepted": True,
    })
    assert created.status_code == 200, created.text
    pid = created.json()["id"]

    # Контроль: до блокировки посылка в ленте есть — иначе проверка ниже ничего не значит.
    before = client.get("/parcels/available", headers=courier["auth"]).json()
    assert any(p.get("id") == pid for p in before), (
        "посылки нет в ленте и без блокировки — проверка фильтра ничего не докажет"
    )

    _block(client, sender, courier["id"])
    after = client.get("/parcels/available", headers=courier["auth"]).json()
    assert all(p.get("id") != pid for p in after), (
        "заблокированный курьер продолжает видеть посылку в ленте"
    )
