"""Recovery after the response to a taxi submission is lost."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import instant_service as isv, taxi_attempts
from app.db import engine
from app.models import InstantOrder, TaxiOrderAttempt
from test_instant import _order_body, _driver_online, _heartbeat, ORIG
from test_instant import fake_redis as fake_redis

CREATE = "/instant/orders/attempt/v1"
RESULT = "/instant/orders/result/v1"
CLOSE = "/instant/orders/close-attempt/v1"


@pytest.fixture
def submit(client, user_factory, fake_redis):
    owner = user_factory("AttemptOwner")
    key = str(uuid4())

    def send(path=CREATE, account=owner, **changes):
        body = _order_body() if path == CREATE else {}
        return client.post(path, headers=account["auth"], json={**body, "request_key": key, **changes})
    return owner["id"], key, send


def test_lost_expired_result_does_not_restart_or_clear_wait_queue(client, submit, user_factory, monkeypatch):
    owner, key, send = submit
    assert send(RESULT).json() == {"status": "unknown", "order_id": None}
    passenger = user_factory("WaitOwner")
    first = send(account=passenger).json()
    assert first["status"] == "expired"
    path = f"/instant/orders/{first['id']}"
    assert client.post(path + "/wait", headers=passenger["auth"]).json()["wait_until"]
    monkeypatch.setattr(isv, "estimate", lambda *a, **kw: pytest.fail("repeated estimate"))
    for endpoint in (RESULT, CLOSE, CLOSE):
        result = send(endpoint, passenger)
        assert result.json() == {"status": "committed", "order_id": first["id"]}
        assert result.headers["cache-control"] == "no-store"
    retry = send(account=passenger).json()
    assert retry["id"] == first["id"] and retry["wait_until"]
    assert send(account=passenger, comment="changed").status_code == 409
    assert send(RESULT).json() == {"status": "unknown", "order_id": None}
    assert send(CLOSE).json() == {"status": "closed", "order_id": None}
    assert send().status_code == 409
    with Session(engine) as s:
        assert s.get(TaxiOrderAttempt, (owner, key)).order_id is None
        rows = s.exec(select(InstantOrder).where(InstantOrder.passenger_id == passenger["id"])).all()
        assert len(rows) == 1
        rows[0].wait_until = None
        s.commit()


def test_same_active_order_bound_to_second_key_then_order_removed(client, user_factory, submit):
    owner, key, send = submit
    driver = _driver_online(client, user_factory, "AttemptDriver")
    _heartbeat(client, driver, ORIG)
    order = send().json()
    assert order["status"] == "offered"
    other = str(uuid4())
    assert send(request_key=other).json()["id"] == order["id"]
    assert send(CLOSE, request_key=other).json()["order_id"] == order["id"]
    assert send(RESULT).json()["order_id"] == order["id"]
    with Session(engine) as s:
        s.delete(s.get(InstantOrder, order["id"]))
        s.commit()
    assert send(RESULT).json() == {"status": "closed", "order_id": None}
    assert send().status_code == 409
    assert send(request_key=other).status_code == 409


def test_runtime_sqlite_detaches_deleted_order_and_removes_attempt_with_owner():
    # conftest enables foreign keys itself. Use the application engine outside pytest.
    check = """
from fastapi import HTTPException
from sqlmodel import Session

from app.db import engine, init_db
from app.models import InstantOrder, TaxiOrderAttempt, User
from app.taxi_attempts import replay, result

init_db()
with Session(engine, expire_on_commit=False) as session:
    owner = User(name="Synthetic passenger", phone="+79990005001")
    session.add(owner)
    session.flush()
    order = InstantOrder(passenger_id=owner.id)
    session.add(order)
    session.flush()
    key = "synthetic-attempt"
    session.add(TaxiOrderAttempt(passenger_id=owner.id, request_key=key,
                                 body_hash="same", order_id=order.id))
    session.commit()
    assert result(session, owner.id, key, close=False) == {"status": "committed", "order_id": order.id}
    session.delete(order)
    session.commit()
    assert result(session, owner.id, key, close=False) == {"status": "closed", "order_id": None}
    assert result(session, owner.id, key, close=True) == {"status": "closed", "order_id": None}
    try:
        replay(session, owner.id, key, "same")
    except HTTPException as error:
        assert error.status_code == 409
        assert error.detail["code"] == "taxi_attempt_conflict"
    else:
        raise AssertionError("The deleted order's key became reusable")
    session.delete(owner)
    session.commit()
    session.expire_all()
    assert session.get(TaxiOrderAttempt, (owner.id, key)) is None
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", check], cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "DATABASE_URL": "sqlite://", "ENV": "dev"},
        capture_output=True, text=True, timeout=30,
    )
    assert run.returncode == 0, run.stderr


def test_invalid_key_never_creates_order(submit):
    _, _, send = submit
    for path in (CREATE, CLOSE, RESULT):
        assert send(path, request_key="bad").status_code == 422
    assert send(RESULT).json()["status"] == "unknown"


def test_rollback_of_failed_creation_does_not_publish_an_attempt(submit, monkeypatch):
    owner, key, send = submit
    from sqlalchemy import event

    def fail_insert(mapper, connection, target):
        if target.passenger_id == owner:
            raise RuntimeError("synthetic insert failure")

    event.listen(InstantOrder, "before_insert", fail_insert)
    try:
        with pytest.raises(RuntimeError, match="synthetic insert failure"):
            send()
    finally:
        event.remove(InstantOrder, "before_insert", fail_insert)
    with Session(engine) as session:
        assert session.get(TaxiOrderAttempt, (owner, key)) is None
    assert send(CLOSE).json() == {"status": "closed", "order_id": None}


def test_close_wins_over_delayed_creation(submit, monkeypatch):
    owner, _, send = submit
    ready, release = Event(), Event()
    estimate = isv.estimate

    def delayed(*a, **kw):
        value = estimate(*a, **kw)
        ready.set()
        assert release.wait(15)
        return value

    monkeypatch.setattr(isv, "estimate", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        late = pool.submit(send)
        try:
            assert ready.wait(15)
            assert send(CLOSE).json() == {"status": "closed", "order_id": None}
        finally:
            release.set()
        assert late.result(timeout=15).status_code == 409
    with Session(engine) as s:
        assert s.exec(select(InstantOrder).where(InstantOrder.passenger_id == owner)).first() is None


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires concurrent PostgreSQL transactions")
@pytest.mark.parametrize("second", [CREATE, CLOSE])
def test_concurrent_submission_and_retry_or_close(submit, monkeypatch, second):
    owner, _, send = submit
    both = Barrier(2, timeout=15)
    lock = taxi_attempts.lock_passenger

    def together(session, uid):
        both.wait()
        return lock(session, uid)

    monkeypatch.setattr(taxi_attempts, "lock_passenger", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(send, path) for path in (CREATE, second)]
        first, other = [f.result(timeout=25) for f in futures]
    result = send(RESULT).json()
    with Session(engine) as s:
        ids = s.exec(select(InstantOrder.id).where(InstantOrder.passenger_id == owner)).all()
    if result["status"] == "closed":
        assert second == CLOSE and first.status_code == 409 and ids == []
        assert other.json() == result
    else:
        assert first.status_code == other.status_code == 200
        assert ids == [first.json()["id"]] == [result["order_id"]]
        assert other.json()["id" if second == CREATE else "order_id"] == ids[0]
