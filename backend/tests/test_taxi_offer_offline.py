"""A stale offer in another client does not put a driver back on the line."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event, update
from sqlmodel import Session

from app.db import engine
from app.models import DriverProfile
from test_instant import _create_order, _driver_online, _heartbeat, ORIG, fake_redis  # noqa: F401
from test_taxi_offer_equipment import _offer


def _go_offline(client, driver):
    response = client.post("/driver/online", headers=driver["auth"], json={"online": False})
    assert response.status_code == 200 and response.json()["online"] is False


def test_offline_driver_cannot_take_unsent_accept_from_an_old_offer(client, user_factory, fake_redis):
    first = _driver_online(client, user_factory, "Fixture first")
    second = _driver_online(client, user_factory, "Fixture second")
    _heartbeat(client, first, ORIG)
    _heartbeat(client, second, (ORIG[0] + 0.013, ORIG[1]))
    passenger = user_factory("Fixture passenger")
    order = _create_order(client, passenger, payment_method="cash")
    url = f"/instant/orders/{order['id']}"
    assert _offer(client, first)["id"] == order["id"]
    assert _offer(client, second) is None

    # One client confirms the line is off; a different still-open card submits later.
    _go_offline(client, first)
    reply = client.post(f"{url}/accept", headers=first["auth"])
    assert reply.status_code == 403
    detail = reply.json()["detail"]
    assert detail["code"] == "taxi_offer_driver_offline"
    assert "не на линии" in detail["ru"] and "линияла түгел" in detail["ba"]
    pending = client.get(url, headers=passenger["auth"]).json()
    assert pending["status"] == "offered" and pending["driver_id"] is None
    assert pending["driver_phone"] == "" and not pending["cancel_fee_kop"]
    assert pending["price_estimate"] == order["price_estimate"]

    assert client.post(f"{url}/decline", headers=first["auth"]).status_code == 200
    assert _offer(client, second)["id"] == order["id"]
    accepted = client.post(f"{url}/accept", headers=second["auth"])
    assert accepted.status_code == 200 and accepted.json()["driver_id"] == second["id"]
    assert accepted.json()["price_estimate"] == order["price_estimate"]


def test_taking_driver_offline_does_not_interrupt_an_already_accepted_taxi(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "Fixture driver")
    _heartbeat(client, driver, ORIG)
    passenger = user_factory("Fixture passenger")
    order = _create_order(client, passenger, payment_method="cash")
    url = f"/instant/orders/{order['id']}"
    assert client.post(f"{url}/accept", headers=driver["auth"]).status_code == 200
    _go_offline(client, driver)
    for command, expected in [("arrived", "arriving"), ("onboard", "onboard"), ("done", "done")]:
        answer = client.post(f"{url}/{command}", headers=driver["auth"])
        assert answer.status_code == 200 and answer.json()["status"] == expected


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="row-lock behavior requires PostgreSQL")
def test_accept_reads_offline_change_after_lock(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "Fixture concurrent driver")
    _heartbeat(client, driver, ORIG)
    passenger = user_factory("Fixture concurrent passenger")
    order = _create_order(client, passenger)
    assert _offer(client, driver)["id"] == order["id"]
    locking_profile = Event()

    def observe_lock(conn, cursor, statement, parameters, context, executemany):
        query = statement.lower()
        if "driverprofile.online" in query and "for update" in query:
            locking_profile.set()

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as setup:
        setup.execute(update(DriverProfile).where(DriverProfile.user_id == driver["id"]).values(online=False))
        event.listen(engine, "before_cursor_execute", observe_lock)
        try:
            result = executor.submit(client.post, f"/instant/orders/{order['id']}/accept", headers=driver["auth"])
            assert locking_profile.wait(10), "accept did not read line state under the profile lock"
            assert not result.done()
            setup.commit()
            response = result.result(timeout=10)
        finally:
            setup.rollback()
            event.remove(engine, "before_cursor_execute", observe_lock)
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "taxi_offer_driver_offline"
