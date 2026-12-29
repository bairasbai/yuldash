"""PostgreSQL regressions for concurrent invite, pretrip, and parcel writes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session, select

from app import pretrip
from app.config import settings
from app.db import engine
from app.flood import TOO_MANY_CARRYING
from app.ledger import driver_balance
from app.models import InviteCode, LedgerEntry, LedgerKind, ParcelDelivery, PreTripCheck, User, UserRole
from app.routers import courier, parcels, trust
from app.trust_service import MAX_INVITES_PER_USER
from test_courier import _make_courier, _order
from test_the_wallet_works_one_way_for_couriers import _в_кошелёк, _доставка_с_долгом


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


def _run_with_contending_request(holder, monkeypatch, first, second):
    commit = holder.commit

    def commit_with_contender():
        # Leave the first request paused until the other connection has observed its commit.
        patch.setattr(holder, "commit", commit)
        with pytest.raises(HTTPException) as denied:
            _commit_while_request_waits(holder, second)
        denials.append(denied.value)

    denials = []
    with monkeypatch.context() as patch:
        patch.setattr(holder, "commit", commit_with_contender)
        response = first(holder)
    (denied,) = denials
    return response, denied


def test_postgres_courier_assignments_share_one_slot(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "flood_carrying_parcels_max", 1)
    carrier_id = _make_courier(client, user_factory)["id"]
    sender = user_factory()
    first = _order(client, sender)
    second = _order(client, sender, description="Second parcel")
    assert first.status_code == second.status_code == 200
    first_id, second_id = first.json()["id"], second.json()["id"]
    assert first_id != second_id

    def accept(session, parcel_id):
        return parcels.parcel_accept(parcel_id, user=session.get(User, carrier_id), session=session)

    with Session(engine) as holder:
        accepted, denied = _run_with_contending_request(
            holder, monkeypatch,
            lambda session: accept(session, first_id),
            lambda session: accept(session, second_id),
        )

    assert accepted["status"] == "accepted"
    assert accepted["courier_id"] == carrier_id
    assert denied.status_code == 429
    assert denied.detail["ru"] == TOO_MANY_CARRYING[0]
    with Session(engine) as session:
        first_row = session.get(ParcelDelivery, first_id)
        second_row = session.get(ParcelDelivery, second_id)
        assert (first_row.status, first_row.courier_id) == ("accepted", carrier_id)
        assert (second_row.status, second_row.courier_id) == ("created", None)


def test_postgres_distinct_couriers_can_commit_while_another_assignment_is_open(
    client, user_factory, monkeypatch,
):
    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "flood_carrying_parcels_max", 1)
    first_courier = _make_courier(client, user_factory)["id"]
    second_courier = _make_courier(client, user_factory)["id"]
    sender = user_factory()
    first = _order(client, sender)
    second = _order(client, sender, description="Different courier parcel")
    assert first.status_code == second.status_code == 200
    first_id, second_id = first.json()["id"], second.json()["id"]

    with Session(engine) as holder, monkeypatch.context() as patch:
        commit = holder.commit

        def accept_other_before_commit():
            patch.setattr(holder, "commit", commit)
            with Session(engine) as other:
                other.execute(text("SET LOCAL lock_timeout = '3s'"))
                accepted = parcels.parcel_accept(
                    second_id, user=other.get(User, second_courier), session=other,
                )
                assert (accepted["status"], accepted["courier_id"]) == ("accepted", second_courier)
            commit()

        patch.setattr(holder, "commit", accept_other_before_commit)
        accepted = parcels.parcel_accept(first_id, user=holder.get(User, first_courier), session=holder)

    assert (accepted["status"], accepted["courier_id"]) == ("accepted", first_courier)
    with Session(engine) as session:
        assert session.get(ParcelDelivery, first_id).courier_id == first_courier
        assert session.get(ParcelDelivery, second_id).courier_id == second_courier


@pytest.mark.parametrize("pickup_first", [True, False])
def test_postgres_pickup_and_release_serialize_with_active_waiting(client, user_factory, monkeypatch, pickup_first):
    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "arrival_verify_enabled", False)
    carrier = _make_courier(client, user_factory)
    created = _order(client, user_factory())
    assert created.status_code == 200, created.text
    parcel_id = created.json()["id"]
    accepted = client.post(f"/parcels/{parcel_id}/accept", headers=carrier["auth"])
    assert accepted.status_code == 200, accepted.text
    arrived = client.post(f"/parcels/{parcel_id}/arrived", headers=carrier["auth"])
    assert arrived.status_code == 200, arrived.text

    waiting_started_at = datetime.fromisoformat(arrived.json()["waiting_started_at"])
    now = waiting_started_at + timedelta(minutes=settings.wait_free_minutes + 2)
    monkeypatch.setattr(courier, "utcnow", lambda: now)
    base_price_kop = accepted.json()["price_kop"]
    expected_waiting_kop = 100 * min(2 * settings.wait_fee_rub_per_min, settings.wait_fee_cap_rub)
    assert expected_waiting_kop > 0

    def pick_up(session):
        return parcels.parcel_status(
            parcel_id, parcels.ParcelStatusIn(status="in_transit"),
            user=session.get(User, carrier["id"]), session=session,
        )

    def release(session):
        return parcels.parcel_release(parcel_id, user=session.get(User, carrier["id"]), session=session)

    first, second = (pick_up, release) if pickup_first else (release, pick_up)
    with Session(engine) as holder:
        applied, denied = _run_with_contending_request(holder, monkeypatch, first, second)
    with Session(engine) as session:
        row = session.get(ParcelDelivery, parcel_id)
        if pickup_first:
            assert applied["status"] == "in_transit"
            assert applied["price_kop"] == base_price_kop + expected_waiting_kop
            assert denied.status_code == 409
            assert (row.status, row.courier_id) == ("in_transit", carrier["id"])
            assert row.waiting_started_at is None
            assert row.waiting_sender_kop == expected_waiting_kop
            assert row.delivery_price_kop == base_price_kop + expected_waiting_kop
        else:
            assert applied["status"] == "created"
            assert denied.status_code == 404
            assert (row.status, row.courier_id) == ("created", None)
            assert row.waiting_sender_kop == 0
            assert row.delivery_price_kop == base_price_kop
        assert row.waiting_receiver_kop == 0


@pytest.mark.parametrize("competition,expected_status", [("other-parcel", 429), ("same-parcel", 409)])
def test_postgres_accept_rechecks_after_wallet_settlement(
    client, user_factory, monkeypatch, competition, expected_status,
):
    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "flood_carrying_parcels_max", 1)
    carrier = _make_courier(client, user_factory)
    carrier_id = carrier["id"]
    sender = user_factory()
    first = _order(client, sender)
    assert first.status_code == 200, first.text
    first_id = first.json()["id"]
    if competition == "other-parcel":
        second = _order(client, sender, description="Second parcel")
        assert second.status_code == 200, second.text
        winner_id, winner_parcel_id = carrier_id, second.json()["id"]
        assert first_id != winner_parcel_id
    else:
        winner_id, winner_parcel_id = _make_courier(client, user_factory)["id"], first_id

    amount_kop = 5000
    debt_id = _доставка_с_долгом(carrier_id, sender["id"], amount_kop)
    _в_кошелёк(carrier_id, amount_kop)
    settle = courier.settle_courier_commission_from_wallet
    settlements = []

    def settle_and_accept(session, courier_id):
        amount = settle(session, courier_id)
        if session is not first_session:
            return amount
        settlements.append(amount)
        if amount:
            with Session(engine) as second_session:
                # The real wallet operation committed and released its locks.
                assert second_session.get(ParcelDelivery, debt_id).commission_paid is True
                winner = parcels.parcel_accept(
                    winner_parcel_id, user=second_session.get(User, winner_id), session=second_session,
                )
                assert (winner["status"], winner["courier_id"]) == ("accepted", winner_id)
        return amount

    monkeypatch.setattr(courier, "settle_courier_commission_from_wallet", settle_and_accept)
    with Session(engine) as first_session:
        with pytest.raises(HTTPException) as denied:
            parcels.parcel_accept(first_id, user=first_session.get(User, carrier_id), session=first_session)

    assert settlements == [amount_kop]
    assert denied.value.status_code == expected_status
    with Session(engine) as session:
        owner = session.get(ParcelDelivery, winner_parcel_id)
        assert (owner.status, owner.courier_id) == ("accepted", winner_id)
        if competition == "other-parcel":
            loser = session.get(ParcelDelivery, first_id)
            assert (loser.status, loser.courier_id) == ("created", None)
        debt = session.get(ParcelDelivery, debt_id)
        assert (debt.commission_paid, debt.commission_kop) == (True, amount_kop)
        fees = session.exec(select(LedgerEntry.amount_kop).where(
            LedgerEntry.driver_id == carrier_id, LedgerEntry.kind == LedgerKind.fee,
        )).all()
        assert fees == [-amount_kop]
        assert driver_balance(session, carrier_id) == 0
