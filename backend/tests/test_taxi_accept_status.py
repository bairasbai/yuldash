"""Interrupted Accept verification is a read, not a dispatch tick or a decision."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import InstantOrder, UserRole
from app.models import InstantOrderStatus as S
from app.routers import instant

PATH = "/instant/driver/accept-status/v1"
DEADLINE = datetime(2026, 11, 28, 13, 0, 21, 654321)


@pytest.fixture
def attempt(user_factory):
    pax = user_factory("Recovery passenger")
    driver = user_factory("Recovery driver", role=UserRole.driver)
    other = user_factory("Recovery other", role=UserRole.driver)
    with Session(engine) as session:
        order = InstantOrder(
            passenger_id=pax["id"],
            current_offer_driver_id=driver["id"],
            status=S.offered,
            offer_expires_at=DEADLINE,
            offered_at=DEADLINE - timedelta(seconds=20),
            search_round=3,
            from_text="Private pickup",
        )
        session.add(order)
        session.commit()
        return order.id, pax, driver, other


def read_status(client, oid, actor, deadline=None):
    r = client.get(PATH, headers=actor["auth"], params={"order_id": oid, "offer_expires_at": DEADLINE.isoformat() if deadline is None else deadline})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def test_repeat_recovery_after_deadline_does_not_trigger_dispatch(client, attempt, monkeypatch):
    oid, _, driver, _ = attempt
    monkeypatch.setattr(instant.isv, "utcnow", lambda: DEADLINE + timedelta(seconds=1))
    attempts = []
    monkeypatch.setattr(instant.isv, "try_offer_next", lambda *_a: attempts.append(1))
    for _ in range(3):
        assert read_status(client, oid, driver) == {"state": "pending"}
    with Session(engine) as session:
        row = session.get(InstantOrder, oid)
        assert (row.status, row.current_offer_driver_id, row.offer_expires_at, row.search_round) == (
            S.offered, driver["id"], DEADLINE, 3,
        )
    assert attempts == []


def test_ordinary_order_read_still_reconciles_expired_offer(client, attempt, monkeypatch):
    oid, pax, _, _ = attempt
    monkeypatch.setattr(instant.isv, "utcnow", lambda: DEADLINE + timedelta(seconds=1))
    advanced = []
    original = instant.isv.try_offer_next

    def observe(session, order, *args, **kwargs):
        advanced.append(order.id)
        return original(session, order, *args, **kwargs)

    monkeypatch.setattr(instant.isv, "try_offer_next", observe)
    assert client.get(f"/instant/orders/{oid}", headers=pax["auth"]).status_code == 200
    assert advanced == [oid]


@pytest.mark.parametrize("phase", [S.accepted, S.arriving, S.onboard, S.done, S.cancelled])
def test_only_assigned_driver_sees_current_or_finished_state(client, attempt, phase):
    oid, pax, driver, other = attempt
    with Session(engine) as session:
        row = session.get(InstantOrder, oid)
        row.status = phase
        row.driver_id = driver["id"]
        row.current_offer_driver_id = None
        row.offer_expires_at = None
        session.commit()
    expected = "assigned" if phase in (S.accepted, S.arriving, S.onboard) else "finished"
    assert read_status(client, oid, driver) == {"state": expected}
    for actor in (pax, other):
        assert read_status(client, oid, actor) == {"state": "unknown"}


def test_replaced_or_missing_and_malformed_are_generic_unknown(client, attempt):
    oid, pax, driver, other = attempt
    iso_utc = DEADLINE.replace(tzinfo=UTC).isoformat()
    assert read_status(client, oid, driver, iso_utc) == {"state": "pending"}
    for actor in (pax, other):
        assert read_status(client, oid, actor) == {"state": "unknown"}
    assert read_status(client, 2**31 - 1, driver) == {"state": "unknown"}
    assert read_status(client, oid, driver, "invalid") == {"state": "unknown"}
    with Session(engine) as session:
        row = session.get(InstantOrder, oid)
        row.offer_expires_at = DEADLINE + timedelta(seconds=20)
        session.commit()
    assert read_status(client, oid, driver) == {"state": "unknown"}
    assert client.get(PATH, params={"order_id": oid, "offer_expires_at": iso_utc}).status_code == 401
