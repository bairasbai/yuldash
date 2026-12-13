"""The ordinary accept action must honor equipment requirements at that moment."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event, update
from sqlmodel import Session

from app.db import engine
from app.models import DriverProfile
from test_instant import _create_order, _driver_online, _heartbeat, ORIG, fake_redis  # noqa: F401


def _equipment(client, driver, *options):
    result = client.post("/taxi/classes", headers=driver["auth"], json={"car_options": list(options)})
    assert result.status_code == 200
    assert set(result.json()["options"]) == set(options)


def _offer(client, driver):
    r = client.get("/instant/driver/offer", headers=driver["auth"])
    assert r.status_code == 200
    return r.json()["offer"]


def test_changed_equipment_blocks_accept_and_allows_next_suitable_driver(client, user_factory, fake_redis):
    first = _driver_online(client, user_factory, "Fixture first")
    second = _driver_online(client, user_factory, "Fixture second")
    passenger = user_factory("Fixture passenger")
    for driver in (first, second):
        _equipment(client, driver, "seat_1_4")
    _heartbeat(client, first, ORIG)
    _heartbeat(client, second, (ORIG[0] + 0.013, ORIG[1]))
    order = _create_order(client, passenger, options=["seat_1_4"], payment_method="cash")
    oid = order["id"]
    base = f"/instant/orders/{oid}"
    assert _offer(client, first)["id"] == oid
    assert _offer(client, second) is None

    # Valid settings change after matching, before the ordinary Accept action.
    _equipment(client, first)
    reply = client.post(f"{base}/accept", headers=first["auth"])
    assert reply.status_code == 403
    detail = reply.json()["detail"]
    assert detail["code"] == "taxi_offer_options_changed"
    assert "Пропусти" in detail["ru"] and "үткәреп ебәр" in detail["ba"]

    pending = client.get(base, headers=passenger["auth"]).json()
    assert pending["status"] == "offered" and pending["driver_id"] is None
    assert pending["driver_phone"] == ""
    assert not pending["cancel_fee_kop"]
    assert pending["price_estimate"] == order["price_estimate"]

    # Existing Skip/expiry still works; the server doesn't downgrade the requirements.
    assert client.post(f"{base}/decline", headers=first["auth"]).status_code == 200
    assert _offer(client, second)["id"] == oid
    got = client.post(f"{base}/accept", headers=second["auth"])
    assert got.status_code == 200 and got.json()["status"] == "accepted"
    assert got.json()["driver_id"] == second["id"]
    assert got.json()["options_fee_kop"] == order["options_fee_kop"]
    assert got.json()["price_estimate"] == order["price_estimate"]


def test_ordinary_accept_does_not_require_equipment_for_an_empty_options_list(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "Fixture no equipment")
    passenger = user_factory("Fixture passenger no options")
    _equipment(client, driver)
    _heartbeat(client, driver, ORIG)
    order = _create_order(client, passenger)
    got = client.post(f"/instant/orders/{order['id']}/accept", headers=driver["auth"])
    assert got.status_code == 200 and got.json()["status"] == "accepted"

@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="row-lock behavior requires PostgreSQL")
def test_accept_reads_equipment_change_after_its_profile_lock(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "Fixture concurrent driver")
    passenger = user_factory("Fixture concurrent passenger")
    _equipment(client, driver, "seat_1_4")
    _heartbeat(client, driver, ORIG)
    order = _create_order(client, passenger, options=["seat_1_4"])
    assert _offer(client, driver)["id"] == order["id"]
    ready = Event()

    def observe_lock(conn, cursor, statement, parameters, context, executemany):
        query = statement.lower()
        if "select driverprofile.car_options" in query and "for update" in query:
            ready.set()

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as setup:
        # Represent the uncommitted equipment update from the other legitimate session.
        setup.execute(update(DriverProfile).where(DriverProfile.user_id == driver["id"]).values(car_options=""))
        event.listen(engine, "before_cursor_execute", observe_lock)
        try:
            result = executor.submit(client.post, f"/instant/orders/{order['id']}/accept", headers=driver["auth"])
            assert ready.wait(10), "accept did not check the current profile under a row lock"
            assert not result.done()
            setup.commit()
            response = result.result(timeout=10)
        finally:
            setup.rollback()
            event.remove(engine, "before_cursor_execute", observe_lock)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "taxi_offer_options_changed"
    assert _offer(client, driver)["id"] == order["id"]
