"""An accepted cheaper class must actually update dispatch, not just the class list."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlmodel import Session, select, update

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import DriverProfile, InstantOrder, InstantOrderStatus
from app.routers import instant as instant_router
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
    yield first, second, passenger, original, url, economy["price"]
    # Не оставляем синтетический спрос у точки ORIG для соседних проверок.
    with Session(engine) as cleanup:
        cleanup.get(InstantOrder, original["id"]).status = InstantOrderStatus.cancelled
        cleanup.commit()


def _agree(client, passenger, url):
    return client.post(f"{url}/alternatives", headers=passenger["auth"], json={"category": "standard"})


@pytest.mark.parametrize("found", [True, False])
def test_stale_candidate_result_cannot_replace_a_new_search(client, scenario, monkeypatch, found):
    _, second, passenger, original, url, _ = scenario
    pushes = []

    def advance_round(redis, session, order, exclude):
        # Имитируем новую версию в БД, сохраняя прежний снимок у подбора.
        session.execute(
            update(InstantOrder).where(InstantOrder.id == order.id)
            .values(search_round=order.search_round + 1)
            .execution_options(synchronize_session=False)
        )
        return [second["id"]] if found else []

    monkeypatch.setattr(isv, "candidates", advance_round)
    monkeypatch.setattr(isv, "_push_offer", lambda *args: pushes.append("offer"))
    monkeypatch.setattr(isv, "push_bilingual", lambda *args, **kwargs: pushes.append("expired"))
    assert _agree(client, passenger, url).status_code == 200
    with Session(engine) as session:
        row = session.get(InstantOrder, original["id"])
        assert row.status == InstantOrderStatus.searching
        assert row.current_offer_driver_id is None
    assert pushes == []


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

    # accept блокирует строку уже в роутере, до вызова transition.
    # Приостанавливаем проигравшего до блокировки, чтобы не ждать его же транзакцию.
    owner, name = ((isv, "add_fallback_category") if first_to_finish == "accept"
                   else (instant_router, "select"))
    original_service = getattr(owner, name)

    def wait_before_lock(*args, **kwargs):
        if read.is_set() or (owner is instant_router and args[0] is not InstantOrder):
            return original_service(*args, **kwargs)
        read.set()
        assert other_done.wait(10), "the other request did not complete"
        return original_service(*args, **kwargs)

    monkeypatch.setattr(owner, name, wait_before_lock)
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
