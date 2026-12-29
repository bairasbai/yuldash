"""Кнопка «Я на месте» использует свежую точку текущего назначения при пустом теле."""
import json
from datetime import timedelta

import fakeredis
import pytest
from sqlmodel import Session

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
        return {"id": o.id, "drv": drv, "position_kind": position_kind}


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
    """Водитель у подъезда — кнопка работает как раньше."""
    livepos.livepos_set(accepted["position_kind"], accepted["id"], PICKUP[0] + 0.001, PICKUP[1] + 0.001)

    r = client.post(f"/instant/orders/{accepted['id']}/arrived", headers=accepted["drv"]["auth"])

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "arriving"


def test_arrived_still_works_without_any_position(client, accepted, fake_redis):
    """Ни тела, ни позиции в Redis (GPS в селе пропал) — работу не рубим."""
    r = client.post(f"/instant/orders/{accepted['id']}/arrived", headers=accepted["drv"]["auth"])
    assert r.status_code == 200, r.text


def test_stale_position_does_not_block_an_honest_driver(client, accepted, fake_redis):
    """Связь пропала на подъезде: последняя точка осталась в километре позади. Судить по ней
    нельзя — водитель уже у подъезда, а кнопка бы не нажалась."""
    stale = {"lat": UFA[0], "lng": UFA[1], "bearing": None,
             "ts": (utcnow() - timedelta(minutes=2)).isoformat()}
    fake_redis.set(f"livepos:{accepted['position_kind']}:{accepted['id']}", json.dumps(stale), ex=300)

    r = client.post(f"/instant/orders/{accepted['id']}/arrived", headers=accepted["drv"]["auth"])
    assert r.status_code == 200, r.text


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
    started_at = first.json()["waiting_started_at"]
    assert started_at

    repeated = client.post(url, headers=replacement["auth"])
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["waiting_started_at"] == started_at
