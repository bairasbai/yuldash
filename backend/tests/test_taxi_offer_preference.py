"""The passenger's explicitly selected driver filter applies at assignment too."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event, update
from sqlmodel import Session

from app.db import engine
from app.models import DriverProfile
from test_instant import _create_order, _heartbeat, ORIG, fake_redis  # noqa: F401
from test_taxi_offer_equipment import _offer
from test_taxi_women_only import _driver


def _confirmation_change(session, driver):
    session.execute(update(DriverProfile).where(DriverProfile.user_id == driver["id"])
                    .values(gender_verified=False))


@pytest.mark.parametrize("filtered", [True, False])
def test_current_confirmed_preference_used_when_assigning(client, user_factory, fake_redis, filtered):
    first = _driver(user_factory, "female", "Fixture first")
    second = _driver(user_factory, "female", "Fixture second")
    passenger = user_factory("Fixture passenger")
    _heartbeat(client, first, ORIG)
    _heartbeat(client, second, (ORIG[0] + 0.013, ORIG[1]))
    order = _create_order(client, passenger, women_only=filtered, payment_method="cash")
    oid = order["id"]
    url = f"/instant/orders/{oid}"
    assert _offer(client, first)["id"] == oid
    with Session(engine) as fixture:
        _confirmation_change(fixture, first)
        fixture.commit()

    r = client.post(f"{url}/accept", headers=first["auth"])
    if not filtered:
        assert r.status_code == 200 and r.json()["driver_id"] == first["id"]
        return

    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail["code"] == "taxi_offer_preference_changed"
    assert "Пропусти" in detail["ru"] and "үткәреп ебәр" in detail["ba"]
    pending = client.get(url, headers=passenger["auth"]).json()
    assert pending["status"] == "offered" and pending["driver_id"] is None
    assert pending["women_only"] is True
    assert pending["driver_phone"] == "" and not pending["cancel_fee_kop"]
    assert pending["price_estimate"] == order["price_estimate"]
    assert client.post(f"{url}/decline", headers=first["auth"]).status_code == 200
    assert _offer(client, second)["id"] == oid
    accepted = client.post(f"{url}/accept", headers=second["auth"])
    assert accepted.status_code == 200 and accepted.json()["driver_id"] == second["id"]
    assert accepted.json()["women_only"] is True
    assert accepted.json()["price_estimate"] == order["price_estimate"]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="row-lock behavior requires PostgreSQL")
def test_accept_waits_for_current_confirmation_under_profile_lock(client, user_factory, fake_redis):
    driver = _driver(user_factory, "female", "Fixture concurrent driver")
    passenger = user_factory("Fixture concurrent passenger")
    _heartbeat(client, driver, ORIG)
    order = _create_order(client, passenger, women_only=True)
    assert _offer(client, driver)["id"] == order["id"]
    locking_profile = Event()

    def observe_lock(conn, cursor, statement, parameters, context, executemany):
        query = statement.lower()
        if "driverprofile.gender_verified" in query and "for update" in query:
            locking_profile.set()

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as fixture:
        _confirmation_change(fixture, driver)
        event.listen(engine, "before_cursor_execute", observe_lock)
        try:
            result = executor.submit(client.post, f"/instant/orders/{order['id']}/accept", headers=driver["auth"])
            assert locking_profile.wait(10), "accept did not read verification under the profile lock"
            assert not result.done()
            fixture.commit()
            response = result.result(timeout=10)
        finally:
            fixture.rollback()
            event.remove(engine, "before_cursor_execute", observe_lock)
    assert response.status_code == 403 and response.json()["detail"]["code"] == "taxi_offer_preference_changed"
