"""Сверка подтверждённой суммы, чека отмены и границ ожидания."""

from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app.config import settings
from app.db import engine
from app.models import CommissionDebt, InstantOrder, InstantOrderStatus as S, Tariff
from app.timeutil import utcnow
import test_money_rules as trip
from test_money_rules import fake_redis as fake_redis


@pytest.fixture
def arrived(client, user_factory, fake_redis, monkeypatch):
    driver, pax, order = trip._offered_order(client, user_factory, "QuoteDriver", "QuotePassenger")
    oid = order["id"]
    path = f"/instant/orders/{oid}"
    for action in ("accept", "arrived"):
        assert client.post(f"{path}/{action}", headers=driver["auth"]).status_code == 200
    now = utcnow()
    monkeypatch.setattr(isv, "utcnow", lambda: now)
    trip._shift(oid, accepted_at=now - timedelta(minutes=settings.cancel_free_minutes),
                waiting_started_at=now)
    return oid, path, driver["auth"], pax["auth"], now


def assert_parts(view, amount):
    parts = view["cancel_fee_parts"]
    assert parts["total_kop"] == amount
    assert sum(parts[key] for key in ("base_kop", "pickup_kop", "waiting_kop")) == amount


def test_free_boundary_has_no_fee_lines(client, arrived):
    oid, path, driver, pax, now = arrived
    for actor in (pax, driver):
        view = client.get(path, headers=actor).json()
        assert view["cancel_fee_now_kop"] == 0
        assert_parts(view, 0)
    cancelled = client.post(path + "/cancel", headers=pax, json={"max_cancel_fee_kop": 0})
    assert cancelled.status_code == 200 and cancelled.json()["cancel_fee_kop"] == 0
    assert_parts(cancelled.json(), 0)


@pytest.mark.parametrize("extra", [0, 1])
def test_cap_and_no_show_balance_to_the_last_kopeck(client, arrived, extra):
    oid, path, driver, pax, now = arrived
    with Session(engine) as session:
        row = session.get(InstantOrder, oid)
        ceiling = session.get(Tariff, row.tariff_id).pickup_max_rub * 100
    assert ceiling > trip.CITY_BASE_KOP
    start = now - timedelta(minutes=settings.wait_free_minutes + settings.no_show_extra_minutes)
    waiting = settings.no_show_extra_minutes * settings.wait_fee_rub_per_min * 100
    trip._shift(oid, accepted_at=start - timedelta(minutes=10),
                waiting_started_at=start + timedelta(microseconds=1),
                pickup_fee_kop=ceiling - trip.CITY_BASE_KOP - waiting + extra * 100)
    url = path + "/cancel"
    assert client.post(url, headers=driver, json={"reason": "no_show"}).status_code == 409
    trip._shift(oid, waiting_started_at=start)
    preview = client.get(path, headers=pax).json()
    assert preview["cancel_fee_now_kop"] == ceiling
    assert_parts(preview, ceiling)
    assert preview["cancel_fee_parts"]["waiting_kop"] == waiting - extra * 100
    for body in ({"reason": "no_show", "max_cancel_fee_kop": 0}, {"reason": "no_show"}):
        closed = client.post(url, headers=driver, json=body).json()
        assert closed["no_show_at"] is None and closed["cancel_fee_now_kop"] == 0
        assert closed["no_show"] and closed["cancel_fee_kop"] == ceiling
        assert_parts(closed, ceiling)
        assert closed["cancel_fee_parts"] == preview["cancel_fee_parts"]
    assert client.get(path, headers=pax).json()["cancel_fee_parts"] == preview["cancel_fee_parts"]


@pytest.mark.parametrize("free", [True, False])
def test_growth_needs_new_confirmation(client, arrived, free):
    oid, path, driver, pax, now = arrived
    if not free:
        trip._shift(oid, accepted_at=now - timedelta(minutes=15),
                    waiting_started_at=now - timedelta(minutes=settings.wait_free_minutes, seconds=59))
    before = client.get(path, headers=pax).json()["cancel_fee_now_kop"]
    assert before == (0 if free else trip.CITY_BASE_KOP)
    trip._shift(oid, accepted_at=now - timedelta(minutes=15),
                waiting_started_at=now - timedelta(minutes=settings.wait_free_minutes + 1))
    refused = client.post(path + "/cancel", headers=pax, json={"max_cancel_fee_kop": before})
    assert refused.status_code == 409
    with Session(engine) as session:
        row = session.get(InstantOrder, oid)
        assert row.status == S.arriving and row.cancelled_at is None and not row.cancel_fee_kop
        assert not session.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).all()
    current = client.get(path, headers=pax).json()
    amount = trip.CITY_BASE_KOP + 100 * settings.wait_fee_rub_per_min
    assert current["cancel_fee_now_kop"] == amount
    assert_parts(current, amount)
    for confirmed in (amount, before):
        result = client.post(path + "/cancel", headers=pax, json={"max_cancel_fee_kop": confirmed})
        assert result.status_code == 200 and result.json()["cancel_fee_kop"] == amount
        assert_parts(result.json(), amount)


@pytest.mark.parametrize("invalid", [-1, 0.5, True, "7000", None])
def test_fee_limit_requires_integer_kopecks(client, arrived, invalid):
    oid, path, _, pax, _ = arrived
    reply = client.post(path + "/cancel", headers=pax, json={"max_cancel_fee_kop": invalid})
    assert reply.status_code == 422
    assert trip._db_order(oid).status == S.arriving


def test_cancel_limit_is_not_the_price(client, arrived):
    oid, path, _, pax, now = arrived
    trip._shift(oid, accepted_at=now - timedelta(minutes=15))
    fee = client.get(path, headers=pax).json()["cancel_fee_now_kop"]
    assert fee > 0
    reply = client.post(path + "/cancel", headers=pax, json={"max_cancel_fee_kop": fee + 1})
    assert reply.status_code == 200 and reply.json()["cancel_fee_kop"] == fee
    assert_parts(reply.json(), fee)


def test_pg_cancel_rechecks_limit_after_lock(client, arrived):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from sqlalchemy import event

    if engine.dialect.name != "postgresql":
        pytest.skip("Проверка блокировки строки требует PostgreSQL")
    oid, path, _, pax, now = arrived
    assert client.get(path, headers=pax).json()["cancel_fee_now_kop"] == 0
    reached = Event()

    def observe(conn, cursor, statement, parameters, context, many):
        if "FROM instantorder" in statement and "FOR UPDATE" in statement:
            reached.set()

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as db:
        row = db.get(InstantOrder, oid, with_for_update=True)
        event.listen(engine, "before_cursor_execute", observe)
        try:
            pending = pool.submit(client.post, path + "/cancel", headers=pax,
                                  json={"max_cancel_fee_kop": 0})
            assert reached.wait(10), "Отмена не попыталась получить замок заказа"
            row.accepted_at = now - timedelta(minutes=15)
            db.commit()
        finally:
            event.remove(engine, "before_cursor_execute", observe)
            db.rollback()
        assert pending.result(timeout=10).status_code == 409
        db.refresh(row)
        assert row.status == S.arriving and row.cancelled_at is None and not row.cancel_fee_kop
    assert client.get(path, headers=pax).json()["cancel_fee_now_kop"] > 0

@pytest.mark.parametrize("body", [None, {}, {"reason": "other"}, {"reason": "scheduled_cancel"}])
def test_legacy_cancel_cannot_commit_unconfirmed_fee(client, arrived, body):
    oid, path, _, pax, now = arrived
    assert client.get(path, headers=pax).json()["cancel_fee_now_kop"] == 0
    trip._shift(oid, accepted_at=now - timedelta(minutes=15),
                waiting_started_at=now - timedelta(minutes=settings.wait_free_minutes + 1))
    assert client.post(path + "/cancel", headers=pax, json=body).status_code == 409
    assert client.post(f"/instant/scheduled/{oid}/cancel", headers=pax).status_code == 409
    row = trip._db_order(oid)
    assert row.status == S.arriving and row.cancelled_at is None and not row.cancel_fee_kop


def test_legacy_free_cancel_and_retry_stay_free(client, arrived):
    oid, path, _, pax, _ = arrived
    assert client.post(f"/instant/scheduled/{oid}/cancel", headers=pax).status_code == 409
    for body in ({}, {"reason": "other"}):
        response = client.post(path + "/cancel", headers=pax, json=body)
        assert response.status_code == 200
        assert response.json()["cancel_fee_kop"] == 0
    assert trip._db_order(oid).status == S.cancelled
