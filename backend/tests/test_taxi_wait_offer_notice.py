"""Passenger assignment push must mean the driver has actually accepted."""

from datetime import timedelta

import pytest
import test_instant
import test_taxi_worker
from sqlmodel import Session, select

from app import instant_service as isv
from app import taxi_worker
from app.db import engine
from app.models import InstantOrder, Notification
from app.models import InstantOrderStatus as S
from app.timeutil import utcnow

fake_redis = test_instant.fake_redis


@pytest.mark.parametrize("answer", ["accept", "skip", "timeout"])
def test_waiting_passenger_is_not_notified_until_driver_accepts(client, user_factory, fake_redis, monkeypatch, answer):
    pickup = (54.4836, 56.5057)
    rider = user_factory("WaitingRider")
    oid = test_taxi_worker._order(
        rider["id"], status=S.expired, searching_at=utcnow() - timedelta(minutes=15),
        from_lat=pickup[0], from_lng=pickup[1], to_lat=pickup[0] + 0.015, to_lng=pickup[1],
    )
    url = f"/instant/orders/{oid}"
    wait = client.post(f"{url}/wait", headers=rider["auth"])
    assert wait.status_code == 200
    driver = test_instant._driver_online(client, user_factory, "WaitingDriver")
    test_instant._heartbeat(client, driver, pickup)

    events = []

    def capture(_db, user_id, title_ru, title_ba, body_ru, body_ba, *, data=None, **_kwargs):
        if user_id != rider["id"] or (data or {}).get("order_id") != str(oid):
            return
        if data.get("status") == "accepted":
            with Session(engine) as reader:
                assigned = reader.get(InstantOrder, oid)
                assert (assigned.status, assigned.driver_id) == (S.accepted, driver["id"])
        events.append((data["status"], title_ru, title_ba))

    monkeypatch.setattr(isv, "push_bilingual", capture)
    with Session(engine) as worker:
        assert oid in taxi_worker.retry_waiting_orders(worker)
    with Session(engine) as reader:
        row = reader.get(InstantOrder, oid)
        assert (row.status, row.current_offer_driver_id, row.driver_id) == (S.offered, driver["id"], None)
        expires = row.offer_expires_at
        notices = reader.exec(select(Notification).where(
            Notification.user_id == rider["id"], Notification.ref_kind == "instant", Notification.ref_id == oid,
        )).all()
        assert not notices, [n.title_ru for n in notices]
    assert events == []

    if answer == "timeout":
        monkeypatch.setattr(isv, "utcnow", lambda: expires + timedelta(seconds=1))
        assert client.get(url, headers=rider["auth"]).json()["status"] == "expired"
    else:
        shown = client.get("/instant/driver/offer", headers=driver["auth"]).json()["offer"]
        assert shown["id"] == oid
        terms = {"offer_expires_at": shown["offer_expires_at"], "offer_revision": shown["accept_offer_revision"]}
        action = "accept/v2" if answer == "accept" else "decline/v2"
        assert client.post(f"{url}/{action}", headers=driver["auth"], json=terms).status_code == 200

    confirmed = [event for event in events if event[0] == "accepted"]
    assert confirmed == (
        [("accepted", "Водитель найден 🚗", "Водитель табылды 🚗")] if answer == "accept" else []
    )
