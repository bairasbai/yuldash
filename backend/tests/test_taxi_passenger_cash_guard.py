"""Both participants must resolve an online attempt before marking taxi cash."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import ledger
from app.db import engine
from app.models import Booking, InstantOrder, LedgerEntry, LedgerKind, Payment, UserRole
from app.routers import payments, wallet

from test_ledger import _make_done_booking, _make_done_order


CASH = {"method": "cash_if_clear"}


@pytest.fixture
def trip(user_factory):
    passenger = user_factory("CashGuardPassenger")
    driver = user_factory("CashGuardDriver", role=UserRole.driver)
    order_id = _make_done_order(driver["id"], passenger["id"], price_rub=200)
    return order_id, passenger, driver


def _read_receipt(client, order_id, user):
    response = client.get(f"/instant/orders/{order_id}/receipt", headers=user["auth"])
    assert response.status_code == 200
    return response.json()


def _pay(client, order_id, user, body=CASH):
    return client.post(f"/instant/orders/{order_id}/pay", headers=user["auth"], json=body)


def _receive(client, order_id, driver):
    return client.post(f"/instant/orders/{order_id}/cash-received", headers=driver["auth"])


def _seed_attempt(order_id, user, status="pending", provider_id="fixture-link"):
    with Session(engine) as session:
        row = Payment(
            user_id=user["id"], purpose="ride", order_id=order_id,
            amount_kop=20000, method="card", status=status, provider_id=provider_id,
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return row.id


def _assert_held(response):
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "taxi_online_payment_open"


@pytest.mark.parametrize(("status", "provider_id"), [
    ("pending", ""), ("pending", "fixture-link"), ("refund_due", "fixture-link"),
    ("canceled", "fixture-link"), ("unknown", "fixture-link"),
    ("refunded", "fixture-link"), ("succeeded", "fixture-link"),
])
def test_online_attempt_keeps_cash_disabled_without_mutation(client, trip, status, provider_id):
    order_id, passenger, driver = trip
    # The receipt displayed before an online attempt cannot authorize a later cash POST.
    old_receipt = _read_receipt(client, order_id, passenger)
    payment_id = _seed_attempt(order_id, passenger, status, provider_id)

    _assert_held(_pay(client, order_id, passenger))
    _assert_held(_pay(client, order_id, passenger, {"method": "cash"}))
    _assert_held(_receive(client, order_id, driver))
    assert old_receipt["cash_mark_available"] is True
    passenger_receipt = _read_receipt(client, order_id, passenger)
    assert passenger_receipt["cash_mark_available"] is False
    assert passenger_receipt["paid"] is False
    assert passenger_receipt["amount_kop"] == 20000
    assert "cash_mark_available" not in _read_receipt(client, order_id, driver)
    with Session(engine) as session:
        payment = session.get(Payment, payment_id)
        assert (payment.status, payment.provider_id) == (status, provider_id)
        assert session.exec(select(LedgerEntry).where(LedgerEntry.order_id == order_id)).first() is None


def test_cash_guard_permissions_contract_and_idempotency(client, trip, user_factory):
    order_id, passenger, driver = trip
    stranger = user_factory("CashGuardStranger")
    assert _pay(client, order_id, driver).status_code == 403
    assert _pay(client, order_id, stranger).status_code == 403
    assert _pay(client, order_id, passenger, {"method": "invalid"}).status_code == 400
    assert _pay(client, order_id, passenger).json() == {"status": "paid", "method": "cash"}
    assert _pay(client, order_id, passenger).json() == {"status": "already_paid", "method": "cash"}
    receipt = _read_receipt(client, order_id, passenger)
    assert receipt["paid"] and receipt["payment_method"] == "cash" and receipt["amount_kop"] == 20000
    assert "cash_mark_available" not in receipt
    with Session(engine) as session:
        assert session.exec(select(Payment).where(Payment.order_id == order_id)).first() is None


def test_old_cash_call_without_attempt_preserves_existing_contract(client, trip):
    order_id, passenger, driver = trip
    assert _pay(client, order_id, passenger, {"method": "cash"}).json() == {"status": "paid", "method": "cash"}
    assert _receive(client, order_id, driver).json() == {"status": "already_paid", "method": "cash"}


def test_late_confirmation_after_blocked_cash_is_applied_once(client, trip):
    order_id, passenger, driver = trip
    payment_id = _seed_attempt(order_id, passenger)
    _assert_held(_receive(client, order_id, driver))
    _assert_held(_pay(client, order_id, passenger, {"method": "cash"}))
    with Session(engine) as session:
        payment = session.get(Payment, payment_id)
        payments._activate_payment(session, payment)
        payments._activate_payment(session, payment)
    already = {"status": "already_paid", "method": "card"}
    assert _pay(client, order_id, passenger, {"method": "cash"}).json() == already
    assert _pay(client, order_id, passenger).json() == already
    assert _receive(client, order_id, driver).json() == already
    with Session(engine) as session:
        rows = session.exec(select(LedgerEntry).where(LedgerEntry.order_id == order_id)).all()
        assert sorted(row.kind for row in rows) == [LedgerKind.earn, LedgerKind.fee]


def test_sqlite_attempt_committed_just_before_cash_update(client, trip):
    if engine.dialect.name != "sqlite":
        pytest.skip("PostgreSQL takes an order lock before this point")
    order_id, passenger, driver = trip

    def before_write(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE instantorder "):
            _seed_attempt(order_id, passenger)

    event.listen(engine, "before_cursor_execute", before_write)
    try:
        _assert_held(_receive(client, order_id, driver))
    finally:
        event.remove(engine, "before_cursor_execute", before_write)
    with Session(engine) as session:
        assert not session.get(InstantOrder, order_id).paid
        assert session.exec(select(Payment).where(Payment.order_id == order_id)).one().status == "pending"


def test_sqlite_cash_committed_after_online_order_read(client, trip, monkeypatch):
    if engine.dialect.name != "sqlite":
        pytest.skip("PostgreSQL takes an order lock before this point")
    order_id, passenger, driver = trip

    def check_provider():
        assert _receive(client, order_id, driver).json()["status"] == "paid"
        return False

    monkeypatch.setattr(wallet, "payments_closed", check_provider)
    monkeypatch.setattr(wallet, "_start_yookassa", lambda *args: pytest.fail("Cash already settled"))
    assert _pay(client, order_id, passenger, {"method": "card"}).json() == {
        "status": "already_paid", "method": "cash",
    }
    with Session(engine) as session:
        assert session.exec(select(Payment).where(Payment.order_id == order_id)).first() is None


def test_provider_sync_and_restart_release_order_before_external_call(client, trip, monkeypatch):
    order_id, passenger, driver = trip
    old_id = _seed_attempt(order_id, passenger)

    def sync_provider(session, payment):
        _assert_held(_receive(client, order_id, driver))
        payment.status = "canceled"
        session.commit()
        return payment, {}

    def start_provider(session, payment, description, phone):
        _assert_held(_receive(client, order_id, driver))
        return {"status": "pending", "provider_id": "fixture-retry", "confirmation_url": ""}

    monkeypatch.setattr(wallet, "_sync_provider_status", sync_provider)
    monkeypatch.setattr(wallet, "_start_yookassa", start_provider)
    response = _pay(client, order_id, passenger, {"method": "card"})
    assert response.json()["status"] == "pending"
    with Session(engine) as session:
        assert session.get(Payment, old_id).status == "canceled"
        assert session.get(Payment, response.json()["payment_id"]).status == "pending"
        assert not session.get(InstantOrder, order_id).paid


def test_checked_taxi_cash_cannot_settle_a_rideshare_booking(client, trip):
    _, passenger, driver = trip
    booking_id = _make_done_booking(driver["id"], passenger["id"])
    response = client.post(f"/bookings/{booking_id}/pay", headers=passenger["auth"], json=CASH)
    assert response.status_code == 400
    with Session(engine) as session:
        assert not session.get(Booking, booking_id).paid
        assert session.exec(select(Payment).where(Payment.booking_id == booking_id)).first() is None


@pytest.mark.parametrize("first", ["online", "cash"])
def test_online_and_android_cash_are_serialized(client, trip, monkeypatch, first):
    if engine.dialect.name != "postgresql":
        pytest.skip("Order locking requires PostgreSQL")
    order_id, passenger, _ = trip
    first_in_progress = Event()
    ready = Event()
    settle = ledger.settle_instant_order

    def start_provider(session, payment, description, phone):
        assert first == "online"
        first_in_progress.set()
        assert ready.wait(12), "No concurrent cash response while the provider was pending"
        return {"status": "pending", "provider_id": "fixture-card-race", "confirmation_url": ""}

    def settle_cash(session, target, method, *args, **kwargs):
        if target == order_id and method == "cash" and first == "cash":
            first_in_progress.set()
            assert ready.wait(12), "Online command never reached its order lock"
        return settle(session, target, method, *args, **kwargs)

    def observe_order_lock(connection, cursor, statement, parameters, context, executemany):
        if first == "cash" and first_in_progress.is_set() and "FROM instantorder" in statement and "FOR UPDATE" in statement:
            ready.set()

    monkeypatch.setattr(wallet, "_start_yookassa", start_provider)
    monkeypatch.setattr(ledger, "settle_instant_order", settle_cash)
    event.listen(engine, "before_cursor_execute", observe_order_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            methods = {"online": {"method": "card"}, "cash": CASH}
            second = "cash" if first == "online" else "online"
            first_future = pool.submit(_pay, client, order_id, passenger, methods[first])
            assert first_in_progress.wait(10)
            second_future = pool.submit(_pay, client, order_id, passenger, methods[second])
            try:
                second_response = second_future.result(10)
            finally:
                ready.set()
            first_response = first_future.result(10)
    finally:
        event.remove(engine, "before_cursor_execute", observe_order_lock)

    if first == "online":
        _assert_held(second_response)
        assert first_response.json()["status"] == "pending"
        with Session(engine) as session:
            assert not session.get(InstantOrder, order_id).paid
            assert session.exec(select(Payment).where(Payment.order_id == order_id)).one().status == "pending"
    else:
        assert first_response.json() == {"status": "paid", "method": "cash"}
        assert second_response.json() == {"status": "already_paid", "method": "cash"}
        with Session(engine) as session:
            assert session.exec(select(Payment).where(Payment.order_id == order_id)).first() is None


def test_android_cash_does_not_wait_on_payment_lock_held_by_confirmation(client, trip):
    if engine.dialect.name != "postgresql":
        pytest.skip("Payment locking requires PostgreSQL")
    order_id, passenger, _ = trip
    payment_id = _seed_attempt(order_id, passenger)
    with ThreadPoolExecutor() as pool, Session(engine) as session:
        payment = session.get(Payment, payment_id, with_for_update=True)
        pending_cash = pool.submit(_pay, client, order_id, passenger)
        _assert_held(pending_cash.result(8))
        payments._activate_payment(session, payment)
    assert _pay(client, order_id, passenger).json() == {"status": "already_paid", "method": "card"}
    with Session(engine) as session:
        rows = session.exec(select(LedgerEntry).where(LedgerEntry.order_id == order_id)).all()
        assert sorted(row.kind for row in rows) == [LedgerKind.earn, LedgerKind.fee]
