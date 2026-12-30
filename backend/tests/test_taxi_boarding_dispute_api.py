from datetime import timedelta, timezone

import pytest
from sqlmodel import Session, select

from app import cleanup, debt, instant_service, ledger, taxi_boarding_dispute
from app.db import engine
from app.models import CommissionDebt, Incident, InstantOrder, InstantOrderStatus as S, LedgerEntry, UserRole
from app.timeutil import utcnow


@pytest.fixture
def boarding_trip(user_factory, monkeypatch):
    passenger = user_factory("Юлсы")
    driver = user_factory("Водитель", role=UserRole.driver)
    admin = user_factory("Поддержка", role=UserRole.admin)
    now = utcnow()
    monkeypatch.setattr(instant_service, "send_push", lambda *args, **kwargs: None)
    with Session(engine) as session:
        start = now - timedelta(minutes=8)
        order = InstantOrder(
            passenger_id=passenger["id"], driver_id=driver["id"], status=S.onboard,
            accepted_at=start - timedelta(minutes=3), arriving_at=start, onboard_at=now,
            waiting_started_at=start, waiting_fee_kop=instant_service.waiting_fee_kop(start, now),
            from_lat=52.591, from_lng=58.317, to_lat=52.716, to_lng=58.664,
            from_text="Старт стенда", to_text="Финиш стенда", price_estimate=300,
        )
        session.add(order)
        session.commit()
        session.refresh(order)
        return order.id, passenger["auth"], driver["auth"], admin["auth"], now, order.waiting_fee_kop


def test_open_review_blocks_all_finishing_paths_and_allows_ordinary_finish_after_restore(client, boarding_trip):
    oid, passenger, driver, admin, now, confirmed_wait = boarding_trip
    trip = f"/instant/orders/{oid}"
    body = {"expected_boarding_revision": 0}
    first = client.post(trip + "/boarding-dispute", json=body, headers=passenger)
    assert first.status_code == 200, first.text
    case_id = first.json()["boarding_dispute_id"]
    assert first.json()["boarding_revision"] == 1
    same = client.post(trip + "/boarding-dispute", json=body, headers=driver)
    assert same.status_code == 200 and same.json()["boarding_dispute_id"] == case_id
    assert not client.get(trip, headers=passenger).json()["passenger_can_close"]

    expect_blocked = (
        client.post(trip + "/done?boarding_revision=1", headers=driver),
        client.post(trip + "/passenger-done?boarding_revision=1", headers=passenger),
        client.post(trip + "/destination/decline?boarding_revision=1", json={"asked_at": ""}, headers=driver),
        client.post(trip + "/stop?boarding_revision=1", headers=driver),
        client.post(trip + "/cancel?boarding_revision=1", headers=driver),
        client.post(trip + "/cash-received", headers=driver),
        client.get(trip + "/receipt", headers=passenger),
    )
    assert all(response.status_code == 409 for response in expect_blocked), [r.text for r in expect_blocked]
    assert cleanup._close_stale_onboard([oid], now + timedelta(days=1), now) == []
    with Session(engine) as session:
        assert debt.accrue_for_order(session, session.get(InstantOrder, oid)) is None
        assert ledger.settle_instant_order(session, oid, "wallet", 30000) == "skip"
        assert session.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).first() is None
        assert session.exec(select(LedgerEntry).where(LedgerEntry.order_id == oid)).first() is None

    resolution = {"resolution": taxi_boarding_dispute.RESTORE, "expected_boarding_revision": 1,
                  "note": "Обе стороны подтвердили ошибку до движения"}
    resolve = f"/admin/incidents/{case_id}/resolve"
    assert client.post(resolve, json=resolution, headers=driver).status_code == 403
    result = client.post(resolve, json=resolution, headers=admin)
    assert result.status_code == 200, result.text
    assert client.post(resolve, json=resolution, headers=admin).status_code == 200
    restored = client.get(trip, headers=driver).json()
    assert restored["status"] == "arriving" and restored["boarding_revision"] == 2
    assert restored["boarding_dispute_id"] is None
    assert restored["waiting_started_at"] is None and restored["no_show_at"] is None
    assert restored["waiting_fee_kop"] == confirmed_wait
    assert client.post(trip + "/onboard?boarding_revision=1", headers=driver).status_code == 409
    assert client.post(trip + "/onboard", headers=driver).status_code == 409
    reboarded = client.post(trip + "/onboard?boarding_revision=2", headers=driver)
    assert reboarded.status_code == 200 and reboarded.json()["waiting_fee_kop"] == confirmed_wait
    assert client.post(trip + "/done?boarding_revision=1", headers=driver).status_code == 409
    assert client.post(trip + "/done?boarding_revision=2", headers=driver).status_code == 200
    assert client.get(trip + "/receipt", headers=passenger).status_code == 200


def test_new_pickup_fix_keeps_prior_wait_and_excludes_the_dispute_interval(client, boarding_trip, monkeypatch):
    oid, passenger, driver, admin, started, confirmed_wait = boarding_trip
    trip = f"/instant/orders/{oid}"
    case = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger).json()
    resolved_at = started + timedelta(minutes=40)
    monkeypatch.setattr(taxi_boarding_dispute, "utcnow", lambda: resolved_at)
    resolved = client.post(f"/admin/incidents/{case['boarding_dispute_id']}/resolve", json={
        "expected_boarding_revision": 1, "resolution": taxi_boarding_dispute.RESTORE,
        "note": "Пассажир не садился, машина оставалась у подачи",
    }, headers=admin)
    assert resolved.status_code == 200, resolved.text
    instant = resolved_at + timedelta(seconds=10)
    monkeypatch.setattr(instant_service, "utcnow", lambda: instant)
    coords = {"reassigns": 0, "lat": 52.591, "lng": 58.317}
    for measured, confirmed in ((resolved_at - timedelta(seconds=1), False), (instant, True)):
        result = client.post(trip + "/arrived?boarding_revision=2", json={
            **coords, "measured_at": measured.replace(tzinfo=timezone.utc).isoformat(),
        }, headers=driver)
        assert result.status_code == 200, result.text
        assert (result.json()["waiting_started_at"] is not None) == confirmed
    instant += timedelta(minutes=1)
    boarded = client.post(trip + "/onboard?boarding_revision=2", headers=driver)
    assert boarded.status_code == 200, boarded.text
    with Session(engine) as session:
        case_record = session.get(Incident, case["boarding_dispute_id"])
        assert case_record.taxi_boarding_snapshot["waiting_fee_kop"] == confirmed_wait
    expected_increment = instant_service.waiting_fee_kop(
        instant - timedelta(minutes=9), instant,
    ) - confirmed_wait
    assert boarded.json()["waiting_fee_kop"] == confirmed_wait + expected_increment


def test_support_can_close_a_moving_car_without_passenger_and_without_billing(client, boarding_trip):
    oid, passenger, driver, admin, _, confirmed_wait = boarding_trip
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.driven_km = 1.2
        session.add(order)
        session.commit()
    trip = f"/instant/orders/{oid}"
    case = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger).json()
    url = f"/admin/incidents/{case['boarding_dispute_id']}/resolve"
    payload = {"expected_boarding_revision": 1, "note": "Машина уехала, пассажир не сел"}
    restore = client.post(url, json={**payload, "resolution": taxi_boarding_dispute.RESTORE}, headers=admin)
    assert restore.status_code == 409
    payload["resolution"] = taxi_boarding_dispute.VOID
    assert client.post(url, json=payload, headers=admin).status_code == 200
    assert client.post(url, json=payload, headers=admin).status_code == 200
    result = client.get(trip, headers=passenger).json()
    assert result["status"] == "cancelled" and result["cancel_reason"] == "boarding_dispute_no_trip"
    assert not result["no_show"] and result["cancel_fee_kop"] == result["waiting_fee_kop"] == 0
    assert client.get(trip + "/receipt", headers=passenger).status_code == 409
    assert client.post(trip + "/done?boarding_revision=1", headers=driver).status_code == 409
    with Session(engine) as session:
        assert session.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).first() is None
        assert session.exec(select(LedgerEntry).where(LedgerEntry.order_id == oid)).first() is None
        record = session.get(Incident, case["boarding_dispute_id"])
        assert record.taxi_boarding_snapshot["waiting_fee_kop"] == confirmed_wait
