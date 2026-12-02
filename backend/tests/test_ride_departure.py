from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.db import engine
from app.config import settings
from app.models import UserRole
from app.routers import rides

from test_flows import _publish


@pytest.fixture(autouse=True)
def enable_v52_departure(monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)


def test_driver_records_actual_departure_once_and_readers_get_only_status(client, user_factory, monkeypatch):
    driver = user_factory("Водитель выезда", role=UserRole.driver)
    passenger = user_factory("Пассажир выезда")
    ride = _publish(client, driver)
    path = f"/rides/{ride['id']}/depart"
    before = client.get(f"/rides/{ride['id']}").json()
    assert before["has_departed"] is False
    assert client.post(path, headers=passenger["auth"]).status_code == 403
    changes = []
    monkeypatch.setattr(rides, "notify_map_changed", lambda: changes.append(True))

    first = client.post(path, headers=driver["auth"])
    assert first.status_code == 200, first.text
    assert first.json()["actual_departed_at"] != before["depart_at"]
    assert client.post(path, headers=driver["auth"]).json() == first.json()
    after = client.get(f"/rides/{ride['id']}").json()
    assert after["has_departed"] is True
    assert after["depart_at"] == before["depart_at"]
    assert "actual_departed_at" not in after
    assert changes == [True]


def test_departure_refused_when_cancelled_before_first_mark(client, user_factory):
    driver = user_factory("Водитель отмены выезда", role=UserRole.driver)
    ride = _publish(client, driver)
    path = f"/rides/{ride['id']}"
    assert client.post(path + "/cancel", headers=driver["auth"]).status_code == 200
    response = client.post(path + "/depart", headers=driver["auth"])
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "ride_departure_closed"


def test_departure_does_not_change_legacy_booking_when_switch_is_off(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", False)
    driver = user_factory("Водитель при выключенной отметке", role=UserRole.driver)
    passenger = user_factory("Пассажир при выключенной отметке")
    ride_id = _publish(client, driver, seats=1)["id"]
    booked = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id})
    assert booked.status_code == 200, booked.text
    response = client.post(f"/rides/{ride_id}/depart", headers=driver["auth"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ride_departure_unavailable"
    after = client.get(f"/rides/{ride_id}").json()
    assert after["has_departed"] is False
    assert after["direct_booking_policy_v52"] is False
    assert after["seats_left"] == 0
    assert client.get(f"/bookings/{booked.json()['id']}/details", headers=passenger["auth"]).json()["status"] == "pending"


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row lock")
def test_concurrent_departure_marks_share_one_timestamp(client, user_factory, monkeypatch):
    driver = user_factory("Водитель повторного выезда", role=UserRole.driver)
    ride = _publish(client, driver)
    changes = []
    monkeypatch.setattr(rides, "notify_map_changed", lambda: changes.append(True))
    gate = Barrier(2)

    def mark():
        gate.wait(timeout=5)
        return client.post(f"/rides/{ride['id']}/depart", headers=driver["auth"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.submit(mark), pool.submit(mark)
        first, second = one.result(timeout=10), two.result(timeout=10)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert changes == [True]
