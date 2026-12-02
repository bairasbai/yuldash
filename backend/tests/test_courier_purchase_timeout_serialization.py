"""Verify courier expense and timeout ordering with real PostgreSQL row locks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event, Lock
from time import monotonic, sleep

import pytest
from sqlalchemy import event, text
from sqlmodel import Session

from app import taxi_worker
from app.config import settings
from app.db import engine
from app.models import ParcelDelivery
from app.timeutil import utcnow
from test_courier_c2 import _accept, _courier_on, _make_courier, _order  # noqa: F401


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("first", ["expense", "timeout"])
def test_expense_and_timeout_follow_the_committed_assignment(client, user_factory, monkeypatch, first):
    assert engine.url.host in ("localhost", "127.0.0.1", "::1")
    assert engine.url.database in ("yuldash_run", "yuldash_purchase_qa")
    courier = _make_courier(client, user_factory)
    sender = user_factory(name="Synthetic courier timeout sender")
    order = _order(client, sender, description="Synthetic parcel")
    assert order.status_code == 200, order.text
    pid = order.json()["id"]
    accept = _accept(client, courier, pid)
    assert accept.status_code == 200, accept.text
    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, pid)
        old = utcnow() - timedelta(hours=settings.parcel_stuck_hours + 1)
        parcel.accepted_at = parcel.created_at = old
        delivery_price = parcel.delivery_price_kop
        session.commit()
        old = parcel.accepted_at

    notifications = []
    monkeypatch.setattr(taxi_worker, "push_notification",
                        lambda _session, user_id, *_args, **kw: notifications.append((user_id, kw["ref_id"])))

    acquired, contender, proceed = Event(), Event(), Event()
    mutex, pids = Lock(), []

    def before_lock(conn, _cursor, statement, parameters, context, _executemany):
        sql = " ".join(statement.lower().split())
        if " from parceldelivery " not in sql or " for update" not in sql:
            return
        compiled = context.compiled_parameters
        if not compiled or pid not in compiled[0].values():
            return
        with conn.connection.cursor() as control:
            control.execute("SET LOCAL lock_timeout = '8s'")
            control.execute("SET LOCAL statement_timeout = '12s'")
            control.execute("SELECT pg_backend_pid()")
            backend_pid = control.fetchone()[0]
        with mutex:
            pids.append(backend_pid)
            context.test_expense_timeout_order = len(pids)
            if len(pids) == 2:
                contender.set()

    def after_lock(_conn, _cursor, _stmt, _params, context, _executemany):
        if getattr(context, "test_expense_timeout_order", None) == 1:
            acquired.set()
            assert proceed.wait(15), "first transaction did not resume"

    def call(which):
        if which == "expense":
            return client.post(f"/courier/orders/{pid}/goods-cost", headers=courier["auth"],
                               json={"actual_kop": 180_000})
        with Session(engine) as session:
            return taxi_worker.close_stuck_parcels(session)

    second = "expense" if first == "timeout" else "timeout"
    event.listen(engine, "before_cursor_execute", before_lock)
    event.listen(engine, "after_cursor_execute", after_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            winner = pool.submit(call, first)
            try:
                assert acquired.wait(5), "first transaction did not lock the parcel"
                loser = pool.submit(call, second)
                assert contender.wait(5), "second transaction did not reach the parcel row lock"
                assert len(set(pids)) == 2
                with engine.connect() as observer:
                    deadline = monotonic() + 5
                    while pids[0] not in observer.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": pids[1]}
                    ).scalar_one():
                        assert monotonic() < deadline, "the second DB session did not wait for the first"
                        sleep(0.02)
            finally:
                proceed.set()
            results = {first: winner.result(timeout=15), second: loser.result(timeout=15)}
    finally:
        event.remove(engine, "before_cursor_execute", before_lock)
        event.remove(engine, "after_cursor_execute", after_lock)

    response = results["expense"]
    with Session(engine) as session:
        saved = session.get(ParcelDelivery, pid)
        assert saved.delivery_price_kop == delivery_price
        if first == "expense":
            assert response.status_code == 200, response.text
            assert pid not in results["timeout"]
            assert (saved.status, saved.courier_id, saved.goods_actual_kop) == ("accepted", courier["id"], 180_000)
            assert saved.accepted_at == old
            assert not [(uid, ref) for uid, ref in notifications if ref == pid]
        else:
            assert response.status_code == 404, response.text
            assert pid in results["timeout"]
            assert saved.status == "created" and saved.courier_id is None
            assert saved.accepted_at is None and (saved.goods_actual_kop or 0) == 0
            assert sorted(uid for uid, ref in notifications if ref == pid) == sorted([courier["id"], sender["id"]])
