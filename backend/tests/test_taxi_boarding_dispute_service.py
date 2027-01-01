"""Ошибочная посадка: атомарное решение поддержки, кредит ожидания и границы повтора."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlmodel import Session, select

from app import taxi_boarding_dispute as boarding
from app.db import engine
from app.models import (
    CommissionDebt, Incident, InstantOrder, InstantOrderStatus as S, LedgerEntry, LedgerKind,
    Payment, User, UserRole,
)
from app.timeutil import utcnow


@pytest.fixture
def trip(user_factory):
    passenger = user_factory()["id"]
    driver = user_factory(role=UserRole.driver)["id"]
    admin = user_factory(role=UserRole.admin)["id"]
    now = utcnow() - timedelta(minutes=3)
    with Session(engine) as session:
        order = InstantOrder(
            passenger_id=passenger, driver_id=driver, status=S.onboard,
            accepted_at=now - timedelta(minutes=25), arriving_at=now - timedelta(minutes=14),
            waiting_started_at=now - timedelta(seconds=739), onboard_at=now,
            price_estimate=300, waiting_fee_kop=3500,
        )
        session.add(order)
        session.commit()
        return order.id, passenger, driver, admin


def _resolve(session, cid, admin, revision=1, resolution=boarding.RESTORE, note="Обе стороны подтвердили ошибку до движения"):
    return boarding.resolve_dispute(session, cid, session.get(User, admin), revision, resolution, note)


def test_restore_preserves_wait_history_and_rejects_late_commands(trip, monkeypatch):
    oid, passenger, driver, admin = trip
    audit = []
    monkeypatch.setattr(boarding, "admin_action", lambda *args, **kw: audit.append((args, kw)))
    with Session(engine) as session:
        order = boarding.open_dispute(session, oid, passenger, 0, "Я ещё у подъезда")
        cid, onboard, arrived = order.boarding_dispute_id, order.onboard_at, order.arriving_at
        assert cid and order.boarding_revision == 1 and order.status == S.onboard
        assert boarding.open_dispute(session, oid, passenger, 0).boarding_dispute_id == cid
        with pytest.raises(HTTPException) as exc:
            boarding.guard_order(order, 1)
        assert exc.value.detail["code"] == "boarding_dispute_open"
        for _ in range(2):
            order = boarding.open_dispute(session, oid, driver, 0, "Случайно нажал")
            assert (order.boarding_dispute_id, order.boarding_revision) == (cid, 2)
        with pytest.raises(HTTPException) as exc:
            _resolve(session, cid, admin)
        assert exc.value.status_code == 409
        for _ in range(2):
            case = _resolve(session, cid, admin, 2)
            assert case.status == "resolved" and case.resolved_by == admin and case.resolved_at
            assert case.respondent_statement == "Случайно нажал"
            assert case.taxi_boarding_snapshot["assignment"]["onboard_at"] == onboard.isoformat()
            assert case.taxi_boarding_snapshot["arriving_at"] == arrived.isoformat()
            assert case.taxi_boarding_snapshot["result_revision"] == 3
        assert len(audit) == 1 and audit[0][1]["order_id"] == oid
        session.refresh(order)
        assert order.boarding_dispute_id is None and order.boarding_revision == 3
        assert order.status == S.arriving and order.arriving_at == case.resolved_at
        assert order.onboard_at is None and order.waiting_started_at is None
        assert (order.boarding_wait_elapsed_s, order.waiting_fee_kop) == (739, 3500)
        assert order.price_final is None and order.done_at is None and not order.paid
        for version in (None, 0, 1, 2):
            with pytest.raises(HTTPException) as exc:
                boarding.guard_order(order, version, require_revision=True)
            assert exc.value.status_code == 409
        boarding.guard_order(order, 3, require_revision=True)
        with pytest.raises(HTTPException) as exc:
            _resolve(session, cid, admin, 2, boarding.KEEP)
        assert exc.value.status_code == 409


@pytest.mark.parametrize("second_interval", [None, 42])
def test_second_correction_counts_only_new_confirmed_wait(trip, second_interval):
    oid, passenger, driver, admin = trip
    with Session(engine) as session:
        cid = boarding.open_dispute(session, oid, driver, 0).boarding_dispute_id
        _resolve(session, cid, admin)
        order = session.get(InstantOrder, oid)
        order.status = S.onboard
        order.onboard_at = utcnow()
        if second_interval is not None:
            order.waiting_started_at = order.onboard_at - timedelta(seconds=second_interval)
        session.commit()
        with pytest.raises(HTTPException) as exc:
            boarding.open_dispute(session, oid, passenger, 0)
        assert exc.value.status_code == 409
        next_cid = boarding.open_dispute(session, oid, passenger, 2).boarding_dispute_id
        assert next_cid != cid
        _resolve(session, cid, admin)  # Ответ старого дела не закрывает новое.
        assert session.get(InstantOrder, oid).boarding_dispute_id == next_cid
        _resolve(session, next_cid, admin, 3)
        session.refresh(order)
        assert order.boarding_wait_elapsed_s == 739 + (second_interval or 0)
        assert order.waiting_fee_kop == 3500


@pytest.mark.parametrize("signal", ["driven_km", "stop_started_at", "stop_revision"])
def test_motion_discovered_during_review_blocks_restore_but_support_can_keep(trip, signal):
    oid, _, driver, admin = trip
    with Session(engine) as session:
        order = boarding.open_dispute(session, oid, driver, 0)
        cid, onboard = order.boarding_dispute_id, order.onboard_at
        setattr(order, signal, utcnow() if signal == "stop_started_at" else 1)
        session.commit()
        with pytest.raises(HTTPException) as exc:
            _resolve(session, cid, admin)
        assert exc.value.detail["code"] == "boarding_motion_detected"
        assert session.get(Incident, cid).status == "under_review"
        case = _resolve(session, cid, admin, resolution=boarding.KEEP, note="Поездку подтвердили обе стороны")
        assert case.taxi_boarding_snapshot["motion_at_decision"] is True
        session.refresh(order)
        assert order.status == S.onboard and order.onboard_at == onboard
        assert order.boarding_dispute_id is None and order.boarding_revision == 2
        assert order.price_final is None and order.waiting_fee_kop == 3500


def test_confirmed_empty_car_closes_without_trip_or_charges(trip):
    oid, passenger, _, admin = trip
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.driven_km = 1.75
        order.stop_started_at = utcnow()
        session.commit()
        cid = boarding.open_dispute(session, oid, passenger, 0).boarding_dispute_id
        onboard = order.onboard_at
        for resolution, reason in ((boarding.RESTORE, "Машина двигалась"), (boarding.VOID, " ")):
            with pytest.raises(HTTPException) as exc:
                _resolve(session, cid, admin, resolution=resolution, note=reason)
            assert exc.value.status_code == (409 if resolution == boarding.RESTORE else 422)
        assert session.get(Incident, cid).status == "under_review"
        assert order.boarding_dispute_id == cid and order.waiting_fee_kop == 3500
        for _ in range(2):
            case = _resolve(session, cid, admin, resolution=boarding.VOID, note="Оба подтвердили, что машина ехала пустой")
            assert case.resolution == boarding.VOID and case.resolved_by == admin
        assert case.taxi_boarding_snapshot["assignment"]["onboard_at"] == onboard.isoformat()
        assert case.taxi_boarding_snapshot["waiting_fee_kop"] == 3500
        session.refresh(order)
        assert order.status == S.cancelled and order.cancelled_at == case.resolved_at
        assert (order.cancel_by, order.cancel_reason) == ("support", "boarding_dispute_no_trip")
        assert order.boarding_dispute_id is None and order.boarding_revision == 2
        assert order.onboard_at is order.waiting_started_at is order.stop_started_at is None
        assert order.cancel_fee_kop == order.waiting_fee_kop == 0 and not order.no_show
        assert order.done_at is order.price_final is None and not order.paid
        for table in (Payment, CommissionDebt, LedgerEntry):
            assert not session.exec(select(table.id).where(table.order_id == oid)).all()


def test_confirmed_ride_excludes_review_time_from_an_open_stop(trip, monkeypatch):
    oid, passenger, _, admin = trip
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.stop_started_at = utcnow() - timedelta(minutes=3)
        session.commit()
        cid = boarding.open_dispute(session, oid, passenger, 0).boarding_dispute_id
        case = session.get(Incident, cid)
        confirmed_before = case.created_at - order.stop_started_at
        decided = case.created_at + timedelta(minutes=25)
        monkeypatch.setattr(boarding, "utcnow", lambda: decided)
        for _ in range(2):
            _resolve(session, cid, admin, resolution=boarding.KEEP, note="Поездка и остановка подтверждены")
            assert decided - order.stop_started_at == confirmed_before
        assert order.waiting_fee_kop == 3500 and order.status == S.onboard


def test_void_cannot_rewrite_payment_recorded_during_review(trip):
    oid, passenger, _, admin = trip
    with Session(engine) as session:
        order = boarding.open_dispute(session, oid, passenger, 0)
        cid = order.boarding_dispute_id
        row = Payment(user_id=passenger, order_id=oid, purpose="ride", status="succeeded")
        session.add(row)
        session.commit()
        with pytest.raises(HTTPException) as exc:
            _resolve(session, cid, admin, resolution=boarding.VOID, note="Машина ехала пустой")
        assert exc.value.detail["code"] == "boarding_settlement_review"
        assert row.status == "succeeded" and order.status == S.onboard
        assert session.get(Incident, cid).status == "under_review"


def test_participants_cannot_decide_and_revoked_admin_cannot_use_stale_role(trip, user_factory):
    oid, passenger, driver, admin = trip
    outsider = user_factory()["id"]
    with Session(engine) as session:
        with pytest.raises(HTTPException) as exc:
            boarding.open_dispute(session, oid, outsider, 0)
        assert exc.value.status_code == 403
        cid = boarding.open_dispute(session, oid, driver, 0).boarding_dispute_id
        session.get(User, passenger).role = UserRole.admin
        session.commit()
        for uid in (passenger, driver, outsider):
            with pytest.raises(HTTPException) as exc:
                _resolve(session, cid, uid)
            assert exc.value.status_code == 403
        with pytest.raises(HTTPException) as exc:
            _resolve(session, cid, admin, note="  ")
        assert exc.value.status_code == 422
        session.rollback()
        stale = session.get(User, admin)
        with Session(engine) as other:
            other.get(User, admin).auth_epoch += 1
            other.commit()
        with pytest.raises(HTTPException) as exc:
            boarding.resolve_dispute(session, cid, stale, 1, boarding.RESTORE, "Проверено")
        assert exc.value.status_code == 403
        assert session.get(InstantOrder, oid).boarding_dispute_id == cid


@pytest.mark.parametrize("settled", ["done", "done_at", "paid", "price_final", "payment", "debt", "entry"])
def test_settled_order_requires_separate_review(trip, settled):
    oid, passenger, driver, _ = trip
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        if settled == "payment":
            session.add(Payment(user_id=passenger, order_id=oid, purpose="ride", status="succeeded"))
        elif settled == "debt":
            session.add(CommissionDebt(driver_id=driver, order_id=oid, amount_kop=2400))
        elif settled == "entry":
            session.add(LedgerEntry(driver_id=driver, order_id=oid, kind=LedgerKind.fee, amount_kop=-2400))
        elif settled == "done":
            order.status = S.done
        else:
            setattr(order, settled, {"done_at": utcnow(), "paid": True, "price_final": 0}[settled])
        session.commit()
        with pytest.raises(HTTPException) as exc:
            boarding.open_dispute(session, oid, passenger, 0)
        assert exc.value.status_code == 409
        assert not session.exec(select(Incident).where(Incident.order_id == oid)).all()


def test_concurrent_participants_create_one_case(trip):
    oid, passenger, driver, _ = trip
    barrier = Barrier(2)

    def report(uid):
        with Session(engine) as session:
            barrier.wait(10)
            return boarding.open_dispute(session, oid, uid, 0, str(uid)).boarding_dispute_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(report, (passenger, driver))
    with Session(engine) as session:
        case = session.exec(select(Incident).where(Incident.order_id == oid)).one()
        assert first == second == case.id
        assert {case.description, case.respondent_statement} == {str(passenger), str(driver)}
        assert case.taxi_boarding_revision == 2


def test_competing_support_decisions_have_one_winner(trip, user_factory):
    oid, passenger, _, admin = trip
    other = user_factory(role=UserRole.admin)["id"]
    with Session(engine) as session:
        cid = boarding.open_dispute(session, oid, passenger, 0).boarding_dispute_id
    barrier = Barrier(2)

    def decide(uid, outcome):
        with Session(engine) as session:
            moderator = session.get(User, uid)
            barrier.wait(10)
            try:
                return boarding.resolve_dispute(session, cid, moderator, 1, outcome, "Проверены объяснения").resolution
            except HTTPException as error:
                assert error.status_code == 409
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(decide, (admin, other), (boarding.RESTORE, boarding.KEEP)))
    with Session(engine) as session:
        case = session.get(Incident, cid)
        order = session.get(InstantOrder, oid)
        assert results.count(None) == 1 and case.resolution in results
        assert case.resolved_by == (admin if results[0] else other)
        assert order.status == (S.arriving if results[0] else S.onboard)
        assert order.boarding_dispute_id is None and order.boarding_revision == 2


def test_failed_case_write_rolls_back_return_to_pickup(trip):
    oid, passenger, _, admin = trip
    with Session(engine) as session:
        cid = boarding.open_dispute(session, oid, passenger, 0).boarding_dispute_id

    def fail_on_resolution(session, *_):
        if any(isinstance(row, Incident) and row.status == "resolved" for row in session.dirty):
            raise RuntimeError("incident write failed")

    with Session(engine) as session:
        event.listen(session, "before_flush", fail_on_resolution)
        with pytest.raises(RuntimeError, match="incident write failed"):
            _resolve(session, cid, admin)
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert order.status == S.onboard and order.boarding_dispute_id == cid
        assert order.boarding_revision == 1 and order.boarding_wait_elapsed_s == 0
        assert session.get(Incident, cid).status == "under_review"
