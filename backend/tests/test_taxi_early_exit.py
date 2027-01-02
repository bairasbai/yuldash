from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app import debt, instant_service, services, taxi_early_exit
from app.db import engine
from app.models import CommissionDebt, InstantOrder, Notification
from app.timeutil import utcnow
from test_taxi_boarding_dispute_api import boarding_trip as boarding_trip


def _command(action, version=0, **scope):
    return {"action": action, "version": version, "boarding_revision": 0, "reassigns": 0, **scope}


def _commission_count(order_id):
    with Session(engine) as session:
        return len(session.exec(select(CommissionDebt.id).where(CommissionDebt.order_id == order_id)).all())


def test_request_is_visible_to_the_two_parties_without_ending_the_ride(client, boarding_trip, monkeypatch):
    order_id, customer, driver, admin, *_ = boarding_trip
    route = f"/instant/orders/{order_id}"
    notifications = []
    monkeypatch.setattr(services, "send_recorded_notification", lambda session, note: notifications.append(note.id))
    assert client.get(route, headers=customer).json()["early_exit"] == {"version": 0, "state": None}
    assert client.post(route + "/early-exit", headers=driver, json=_command("request")).status_code == 404

    for _ in range(2):
        response = client.post(route + "/early-exit", headers=customer, json=_command("request"))
        assert response.status_code == 200
        assert response.json()["early_exit"] == {"version": 1, "state": "pending"}

    current = client.get(route, headers=driver).json()
    assert (current["status"], current["to_text"]) == ("onboard", "Финиш стенда")
    assert current["early_exit"] == {"version": 1, "state": "pending"}
    assert client.get(route + "/receipt", headers=customer).status_code == 409
    assert client.post(route + "/early-exit", headers=customer, json=_command("confirm", 1)).status_code == 404
    assert client.post(route + "/early-exit", headers=admin, json=_command("confirm", 1)).status_code == 404
    assert _commission_count(order_id) == 0
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        assert len(notifications) == 1
        notice = session.get(Notification, notifications[0])
        assert notice is not None
        assert notice.user_id == order.driver_id and notice.ref_id == order.id


def test_route_decline_and_early_exit_decline_leave_the_ride_active(client, boarding_trip, monkeypatch):
    order_id, customer, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}"
    asked = utcnow()
    monkeypatch.setattr(services, "send_recorded_notification", lambda *args: None)
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        order.pending_to_lat, order.pending_to_lng = 53.0, 58.7
        order.pending_to_text = "Предложенный адрес"
        order.pending_asked_at = asked
        session.commit()

    assert client.post(route + "/early-exit", headers=customer, json=_command("request")).status_code == 200
    route_reply = client.post(route + "/destination/decline?boarding_revision=0", headers=driver,
                              json={"asked_at": asked.isoformat(), "reason": "out_of_zone"})
    assert route_reply.status_code == 200 and route_reply.json()["kept_old_destination"]
    assert route_reply.json()["order"]["early_exit"] == {"version": 1, "state": "pending"}
    rejected = client.post(route + "/early-exit", headers=driver, json=_command("decline", 1)).json()
    assert rejected["status"] == "onboard" and rejected["to_text"] == "Финиш стенда"
    assert rejected["early_exit"] == {"version": 2, "state": "declined"}
    assert client.post(route + "/early-exit", headers=customer, json=_command("request")).status_code == 409
    assert client.post(route + "/early-exit", headers=driver, json=_command("confirm", 1)).status_code == 409
    assert client.get(route + "/receipt", headers=customer).status_code == 409
    assert _commission_count(order_id) == 0


def test_withdrawal_and_route_change_reject_late_decisions(client, boarding_trip, monkeypatch):
    order_id, customer, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}/early-exit"
    monkeypatch.setattr(services, "send_recorded_notification", lambda *args: None)
    assert client.post(route, headers=customer, json=_command("request")).status_code == 200
    withdrawn = client.post(route, headers=customer, json=_command("withdraw", 1)).json()
    assert withdrawn["early_exit"] == {"version": 2, "state": "withdrawn"}
    assert client.post(route, headers=driver, json=_command("confirm", 1)).status_code == 409
    assert client.post(route, headers=customer, json=_command("request", 2)).status_code == 200
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        instant_service.apply_waypoints(session, order, [], {"price": 300, "distance_km": 10, "eta_min": 15})
    current = client.get(route.removesuffix("/early-exit"), headers=customer).json()
    assert current["early_exit"] == {"version": 4, "state": "route_changed"}
    assert client.post(route, headers=driver, json=_command("confirm", 3)).status_code == 409
    assert client.post(route, headers=customer, json=_command("request", 2)).status_code == 409
    assert _commission_count(order_id) == 0


def test_confirm_returns_the_existing_early_fare_and_one_commission(client, boarding_trip, monkeypatch):
    order_id, customer, driver, _, boarded_at, _ = boarding_trip
    stopped_at = boarded_at + timedelta(minutes=9)
    monkeypatch.setattr(instant_service, "utcnow", lambda: stopped_at)
    monkeypatch.setattr(taxi_early_exit, "utcnow", lambda: stopped_at)
    monkeypatch.setattr(services, "send_recorded_notification", lambda *args: None)
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        order.driven_km = 3.4
        order.pickup_fee_kop = 6700
        order.promo_discount_kop = 500
        order.stop_started_at = stopped_at - timedelta(minutes=2)
        comparison = InstantOrder(**order.model_dump(exclude={"id"}))
        session.add_all([order, comparison])
        session.commit()
        comparison_id = comparison.id

    route = f"/instant/orders/{order_id}"
    baseline_route = f"/instant/orders/{comparison_id}"
    ordinary = client.post(baseline_route + "/destination/decline?boarding_revision=0", headers=driver,
                           json={"asked_at": "", "reason": "other"})
    assert ordinary.status_code == 200
    assert client.post(route + "/early-exit", headers=customer, json=_command("request")).status_code == 200
    assert client.post(route + "/early-exit", headers=driver, json=_command("confirm", 1, reassigns=1)).status_code == 409

    for _ in range(2):
        response = client.post(route + "/early-exit", headers=driver, json=_command("confirm", 1))
        assert response.status_code == 200
        ended = response.json()
        assert (ended["status"], ended["early_finish_reason"]) == ("done", "passenger_request")
        assert ended["early_exit"] == {"version": 2, "state": "confirmed"}
    baseline = client.get(baseline_route + "/receipt", headers=customer).json()
    for headers in (customer, driver):
        result = client.get(route + "/receipt", headers=headers).json()
        assert result["early_finish_reason"] == "passenger_request"
        for field in ("amount_kop", "price_kop", "ride_price", "pickup_fee_kop", "waiting_fee_kop", "promo_discount_kop"):
            assert result[field] == baseline[field]
    customer_history = client.get("/instant/orders/mine", headers=customer).json()
    driver_history = client.get("/driver/taxi-rides", headers=driver).json()["rides"]
    assert next(row for row in customer_history if row["id"] == order_id)["early_finish_reason"] == "passenger_request"
    assert {row["order_id"]: row["early_finish_reason"] for row in driver_history} == {
        comparison_id: "other", order_id: "passenger_request",
    }
    assert _commission_count(order_id) == 1


def test_failure_rolls_back_confirmation_and_settlement(client, boarding_trip, monkeypatch):
    order_id, customer, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}"
    monkeypatch.setattr(services, "send_recorded_notification", lambda *args: None)
    assert client.post(route + "/early-exit", headers=customer, json=_command("request")).status_code == 200

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic accounting failure")

    with monkeypatch.context() as patch:
        patch.setattr(debt, "accrue_for_order", fail)
        with pytest.raises(RuntimeError, match="synthetic accounting failure"):
            client.post(route + "/early-exit", headers=driver, json=_command("confirm", 1))
    current = client.get(route, headers=customer).json()
    assert current["status"] == "onboard" and current["early_exit"] == {"version": 1, "state": "pending"}
    assert _commission_count(order_id) == 0
    assert client.post(route + "/early-exit", headers=driver, json=_command("confirm", 1)).status_code == 200
    assert _commission_count(order_id) == 1


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Проверка блокировки строки в PostgreSQL")
def test_concurrent_confirmation_has_one_receipt(client, boarding_trip, monkeypatch):
    order_id, customer, driver, *_ = boarding_trip
    route = f"/instant/orders/{order_id}/early-exit"
    monkeypatch.setattr(services, "send_recorded_notification", lambda *args: None)
    assert client.post(route, headers=customer, json=_command("request")).status_code == 200
    start = Barrier(2, timeout=10)

    def send():
        start.wait()
        return client.post(route, headers=driver, json=_command("confirm", 1))

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(send) for _ in range(2)]
        first, second = [request.result(timeout=15) for request in requests]
    assert first.status_code == second.status_code == 200
    assert first.json()["status"] == second.json()["status"] == "done"
    assert first.json()["price_final"] == second.json()["price_final"]
    assert _commission_count(order_id) == 1
