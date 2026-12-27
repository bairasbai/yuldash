"""A new taxi commission invoice bills only payable debt; a retry keeps its own invoice."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
from time import monotonic, sleep

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, select

from app import debt
from app.config import settings
from app.db import engine
from app.models import CommissionDebt, DebtStatus, LedgerEntry, Payment
from app.routers import payments as payments_router
from app.timeutil import utcnow
from walk.l1_2.test_l1_2b_taxi_debt_snapshot import _driver_with_debts


@pytest.fixture
def bank(monkeypatch):
    calls = []
    state = {"calls": calls, "reads": [], "result": {}, "fail_create": False, "before_fetch": None}

    def create(amount_kop, description, metadata, customer_phone="", idempotence_key=""):
        payment_id = int(metadata["payment_id"])
        calls.append((amount_kop, payment_id, idempotence_key))
        if state["fail_create"]:
            raise TimeoutError("Synthetic loss after the provider received the command")
        return {"provider_id": f"taxi-invoice-fixture-{payment_id}", "status": "pending",
                "confirmation_url": "https://pay.example/taxi-invoice-fixture"}

    def fetch(provider_id):
        state["reads"].append(provider_id)
        if state["before_fetch"]:
            state["before_fetch"]()
        status = state["result"].get(provider_id, "pending")
        if status == "unavailable":
            raise TimeoutError("Synthetic provider outage")
        return {"status": status, "metadata": {}, "confirmation_url": "https://pay.example/taxi-invoice-fixture"}

    monkeypatch.setattr(settings, "payments_provider", "yookassa")
    monkeypatch.setattr(payments_router, "create_payment", create)
    monkeypatch.setattr(payments_router, "fetch_payment", fetch)
    return state


def _invoice_rows(driver):
    with Session(engine) as session:
        return session.exec(select(Payment).where(
            Payment.user_id == driver["id"], Payment.purpose == "taxi_debt",
        ).order_by(Payment.id)).all()


def _mark_waiting(*ids):
    with Session(engine) as session:
        for debt_id in ids:
            item = session.get(CommissionDebt, debt_id)
            item.status = DebtStatus.pending
            item.paid_declared_at = utcnow()
        session.commit()


def _old_invoice(driver, ids):
    with Session(engine) as session:
        payment = Payment(
            user_id=driver["id"], purpose="taxi_debt", amount_kop=27_125, method="yookassa", status="pending",
            provider_id=f"legacy-taxi-invoice-{driver['id']}", tier=debt.make_taxi_debt_snapshot_tier(ids),
        )
        session.add(payment)
        session.commit()
        session.refresh(payment)
        return payment


def _request_bill(client, driver):
    return client.post("/driver/debt/paid", headers=driver["auth"])


def test_new_bill_and_its_activation_exclude_debt_under_review(client, user_factory, bank):
    driver, (unpaid, pending) = _driver_with_debts(user_factory, "NewTaxiMixed", [12_075, 15_050])
    _mark_waiting(pending)
    shown = client.get("/driver/debt", headers=driver["auth"]).json()
    assert (shown["unpaid_kop"], shown["pending_kop"]) == (12_075, 15_050)

    response = _request_bill(client, driver)
    assert response.status_code == 200, response.text
    assert response.json()["amount_kop"] == 12_075
    (invoice,) = _invoice_rows(driver)
    assert invoice.amount_kop == 12_075
    assert debt.taxi_debt_snapshot_ids(invoice) == (unpaid,)
    assert bank["calls"] == [(12_075, invoice.id, f"yuldash-payment-{invoice.id}")]

    bank["result"][invoice.provider_id] = "succeeded"
    activated = _request_bill(client, driver).json()
    assert activated["payment_id"] == invoice.id and activated["status"] == "succeeded"
    assert _request_bill(client, driver).json()["amount_kop"] == 0
    assert len(_invoice_rows(driver)) == len(bank["calls"]) == 1
    with Session(engine) as session:
        assert session.get(CommissionDebt, unpaid).status == DebtStatus.paid
        assert session.get(CommissionDebt, pending).status == DebtStatus.pending
        assert not session.exec(select(LedgerEntry).where(LedgerEntry.driver_id == driver["id"])).all()


def test_only_waiting_without_existing_bill_does_not_contact_provider(client, user_factory, bank):
    driver, (pending,) = _driver_with_debts(user_factory, "NewTaxiOnlyPending", [15_050])
    _mark_waiting(pending)

    response = _request_bill(client, driver)

    assert response.json() == {"ok": True, "method": "yookassa", "status": "succeeded", "amount_kop": 0}
    assert _invoice_rows(driver) == bank["calls"] == []


@pytest.mark.parametrize("provider_status", ["pending", "unavailable"])
def test_existing_invoice_is_preserved_with_no_unpaid_debt(client, user_factory, bank, provider_status):
    driver, ids = _driver_with_debts(user_factory, "ExistingTaxiMixed", [12_075, 15_050])
    old = _old_invoice(driver, ids)
    _mark_waiting(*ids)
    bank["result"][old.provider_id] = provider_status

    response = _request_bill(client, driver)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["payment_id"], body["amount_kop"], body["status"]) == (old.id, 27_125, "pending")
    (stored,) = _invoice_rows(driver)
    assert (stored.id, stored.amount_kop, stored.tier, stored.provider_id) == (
        old.id, old.amount_kop, old.tier, old.provider_id,
    )
    assert bank["calls"] == []


def test_prior_zero_response_is_preserved_when_all_debts_were_settled(client, user_factory, bank):
    driver, (debt_id,) = _driver_with_debts(user_factory, "ExistingTaxiAllPaid", [12_075])
    with Session(engine) as session:
        prior = Payment(user_id=driver["id"], purpose="taxi_debt", amount_kop=12_075, method="yookassa",
                        status="pending", provider_id="legacy-paid-debts",
                        tier=debt.make_taxi_debt_snapshot_tier((debt_id,)))
        session.add(prior)
        session.get(CommissionDebt, debt_id).status = DebtStatus.paid
        session.commit()

    result = _request_bill(client, driver)

    assert result.json() == {"ok": True, "method": "yookassa", "status": "succeeded", "amount_kop": 0}
    (stored,) = _invoice_rows(driver)
    assert stored.status == "pending" and stored.provider_id == "legacy-paid-debts"
    assert bank["reads"] == bank["calls"] == []


def test_lost_provider_response_retries_the_same_saved_bill(client, user_factory, bank):
    driver, (unpaid,) = _driver_with_debts(user_factory, "NewTaxiLostReply", [12_075])
    bank["fail_create"] = True
    assert _request_bill(client, driver).status_code == 503
    (old,) = _invoice_rows(driver)
    assert old.provider_id == "" and old.amount_kop == 12_075
    _mark_waiting(unpaid)
    bank["fail_create"] = False

    response = _request_bill(client, driver)

    assert response.status_code == 200 and response.json()["payment_id"] == old.id
    assert bank["calls"] == [(12_075, old.id, f"yuldash-payment-{old.id}")] * 2
    assert len(_invoice_rows(driver)) == 1


def test_confirmed_cancel_creates_a_new_bill_for_current_unpaid_debt(client, user_factory, bank):
    driver, (unpaid, pending) = _driver_with_debts(user_factory, "NewTaxiCanceled", [12_075, 15_050])
    old = _old_invoice(driver, (unpaid, pending))
    bank["before_fetch"] = lambda: _mark_waiting(pending)
    bank["result"][old.provider_id] = "canceled"

    response = _request_bill(client, driver)

    assert response.status_code == 200 and response.json()["amount_kop"] == 12_075
    stored_old, new = _invoice_rows(driver)
    assert (stored_old.id, stored_old.status, stored_old.amount_kop, stored_old.tier) == (
        old.id, "canceled", old.amount_kop, old.tier,
    )
    assert new.id != old.id
    assert debt.taxi_debt_snapshot_ids(new) == (unpaid,)
    assert bank["calls"] == [(12_075, new.id, f"yuldash-payment-{new.id}")]


def _require_postgres():
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires isolated PostgreSQL row locking")


def _blocked_by(pid, table):
    deadline = monotonic() + 8
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        while monotonic() < deadline:
            if observer.execute(text(
                "SELECT EXISTS(SELECT 1 FROM pg_stat_activity "
                "WHERE wait_event_type = 'Lock' AND lower(query) LIKE :table "
                "AND :holder = ANY(pg_blocking_pids(pid)))"
            ), {"table": f"%{table}%", "holder": pid}).scalar():
                return True
            sleep(0.05)
    return False


def test_pg_parallel_requests_after_wallet_commit_reuse_one_bill(client, user_factory, bank, monkeypatch):
    _require_postgres()
    driver, (unpaid,) = _driver_with_debts(user_factory, "NewTaxiParallelBill", [12_075])
    after_wallet = Barrier(2, timeout=12)
    real_wallet = debt.settle_debt_from_wallet

    def wallet_commit(session, driver_id, *args, **kwargs):
        settled = real_wallet(session, driver_id, *args, **kwargs)
        session.commit()
        after_wallet.wait()
        return settled

    monkeypatch.setattr(debt, "settle_debt_from_wallet", wallet_commit)
    staged, release, claim = Event(), Event(), Lock()
    owner = []

    def hold_first_bill(session, context, instances):
        if not any(isinstance(row, Payment) and row.user_id == driver["id"] for row in session.new):
            return
        with claim:
            if owner:
                return
            owner.append(session.exec(text("SELECT pg_backend_pid()")).one()[0])
            staged.set()
        assert release.wait(15), "The first synthetic invoice was never released"

    event.listen(Session, "before_flush", hold_first_bill)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = [pool.submit(_request_bill, client, driver) for _ in range(2)]
            try:
                assert staged.wait(13)
                blocked = _blocked_by(owner[0], "user")
            finally:
                release.set()
            results = [reply.result(16) for reply in replies]
    finally:
        event.remove(Session, "before_flush", hold_first_bill)

    assert [result.status_code for result in results] == [200, 200]
    (invoice,) = _invoice_rows(driver)
    assert [result.json()["payment_id"] for result in results] == [invoice.id] * 2
    assert set(bank["calls"]) == {(12_075, invoice.id, f"yuldash-payment-{invoice.id}")}
    assert debt.taxi_debt_snapshot_ids(invoice) == (unpaid,)
    assert blocked, "The second request never waited for the first invoice transaction"


def test_pg_debt_moved_to_review_while_snapshot_waits_is_excluded(client, user_factory, bank):
    _require_postgres()
    driver, (unpaid, pending) = _driver_with_debts(user_factory, "NewTaxiPendingWhileWaiting", [12_075, 15_050])

    with Session(engine) as session, ThreadPoolExecutor(max_workers=1) as pool:
        moving = session.get(CommissionDebt, pending)
        moving.status = DebtStatus.pending
        moving.paid_declared_at = utcnow()
        session.flush()
        writer = session.exec(text("SELECT pg_backend_pid()")).one()[0]
        reply = pool.submit(_request_bill, client, driver)
        try:
            blocked = _blocked_by(writer, "commissiondebt")
        finally:
            session.commit()
        response = reply.result(16)

    assert response.status_code == 200, response.text
    (invoice,) = _invoice_rows(driver)
    assert invoice.amount_kop == 12_075
    assert debt.taxi_debt_snapshot_ids(invoice) == (unpaid,)
    assert blocked, "The invoice snapshot never waited for the status transition"
