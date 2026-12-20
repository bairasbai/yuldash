"""Карта подачи не выдаёт живой heartbeat занятого водителя за свободного."""
import pytest
import test_instant
from sqlmodel import Session

from app import instant_service as isv, pricing
from app.config import settings
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S
from test_instant import DEST, ORIG, _driver_online, _heartbeat, _order_body

# Register the existing fixture without starting a Redis service.
fake_redis = test_instant.fake_redis


def _map(client, passenger):
    response = client.get("/instant/nearby-drivers", headers=passenger["auth"],
                          params={"lat": ORIG[0], "lng": ORIG[1]})
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"drivers"}
    return response.json()["drivers"]


def _estimate(client, passenger):
    response = client.post("/instant/estimate", json=_order_body(), headers=passenger["auth"])
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("occupied", [S.accepted, S.offered])
@pytest.mark.parametrize("has_free", [False, True])
def test_nearby_map_skips_occupied_without_changing_quote(
    client, user_factory, fake_redis, monkeypatch, occupied, has_free,
):
    monkeypatch.setattr(settings, "surge_radius_km", 7.0)
    monkeypatch.setattr(settings, "instant_avg_speed_kmh", 40.0)
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(35, 35, "fallback"))
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    monkeypatch.setattr(isv, "surge_k_for", lambda *_: 1.0)
    busy = _driver_online(client, user_factory, "OccupiedMapDriver")
    _heartbeat(client, busy, ORIG)
    if has_free:
        free = _driver_online(client, user_factory, "FreeMapDriver")
        _heartbeat(client, free, (ORIG[0] + 0.05, ORIG[1]))
    occupied_passenger = user_factory("OccupiedMapPassenger")
    passenger = user_factory("MapPassenger")
    before = _map(client, passenger)
    assert len(before) == 1 + int(has_free) and before[0]["eta_min"] == 1
    money_before = _estimate(client, passenger)

    with Session(engine) as session:
        order = InstantOrder(passenger_id=occupied_passenger["id"], from_lat=ORIG[0],
                             from_lng=ORIG[1], to_lat=DEST[0], to_lng=DEST[1],
                             status=occupied, driver_id=busy["id"] if occupied == S.accepted else None,
                             current_offer_driver_id=busy["id"] if occupied == S.offered else None)
        session.add(order)
        session.commit()
        order_id = order.id

    after = _map(client, passenger)
    assert after == before[1:]  # только дальняя свободная, иначе без точек и чужих минут
    if has_free:
        assert after[0]["eta_min"] == 8
        assert set(after[0]) == {"lat", "lng", "eta_min", "category"}

    # Витрина карты не становится источником цены. У текущего расчёта остаются
    # те же входы, включая исторический выбор точки для стоимости подачи.
    money_after = _estimate(client, passenger)
    for key in ("price", "ride_price", "pickup_fee", "pickup_pending", "dynamic_k", "tariff_id"):
        assert money_after[key] == money_before[key], key
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        assert order.status == occupied
        order.status = S.cancelled
        session.add(order)
        session.commit()
    assert _map(client, passenger) == before  # завершилось бронирование водителя — он снова виден


def test_nearby_map_filters_before_limit(client, user_factory, fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "surge_radius_km", 7.0)
    passenger = user_factory("MapBoundedPassenger")
    busy_passenger = user_factory("MapBoundedBusyPassenger")
    for i in range(9):
        driver = _driver_online(client, user_factory, f"MapBoundedDriver{i}")
        _heartbeat(client, driver, (ORIG[0] + 0.003 * i, ORIG[1]))
        if i < 8:
            with Session(engine) as session:
                session.add(InstantOrder(passenger_id=busy_passenger["id"], from_lat=ORIG[0],
                                         from_lng=ORIG[1], to_lat=DEST[0], to_lng=DEST[1],
                                         status=S.accepted, driver_id=driver["id"]))
                session.commit()
    points = _map(client, passenger)
    assert len(points) == 1  # девятая машина в исходном окне 16, но первая после фильтра
    assert points[0]["lat"] == pytest.approx(ORIG[0] + 0.024, abs=0.00001)
    fake_redis.delete(f"presence:hb:{driver['id']}")
    assert _map(client, passenger) == []  # устаревший heartbeat не заменяет свободную машину
