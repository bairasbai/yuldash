"""A worker-started preorder must survive a later passenger history page."""
from datetime import timedelta

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S
from app.taxi_worker import activate_due_scheduled
from app.timeutil import utcnow

from test_instant import _driver_online, _heartbeat, fake_redis  # noqa: F401 — fixture
from test_instant_scheduled import DEST, ORIG, _schedule


@pytest.mark.usefixtures("fake_redis")
def test_find_old_active_prebooking_before_history_limit(client, user_factory):
    pax = user_factory("OldPrebooking")
    other = user_factory("OtherPrebooking")
    driver = _driver_online(client, user_factory, "PrebookingDriver")
    _heartbeat(client, driver, ORIG)
    now = utcnow()
    response = _schedule(client, pax, now + timedelta(hours=1))
    assert response.status_code == 200, response.text
    oid = response.json()["id"]
    with Session(engine) as s:
        order = s.get(InstantOrder, oid)
        order.scheduled_at = now - timedelta(minutes=1)
        s.add(order)
        for status in (S.done, S.cancelled, S.expired, S.done, S.cancelled):
            s.add(InstantOrder(
                passenger_id=pax["id"], from_lat=ORIG[0], from_lng=ORIG[1],
                to_lat=DEST[0], to_lng=DEST[1], status=status,
                scheduled_at=now - timedelta(hours=2),
                wait_until=(now + timedelta(minutes=5) if status == S.cancelled
                            else now - timedelta(minutes=1) if status == S.expired else None),
            ))
        s.commit()
        assert oid in activate_due_scheduled(s)
    accepted = client.post(f"/instant/orders/{oid}/accept", headers=driver["auth"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"

    url = "/instant/orders/mine?limit=5"
    history = client.get(url, headers=pax["auth"])
    assert history.status_code == 200, history.text
    assert len(history.json()) == 5 and oid not in [o["id"] for o in history.json()]
    active = client.get(url + "&active_only=true", headers=pax["auth"])
    assert active.status_code == 200, active.text
    assert [(o["id"], o["status"]) for o in active.json()] == [(oid, "accepted")]
    assert client.get(url + "&active_only=true", headers=other["auth"]).json() == []

    next_order = _schedule(client, pax, now + timedelta(hours=2))
    assert next_order.status_code == 200, next_order.text
    with Session(engine) as s:
        order = s.get(InstantOrder, oid)
        order.status, order.wait_until = S.expired, now + timedelta(minutes=5)
        s.add(order)
        s.commit()
    queued = client.get(url + "&active_only=true", headers=pax["auth"]).json()
    assert [(o["id"], o["status"]) for o in queued] == [(oid, "expired")]
    assert queued[0]["wait_until"] is not None
