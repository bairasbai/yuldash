"""Семейная ссылка такси под реальной блокировкой строк PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, select

from app.db import engine
from app.models import FamilySmsLog, TripShare
from app.routers import family
from test_instant import fake_redis as fake_redis
from test_taxi_polish import _accepted_order
from test_taxi_polish2 import _contact

pytestmark = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")

PHONE = "+79990001001"
GATE_TIMEOUT = 15


def _backend_pid(connection):
    with connection.connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def _assert_blocked(future, blocker, table):
    query = text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_stat_activity
            WHERE :blocker = ANY(pg_blocking_pids(pid)) AND query ILIKE :statement
        )
    """)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if observer.execute(query, {"blocker": blocker, "statement": f"%{table}%"}).scalar_one():
                return
            if future.done():
                response = future.result()
                pytest.fail(f"Запрос завершился с HTTP {response.status_code} без ожидания {table}")
            sleep(0.02)
    pytest.fail(f"PostgreSQL не подтвердил ожидание {table} за PID {blocker}")


def test_concurrent_share_posts_issue_one_link_and_one_sms(client, user_factory, fake_redis, monkeypatch):
    _, passenger, order = _accepted_order(client, user_factory, fake_redis, "ShareRaceDrv", "ShareRacePax")
    contact_id = _contact(client, passenger, phone=PHONE)
    url = f"/instant/orders/{order['id']}/share"
    sent = []
    monkeypatch.setattr(family, "send_text", lambda phone, message: sent.append((phone, message)))
    inserting = Event()
    release = Event()
    blockers = []

    def before_insert(connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().lower().startswith("insert into tripshare ") and not inserting.is_set():
            blockers.append(_backend_pid(connection))
            inserting.set()
            assert release.wait(GATE_TIMEOUT), "Выдача ссылки осталась на паузе"

    def post_share():
        return client.post(url, headers=passenger["auth"], json={"contact_id": contact_id})

    event.listen(engine, "before_cursor_execute", before_insert)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                first = pool.submit(post_share)
                assert inserting.wait(5), "Первый POST не дошёл до вставки ссылки"
                second = pool.submit(post_share)
                _assert_blocked(second, blockers[0], "instantorder")
            finally:
                release.set()
            a, b = first.result(timeout=5), second.result(timeout=5)
    finally:
        event.remove(engine, "before_cursor_execute", before_insert)

    assert a.status_code == 200, a.text
    assert b.status_code == 200, b.text
    share = a.json()
    assert (b.json()["id"], b.json()["token"]) == (share["id"], share["token"])
    assert share["token"]
    with Session(engine) as session:
        links = session.exec(select(TripShare).where(TripShare.order_id == order["id"])).all()
        assert [(row.id, row.contact_id, row.token) for row in links] == [
            (share["id"], contact_id, share["token"]),
        ]
        spending = session.exec(select(FamilySmsLog.kind).where(FamilySmsLog.user_id == passenger["id"])).all()
        assert spending == ["share_taxi"]
    assert len(sent) == 1
    assert sent[0][0] == PHONE
    assert f"/t/{share['token']}" in sent[0][1]


def test_revoke_waits_for_first_sms_and_invalidates_public_token(client, user_factory, fake_redis, monkeypatch):
    _, passenger, order = _accepted_order(client, user_factory, fake_redis, "RevokeRaceDrv", "RevokeRacePax")
    contact_id = _contact(client, passenger, phone=PHONE)
    url = f"/instant/orders/{order['id']}/share"
    handing_off = Event()
    release = Event()
    share_pids = []

    def after_share_read(connection, _cursor, statement, _parameters, _context, _executemany):
        if "from tripshare " in " ".join(statement.lower().split()) and not handing_off.is_set():
            share_pids.append(_backend_pid(connection))

    def send_text(_phone, _message):
        handing_off.set()
        assert release.wait(GATE_TIMEOUT), "Шлюз SMS остался на паузе"

    monkeypatch.setattr(family, "send_text", send_text)
    event.listen(engine, "after_cursor_execute", after_share_read)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                first = pool.submit(client.post, url, headers=passenger["auth"], json={"contact_id": contact_id})
                assert handing_off.wait(5), "Первый POST не дошёл до шлюза SMS"
                assert share_pids, "Не найдена сессия PostgreSQL, прочитавшая ссылку"
                with Session(engine) as observer:
                    share_id, token = observer.exec(select(TripShare.id, TripShare.token).where(
                        TripShare.order_id == order["id"], TripShare.contact_id == contact_id,
                    )).one()
                live_url = f"/t/{token}"
                assert client.get(live_url).status_code == 200
                assert client.get(f"{live_url}/state.json").status_code == 200
                revoke = pool.submit(client.delete, f"{url}/{share_id}", headers=passenger["auth"])
                _assert_blocked(revoke, share_pids[-1], "tripshare")
            finally:
                release.set()
            issued, revoked = first.result(timeout=5), revoke.result(timeout=5)
    finally:
        event.remove(engine, "after_cursor_execute", after_share_read)

    assert issued.status_code == 200, issued.text
    assert issued.json()["token"] == token
    assert revoked.status_code == 200, revoked.text
    assert client.get(live_url).status_code == 404
    assert client.get(f"{live_url}/state.json").status_code == 404
    repeated = client.post(url, headers=passenger["auth"], json={"contact_id": contact_id})
    assert repeated.status_code == 200, repeated.text
    new_token = repeated.json()["token"]
    assert new_token and new_token != token
    assert client.get(f"/t/{new_token}").status_code == 200
    assert client.get(f"/t/{new_token}/state.json").status_code == 200
