"""PostgreSQL regressions for concurrent invite and first pretrip writes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session, select

from app import pretrip
from app.db import engine
from app.models import InviteCode, PreTripCheck, User, UserRole
from app.routers import trust
from app.trust_service import MAX_INVITES_PER_USER


pytestmark = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")


def _commit_while_request_waits(holder, request):
    waiter = Queue()
    holder_pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()

    def run_request():
        with Session(engine) as contender:
            contender.execute(text("SET LOCAL statement_timeout = '12s'"))
            waiter.put(contender.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return request(contender)

    waited = False
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(run_request)
        try:
            contender_pid = waiter.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline and not pending.done():
                blockers = holder.execute(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": contender_pid},
                ).scalar_one()
                if holder_pid in blockers:
                    waited = True
                    break
                sleep(0.02)
            holder.commit()
        finally:
            holder.rollback()
        try:
            return pending.result(timeout=15)
        finally:
            assert waited, "The request completed without waiting for the other transaction"


def test_postgres_invite_request_rechecks_quota_after_waiting(user_factory):
    owner_id = user_factory("Invite race")["id"]

    with Session(engine) as holder:
        holder.add_all(
            InviteCode(code=f"AUDIT-{owner_id}-{i}", owner_id=owner_id)
            for i in range(MAX_INVITES_PER_USER - 1)
        )
        holder.commit()
        holder.exec(select(User.id).where(User.id == owner_id).with_for_update(key_share=True)).one()
        holder.add(InviteCode(code=f"AUDIT-{owner_id}-LAST", owner_id=owner_id))
        holder.flush()

        with pytest.raises(HTTPException) as exc:
            _commit_while_request_waits(holder, lambda session: trust.create_invite(session.get(User, owner_id), session))
    assert exc.value.status_code == 400
    assert exc.value.detail["ru"] == "Закончились приглашения"

    with Session(engine) as session:
        codes = session.exec(select(InviteCode.code).where(InviteCode.owner_id == owner_id)).all()
    assert len(codes) == MAX_INVITES_PER_USER
    assert f"AUDIT-{owner_id}-LAST" in codes


def test_postgres_first_pretrip_confirmation_reuses_committed_row(user_factory, monkeypatch):
    driver_id = user_factory("Pretrip race", role=UserRole.driver, taxi_approved=False)["id"]
    now = datetime(2026, 9, 20, 14, 0)
    first_at = now - timedelta(minutes=1)
    day = pretrip.local_day(now)
    monkeypatch.setattr(pretrip, "utcnow", lambda: now)
    monkeypatch.setattr(pretrip, "wd_last_online", lambda *_: None)

    def confirm(session):
        row = pretrip.confirm(session, driver_id, True, True, True, "updated")
        return row.id

    with Session(engine) as holder:
        first = PreTripCheck(
            driver_id=driver_id, day=day, created_at=first_at,
            health_ok=True, car_ok=True, no_alcohol=True, note="first",
        )
        holder.add(first)
        holder.flush()
        first_id = first.id
        assert _commit_while_request_waits(holder, confirm) == first_id

    with Session(engine) as session:
        row = session.exec(select(PreTripCheck).where(PreTripCheck.driver_id == driver_id)).one()
        assert row.id == first_id
        assert row.created_at == first_at
        assert row.note == "updated"
        assert row.health_ok and row.car_ok and row.no_alcohol

def test_postgres_invite_rechecks_verified_owner_after_waiting(user_factory):
    owner_id = user_factory("Revoked inviter")["id"]

    def create_invitation(session):
        owner = session.get(User, owner_id)
        return trust.create_invite(owner, session)

    with Session(engine) as holder:
        owner = holder.get(User, owner_id)
        assert owner.verified
        owner.verified = False
        holder.flush()

        with pytest.raises(HTTPException) as exc:
            _commit_while_request_waits(holder, create_invitation)

    assert exc.value.status_code == 403
    with Session(engine) as session:
        assert session.exec(select(InviteCode.id).where(InviteCode.owner_id == owner_id)).first() is None
