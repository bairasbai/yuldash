"""PostgreSQL regression coverage for taxi and courier assignment ordering."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text
from sqlmodel import Session, select

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, LedgerEntry, LedgerKind, ParcelDelivery, UserRole
from app.routers import courier
from app.timeutil import utcnow
from test_courier import _apply, _approve, _courier_on, _make_courier, _order  # noqa: F401
from test_courier_money_identity import _delivered
from test_instant import _offered_order, fake_redis  # noqa: F401
from test_role_transport_cross_mode import _set_account_pause


pytestmark = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны PostgreSQL row locks")


@pytest.fixture
def taxi_and_delivery(client, user_factory, fake_redis):
    driver, _, taxi = _offered_order(client, user_factory, fake_redis)
    admin = user_factory("Модератор двух режимов", role=UserRole.admin)
    application = _apply(client, driver)
    assert application.status_code == 200, application.text
    assert _approve(client, admin, application.json()["id"]).status_code == 200
    online = client.post("/courier/online", headers=driver["auth"], json={"zone": "region"})
    assert online.status_code == 200, online.text
    sender = user_factory("Отправитель двух режимов")
    parcel = _order(client, sender)
    assert parcel.status_code == 200, parcel.text
    return driver, sender, taxi["id"], parcel.json()["id"]


@pytest.mark.parametrize("schedule", ["taxi-commits", "taxi-rolls-back", "delivery-commits"])
def test_taxi_and_delivery_serialize_acceptance(client, taxi_and_delivery, schedule):
    driver, _, taxi_id, parcel_id = taxi_and_delivery
    taxi_path = f"/instant/orders/{taxi_id}/accept"
    parcel_path = f"/parcels/{parcel_id}/accept"
    delivery_first = schedule == "delivery-commits"
    first_path, second_path = (parcel_path, taxi_path) if delivery_first else (taxi_path, parcel_path)
    first_table = "parceldelivery" if delivery_first else "instantorder"
    assignment_column = "courier_id" if delivery_first else "driver_id"

    first_written, release_first = Event(), Event()
    waiting_backend = Queue()
    first_backends = []

    def hold_first_write(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lstrip().lower()
        if sql.startswith(f"update {first_table} set") and assignment_column in sql and not first_written.is_set():
            first_backends.append(cursor.connection.get_backend_pid())
            first_written.set()
            assert release_first.wait(15), "Первую транзакцию не отпустили"
            if schedule == "taxi-rolls-back":
                raise HTTPException(status_code=409, detail="Synthetic rollback")

    def capture_waiting_connection(conn, cursor, statement, parameters, context, executemany):
        sql = " ".join(statement.lower().split())
        if first_written.is_set() and 'from "user"' in sql and "for no key update" in sql:
            waiting_backend.put(cursor.connection.get_backend_pid())

    waiting_query = text("SELECT pg_blocking_pids(:waiter)")
    event.listen(engine, "after_cursor_execute", hold_first_write)
    event.listen(engine, "before_cursor_execute", capture_waiting_connection)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                first = pool.submit(client.post, first_path, headers=driver["auth"])
                assert first_written.wait(5), "Первое назначение не записано"
                second = pool.submit(client.post, second_path, headers=driver["auth"])
                waiter_pid = waiting_backend.get(timeout=5)
                assert waiter_pid != first_backends[0]
                deadline = monotonic() + 5
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                    while first_backends[0] not in observer.execute(waiting_query, {"waiter": waiter_pid}).scalar_one():
                        assert monotonic() < deadline, "Второе принятие не ждёт первую транзакцию"
                        sleep(0.02)
            finally:
                release_first.set()
            first_result, second_result = first.result(timeout=10), second.result(timeout=10)
    finally:
        event.remove(engine, "after_cursor_execute", hold_first_write)
        event.remove(engine, "before_cursor_execute", capture_waiting_connection)

    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, parcel_id)
        taxi = session.get(InstantOrder, taxi_id)
        snapshot = (first_result.status_code, second_result.status_code, taxi.status, taxi.driver_id,
                    parcel.status, parcel.courier_id)
        if schedule == "taxi-commits":
            assert snapshot == (200, 409, S.accepted, driver["id"], "created", None)
            assert parcel.accepted_at is None
        elif schedule == "taxi-rolls-back":
            assert snapshot == (409, 200, S.offered, None, "accepted", driver["id"])
            assert parcel.accepted_at is not None
        else:
            assert snapshot == (200, 200, S.accepted, driver["id"], "accepted", driver["id"])
            assert parcel.accepted_at is not None


@pytest.mark.parametrize("change", ["taxi-accepts", "account-paused", "other-courier", "no-change"])
def test_delivery_rechecks_state_after_wallet_commit(client, user_factory, taxi_and_delivery, monkeypatch, change):
    driver, sender, taxi_id, parcel_id = taxi_and_delivery
    competitor = _make_courier(client, user_factory) if change == "other-courier" else None
    debt_id = _delivered(driver["id"], sender["id"], price_kop=5000, commission_kop=250)
    with Session(engine) as session:
        session.add(LedgerEntry(driver_id=driver["id"], kind=LedgerKind.adj, amount_kop=250,
                                note="Synthetic balance for delivery assignment"))
        session.commit()

    wallet_committed, resume_delivery = Event(), Event()
    settle = courier.settle_courier_commission_from_wallet
    paid_amounts = []

    def hold_after_wallet_commit(session, courier_id, *args, **kwargs):
        transaction = session.get_transaction()
        paid = settle(session, courier_id, *args, **kwargs)
        if courier_id == driver["id"]:
            paid_amounts.append(paid)
            if paid:
                assert session.get_transaction() is not transaction
                wallet_committed.set()
                assert resume_delivery.wait(15), "Тест не отпустил принятие доставки"
        return paid

    monkeypatch.setattr(courier, "settle_courier_commission_from_wallet", hold_after_wallet_commit)
    path = f"/parcels/{parcel_id}/accept"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, path, headers=driver["auth"])
        try:
            assert wallet_committed.wait(5), "Зачёт не сохранился до конкурентного действия"
            if change == "taxi-accepts":
                result = client.post(f"/instant/orders/{taxi_id}/accept", headers=driver["auth"])
                assert result.status_code == 200, result.text
            elif change == "account-paused":
                with Session(engine) as session:
                    _set_account_pause(session, driver["id"], utcnow() + timedelta(hours=1))
                    session.commit()
            elif competitor is not None:
                result = client.post(path, headers=competitor["auth"])
                assert result.status_code == 200, result.text
        finally:
            resume_delivery.set()
        response = pending.result(timeout=10)

    assert paid_amounts == [250]
    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, parcel_id)
        assert session.get(ParcelDelivery, debt_id).commission_paid
        fees = session.exec(select(LedgerEntry.amount_kop).where(
            LedgerEntry.driver_id == driver["id"], LedgerEntry.kind == LedgerKind.fee,
        )).all()
        assert fees == [-250]
        result = response.status_code, parcel.status, parcel.courier_id
        if change == "taxi-accepts":
            taxi = session.get(InstantOrder, taxi_id)
            assert (taxi.status, taxi.driver_id) == (S.accepted, driver["id"])
            assert result == (409, "created", None)
            assert parcel.accepted_at is None
        elif change == "account-paused":
            assert result == (403, "created", None)
            assert parcel.accepted_at is None
            assert "Аккаунт на паузе" in response.json()["detail"]["ru"]
        elif competitor is not None:
            assert result == (409, "accepted", competitor["id"])
            assert parcel.accepted_at is not None
        else:
            assert result == (200, "accepted", driver["id"])
            assert parcel.accepted_at is not None
