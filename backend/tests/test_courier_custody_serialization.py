"""Two committed orderings of pickup vs administrative release or timeout on isolated PostgreSQL."""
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
from app.models import ParcelDelivery, UserRole
from app.timeutil import utcnow
from test_courier_gaps import _courier_on, _make_courier, _order, _parcel, _quiet  # noqa: F401
from conftest import upload_evidence


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("first", ["pickup", "release"])
@pytest.mark.parametrize("mechanism", ["admin", "timer"])
def test_pickup_and_release_serialize(client, user_factory, monkeypatch, first, mechanism):
    assert engine.url.host in ("localhost", "127.0.0.1", "::1")
    assert engine.url.database in ("yuldash_run", "yuldash_custody_qa")
    admin = user_factory(name="Race admin", role=UserRole.admin)
    courier = _make_courier(client, user_factory, name="Race courier")
    sender = user_factory(name="Race sender")
    pid = _order(client, sender)["id"]
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"]).status_code == 200
    photo = upload_evidence(client, courier["auth"])
    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        row.waiting_started_at = utcnow() - timedelta(minutes=10)
        if mechanism == "timer":
            row.accepted_at = row.created_at = utcnow() - timedelta(hours=settings.parcel_stuck_hours + 1)
        session.commit()
    notifications = []
    monkeypatch.setattr(taxi_worker, "push_notification",
                        lambda _s, uid, *_a, **kw: notifications.append((uid, kw["ref_id"])))
    before = _parcel(pid)

    acquired, contender, go = Event(), Event(), Event()
    mutex, pids = Lock(), []

    def before_lock(conn, cursor, statement, parameters, context, executemany):
        sql = " ".join(statement.lower().split())
        if " from parceldelivery " not in sql or " for update" not in sql:
            return
        with conn.connection.cursor() as control:
            control.execute("SET LOCAL lock_timeout = '8s'")
            control.execute("SET LOCAL statement_timeout = '12s'")
            control.execute("SELECT pg_backend_pid()")
            backend_pid = control.fetchone()[0]
        with mutex:
            pids.append(backend_pid)
            context.custody_order = len(pids)
            if len(pids) == 2:
                contender.set()

    def after_lock(conn, cursor, statement, parameters, context, executemany):
        if getattr(context, "custody_order", None) == 1:
            acquired.set()
            assert go.wait(15), "first lock was not released"

    def call(action):
        if action == "pickup":
            return client.post(f"/parcels/{pid}/status", headers=courier["auth"],
                               json={"status": "in_transit", "pickup_photo_url": photo})
        if mechanism == "timer":
            with Session(engine) as session:
                return taxi_worker.close_stuck_parcels(session)
        return client.post(f"/admin/parcels/{pid}/release-courier",
                           headers=admin["auth"], json={"reason": "synthetic test"})

    second = "release" if first == "pickup" else "pickup"
    event.listen(engine, "before_cursor_execute", before_lock)
    event.listen(engine, "after_cursor_execute", after_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            winner = pool.submit(call, first)
            try:
                assert acquired.wait(5), "first request did not take the parcel lock"
                loser = pool.submit(call, second)
                assert contender.wait(5), "second request did not reach the row lock"
                assert len(set(pids)) == 2
                with engine.connect() as reader:
                    row = reader.execute(text(
                        "SELECT pg_backend_pid(), status, courier_id FROM parceldelivery WHERE id=:pid"
                    ), {"pid": pid}).one()
                    assert row[0] not in pids
                    assert tuple(row[1:]) == ("accepted", courier["id"])
                    deadline = monotonic() + 5
                    while pids[0] not in reader.execute(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": pids[1]}
                    ).scalar_one():
                        assert monotonic() < deadline, "contender did not wait on the first connection"
                        sleep(0.02)
            finally:
                go.set()
            results = {first: winner.result(timeout=15), second: loser.result(timeout=15)}
    finally:
        event.remove(engine, "before_cursor_execute", before_lock)
        event.remove(engine, "after_cursor_execute", after_lock)
    if first == "pickup" or mechanism == "admin":
        assert results[first].status_code == 200, results[first].text
    after = _parcel(pid)
    if first == "pickup":
        if mechanism == "admin":
            assert results[second].status_code == 409, results[second].text
            assert results[second].json()["detail"]["code"] == "parcel_custody_release_blocked"
        else:
            assert pid not in results["release"]
            assert not [uid for uid, ref in notifications if ref == pid]
        assert after.status == "in_transit" and after.courier_id == courier["id"]
        assert after.accepted_at == before.accepted_at and after.pickup_photo_url == photo
        assert after.waiting_started_at is None and after.waiting_sender_kop > before.waiting_sender_kop
    else:
        if mechanism == "timer":
            assert pid in results["release"]
            assert sorted(uid for uid, ref in notifications if ref == pid) == sorted([courier["id"], sender["id"]])
        assert results[second].status_code == 404, results[second].text
        assert after.status == "created" and after.courier_id is None
        assert not after.pickup_photo_url and after.accepted_at is None
        assert after.waiting_started_at == before.waiting_started_at
        assert after.waiting_sender_kop == before.waiting_sender_kop
        assert after.delivery_price_kop == before.delivery_price_kop
