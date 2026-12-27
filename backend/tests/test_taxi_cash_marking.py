"""Two legitimate participants mark the same synthetic cash journey concurrently."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import ledger
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus, LedgerEntry, Payment, UserRole
from app.timeutil import utcnow
from test_taxi_fixed_route_api_journey import _fence_network
from test_waypoints import _make_order


@pytest.mark.parametrize("first", ["passenger", "driver"])
def test_concurrent_cash_marks_only_report_success_once(client, user_factory, monkeypatch, first):
    if engine.dialect.name != "postgresql":
        pytest.skip("The settlement overlap requires PostgreSQL row locking")
    _fence_network(monkeypatch)
    pax = user_factory("CashOverlapPassenger")
    driver = user_factory("CashOverlapDriver", role=UserRole.driver)
    order_id = _make_order(pax["id"], driver["id"])
    with Session(engine) as session:
        order = session.get(InstantOrder, order_id)
        order.status = InstantOrderStatus.done
        order.done_at = utcnow()
        session.commit()

    path = f"/instant/orders/{order_id}"
    commands = {
        "passenger": (path + "/pay", {"headers": pax["auth"], "json": {"method": "cash"}}),
        "driver": (path + "/cash-received", {"headers": driver["auth"]}),
    }
    second = "driver" if first == "passenger" else "passenger"
    first_in_ledger = Event()
    second_at_lock = Event()
    settle = ledger.settle_instant_order

    def hold_first(session, target, method, amount_kop, **kwargs):
        if target == order_id:
            if first_in_ledger.is_set():
                second_at_lock.set()
            else:
                first_in_ledger.set()
                assert second_at_lock.wait(10), "The second request never reached settlement"
        return settle(session, target, method, amount_kop, **kwargs)

    def observe_lock(connection, cursor, statement, parameters, context, executemany):
        if first_in_ledger.is_set() and "FOR UPDATE" in statement and "FROM instantorder" in statement:
            second_at_lock.set()

    monkeypatch.setattr(ledger, "settle_instant_order", hold_first)
    event.listen(engine, "before_cursor_execute", observe_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_path, first_options = commands[first]
            first_response = pool.submit(client.post, first_path, **first_options)
            assert first_in_ledger.wait(10)
            second_path, second_options = commands[second]
            second_response = pool.submit(client.post, second_path, **second_options)
            replies = [future.result(20) for future in (first_response, second_response)]
    finally:
        event.remove(engine, "before_cursor_execute", observe_lock)

    assert [response.status_code for response in replies] == [200, 200]
    assert [response.json()["status"] for response in replies] == ["paid", "already_paid"]
    assert [response.json()["method"] for response in replies] == ["cash", "cash"]
    with Session(engine) as session:
        assert session.get(InstantOrder, order_id).paid is True
        assert not session.exec(select(Payment).where(Payment.order_id == order_id)).all()
        assert not session.exec(select(LedgerEntry).where(LedgerEntry.order_id == order_id)).all()
