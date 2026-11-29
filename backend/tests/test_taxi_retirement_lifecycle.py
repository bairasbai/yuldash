"""Recovery gates on the exact v2 outcome, not token freshness or request arrival order."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
import test_instant
import test_taxi_accept_v2
from sqlalchemy import event, literal
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session
from test_taxi_offer_retirement import _retire

from app import instant_service as isv
from app import security
from app.config import settings
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S
from app.taxi_accept_attempt import (
    Outcome,
    offer_attempt,
    offer_proof,
    read,
    retire_expired,
    stage,
)
from app.timeutil import utcnow

fake_redis = test_instant.fake_redis
offered = test_taxi_accept_v2.offered


@pytest.mark.parametrize(
    ("hours", "evidence", "expected"),
    [(13, None, "retired"), (25, None, "obsolete"), (25, Outcome.committed, "committed")],
)
def test_reopen_same_login_after_expired_access(client, offered, monkeypatch, hours, evidence, expected):
    driver, _, oid, body, _ = offered
    then = utcnow() - timedelta(hours=hours)
    secret = settings.jwt_secret.encode()
    body = {**body, "offer_expires_at": (then + timedelta(seconds=20)).isoformat()}
    key = offer_attempt(secret, driver["id"], oid, body["offer_expires_at"], body["offer_revision"])
    with monkeypatch.context() as patch, Session(engine) as session:
        patch.setattr(security, "utcnow", lambda: then)
        patch.setattr(settings, "access_expire_min", 12 * 60)
        patch.setattr(settings, "refresh_expire_days", 90)
        tokens = security.issue_tokens(session, driver["id"])
    if evidence is not None:
        with Session(engine) as session:
            assert stage(session, key, secret, evidence)
            session.commit()
    old = {"Authorization": "Bearer " + tokens["access_token"]}
    assert test_taxi_accept_v2._outcome(client, old, oid, body).status_code == 401
    response = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 200, response.text
    renewed = response.json()
    assert renewed["session_id"] == tokens["session_id"]
    auth = {"Authorization": "Bearer " + renewed["access_token"]}
    proof = offer_proof(key, secret)
    assert _retire(client, oid, auth, body, proof, version="v3") == {"state": expected}
    assert _retire(client, oid, auth, body, proof) == {
        "state": "unknown" if expected == "obsolete" else expected,
    }


@pytest.mark.parametrize("assignment_commits", [True, False])
def test_retirement_waits_for_overlapping_assignment(offered, monkeypatch, assignment_commits):
    driver, _, oid, _, _ = offered
    secret = settings.jwt_secret.encode()
    deadline = utcnow() - timedelta(minutes=1)
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.offer_expires_at = deadline
        session.commit()
        snapshot = isv.capture_offer_for_accept(order)
    key = offer_attempt(secret, driver["id"], oid, deadline.isoformat(), isv.accept_offer_revision(snapshot))
    # Controlled clock at the actual UPDATE: assignment reached that statement before expiry.
    # The later retirement performs its normal fresh database-time check.
    monkeypatch.setattr(isv, "utcnow", lambda: deadline - timedelta(seconds=1))
    monkeypatch.setattr(isv, "_accept_write_clock", lambda _: literal(deadline - timedelta(seconds=1)))
    monkeypatch.setattr(isv, "_notify_transition", lambda *_: None)
    retirement_entered = Event()
    statements = []

    def retirement_worker():
        with Session(engine) as session:
            conn = session.connection()

            @event.listens_for(conn, "before_cursor_execute")
            def observe(_conn, _cur, sql, _args, _context, _many):
                if ("INSERT INTO taxiacceptattempt" in sql
                        or ("FROM instantorder" in sql and "FOR UPDATE" in sql)):
                    statements.append(sql)
                    retirement_entered.set()

            try:
                result = retire_expired(session, key, secret, offer_proof(key, secret))
                session.commit()
                return result
            finally:
                event.remove(conn, "before_cursor_execute", observe)

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as writer:
        commit = writer.commit

        def finish_while_retirement_waits():
            assert read(writer, key, secret) == Outcome.committed
            pending = pool.submit(retirement_worker)
            futures.append(pending)
            assert retirement_entered.wait(5)
            assert not pending.done()
            if not assignment_commits:
                raise SQLAlchemyError("synthetic assignment commit failure")
            commit()

        futures = []
        monkeypatch.setattr(writer, "commit", finish_while_retirement_waits)

        def accept():
            return isv.transition(writer, oid, isv.Actor.driver, S.accepted, driver["id"],
                                  idempotent=False, expected_offer=snapshot, accept_attempt=key)

        if assignment_commits:
            assert accept().driver_id == driver["id"]
        else:
            with pytest.raises(SQLAlchemyError, match="synthetic assignment commit failure"):
                accept()
        expected = Outcome.committed if assignment_commits else Outcome.retired
        assert futures[0].result(timeout=8) == expected
        assert statements

    with Session(engine) as reader:
        order = reader.get(InstantOrder, oid)
        assert (order.status, order.driver_id) == (
            (S.accepted, driver["id"]) if assignment_commits else (S.offered, None)
        )
        assert read(reader, key, secret) == expected
