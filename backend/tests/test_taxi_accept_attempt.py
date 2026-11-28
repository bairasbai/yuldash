"""Atomic first-writer evidence before the versioned API is connected."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import delete, inspect
from sqlmodel import Session

from app.db import engine
from app.models import InstantOrder, UserRole
from app.taxi_accept_attempt import AttemptKey, Outcome, read, stage
from app.taxi_accept_attempt_models import TaxiAcceptAttempt

_KEY = b"isolated test input"
_DEADLINE = "2026-11-28T18:30:00.123456"


@pytest.fixture
def attempt(client, user_factory):
    passenger = user_factory("Attempt passenger")
    driver = user_factory("Attempt driver", role=UserRole.driver)
    other = user_factory("Other driver", role=UserRole.driver)
    with Session(engine) as session:
        order = InstantOrder(passenger_id=passenger["id"])
        session.add(order)
        session.commit()
        return AttemptKey(driver["id"], order.id, str(uuid4()), _DEADLINE, "a" * 64), other["id"]


@pytest.mark.parametrize("first,second", [(Outcome.committed, Outcome.retired), (Outcome.retired, Outcome.committed)])
def test_only_first_transaction_wins(attempt, first, second):
    key, _ = attempt
    started = Event()

    def contender():
        with Session(engine) as rival:
            started.set()
            won = stage(rival, key, _KEY, second)
            result = read(rival, key, _KEY)
            rival.rollback()
            return won, result

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as leader:
        assert stage(leader, key, _KEY, first)
        try:
            pending = pool.submit(contender)
            assert started.wait(3)
            with Session(engine) as observer:
                assert read(observer, key, _KEY) is None
        finally:
            leader.commit()
        assert pending.result(timeout=8) == (False, first)
    with Session(engine) as observer:
        assert read(observer, key, _KEY) == first


def test_failed_assignment_can_rollback_and_a_retirement_can_win(attempt):
    key, _ = attempt
    with Session(engine) as failed:
        assert stage(failed, key, _KEY, Outcome.committed)
        failed.rollback()
    with Session(engine) as retired:
        assert stage(retired, key, _KEY, Outcome.retired)
        retired.commit()
    with Session(engine) as later:
        assert read(later, key, _KEY) == Outcome.retired
        assert not stage(later, key, _KEY, Outcome.committed)


def test_outcomes_are_bound_to_exact_terms_and_owner(attempt):
    key, other = attempt
    with Session(engine) as writer:
        assert stage(writer, key, _KEY, Outcome.committed)
        writer.commit()
    with Session(engine) as reader:
        for stale in (
            replace(key, driver_id=other), replace(key, attempt_id=str(uuid4())),
            replace(key, deadline=_DEADLINE + "Z"), replace(key, revision="b" * 64),
        ):
            assert read(reader, stale, _KEY) is None
        assert read(reader, key, b"different key") is None
        assert not stage(reader, replace(key, revision="b" * 64), _KEY, Outcome.retired)
        assert read(reader, key, _KEY) == Outcome.committed


def test_order_deletion_removes_evidence_with_database_cascade(attempt):
    key, _ = attempt
    with Session(engine) as writer:
        assert stage(writer, key, _KEY, Outcome.retired)
        writer.commit()
        writer.execute(delete(InstantOrder).where(InstantOrder.id == key.order_id))
        writer.commit()
        assert read(writer, key, _KEY) is None
    fks = inspect(engine).get_foreign_keys(TaxiAcceptAttempt.__tablename__)
    assert {fk["referred_table"]: fk["options"]["ondelete"] for fk in fks} == {
        "user": "CASCADE", "instantorder": "CASCADE",
    }
