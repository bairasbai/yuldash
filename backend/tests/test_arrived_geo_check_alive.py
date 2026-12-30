"""Кнопка «Я на месте» использует свежую точку текущего назначения при пустом теле."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from math import degrees
from threading import Barrier, Event

import fakeredis
import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app import livepos
from app.db import engine
from app.models import DriverProfile, InstantOrder, InstantOrderStatus as S, UserRole
from app.timeutil import utcnow

PICKUP = (52.591, 58.317)        # Баймак, точка подачи
UFA = (54.735, 55.958)           # Уфа — 300+ км, «жму кнопку из дома»


@pytest.fixture
def fake_redis():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    isv._redis_override = r
    yield r
    isv._redis_override = None


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr("app.instant_service.send_push", lambda *a, **k: None)


@pytest.fixture
def accepted(client, user_factory):
    """Принятый заказ: водитель назначен, «Я на месте» ему доступно."""
    pax = user_factory("ГеоПассажир")
    drv = user_factory("ГеоВодитель", role=UserRole.driver)
    with Session(engine) as s:
        s.add(DriverProfile(user_id=drv["id"], car_make="Lada", car_model="Vesta",
                            car_plate="Т777ТТ102", rating=4.9))
        o = InstantOrder(passenger_id=pax["id"], driver_id=drv["id"], status=S.accepted,
                         accepted_at=utcnow(),
                         from_lat=PICKUP[0], from_lng=PICKUP[1], to_lat=52.716, to_lng=58.664,
                         from_text="Баймак, Ленина 12", to_text="Сибай", price_estimate=300)
        s.add(o)
        s.commit()
        s.refresh(o)
        position_kind = livepos.taxi_family_position_kind(o.driver_id, o.accepted_at, o.reassigns)
        assert position_kind is not None
        return {"id": o.id, "drv": drv, "pax": pax, "position_kind": position_kind}


def _measurement(coords, reassigns=0, measured_at=None):
    return {
        "lat": coords[0],
        "lng": coords[1],
        "reassigns": reassigns,
        "measured_at": (measured_at or utcnow()).replace(tzinfo=timezone.utc).isoformat(),
    }


def test_arrived_rejects_driver_who_is_still_at_home(client, accepted, fake_redis):
    """Клиент координат не шлёт — берём последнюю позицию из WS-трека. Водитель в Уфе → нельзя."""
    livepos.livepos_set("order", accepted["id"], *PICKUP)
    livepos.livepos_set(accepted["position_kind"], accepted["id"], *UFA)

    r = client.post(f"/instant/orders/{accepted['id']}/arrived", headers=accepted["drv"]["auth"])

    assert r.status_code == 409, (
        f"водитель отметился «на месте» за 300 км — платное ожидание пошло зря: {r.text}"
    )
    with Session(engine) as s:
        o = s.get(InstantOrder, accepted["id"])
        assert o.status == S.accepted and o.waiting_started_at is None


def test_arrived_passes_when_driver_really_arrived(client, accepted, fake_redis):
    """Старому клиенту доступна отметка, а время получения трека не считается временем замера."""
    livepos.livepos_set(accepted["position_kind"], accepted["id"], PICKUP[0] + 0.001, PICKUP[1] + 0.001)

    r = client.post(f"/instant/orders/{accepted['id']}/arrived", headers=accepted["drv"]["auth"])

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "arriving"
    assert r.json()["arriving_at"] is not None
    assert r.json()["waiting_started_at"] is None


def test_arrived_still_works_without_any_position(client, accepted, fake_redis):
    """Можно отметить прибытие без позиции; платное ожидание и неявка закрыты."""
    r = client.post(f"/instant/orders/{accepted['id']}/arrived", headers=accepted["drv"]["auth"])
    assert r.status_code == 200, r.text
    assert r.json()["arriving_at"] is not None
    assert r.json()["waiting_started_at"] is None
    assert r.json()["no_show_at"] is None


def test_stale_position_does_not_block_an_honest_driver(client, accepted, fake_redis):
    """Связь пропала на подъезде: последняя точка осталась в километре позади. Судить по ней
    нельзя — водитель уже у подъезда, а кнопка бы не нажалась."""
    stale = {"lat": UFA[0], "lng": UFA[1], "bearing": None,
             "ts": (utcnow() - timedelta(minutes=2)).isoformat()}
    fake_redis.set(f"livepos:{accepted['position_kind']}:{accepted['id']}", json.dumps(stale), ex=300)

    r = client.post(f"/instant/orders/{accepted['id']}/arrived", headers=accepted["drv"]["auth"])
    assert r.status_code == 200, r.text
    assert r.json()["waiting_started_at"] is None


@pytest.mark.parametrize("same_driver", (False, True), ids=("new-driver", "same-driver"))
def test_arrived_ignores_previous_assignment_and_preserves_timer(client, accepted, fake_redis, user_factory, same_driver):
    replacement = accepted["drv"] if same_driver else user_factory("НовыйГеоВодитель", role=UserRole.driver)
    order_id = accepted["id"]
    livepos.livepos_set("order", order_id, *UFA)
    livepos.livepos_set(accepted["position_kind"], order_id, *UFA)
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        order.driver_id = replacement["id"]
        order.reassigns += 1
        order.accepted_at = utcnow()
        session.commit()

    url = f"/instant/orders/{order_id}/arrived"
    first = client.post(url, headers=replacement["auth"])
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "arriving"
    arrived_at = first.json()["arriving_at"]
    assert arrived_at and first.json()["waiting_started_at"] is None

    obsolete = client.post(url, headers=replacement["auth"], json=_measurement(PICKUP))
    assert obsolete.status_code == 409, obsolete.text
    verified = client.post(url, headers=replacement["auth"], json=_measurement(PICKUP, reassigns=1))
    assert verified.status_code == 200, verified.text
    assert verified.json()["arriving_at"] == arrived_at
    started_at = verified.json()["waiting_started_at"]
    assert started_at

    repeated = client.post(url, headers=replacement["auth"], json=_measurement(UFA, reassigns=1))
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["waiting_started_at"] == started_at
    assert repeated.json()["arriving_at"] == arrived_at


@pytest.mark.parametrize(("meters", "status_code"), [(499, 200), (500, 200), (501, 409)])
def test_measured_arrival_distance(client, accepted, monkeypatch, meters, status_code):
    coords = (PICKUP[0] + degrees(meters / 6_371_000), PICKUP[1])
    if meters == 500:
        # Проверяем включённую границу без ошибки округления координат.
        monkeypatch.setattr("app.services.haversine_km", lambda *args: 0.5)
    response = client.post(
        f"/instant/orders/{accepted['id']}/arrived",
        headers=accepted["drv"]["auth"], json=_measurement(coords),
    )
    assert response.status_code == status_code, response.text
    if status_code == 200:
        assert response.json()["waiting_started_at"] is not None
    else:
        with Session(engine) as session:
            order = session.get(InstantOrder, accepted["id"])
            assert order.arriving_at is None and order.waiting_started_at is None


@pytest.mark.parametrize(("age", "seconds_since_acceptance", "confirms"), [
    (-1, 120, False), (59, 120, True), (60, 120, True), (61, 120, False), (30, 10, False),
])
def test_only_fresh_measurement_during_assignment_starts_waiting(client, accepted, monkeypatch,
                                                                age, seconds_since_acceptance, confirms):
    with Session(engine) as session:
        accepted_at = session.get(InstantOrder, accepted["id"]).accepted_at
    now = accepted_at + timedelta(seconds=seconds_since_acceptance)
    monkeypatch.setattr(isv, "utcnow", lambda: now)
    response = client.post(
        f"/instant/orders/{accepted['id']}/arrived",
        headers=accepted["drv"]["auth"],
        json=_measurement(PICKUP, measured_at=now - timedelta(seconds=age)),
    )
    assert response.status_code == 200, response.text
    assert (response.json()["waiting_started_at"] is not None) == confirms


@pytest.mark.parametrize("next_action", ["onboard", "passenger_cancel"])
def test_unconfirmed_arrival_does_not_charge_or_allow_no_show(client, accepted, monkeypatch, next_action):
    url = f"/instant/orders/{accepted['id']}"
    auth = accepted["drv"]["auth"]
    pushes = []
    monkeypatch.setattr(isv, "push_bilingual", lambda *args, **kwargs: pushes.append(args[2:6]))
    arrived = client.post(f"{url}/arrived", headers=auth, json={"reassigns": 0})
    assert arrived.status_code == 200, arrived.text
    start = utcnow()
    monkeypatch.setattr(isv, "utcnow", lambda: start + timedelta(minutes=20))
    assert pushes == [("Водитель отметил прибытие", "Йөрөтөүсе килеп етеүен билдәләне",
                       "Ожидание пока бесплатно", "Көтөү әлегә бушлай")]
    assert client.post(f"{url}/cancel", headers=auth, json={"reason": "no_show"}).status_code == 409
    passenger = client.get(url, headers=accepted["pax"]["auth"]).json()
    assert (passenger["waiting_started_at"], passenger["no_show_at"], passenger["cancel_fee_now_kop"]) == (None, None, 0)
    if next_action == "onboard":
        final = client.post(f"{url}/onboard", headers=auth)
    else:
        final = client.post(f"{url}/cancel", headers=accepted["pax"]["auth"])
    assert final.status_code == 200, final.text
    assert final.json()["waiting_fee_kop"] == 0
    assert final.json()["cancel_fee_kop"] == 0
    assert final.json()["no_show"] is False


@pytest.mark.parametrize("new_status", [S.searching, S.arriving])
def test_superseded_arrival_does_not_send_passenger_push(accepted, monkeypatch, request, new_status):
    order_id = accepted["id"]
    notifications = []
    monkeypatch.setattr(isv, "push_bilingual", lambda *args, **kwargs: notifications.append(args[2:6]))

    def close_fixture_order():
        with Session(engine) as session:
            order = session.get(InstantOrder, order_id)
            order.status = S.cancelled
            session.add(order)
            session.commit()

    request.addfinalizer(close_fixture_order)
    with Session(engine) as request_session:
        original_get = request_session.get

        def read_after_other_transition(model, identity):
            with Session(engine) as concurrent:
                current = concurrent.get(model, identity)
                assert current.status == S.arriving
                original_arrival = current.arriving_at
                current.reassigns += 1
                current.status = new_status
                current.arriving_at = original_arrival + timedelta(seconds=1) if new_status == S.arriving else None
                concurrent.add(current)
                concurrent.commit()
            return original_get(model, identity, populate_existing=True)

        monkeypatch.setattr(request_session, "get", read_after_other_transition)
        final = isv.transition(request_session, order_id, isv.Actor.driver, S.arriving, accepted["drv"]["id"])

    assert final.status == new_status
    assert final.reassigns == 1
    assert notifications == []


@pytest.mark.skipif(not os.environ.get("DATABASE_URL", "").startswith("postgres"), reason="нужен row lock PostgreSQL")
def test_two_confirmations_share_one_start_time(client, accepted):
    url = f"/instant/orders/{accepted['id']}/arrived"
    auth = accepted["drv"]["auth"]
    marked = client.post(url, headers=auth, json={"reassigns": 0})
    assert marked.status_code == 200 and marked.json()["waiting_started_at"] is None
    same_time = Barrier(2, timeout=8)

    def confirm():
        same_time.wait()
        return client.post(url, headers=auth, json=_measurement(PICKUP))

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(confirm) for _ in range(2)]
        first, second = [task.result(timeout=10) for task in requests]
    assert first.status_code == second.status_code == 200
    timer = first.json()["waiting_started_at"]
    assert timer is not None and second.json()["waiting_started_at"] == timer
    assert first.json()["arriving_at"] == second.json()["arriving_at"] == marked.json()["arriving_at"]


@pytest.mark.skipif(not os.environ.get("DATABASE_URL", "").startswith("postgres"), reason="нужен row lock PostgreSQL")
def test_arrival_read_before_reassignment_cannot_confirm_new_assignment(client, accepted, monkeypatch):
    from app.routers import instant

    order_id = accepted["id"]
    old_read = Event()
    original_view = instant._order_for_view

    def notice_read(*args, **kwargs):
        result = original_view(*args, **kwargs)
        old_read.set()
        return result

    monkeypatch.setattr(instant, "_order_for_view", notice_read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as guard:
            order = guard.exec(select(InstantOrder).where(InstantOrder.id == order_id).with_for_update()).one()
            future = pool.submit(client.post, f"/instant/orders/{order_id}/arrived",
                                 headers=accepted["drv"]["auth"], json=_measurement(PICKUP))
            assert old_read.wait(timeout=8)
            order.reassigns += 1
            order.accepted_at = utcnow()
            guard.add(order)
            guard.commit()
        assert future.result(timeout=8).status_code == 409

    with Session(engine) as session:
        current = session.get(InstantOrder, order_id)
        assert current.status == S.accepted and current.waiting_started_at is None
