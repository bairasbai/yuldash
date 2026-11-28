"""The real transition and its optional exact evidence share one commit."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
import test_instant
from fastapi import HTTPException
from sqlalchemy import literal
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session
from test_instant import _offered_order

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import InstantOrder
from app.models import InstantOrderStatus as S
from app.taxi_accept_attempt import AttemptKey, Outcome, read, stage

fake_redis = test_instant.fake_redis


@pytest.fixture
def chosen(client, user_factory, fake_redis):
    driver, _, offered = _offered_order(client, user_factory, fake_redis)
    oid = offered["id"]
    with Session(engine) as reader:
        row = reader.get(InstantOrder, oid)
        snapshot = isv.capture_offer_for_accept(row)
        key = AttemptKey(driver["id"], oid, str(uuid4()), row.offer_expires_at.isoformat(),
                         isv.accept_offer_revision(snapshot))
    return key, snapshot


def _accept(session, key, snapshot):
    return isv.transition(session, key.order_id, isv.Actor.driver, S.accepted, key.driver_id,
                          idempotent=False, expected_offer=snapshot, accept_attempt=key)


def _verify(key, status, driver_id, receipt):
    with Session(engine) as reader:
        row = reader.get(InstantOrder, key.order_id)
        assert (row.status, row.driver_id) == (status, driver_id)
        assert read(reader, key, settings.jwt_secret.encode()) == receipt


def test_outcome_and_assignment_are_visible_before_post_commit_notification(chosen, monkeypatch):
    key, snapshot = chosen
    notified = []

    def notify(_session, order, phase):
        assert (order.id, phase) == (key.order_id, S.accepted)
        _verify(key, S.accepted, key.driver_id, Outcome.committed)
        notified.append(phase)
        raise ConnectionError("response lost after commit")

    monkeypatch.setattr(isv, "_notify_transition", notify)
    with Session(engine) as writer, pytest.raises(ConnectionError, match="response lost"):
        _accept(writer, key, snapshot)
    _verify(key, S.accepted, key.driver_id, Outcome.committed)
    with Session(engine) as retire:
        assert not stage(retire, key, settings.jwt_secret.encode(), Outcome.retired)
    assert notified == [S.accepted]


def test_commit_failure_erases_assignment_and_staged_evidence(chosen, monkeypatch):
    key, snapshot = chosen

    def fail_commit():
        assert read(writer, key, settings.jwt_secret.encode()) == Outcome.committed
        raise SQLAlchemyError("simulated failure before commit")

    monkeypatch.setattr(isv, "_notify_transition", lambda *_: pytest.fail("commit did not succeed"))
    with Session(engine) as writer:
        monkeypatch.setattr(writer, "commit", fail_commit)
        with pytest.raises(SQLAlchemyError, match="simulated failure"):
            _accept(writer, key, snapshot)
        assert not writer.in_transaction()
    _verify(key, S.offered, None, None)


def test_retired_attempt_cannot_assign_but_new_attempt_can(chosen):
    key, snapshot = chosen
    with Session(engine) as retire:
        assert stage(retire, key, settings.jwt_secret.encode(), Outcome.retired)
        retire.commit()
    with Session(engine) as writer, pytest.raises(HTTPException) as conflict:
        _accept(writer, key, snapshot)
    assert conflict.value.status_code == 409
    _verify(key, S.offered, None, Outcome.retired)
    fresh = replace(key, attempt_id=str(uuid4()))
    with Session(engine) as writer:
        assert _accept(writer, fresh, snapshot).driver_id == key.driver_id
    _verify(fresh, S.accepted, key.driver_id, Outcome.committed)
    _verify(key, S.accepted, key.driver_id, Outcome.retired)


def test_mismatched_revision_never_writes_evidence(chosen):
    key, snapshot = chosen
    wrong = replace(key, revision="b" * 64)
    with Session(engine) as writer, pytest.raises(HTTPException) as conflict:
        _accept(writer, wrong, snapshot)
    assert conflict.value.status_code == 409
    _verify(key, S.offered, None, None)


def test_expired_at_assignment_write_never_publishes_commit_evidence(chosen, monkeypatch):
    key, snapshot = chosen

    def clock_after_deadline(_session):
        with Session(engine) as reader:
            deadline = reader.get(InstantOrder, key.order_id).offer_expires_at
        return literal(deadline + timedelta(seconds=1))

    monkeypatch.setattr(isv, "_accept_write_clock", clock_after_deadline)
    with Session(engine) as writer, pytest.raises(HTTPException) as conflict:
        _accept(writer, key, snapshot)
    assert conflict.value.status_code == 409
    _verify(key, S.offered, None, None)
