"""При принятии предложения ещё действуют условия, согласованные пассажиром."""
import pytest
from sqlmodel import Session, select

from app.db import engine
from app.models import DriverProfile, InstantOrder, InstantOrderStatus, User
from test_instant import _create_order, _offered_order, fake_redis as fake_redis


@pytest.mark.parametrize("reason", ["class", "disabled", "chair", "confirmation", "removed", "offline"])
def test_mismatched_offer_is_hidden_and_cannot_be_accepted(client, user_factory, fake_redis, reason):
    d, passenger, offered = _offered_order(client, user_factory, fake_redis)
    path = f"/instant/orders/{offered['id']}"
    with Session(engine) as s:
        order = s.get(InstantOrder, offered["id"])
        profile = s.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"])).one()
        if reason == "removed":
            s.delete(profile)
        elif reason == "offline":
            profile.online = False
        elif reason == "class":
            order.category = "minivan"
            profile.car_classes_available = "economy"
        elif reason == "disabled":
            order.category = "comfort"
            profile.car_classes_available = "economy,comfort"
            profile.car_classes_enabled = "economy"
        elif reason == "chair":
            order.options = "seat_1_4"
            profile.car_options = "pets"
        else:
            order.women_only = True
            s.get(User, d["id"]).gender = "female"
            profile.gender_verified = False
        s.commit()

    assert client.get("/instant/driver/offer", headers=d["auth"]).json()["offer"] is None
    assert client.get(path, headers=d["auth"]).status_code == 403
    assert client.get(path, headers=passenger["auth"]).status_code == 200
    rejection = client.post(path + "/accept", headers=d["auth"])
    if reason in ("removed", "offline"):
        assert rejection.status_code == 403 and "taxi_offer_driver_offline" in rejection.text
    else:
        assert rejection.status_code == 409
    with Session(engine) as s:
        order = s.get(InstantOrder, offered["id"])
        assert order.status == InstantOrderStatus.offered
        assert order.driver_id is None and order.accepted_at is None
    assert client.post(path + "/decline", headers=d["auth"]).status_code == 200


def test_newer_incompatible_offer_does_not_hide_older_one(client, user_factory, fake_redis):
    d, _, older = _offered_order(client, user_factory, fake_redis)
    newer = _create_order(client, user_factory("OtherPassenger"))
    with Session(engine) as s:
        order = s.get(InstantOrder, newer["id"])
        # Воспроизводим результат двух параллельных подборов при последовательном создании.
        first = s.get(InstantOrder, older["id"])
        assert order.id > first.id
        order.status = InstantOrderStatus.offered
        order.current_offer_driver_id = d["id"]
        order.offered_at = first.offered_at
        order.offer_expires_at = first.offer_expires_at
        s.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"])).one().car_options = ""
        order.options = "seat_1_4"
        s.commit()
    assert client.get("/instant/driver/offer", headers=d["auth"]).json()["offer"]["id"] == older["id"]


def test_assigned_trip_can_finish_offline(client, user_factory, fake_redis):
    d, _, offered = _offered_order(client, user_factory, fake_redis)
    path = f"/instant/orders/{offered['id']}"
    assert client.post(path + "/accept", headers=d["auth"]).status_code == 200
    with Session(engine) as s:
        s.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"])).one().online = False
        s.commit()
    assert client.get(path, headers=d["auth"]).status_code == 200
    for action, status in (("arrived", "arriving"), ("onboard", "onboard"), ("done", "done")):
        assert client.post(f"{path}/{action}", headers=d["auth"]).json()["status"] == status


def test_explicit_alternative_class_remains_acceptable(client, user_factory, fake_redis):
    d, _, offered = _offered_order(client, user_factory, fake_redis)
    with Session(engine) as s:
        order = s.get(InstantOrder, offered["id"])
        order.category = "comfort"
        order.fallback_categories = "economy"
        s.commit()
    assert client.get("/instant/driver/offer", headers=d["auth"]).json()["offer"]["id"] == offered["id"]
    path = f"/instant/orders/{offered['id']}"
    assert client.get(path, headers=d["auth"]).status_code == 200
    accepted = client.post(path + "/accept", headers=d["auth"])
    assert accepted.status_code == 200 and accepted.json()["driver_id"] == d["id"]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_accept_waits_for_actual_vehicle_before_assignment(client, user_factory, fake_redis):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import text
    d, _, offered = _offered_order(client, user_factory, fake_redis)
    with Session(engine) as s:
        s.get(InstantOrder, offered["id"]).category = "comfort"
        p = s.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"])).one()
        p.car_classes_available = "economy,comfort"
        s.commit()

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as locker:
        p = locker.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"]).with_for_update()).one()
        url = f"/instant/orders/{offered['id']}/accept"
        accepting = pool.submit(client.post, url, headers=d["auth"])
        deadline = time.monotonic() + 10
        connection = locker.connection()
        waiting_on_lock = text(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
        )
        while True:
            # В транзакции старый снимок может не содержать только что открытое соединение accept.
            connection.execute(text("SELECT pg_stat_clear_snapshot()"))
            if connection.execute(waiting_on_lock).scalar_one():
                break
            assert not accepting.done() and time.monotonic() < deadline
            time.sleep(0.02)
        p.car_classes_available = "economy"
        locker.commit()
        assert accepting.result(timeout=10).status_code == 409
    with Session(engine) as s:
        assert s.get(InstantOrder, offered["id"]).driver_id is None
