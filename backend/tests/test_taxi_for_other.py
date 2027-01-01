from datetime import timedelta
from hashlib import sha256
import json

from app import taxi_attempts
from app.db import engine
from app.models import User
from app.routers.instant import OrderIn
from app.timeutil import utcnow
from sqlmodel import Session
from test_instant import ORIG, _create_order, _driver_online, _heartbeat, _order_body
from test_instant import fake_redis as fake_redis
from test_instant_scheduled import _body, scheduled_market as scheduled_market


def test_guest_booking_keeps_selected_mode_with_blank_contact(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "Fixture driver")
    _heartbeat(client, driver, ORIG)
    buyer = user_factory("Fixture purchaser")
    buyer_phone = "+70000000000"
    with Session(engine) as session:
        session.get(User, buyer["id"]).phone = buyer_phone
        session.commit()

    order = _create_order(client, buyer, for_other=True, for_name="", for_phone="")

    assert order["for_other"] is True
    details_path = f"/instant/orders/{order['id']}"
    offer = client.get(details_path, headers=driver["auth"]).json()
    assert offer["passenger_name"] == offer["passenger_phone"] == ""
    assert offer["contact_is_customer"] is False
    accepted = client.post(f"{details_path}/accept", headers=driver["auth"])
    assert accepted.status_code == 200
    assert accepted.json()["passenger_name"] == ""
    assert accepted.json()["passenger_phone"] == buyer_phone
    assert accepted.json()["contact_is_customer"] is True


def test_guest_preorder_keeps_selected_mode_and_reuses_its_order(client, user_factory, scheduled_market):
    buyer = user_factory("Fixture purchaser")
    body = _body(utcnow() + timedelta(hours=1), max_price_kop=10_000_000, for_other=True)

    first = client.post("/instant/scheduled/v2", headers=buyer["auth"], json=body)
    second = client.post("/instant/scheduled/v2", headers=buyer["auth"], json=body)

    assert first.status_code == second.status_code == 200
    assert first.json()["for_other"] is second.json()["for_other"] is True
    assert first.json()["id"] == second.json()["id"]


def test_guest_flag_preserves_existing_attempt_digests():
    direct = OrderIn(**_order_body())
    legacy_guest = OrderIn(**_order_body(for_name="Fixture guest"))

    for order in (direct, legacy_guest):
        previous = json.dumps(order.model_dump(mode="json", exclude={"for_other"}),
                              sort_keys=True, separators=(",", ":"))
        assert taxi_attempts.fingerprint(order) == sha256(previous.encode()).hexdigest()
    assert taxi_attempts.fingerprint(legacy_guest.model_copy(update={"for_other": True})) == (
        taxi_attempts.fingerprint(legacy_guest)
    )
    assert taxi_attempts.fingerprint(direct.model_copy(update={"for_other": True})) != (
        taxi_attempts.fingerprint(direct)
    )
