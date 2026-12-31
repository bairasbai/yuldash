from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

from app import cleanup, debt, instant_service, ledger, livepos, services, taxi_boarding_dispute
from app.db import engine
from app.models import CommissionDebt, Incident, InstantOrder, InstantOrderStatus as S, LedgerEntry, Tariff, User, UserRole
from app.routers import instant as instant_routes
from app.timeutil import utcnow
from test_instant import fake_redis  # noqa: F401 — фикстура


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


def test_open_dispute_blocks_payment_method_from_a_stale_order(client, boarding_trip, monkeypatch):
    oid, passenger, _, admin, _, _ = boarding_trip
    notices = []
    monkeypatch.setattr(services, "push_bilingual", lambda *_args, **_kwargs: notices.append("payment"))
    trip = f"/instant/orders/{oid}"
    with Session(engine, expire_on_commit=False) as payment_session:
        stale_order = payment_session.get(InstantOrder, oid)
        rider = payment_session.get(User, stale_order.passenger_id)
        assert stale_order.boarding_dispute_id is None
        payment_session.commit()

        opened = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger)
        assert opened.status_code == 200, opened.text
        with pytest.raises(HTTPException) as caught:
            instant_routes.set_payment_method(
                oid, instant_routes.PaymentMethodIn(method="cash"), rider, payment_session,
            )
        assert caught.value.status_code == 409
        assert not notices
        payment_session.rollback()

    case = opened.json()
    resolved = client.post(f"/admin/incidents/{case['boarding_dispute_id']}/resolve", json={
        "expected_boarding_revision": 1, "resolution": taxi_boarding_dispute.KEEP,
        "note": "Участники подтвердили, что поездка состоялась",
    }, headers=admin)
    assert resolved.status_code == 200, resolved.text
    saved = client.post(trip + "/payment", json={"method": "cash"}, headers=passenger)
    assert saved.status_code == 200 and saved.json() == {"payment_method": "cash", "changed": True}
    assert notices == ["payment"]


def test_open_dispute_and_completion_cannot_both_succeed(client, boarding_trip):
    oid, passenger, driver, _, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    start = Barrier(2)

    def open_case():
        start.wait(10)
        return client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger)

    def finish():
        start.wait(10)
        return client.post(trip + "/done?boarding_revision=0", headers=driver)

    with ThreadPoolExecutor(max_workers=2) as pool:
        case_result = pool.submit(open_case)
        finish_result = pool.submit(finish)
        opened, finished = case_result.result(), finish_result.result()

    assert sorted((opened.status_code, finished.status_code)) == [200, 409]
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        cases = session.exec(select(Incident).where(Incident.order_id == oid)).all()
        if opened.status_code == 200:
            assert order.status == S.onboard and order.price_final is None
            assert len(cases) == 1 and order.boarding_dispute_id == cases[0].id
            assert session.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).first() is None
        else:
            assert order.status == S.done and order.price_final is not None
            assert not cases and order.boarding_dispute_id is None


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
    assert boarded.json()["boarding_reviewed"] is False
    reopened = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 2}, headers=driver)
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["boarding_dispute_id"] != case["boarding_dispute_id"]


def test_confirmed_ride_resumes_and_cannot_open_a_second_case(client, boarding_trip):
    oid, passenger, driver, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    opened = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger)
    assert opened.status_code == 200, opened.text
    case_id = opened.json()["boarding_dispute_id"]
    decided = client.post(f"/admin/incidents/{case_id}/resolve", json={
        "expected_boarding_revision": 1, "resolution": taxi_boarding_dispute.KEEP,
        "note": "Участники подтвердили состоявшуюся поездку",
    }, headers=admin)
    assert decided.status_code == 200, decided.text
    for actor in (passenger, driver):
        current = client.get(trip, headers=actor).json()
        assert current["status"] == "onboard" and current["boarding_dispute_id"] is None
        assert current["boarding_reviewed"] is True and current["boarding_revision"] == 2
        repeated = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 2}, headers=actor)
        assert repeated.status_code == 409, repeated.text
    with Session(engine) as session:
        cases = session.exec(select(Incident).where(Incident.order_id == oid)).all()
        assert len(cases) == 1 and cases[0].id == case_id and cases[0].resolution == taxi_boarding_dispute.KEEP
    finished = client.post(trip + "/done?boarding_revision=2", headers=driver)
    assert finished.status_code == 200, finished.text
    assert finished.json()["boarding_reviewed"] is True


@pytest.mark.parametrize("resolution", [taxi_boarding_dispute.RESTORE, taxi_boarding_dispute.KEEP])
def test_destination_preview_after_boarding_review_is_read_only(client, boarding_trip, monkeypatch, resolution):
    oid, passenger, _, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    destination = trip + "/destination"
    body = {"to_lat": 52.702, "to_lng": 58.683, "to_text": "Другой финиш стенда"}
    preview = {**body, "preview": True}
    monkeypatch.setattr(instant_service, "destination_quote",
                        lambda *_args: {"ok": True, "price": 350, "needs_driver_ok": False})

    opened = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger)
    assert opened.status_code == 200, opened.text
    case_id = opened.json()["boarding_dispute_id"]
    assert client.post(destination, json=preview, headers=passenger).status_code == 409
    decided = client.post(f"/admin/incidents/{case_id}/resolve", json={
        "expected_boarding_revision": 1, "resolution": resolution, "note": "Проверили обстоятельства посадки",
    }, headers=admin)
    assert decided.status_code == 200, decided.text
    assert client.post(destination + "?boarding_revision=1", json=preview, headers=passenger).status_code == 409

    quoted = client.post(destination, json=preview, headers=passenger)
    assert quoted.status_code == 200, quoted.text
    assert quoted.json()["applied"] is False
    assert client.post(destination, json=body, headers=passenger).status_code == 409
    current = client.get(trip, headers=passenger).json()
    assert current["to_text"] == "Финиш стенда"
    assert current["destination_changes"] == 0
    assert current["pending_destination"] is None


def _open_timed_boarding_review(client, boarding_trip, restore_first, *, travel_seconds=180, review_minutes=25):
    oid, passenger, driver, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    body = {"expected_boarding_revision": 0}
    if restore_first:
        opened = client.post(trip + "/boarding-dispute", json=body, headers=passenger)
        assert opened.status_code == 200, opened.text
        case_id = opened.json()["boarding_dispute_id"]
        restored = client.post(f"/admin/incidents/{case_id}/resolve", json={
            "expected_boarding_revision": 1, "resolution": taxi_boarding_dispute.RESTORE,
            "note": "До первой отметки поездка не началась",
        }, headers=admin)
        assert restored.status_code == 200, restored.text
        reboarded = client.post(trip + "/onboard?boarding_revision=2", headers=driver)
        assert reboarded.status_code == 200, reboarded.text
        body["expected_boarding_revision"] = reboarded.json()["boarding_revision"]

    opened = client.post(trip + "/boarding-dispute", json=body, headers=passenger)
    assert opened.status_code == 200, opened.text
    case_id = opened.json()["boarding_dispute_id"]
    repeated = client.post(trip + "/boarding-dispute", json=body, headers=driver)
    assert repeated.status_code == 200 and repeated.json()["boarding_dispute_id"] == case_id

    with Session(engine) as session:
        onboard_at = session.get(InstantOrder, oid).onboard_at
        case = session.get(Incident, case_id)
        case.created_at = onboard_at + timedelta(seconds=travel_seconds)
        decided_at = case.created_at + timedelta(minutes=review_minutes)
        session.add(case)
        session.commit()
        return case_id, case.taxi_boarding_revision, onboard_at, decided_at


@pytest.mark.parametrize("restore_first,after_review,review_minutes,close_slack", [
    (False, 0, 25, 10), (True, 2, 25, 10), (False, 0, 50, 45),
])
def test_reviewed_boarding_price_excludes_only_review_time(
    client, boarding_trip, monkeypatch, restore_first, after_review, review_minutes, close_slack,
):
    oid, passenger, driver, admin, _, confirmed_wait = boarding_trip
    trip = f"/instant/orders/{oid}"
    case_id, revision, onboard_at, decided_at = _open_timed_boarding_review(
        client, boarding_trip, restore_first, review_minutes=review_minutes,
    )
    changed = {"to_lat": 52.702, "to_lng": 58.683, "to_text": "Другой финиш стенда"}
    preview = {**changed, "preview": True}
    early_finish = {"asked_at": "", "reason": "other"}

    assert client.post(trip + "/destination", json=preview, headers=passenger).status_code == 409
    assert client.post(trip + "/waypoints/preview", json={"waypoints": []}, headers=passenger).status_code == 409
    assert client.post(trip + f"/destination/decline?boarding_revision={revision}", json=early_finish,
                       headers=driver).status_code == 409

    resolution = {"expected_boarding_revision": revision, "resolution": taxi_boarding_dispute.KEEP,
                  "note": "Участники подтвердили поездку"}
    resolve = f"/admin/incidents/{case_id}/resolve"
    monkeypatch.setattr(taxi_boarding_dispute, "utcnow", lambda: decided_at)
    result = client.post(resolve, json=resolution, headers=admin)
    assert result.status_code == 200, result.text

    now = decided_at + timedelta(minutes=after_review)
    monkeypatch.setattr(taxi_boarding_dispute, "utcnow", lambda: now)
    monkeypatch.setattr(instant_service, "utcnow", lambda: now)
    monkeypatch.setattr(instant_service.settings, "taxi_passenger_close_slack_min", close_slack)
    with Session(engine) as session:
        tariff = Tariff(per_min=10, active=False)
        session.add(tariff)
        session.commit()
        session.refresh(tariff)
    monkeypatch.setattr(instant_service, "active_tariff", lambda *_args: tariff)
    monkeypatch.setattr(instant_service.pricing, "route_metrics",
                        lambda *_args, **_kwargs: instant_service.pricing.RouteMetrics(2.0, 4.0))
    assert client.post(resolve, json=resolution, headers=admin).status_code == 200
    assert client.get(trip, headers=passenger).json()["passenger_can_close"] is True

    # Синтетический тариф 10 ₽/мин. У нового адреса ещё 4 минуты пути.
    priced_minutes = 3 + after_review + 4
    expected_eta = priced_minutes + review_minutes
    previews = []
    for path, body in (("/destination", preview), ("/waypoints/preview", {"waypoints": []})):
        quoted = client.post(trip + path, json=body, headers=passenger)
        assert quoted.status_code == 200, quoted.text
        assert quoted.json()["total_kop"] == priced_minutes * 1000 and quoted.json()["applied"] is False
        previews.append(quoted.json()["eta_min"])

    current_revision = revision + 1
    applied = client.post(trip + f"/destination?boarding_revision={current_revision}",
                          json={**changed, "max_price_kop": priced_minutes * 1000}, headers=passenger)
    assert applied.status_code == 200, applied.text
    applied_order = applied.json()["order"]
    assert applied.json()["applied"] is True and applied_order["ride_price"] == priced_minutes * 10
    assert applied_order["passenger_can_close"] is False
    assert previews == [expected_eta, expected_eta]
    assert applied_order["eta_min"] == expected_eta
    finished = client.post(trip + f"/destination/decline?boarding_revision={current_revision}",
                           json=early_finish, headers=driver)
    assert finished.status_code == 200, finished.text
    assert finished.json()["order"]["ride_price"] == (3 + after_review) * 10
    assert finished.json()["order"]["waiting_fee_kop"] == confirmed_wait
    assert finished.json()["order"]["price_final"] == (3 + after_review) * 10 + confirmed_wait // 100
    assert client.post(trip + f"/destination/decline?boarding_revision={current_revision}",
                       json=early_finish, headers=driver).status_code == 409
    with Session(engine) as session:
        assert session.get(InstantOrder, oid).onboard_at == onboard_at
        assert session.get(Incident, case_id).resolved_at == decided_at


@pytest.mark.parametrize("travel_seconds,per_min,expected_rub", [(250, 6, 20), (140, 15, 40)])
def test_reviewed_boarding_price_keeps_rounding(client, boarding_trip, monkeypatch, travel_seconds, per_min, expected_rub):
    oid, passenger, driver, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    case_id, revision, _, decided_at = _open_timed_boarding_review(
        client, boarding_trip, False, travel_seconds=travel_seconds,
    )
    monkeypatch.setattr(taxi_boarding_dispute, "utcnow", lambda: decided_at)
    monkeypatch.setattr(instant_service, "utcnow", lambda: decided_at)
    monkeypatch.setattr(instant_service, "active_tariff", lambda *_args: Tariff(per_min=per_min))
    monkeypatch.setattr(instant_service.pricing, "route_metrics",
                        lambda *_args, **_kwargs: instant_service.pricing.RouteMetrics(2.0, 0.0))
    resolved = client.post(f"/admin/incidents/{case_id}/resolve", json={
        "expected_boarding_revision": revision, "resolution": taxi_boarding_dispute.KEEP,
        "note": "Посадка подтверждена",
    }, headers=admin)
    assert resolved.status_code == 200, resolved.text

    preview = {"to_lat": 52.702, "to_lng": 58.683, "preview": True}
    quoted = client.post(trip + "/destination", json=preview, headers=passenger)
    assert quoted.status_code == 200, quoted.text
    finished = client.post(trip + f"/destination/decline?boarding_revision={revision + 1}",
                           json={"asked_at": ""}, headers=driver)
    assert finished.status_code == 200, finished.text
    assert (quoted.json()["total_kop"], finished.json()["order"]["ride_price"]) == (expected_rub * 100, expected_rub)


@pytest.mark.parametrize("missing_onboard_at", [False, True])
def test_reviewed_boarding_price_requires_the_current_case(client, boarding_trip, monkeypatch, missing_onboard_at):
    oid, passenger, driver, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    case_id, revision, _, decided_at = _open_timed_boarding_review(client, boarding_trip, False)
    monkeypatch.setattr(taxi_boarding_dispute, "utcnow", lambda: decided_at)
    monkeypatch.setattr(instant_service, "utcnow", lambda: decided_at)
    resolved = client.post(f"/admin/incidents/{case_id}/resolve", json={
        "expected_boarding_revision": revision, "resolution": taxi_boarding_dispute.KEEP,
        "note": "Участники подтвердили поездку",
    }, headers=admin)
    assert resolved.status_code == 200, resolved.text
    with Session(engine) as session:
        if missing_onboard_at:
            order = session.get(InstantOrder, oid)
            order.onboard_at = None
            session.add(order)
        else:
            case = session.get(Incident, case_id)
            case.taxi_boarding_snapshot = {**case.taxi_boarding_snapshot, "assignment": {}}
            session.add(case)
        session.commit()

    monkeypatch.setattr(instant_service.pricing, "route_metrics",
                        lambda *_args, **_kwargs: instant_service.pricing.RouteMetrics(2.0, 4.0))
    preview = {"to_lat": 52.702, "to_lng": 58.683, "preview": True}
    quoted = client.post(trip + "/destination", json=preview, headers=passenger)
    assert quoted.status_code == 409, quoted.text
    finished = client.post(trip + f"/destination/decline?boarding_revision={revision + 1}",
                           json={"asked_at": ""}, headers=driver)
    assert finished.status_code == 409, finished.text
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert order.status == S.onboard and order.price_final is None and order.done_at is None


def test_support_can_close_a_moving_car_without_passenger_and_without_billing(client, boarding_trip, caplog):
    oid, passenger, driver, admin, _, confirmed_wait = boarding_trip
    asked_at = utcnow()
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.driven_km = 1.2
        order.pending_to_lat, order.pending_to_lng = 52.8, 58.9
        order.pending_to_text, order.pending_asked_at = "Изменённый финиш", asked_at
        session.add(order)
        session.commit()
    trip = f"/instant/orders/{oid}"
    case = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger).json()
    url = f"/admin/incidents/{case['boarding_dispute_id']}/resolve"
    payload = {"expected_boarding_revision": 1, "note": "Машина уехала, пассажир не сел"}
    restore = client.post(url, json={**payload, "resolution": taxi_boarding_dispute.RESTORE}, headers=admin)
    assert restore.status_code == 409
    payload["resolution"] = taxi_boarding_dispute.VOID
    with caplog.at_level("INFO", logger="yuldash"):
        assert client.post(url, json=payload, headers=admin).status_code == 200
        assert client.post(url, json=payload, headers=admin).status_code == 200
    audit = [record.getMessage() for record in caplog.records if "[ADMIN]" in record.getMessage()]
    assert len(audit) == 1
    assert "incident.resolve" in audit[0] and f"order_id={oid}" in audit[0]
    assert f"resolution={taxi_boarding_dispute.VOID}" in audit[0]
    result = client.get(trip, headers=passenger).json()
    assert result["status"] == "cancelled" and result["cancel_reason"] == "boarding_dispute_no_trip"
    assert not result["no_show"] and result["cancel_fee_kop"] == result["waiting_fee_kop"] == 0
    assert client.get(trip + "/receipt", headers=passenger).status_code == 409
    assert client.post(trip + "/done?boarding_revision=1", headers=driver).status_code == 409
    for action in ("accept", "decline"):
        response = client.post(trip + f"/destination/{action}?boarding_revision=2",
                               json={"asked_at": asked_at.isoformat()}, headers=driver)
        assert response.status_code == 409, response.text
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert order.to_text == "Финиш стенда"
        assert order.pending_to_lat is None and order.pending_asked_at is None
        assert session.exec(select(CommissionDebt).where(CommissionDebt.order_id == oid)).first() is None
        assert session.exec(select(LedgerEntry).where(LedgerEntry.order_id == oid)).first() is None
        record = session.get(Incident, case["boarding_dispute_id"])
        assert record.taxi_boarding_snapshot["waiting_fee_kop"] == confirmed_wait


@pytest.mark.timeout(30)
@pytest.mark.usefixtures("fake_redis")
@pytest.mark.parametrize("first_onboard_frame", [None, 15])
def test_open_socket_does_not_bill_the_pickup_approach(client, boarding_trip, first_onboard_frame):
    oid, passenger, driver, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        order.status, order.onboard_at = S.arriving, None
        session.commit()

    ws_url = f"/ws/instant/{oid}/location"
    with client.websocket_connect(ws_url) as passenger_ws:
        passenger_ws.send_json({"type": "auth", "token": passenger["Authorization"].split()[1]})
        with client.websocket_connect(ws_url) as driver_ws:
            driver_ws.send_json({"type": "auth", "token": driver["Authorization"].split()[1]})

            def send_point(index):
                driver_ws.send_json({"type": "loc", "lat": 52.591 + index * 0.00001, "lng": 58.317, "ts": index})
                assert passenger_ws.receive_json()["ts"] == index

            for frame in range(1, 15):
                send_point(frame)
            assert client.post(trip + "/onboard", headers=driver).status_code == 200
            if first_onboard_frame is not None:
                send_point(first_onboard_frame)

    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert order.driven_km == 0
        assert instant_service._boarding_position(order) is None
    case = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger).json()
    resolved = client.post(f"/admin/incidents/{case['boarding_dispute_id']}/resolve", json={
        "expected_boarding_revision": 1, "resolution": taxi_boarding_dispute.RESTORE,
        "note": "Машина оставалась у места подачи после отметки",
    }, headers=admin)
    assert resolved.status_code == 200, resolved.text


@pytest.mark.timeout(30)
@pytest.mark.usefixtures("fake_redis")
def test_motion_during_review_is_seen_before_the_socket_closes(client, boarding_trip):
    oid, passenger, driver, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    pending = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger).json()
    ws_url = f"/ws/instant/{oid}/location"
    with client.websocket_connect(ws_url) as passenger_ws:
        passenger_ws.send_json({"type": "auth", "token": passenger["Authorization"].split()[1]})
        with client.websocket_connect(ws_url) as driver_ws:
            driver_ws.send_json({"type": "auth", "token": driver["Authorization"].split()[1]})
            for index, lat in enumerate((52.591, 52.59101, 52.59099, 52.5911)):
                driver_ws.send_json({"type": "loc", "lat": lat, "lng": 58.317, "ts": index})
                assert passenger_ws.receive_json()["lat"] == lat
                with Session(engine) as session:
                    moved = taxi_boarding_dispute.motion_detected(session.get(InstantOrder, oid))
                    assert moved == (index == 3)
            response = client.post(f"/admin/incidents/{pending['boarding_dispute_id']}/resolve", json={
                "expected_boarding_revision": 1, "resolution": taxi_boarding_dispute.RESTORE,
                "note": "Попытка восстановления при наличии движения",
            }, headers=admin)
            assert response.status_code == 409 and response.json()["detail"]["code"] == "boarding_motion_detected"


@pytest.mark.usefixtures("fake_redis")
def test_repeat_boarding_does_not_read_the_previous_boarding_position(client, boarding_trip):
    oid, passenger, driver, admin, _, _ = boarding_trip
    trip = f"/instant/orders/{oid}"
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        previous_kind = livepos.taxi_boarding_position_kind(
            order.driver_id, order.accepted_at, order.reassigns, order.onboard_at,
        )
        old_point = (order.to_lat, order.to_lng)
        livepos.livepos_set("order", oid, *old_point)
        livepos.livepos_set(previous_kind, oid, *old_point)
        assert instant_service.can_change_destination(order) == "almost_there"
    case = client.post(trip + "/boarding-dispute", json={"expected_boarding_revision": 0}, headers=passenger).json()
    assert client.post(f"/admin/incidents/{case['boarding_dispute_id']}/resolve", json={
        "expected_boarding_revision": 1, "resolution": taxi_boarding_dispute.RESTORE,
        "note": "Машина оставалась у места подачи после отметки",
    }, headers=admin).status_code == 200
    assert client.post(trip + "/onboard?boarding_revision=2", headers=driver).status_code == 200
    with Session(engine) as session:
        order = session.get(InstantOrder, oid)
        assert instant_service.can_change_destination(order) is None
        assert instant_service._boarding_position(order) is None
        assert instant_service._driven_km_so_far(order, None) == 0.0
        current_kind = livepos.taxi_boarding_position_kind(
            order.driver_id, order.accepted_at, order.reassigns, order.onboard_at,
        )
        livepos.livepos_set(current_kind, oid, order.from_lat + 0.001, order.from_lng)
        assert 0.0 < instant_service._driven_km_so_far(order, instant_service._boarding_position(order)) < 0.3
