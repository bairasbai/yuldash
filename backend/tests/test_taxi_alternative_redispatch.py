"""An accepted cheaper class must actually update dispatch, not just the class list."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import DriverProfile
from test_instant import ORIG, _create_order, _driver_online, _heartbeat
from test_instant import fake_redis as fake_redis


def _offer(client, driver):
    response = client.get("/instant/driver/offer", headers=driver["auth"])
    assert response.status_code == 200, response.text
    return response.json()["offer"]


@pytest.fixture
def scenario(client, user_factory, fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "car_class_min_drivers", 0)
    first = _driver_online(client, user_factory, "Fixture comfort")
    with Session(engine) as setup:
        profile = setup.exec(select(DriverProfile).where(DriverProfile.user_id == first["id"])).one()
        profile.car_classes_available = "economy,comfort"
        setup.commit()
    _heartbeat(client, first, ORIG)
    second = _driver_online(client, user_factory, "Fixture economy")
    passenger = user_factory("Fixture passenger")
    original = _create_order(client, passenger, category="comfort", payment_method="cash")
    url = f"/instant/orders/{original['id']}"
    assert _offer(client, first)["id"] == original["id"]
    assert _offer(client, second) is None
    options = client.get(f"{url}/alternatives", headers=passenger["auth"]).json()["options"]
    economy, = [o for o in options if o["category"] == "standard"]
    assert economy["price"] < original["price_estimate"]
    return first, second, passenger, original, url, economy["price"]


def _agree(client, passenger, url):
    return client.post(f"{url}/alternatives", headers=passenger["auth"], json={"category": "standard"})


def test_opt_in_dispatches_new_offer_at_the_agreed_price(client, scenario):
    first, second, passenger, original, url, price = scenario
    _heartbeat(client, second, (ORIG[0] + 0.013, ORIG[1]))
    changed = _agree(client, passenger, url)
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"price": price, "categories": ["comfort", "standard"]}
    replacement = _offer(client, second)
    assert replacement is not None, "consent cleared the prior offer but did not resume dispatch"
    assert replacement["id"] == original["id"]
    assert replacement["price_estimate"] == price
    assert _offer(client, first) is None
    assert client.post(f"{url}/accept", headers=first["auth"]).status_code in (403, 409)

    # Retrying the passenger request does not replace the fresh card or extend its deadline.
    assert _agree(client, passenger, url).json() == changed.json()
    assert _offer(client, second)["offer_expires_at"] == replacement["offer_expires_at"]
    got = client.post(f"{url}/accept", headers=second["auth"])
    assert got.status_code == 200, got.text
    assert got.json()["driver_id"] == second["id"]
    assert got.json()["price_estimate"] == price
    assert client.post(f"{url}/accept", headers=second["auth"]).status_code == 409


def test_opt_in_with_no_other_driver_ends_search_honestly(client, scenario):
    first, second, passenger, _, url, price = scenario
    changed = _agree(client, passenger, url)
    assert changed.status_code == 200 and changed.json()["price"] == price
    current = client.get(url, headers=passenger["auth"]).json()
    assert current["status"] == "expired"
    assert current["driver_id"] is None
    assert current["price_estimate"] == price
    assert _offer(client, first) is None
    assert _offer(client, second) is None


@pytest.mark.parametrize("candidate_available", (True, False))
def test_cancel_is_not_undone_while_selecting_the_replacement(client, scenario, candidate_available, monkeypatch):
    first, second, passenger, _, url, _ = scenario
    if candidate_available:
        _heartbeat(client, second, (ORIG[0] + 0.013, ORIG[1]))
    selecting, cancelled = Event(), Event()
    candidates = isv.candidates
    notifications = []

    def pause_selection(*args, **kwargs):
        result = candidates(*args, **kwargs)
        selecting.set()
        assert cancelled.wait(10), "cancel did not complete before dispatch"
        return result

    monkeypatch.setattr(isv, "candidates", pause_selection)
    monkeypatch.setattr(isv, "_push_offer", lambda *args: notifications.append("new offer"))
    monkeypatch.setattr(isv, "push_bilingual", lambda *args, **kwargs: notifications.append("no driver"))
    with ThreadPoolExecutor(max_workers=1) as executor:
        agreeing = executor.submit(_agree, client, passenger, url)
        try:
            assert selecting.wait(10), "accepting a cheaper class did not start dispatch"
            response = client.post(f"{url}/cancel", headers=passenger["auth"])
            assert response.status_code == 200 and response.json()["status"] == "cancelled"
        finally:
            cancelled.set()
        assert agreeing.result(timeout=10).status_code == 200
    assert client.get(url, headers=passenger["auth"]).json()["status"] == "cancelled"
    assert _offer(client, first) is None and _offer(client, second) is None
    assert not notifications


@pytest.mark.parametrize("first_to_finish", ("accept", "alternative"))
def test_passenger_opt_in_and_original_driver_accept_cannot_both_succeed(
        client, scenario, first_to_finish, monkeypatch):
    first, second, passenger, original, url, price = scenario
    _heartbeat(client, second, (ORIG[0] + 0.013, ORIG[1]))
    read, other_done = Event(), Event()

    def accept():
        return client.post(f"{url}/accept", headers=first["auth"])

    def alternative():
        return _agree(client, passenger, url)

    # Stop one HTTP request after its route has read the order, before the service locks it.
    name = "add_fallback_category" if first_to_finish == "accept" else "transition"
    original_service = getattr(isv, name)

    def wait_after_read(*args, **kwargs):
        read.set()
        assert other_done.wait(10), "the other request did not complete"
        return original_service(*args, **kwargs)

    monkeypatch.setattr(isv, name, wait_after_read)
    faster, slower = (accept, alternative) if first_to_finish == "accept" else (alternative, accept)
    with ThreadPoolExecutor(max_workers=1) as executor:
        second_request = executor.submit(slower)
        try:
            assert read.wait(10), "request never reached the service"
            assert faster().status_code == 200
        finally:
            other_done.set()
        assert second_request.result(timeout=10).status_code in (403, 409)

    current = client.get(url, headers=passenger["auth"]).json()
    if first_to_finish == "accept":
        assert current["status"] == "accepted"
        assert current["driver_id"] == first["id"]
        assert current["price_estimate"] == original["price_estimate"]
    else:
        assert current["status"] == "offered" and current["driver_id"] is None
        assert _offer(client, second)["price_estimate"] == current["price_estimate"] == price
