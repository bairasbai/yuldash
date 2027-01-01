from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app import debt, instant_service, services, taxi_breakdown
from app.db import engine
from app.models import CommissionDebt, DriverProfile, InstantOrder, InstantOrderStatus as S, Notification
from app.timeutil import utcnow
from test_instant import ORIG, _create_order
from test_instant import fake_redis  # noqa: F401
from test_pickup_fee import _driver_at, _estimate, _north_of
from test_taxi_boarding_dispute_api import boarding_trip  # noqa: F401


def _command(**extra):
    return {"boarding_revision": 0, "reassigns": 0, **extra}


def _counts(order_id):
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        debts = session.exec(select(CommissionDebt.id).where(CommissionDebt.order_id == order_id)).all()
        notices = session.exec(select(Notification).where(
            Notification.user_id == order.passenger_id, Notification.ref_kind == "instant",
            Notification.ref_id == order_id,
        )).all()
        order_ids = session.exec(select(InstantOrder.id).where(InstantOrder.passenger_id == order.passenger_id)).all()
    return len(debts), notices, order_ids


def test_breakdown_closes_trip_with_pending_destination_once(client, boarding_trip, monkeypatch):
    order_id, passenger, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}"
    pushed = []
    monkeypatch.setattr(services, "send_recorded_notification", lambda session, note: pushed.append(note.id))
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        order.pending_to_lat, order.pending_to_lng = 53.0, 58.7
        order.pending_to_text = "Предложенный адрес"
        order.pending_asked_at = utcnow()
        session.add(order)
        session.commit()
    stop = {"lat": 52.7, "lng": 58.5, "shared": True,
            "measured_at": utcnow().replace(tzinfo=timezone.utc).isoformat()}

    response = client.post(route + "/breakdown", json=_command(stop=stop), headers=driver)
    assert response.status_code == 200
    result = response.json()
    assert (result["status"], result["early_finish_reason"]) == ("done", "breakdown")
    assert result["to_text"] == "Финиш стенда"
    assert result["pending_destination"] is None
    assert result["breakdown_stop"] is None
    owner = client.get(route, headers=passenger).json()
    assert owner["breakdown_stop"] == {"lat": 52.7, "lng": 58.5}
    receipt = client.get(route + "/receipt", headers=passenger).json()
    assert receipt["early_finish_reason"] == "breakdown"
    assert receipt["amount_kop"] == owner["passenger_price_kop"]

    repeated = client.post(route + "/breakdown", json=_command(), headers=driver)
    assert repeated.status_code == 200
    assert repeated.json()["price_final"] == result["price_final"]
    assert client.get(route + "/receipt", headers=passenger).json()["done_at"] == receipt["done_at"]
    debts, notices, order_ids = _counts(order_id)
    assert debts == 1 and len(notices) == 1
    assert pushed == [notices[0].id]
    assert notices[0].title_ru == "Машина сломалась в пути"
    assert order_ids == [order_id]


@pytest.mark.parametrize(("shared", "age_seconds"), [(None, 0), (False, 0), (True, 120)])
def test_breakdown_finishes_without_a_shareable_stop(client, boarding_trip, monkeypatch, shared, age_seconds):
    order_id, passenger, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}"
    assert client.post(route + "/breakdown", json=_command(), headers=passenger).status_code == 404
    assert client.post(route + "/breakdown", json=_command(reassigns=1), headers=driver).status_code == 409
    stopped_at = utcnow() + timedelta(minutes=3)
    monkeypatch.setattr(taxi_breakdown, "utcnow", lambda: stopped_at)
    stop = None
    if shared is not None:
        measured = (stopped_at - timedelta(seconds=age_seconds)).replace(tzinfo=timezone.utc)
        stop = {"lat": 52.7, "lng": 58.5, "shared": shared, "measured_at": measured.isoformat()}
    response = client.post(route + "/breakdown", json=_command(stop=stop), headers=driver)
    assert response.status_code == 200
    owner = client.get(route, headers=passenger).json()
    assert owner["status"] == "done"
    assert owner["breakdown_stop"] is None
    assert owner["passenger_price_kop"] > 0


def test_broken_car_leaves_matching_until_driver_explicitly_returns(client, boarding_trip, fake_redis, user_factory):
    order_id, passenger, driver, *_ = boarding_trip
    ride = f"/instant/orders/{order_id}/breakdown"
    with Session(engine) as session:
        driver_id = session.get(InstantOrder, order_id).driver_id

    def set_line(online):
        reply = client.post("/driver/online", json={"online": online}, headers=driver)
        assert reply.status_code == 200
        assert reply.json()["online"] is online

    def ping():
        return client.post("/instant/presence", json={"lat": ORIG[0], "lng": ORIG[1]}, headers=driver)

    def nearby():
        return client.get("/instant/nearby-drivers", params={"lat": ORIG[0], "lng": ORIG[1]}, headers=passenger).json()["drivers"]

    set_line(True)
    assert ping().status_code == 200
    assert instant_service.presence_alive(fake_redis, driver_id)
    assert client.post(ride, json=_command(), headers=driver).status_code == 200
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver_id)).one()
        assert not profile.online
    assert not instant_service.presence_alive(fake_redis, driver_id)
    assert ping().status_code == 409
    owner = {"auth": passenger}
    pricing_fields = ("pickup_eta_min", "pickup_pending", "pickup_fee", "pickup_km", "price", "surge_k")
    without_cars = _estimate(client, owner)

    # A heartbeat already in flight can update Redis after completion. It cannot make an offline car visible.
    assert instant_service.presence_heartbeat(driver_id, *ORIG)
    assert nearby() == []
    with_stale_signal = _estimate(client, owner)
    assert {key: with_stale_signal.get(key) for key in pricing_fields} == {
        key: without_cars.get(key) for key in pricing_fields
    }
    replacement = _create_order(client, owner)
    with Session(engine) as session:
        next_order = session.get(InstantOrder, replacement["id"])
        assert next_order.driver_id is None
        assert instant_service.eligible(session, [driver_id], next_order) == []
        assert instant_service.nearby_pickup_eta_by_category(session, *ORIG) == {}

    instant_service.presence_offline(driver_id)
    _driver_at(client, user_factory, _north_of(ORIG, 8))
    farther_car = _estimate(client, owner)
    assert farther_car["pickup_eta_min"] > 1
    assert instant_service.presence_heartbeat(driver_id, *ORIG)
    with_stale_signal = _estimate(client, owner)
    assert {key: with_stale_signal.get(key) for key in pricing_fields} == {
        key: farther_car.get(key) for key in pricing_fields
    }

    set_line(True)
    assert ping().status_code == 200
    assert client.post(ride, json=_command(), headers=driver).status_code == 200
    assert nearby()
    assert instant_service.presence_alive(fake_redis, driver_id)


def test_breakdown_uses_the_same_fare_and_debt_as_an_ordinary_early_finish(client, boarding_trip, monkeypatch):
    order_id, passenger, driver, _, boarded_at, _ = boarding_trip
    stopped_at = boarded_at + timedelta(minutes=9)
    monkeypatch.setattr(instant_service, "utcnow", lambda: stopped_at)
    monkeypatch.setattr(taxi_breakdown, "utcnow", lambda: stopped_at)
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        order.driven_km = 3.4
        order.pickup_fee_kop = 6700
        order.promo_discount_kop = 500
        order.stop_started_at = stopped_at - timedelta(minutes=2)
        other = InstantOrder(**order.model_dump(exclude={"id"}))
        session.add_all((order, other))
        session.commit()
        comparison_id = other.id

    early_route = f"/instant/orders/{comparison_id}"
    breakdown_route = f"/instant/orders/{order_id}"
    ordinary = client.post(early_route + "/destination/decline?boarding_revision=0",
                           json={"asked_at": "", "reason": "other"}, headers=driver)
    breakdown = client.post(breakdown_route + "/breakdown", json=_command(), headers=driver)
    assert ordinary.status_code == breakdown.status_code == 200
    expected, actual = [client.get(route + "/receipt", headers=passenger).json()
                        for route in (early_route, breakdown_route)]
    assert actual["pickup_fee_kop"] == 6700
    assert actual["promo_discount_kop"] == 500
    assert actual["waiting_fee_kop"] > 0
    for field in ("amount_kop", "price_kop", "ride_price", "pickup_fee_kop", "waiting_fee_kop", "promo_discount_kop"):
        assert actual[field] == expected[field]
    with Session(engine) as session:
        charged = {charge.order_id: charge.amount_kop for charge in session.exec(select(CommissionDebt).where(
            CommissionDebt.order_id.in_((order_id, comparison_id)),
        )).all()}
    assert charged[order_id] == charged[comparison_id] > 0


@pytest.mark.parametrize(("module", "function"), [(debt, "accrue_for_order"), (services, "stage_notification")])
def test_breakdown_rolls_back_if_a_required_record_fails(client, boarding_trip, monkeypatch, module, function):
    order_id, _, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}/breakdown"

    def fail_record(*args, **kwargs):
        raise RuntimeError("synthetic accounting failure")

    with monkeypatch.context() as patch:
        patch.setattr(module, function, fail_record)
        with pytest.raises(RuntimeError, match="synthetic accounting failure"):
            client.post(route, json=_command(), headers=driver)
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        assert order.status == S.onboard and not order.early_finish_reason
    assert _counts(order_id) == (0, [], [order_id])
    assert client.post(route, json=_command(), headers=driver).status_code == 200


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Проверка блокировки строки в PostgreSQL")
def test_concurrent_breakdown_commands_share_one_settlement(client, boarding_trip):
    order_id, _, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}/breakdown"
    start = Barrier(2, timeout=10)

    def submit():
        start.wait()
        return client.post(route, json=_command(), headers=driver)

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(submit) for _ in range(2)]
        first, second = [request.result(timeout=15) for request in requests]
    assert first.status_code == second.status_code == 200
    assert (first.json()["status"], first.json()["early_finish_reason"]) == ("done", "breakdown")
    assert first.json()["price_final"] == second.json()["price_final"]
    debts, notices, order_ids = _counts(order_id)
    assert debts == 1 and len(notices) == 1 and order_ids == [order_id]
