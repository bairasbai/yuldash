"""Границы одновременной работы одного исполнителя, реальные PostgreSQL-сессии."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, select

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, ParcelDelivery, SafetyProfile, UserRole
from app.timeutil import utcnow
from test_instant import _offered_order, _create_order, fake_redis  # noqa: F401
from test_courier import _apply, _approve, _order, _courier_on, _make_courier  # noqa: F401


def _set_account_pause(session, driver_id, until):
    profile = session.exec(select(SafetyProfile).where(SafetyProfile.user_id == driver_id)).first()
    profile = profile or SafetyProfile(user_id=driver_id)
    profile.standing = "suspended"
    profile.suspended_until = until
    session.add(profile)


def test_existing_delivery_can_coexist_but_taxi_blocks_taking_next(client, user_factory, fake_redis):
    driver, passenger, taxi = _offered_order(client, user_factory, fake_redis)
    admin = user_factory("Админ двух режимов", role=UserRole.admin)
    application = _apply(client, driver)
    assert application.status_code == 200, application.text
    assert _approve(client, admin, application.json()["id"]).status_code == 200
    assert client.post("/courier/online", headers=driver["auth"], json={"zone": "region"}).status_code == 200
    sender = user_factory("Отправитель двух режимов")
    first = _order(client, sender)
    assert first.status_code == 200, first.text
    first_id = first.json()["id"]
    assert client.post(f"/parcels/{first_id}/accept", headers=driver["auth"]).status_code == 200
    oid = taxi["id"]
    assert client.post(f"/instant/orders/{oid}/accept", headers=driver["auth"]).status_code == 200
    second = _order(client, sender, description="Другая доставка после такси")
    assert second.status_code == 200, second.text
    second_id = second.json()["id"]
    assert second_id != first_id
    blocked = client.post(f"/parcels/{second_id}/accept", headers=driver["auth"])
    assert blocked.status_code == 409, blocked.text
    for action in ("arrived", "onboard", "done"):
        response = client.post(f"/instant/orders/{oid}/{action}", headers=driver["auth"])
        assert response.status_code == 200, response.text
    assert client.post(f"/parcels/{second_id}/accept", headers=driver["auth"]).status_code == 200


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны независимые PostgreSQL row locks")
@pytest.mark.parametrize("expired_pause", [False, True], ids=["ordinary", "expired-account-pause"])
def test_one_driver_cannot_accept_two_different_offers(client, user_factory, fake_redis, expired_pause):
    driver, passenger, first = _offered_order(client, user_factory, fake_redis)
    other_passenger = user_factory("Второй пассажир двух офферов")
    second = _create_order(client, other_passenger)
    # Два оффера одному водителю: допустимая исходная гонка матчера, которую accept
    # прямо обещает остановить. Подготавливаем её, не подменяя проверяемые HTTP accept.
    with Session(engine) as session:
        order = session.get(InstantOrder, second["id"])
        order.status = S.offered
        order.current_offer_driver_id = driver["id"]
        order.offer_expires_at = utcnow() + timedelta(minutes=1)
        session.add(order)
        if expired_pause:
            _set_account_pause(session, driver["id"], utcnow() - timedelta(minutes=1))
        session.commit()
    assigning = threading.Event()
    resume_assignment = threading.Event()
    blockers = []

    def before_update(conn, cursor, statement, parameters, context, executemany):
        sql = statement.lstrip().lower()
        if sql.startswith("update instantorder set") and "driver_id" in sql and not assigning.is_set():
            blockers.append(cursor.connection.get_backend_pid())
            assigning.set()
            assert resume_assignment.wait(15), "Первое принятие не отпустили"

    def accept(oid):
        return client.post(f"/instant/orders/{oid}/accept", headers=driver["auth"])

    blocking_query = text(
        "SELECT query FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid))"
    )
    waiting_sql = ""
    event.listen(engine, "before_cursor_execute", before_update)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                first_accept = pool.submit(accept, first["id"])
                assert assigning.wait(5), "Первый POST не дошёл до записи назначения"
                second_accept = pool.submit(accept, second["id"])
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                    deadline = time.monotonic() + 5
                    while not second_accept.done() and time.monotonic() < deadline:
                        waiting_sql = observer.execute(blocking_query, {"blocker": blockers[0]}).scalar() or ""
                        if waiting_sql:
                            break
                        time.sleep(0.02)
            finally:
                resume_assignment.set()
            results = [job.result(timeout=10) for job in (first_accept, second_accept)]
    finally:
        event.remove(engine, "before_cursor_execute", before_update)
    assert [result.status_code for result in results] == [200, 409], (waiting_sql, [r.text for r in results])
    assert 'from "user"' in " ".join(waiting_sql.lower().split()), waiting_sql
    with Session(engine) as session:
        active = session.exec(select(InstantOrder.id).where(
            InstantOrder.driver_id == driver["id"],
            InstantOrder.status.in_([S.accepted, S.arriving, S.onboard]),
        )).all()
        assert session.get(InstantOrder, second["id"]).driver_id is None
    assert active == [first["id"]]
    assignment = client.get("/instant/driver/assignment", headers=driver["auth"])
    assert assignment.status_code == 200 and assignment.json()["order_id"] == first["id"], assignment.text


def test_driver_with_active_account_pause_cannot_accept_existing_offer(client, user_factory, fake_redis):
    driver, _, offer = _offered_order(client, user_factory, fake_redis)
    with Session(engine) as session:
        _set_account_pause(session, driver["id"], utcnow() + timedelta(minutes=10))
        session.commit()

    refused = client.post(f"/instant/orders/{offer['id']}/accept", headers=driver["auth"])
    assert refused.status_code == 403, refused.text
    assert "Аккаунт на паузе" in refused.json()["detail"]["ru"]
    with Session(engine) as session:
        order = session.get(InstantOrder, offer["id"])
        assert (order.status, order.driver_id) == (S.offered, None)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны независимые PostgreSQL row locks")
def test_two_couriers_cannot_take_the_same_delivery(client, user_factory):
    couriers = [_make_courier(client, user_factory) for _ in range(2)]
    sender = user_factory("Отправитель одной коробки")
    created = _order(client, sender)
    assert created.status_code == 200, created.text
    pid = created.json()["id"]
    start = threading.Barrier(2)

    def accept(courier):
        start.wait(timeout=5)
        response = client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
        return courier["id"], response

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(accept, courier) for courier in couriers]
        results = [job.result(timeout=15) for job in jobs]
    assert sorted(response.status_code for _, response in results) == [200, 409]
    winner = next(uid for uid, response in results if response.status_code == 200)
    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, pid)
        assert parcel.status == "accepted" and parcel.courier_id == winner
