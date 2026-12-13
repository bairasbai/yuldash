"""Changing the class on the line must not turn an old offer into a wrong assignment."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event, update
from sqlmodel import Session, select

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import DriverProfile, InstantOrder
from test_instant import _create_order, _driver_online, _heartbeat, ORIG, fake_redis  # noqa: F401
from test_taxi_offer_equipment import _offer


def _enable_classes(client, driver, *classes):
    r = client.post("/taxi/classes", headers=driver["auth"], json={"car_classes_enabled": list(classes)})
    assert r.status_code == 200
    assert {c["car_class"] for c in r.json()["classes"] if c["enabled"]} == set(classes)


def _go_live_with_comfort(client, user_factory, name, coord):
    driver = _driver_online(client, user_factory, name)
    with Session(engine) as setup:
        p = setup.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        p.car_classes_available = "economy,comfort"
        setup.add(p)
        setup.commit()
    _heartbeat(client, driver, coord)
    return driver


def test_class_disabled_after_offer_blocks_assignment_and_allows_next_driver(client, user_factory, fake_redis):
    first = _go_live_with_comfort(client, user_factory, "Fixture first", ORIG)
    second = _driver_online(client, user_factory, "Fixture second")
    _heartbeat(client, second, (ORIG[0] + 0.013, ORIG[1]))
    passenger = user_factory("Fixture passenger")
    order = _create_order(client, passenger, category="standard", payment_method="cash")
    oid = order["id"]
    url = f"/instant/orders/{oid}"
    assert _offer(client, first)["id"] == oid
    assert _offer(client, second) is None

    _enable_classes(client, first, "comfort")
    r = client.post(f"{url}/accept", headers=first["auth"])
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail["code"] == "taxi_offer_class_changed"
    assert "Пропусти" in detail["ru"] and "үткәреп ебәр" in detail["ba"]
    pending = client.get(url, headers=passenger["auth"]).json()
    assert pending["status"] == "offered" and pending["driver_id"] is None
    assert pending["driver_phone"] == "" and not pending["cancel_fee_kop"]
    assert pending["category"] == "standard"
    assert pending["price_estimate"] == order["price_estimate"]

    assert client.post(f"{url}/decline", headers=first["auth"]).status_code == 200
    assert _offer(client, second)["id"] == oid
    got = client.post(f"{url}/accept", headers=second["auth"])
    assert got.status_code == 200 and got.json()["status"] == "accepted"
    assert got.json()["driver_id"] == second["id"]
    assert got.json()["price_estimate"] == order["price_estimate"]


def test_accept_still_allows_a_class_the_passenger_added(client, user_factory, fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "car_class_min_drivers", 0)
    first = _go_live_with_comfort(client, user_factory, "Fixture comfort", ORIG)
    driver = _driver_online(client, user_factory, "Fixture economy")
    _heartbeat(client, driver, (ORIG[0] + 0.013, ORIG[1]))
    passenger = user_factory("Fixture passenger")
    order = _create_order(client, passenger, category="comfort", payment_method="cash")
    url = f"/instant/orders/{order['id']}"
    assert _offer(client, first)["id"] == order["id"]
    assert _offer(client, driver) is None

    # The passenger, not the driver or dispatcher, opts in to Economy for this order.
    agreed = client.post(f"{url}/alternatives", headers=passenger["auth"], json={"category": "standard"})
    assert agreed.status_code == 200
    assert set(agreed.json()["categories"]) == {"standard", "comfort"}
    with Session(engine) as setup:
        isv.advance_after_no_accept(setup, setup.get(InstantOrder, order["id"]), notify=False)
    resent = _offer(client, driver)
    assert resent["id"] == order["id"]
    got = client.post(f"{url}/accept", headers=driver["auth"])
    assert got.status_code == 200 and got.json()["driver_id"] == driver["id"]
    assert got.json()["price_estimate"] == resent["price_estimate"] == agreed.json()["price"]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="row-lock behavior requires PostgreSQL")
def test_accept_reads_changed_class_after_lock(client, user_factory, fake_redis):
    driver = _go_live_with_comfort(client, user_factory, "Fixture concurrent driver", ORIG)
    passenger = user_factory("Fixture concurrent passenger")
    order = _create_order(client, passenger, category="standard")
    assert _offer(client, driver)["id"] == order["id"]
    locking_profile = Event()

    def observe_lock(conn, cursor, statement, parameters, context, executemany):
        query = statement.lower()
        if "driverprofile.car_classes_enabled" in query and "for update" in query:
            locking_profile.set()

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as setup:
        setup.execute(update(DriverProfile).where(DriverProfile.user_id == driver["id"])
                      .values(car_classes_enabled="comfort"))
        event.listen(engine, "before_cursor_execute", observe_lock)
        try:
            result = executor.submit(client.post, f"/instant/orders/{order['id']}/accept", headers=driver["auth"])
            assert locking_profile.wait(10), "accept did not read enabled classes under the profile lock"
            assert not result.done()
            setup.commit()
            response = result.result(timeout=10)
        finally:
            setup.rollback()
            event.remove(engine, "before_cursor_execute", observe_lock)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "taxi_offer_class_changed"
    assert _offer(client, driver)["id"] == order["id"]
