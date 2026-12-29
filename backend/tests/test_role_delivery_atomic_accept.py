"""Parcel assignment and waiting changes are atomic."""
from conftest import upload_evidence
from test_parcels import _create_parcel
from test_courier import _make_courier, _order
from app.config import settings
from app.db import engine
from app.models import Notification, ParcelDelivery
from app.routers import courier as courier_routes
from app.timeutil import utcnow
from sqlalchemy import event
from sqlmodel import Session, select
from datetime import datetime, timedelta
from fastapi import HTTPException
import pytest


def test_rejected_evidence_leaves_parcel_available_to_another_carrier(client, user_factory):
    sender, first, second, photo_owner = [user_factory() for _ in range(4)]
    photo = upload_evidence(client, photo_owner["auth"])
    created = _create_parcel(client, sender)
    assert created.status_code == 200, created.text
    pid = created.json()["id"]
    rejected = client.post(f"/parcels/{pid}/accept", headers=first["auth"],
                           json={"pickup_photo_url": photo})
    assert rejected.status_code == 403, rejected.text
    mine = client.get("/parcels/mine", headers=sender["auth"])
    assert mine.status_code == 200, mine.text
    parcel = next(p for p in mine.json() if p["id"] == pid)
    assert parcel["status"] == "created", parcel
    accepted = client.post(f"/parcels/{pid}/accept", headers=second["auth"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["courier_id"] == second["id"]


@pytest.mark.parametrize("work_city,expected_fee", [("Сибай", 7_000), ("", 0)])
def test_accept_rolls_back_courier_pickup_and_photo_if_commit_fails(
        client, user_factory, monkeypatch, work_city, expected_fee):
    monkeypatch.setattr(settings, "courier_enabled", True)
    carrier = _make_courier(client, user_factory)
    sender = user_factory()
    online = client.post("/courier/online", headers=carrier["auth"], json={"zone": "region", "work_city": work_city})
    assert online.status_code == 200, online.text
    photo = upload_evidence(client, carrier["auth"])
    created = _order(client, sender)
    assert created.status_code == 200, created.text
    parcel_id = created.json()["id"]
    base_price = created.json()["price_kop"]
    monkeypatch.setattr(courier_routes, "courier_pickup_fee_kop", lambda distance, zone: 7_000)

    def fail_after_flush(session):
        row = session.get(ParcelDelivery, parcel_id)
        if row.courier_id != carrier["id"] or row.pickup_photo_url != photo:
            return
        session.flush()
        assert row.status == "accepted" and row.accepted_at is not None
        assert row.pickup_photo_url == photo and row.pickup_pending is False
        assert row.pickup_fee_kop == expected_fee
        assert row.delivery_price_kop == base_price + expected_fee
        raise HTTPException(status_code=503, detail="Synthetic assignment write failure")

    event.listen(Session, "before_commit", fail_after_flush)
    try:
        failed = client.post(f"/parcels/{parcel_id}/accept", headers=carrier["auth"],
                             json={"pickup_photo_url": photo})
    finally:
        event.remove(Session, "before_commit", fail_after_flush)
    assert failed.status_code == 503, failed.text
    assert failed.json()["detail"] == "Synthetic assignment write failure"

    with Session(engine) as session:
        row = session.get(ParcelDelivery, parcel_id)
        assert (row.status, row.courier_id, row.accepted_at) == ("created", None, None)
        assert row.pickup_photo_url == "" and row.pickup_pending is True
        assert row.pickup_fee_kop == 0 and row.pickup_km == 0
        assert row.delivery_price_kop == base_price
        notes = session.exec(select(Notification.id).where(
            Notification.user_id == sender["id"], Notification.type == "parcel",
            Notification.ref_kind == "parcel", Notification.ref_id == parcel_id,
        )).all()
        assert notes == []

    retried = client.post(f"/parcels/{parcel_id}/accept", headers=carrier["auth"],
                          json={"pickup_photo_url": photo})
    assert retried.status_code == 200, retried.text
    assert (retried.json()["courier_id"], retried.json()["price_kop"]) == (carrier["id"], base_price + expected_fee)
    with Session(engine) as session:
        row = session.get(ParcelDelivery, parcel_id)
        assert row.pickup_photo_url == photo and row.pickup_fee_kop == expected_fee


@pytest.mark.parametrize("target,photo_field", [("in_transit", "pickup_photo_url"),
                                               ("delivered", "delivery_photo_url")])
def test_rejected_status_photo_does_not_stop_paid_waiting(client, user_factory, monkeypatch,
                                                       target, photo_field):
    monkeypatch.setattr(settings, "courier_enabled", True)
    courier = _make_courier(client, user_factory)
    sender, owner = user_factory(), user_factory()
    photo = upload_evidence(client, owner["auth"])
    created = _order(client, sender)
    assert created.status_code == 200, created.text
    pid, code = created.json()["id"], created.json()["confirm_code"]
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"]).status_code == 200
    if target == "delivered":
        assert client.post(f"/parcels/{pid}/status", headers=courier["auth"],
                           json={"status": "in_transit"}).status_code == 200
    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, pid)
        parcel.waiting_started_at = utcnow() - timedelta(minutes=8)
        session.add(parcel)
        session.commit()
    result = client.post(f"/parcels/{pid}/status", headers=courier["auth"],
                         json={"status": target, "code": code, photo_field: photo})
    assert result.status_code == 403, result.text
    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, pid)
        assert parcel.waiting_started_at is not None
        assert parcel.status == ("accepted" if target == "in_transit" else "in_transit")


def test_failed_delivery_finalization_rolls_back_calculated_waiting(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "arrival_verify_enabled", False)
    carrier = _make_courier(client, user_factory)
    created = _order(client, user_factory())
    assert created.status_code == 200, created.text
    parcel_id, confirm_code = created.json()["id"], created.json()["confirm_code"]
    url = f"/parcels/{parcel_id}"
    accepted = client.post(f"{url}/accept", headers=carrier["auth"])
    assert accepted.status_code == 200, accepted.text
    picked_up = client.post(f"{url}/status", headers=carrier["auth"], json={"status": "in_transit"})
    assert picked_up.status_code == 200, picked_up.text
    arrived = client.post(f"{url}/arrived", headers=carrier["auth"])
    assert arrived.status_code == 200, arrived.text
    assert arrived.json()["where"] == "receiver"

    base_price_kop = picked_up.json()["price_kop"]
    waiting_started_at = datetime.fromisoformat(arrived.json()["waiting_started_at"])
    now = waiting_started_at + timedelta(minutes=settings.wait_free_minutes + 2)
    monkeypatch.setattr(courier_routes, "utcnow", lambda: now)
    expected_waiting_kop = 100 * min(2 * settings.wait_fee_rub_per_min, settings.wait_fee_cap_rub)
    assert expected_waiting_kop > 0
    finalize = courier_routes.finalize_commission_kop

    def fail_after_calculation(session, parcel, now):
        finalize(session, parcel, now)
        session.flush()
        assert parcel.status == "delivered"
        assert parcel.waiting_started_at is None
        assert parcel.waiting_receiver_kop == expected_waiting_kop
        assert parcel.delivery_price_kop == base_price_kop + expected_waiting_kop
        raise HTTPException(status_code=503, detail="Synthetic failure before final commit")

    monkeypatch.setattr(courier_routes, "finalize_commission_kop", fail_after_calculation)
    failed = client.post(f"{url}/status", headers=carrier["auth"],
                         json={"status": "delivered", "code": confirm_code})
    assert failed.status_code == 503, failed.text
    assert failed.json()["detail"] == "Synthetic failure before final commit"

    with Session(engine) as session:
        row = session.get(ParcelDelivery, parcel_id)
        assert (row.status, row.courier_id) == ("in_transit", carrier["id"])
        assert row.delivered_at is None
        assert row.waiting_started_at == waiting_started_at
        assert row.waiting_sender_kop == row.waiting_receiver_kop == 0
        assert row.delivery_price_kop == base_price_kop


@pytest.mark.parametrize("release_by", ["courier", "admin", "timeout"])
@pytest.mark.parametrize("old_pickup,new_pickup", [(7_000, 0), (0, 7_000)])
def test_reassignment_freezes_quote_and_preserves_each_couriers_costs(
        client, user_factory, monkeypatch, release_by, old_pickup, new_pickup):
    from app.instant_service import capped_waiting_kop
    from app.models import UserRole
    from app.parcel_reassignment import ParcelCourierRelease
    from app.taxi_worker import close_stuck_parcels

    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "arrival_verify_enabled", False)
    sender = user_factory()
    admin = user_factory(role=UserRole.admin)
    first = _make_courier(client, user_factory)
    second = _make_courier(client, user_factory)
    for courier, city in [(first, "Сибай"), (second, "Уфа")]:
        online = client.post("/courier/online", headers=courier["auth"],
                             json={"zone": "region", "work_city": city})
        assert online.status_code == 200, online.text
    action_fees = iter([old_pickup, new_pickup])
    monkeypatch.setattr(courier_routes, "courier_pickup_fee_kop", lambda _dist, _zone: next(action_fees))
    created = _order(client, sender)
    assert created.status_code == 200, created.text
    pid, base, code = (created.json()[key] for key in ("id", "price_kop", "confirm_code"))

    def sender_card():
        response = client.get("/parcels/mine", headers=sender["auth"])
        assert response.status_code == 200, response.text
        return next(parcel for parcel in response.json() if parcel["id"] == pid)

    accepted = client.post(f"/parcels/{pid}/accept", headers=first["auth"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["price_kop"] == base + old_pickup
    assert client.post(f"/parcels/{pid}/arrived", headers=first["auth"]).status_code == 200
    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        old_wait_start = utcnow() - timedelta(hours=settings.parcel_stuck_hours + 1)
        row.created_at = row.accepted_at = row.waiting_started_at = old_wait_start
        session.commit()

    frozen = sender_card()["price_kop"]
    assert frozen == base + old_pickup
    if release_by == "timeout":
        with Session(engine) as session:
            assert pid in close_stuck_parcels(session, dry_run=True)
            assert session.get(ParcelDelivery, pid).courier_id == first["id"]
            assert pid in close_stuck_parcels(session)
    else:
        url = (f"/parcels/{pid}/release" if release_by == "courier"
               else f"/admin/parcels/{pid}/release-courier")
        auth = first["auth"] if release_by == "courier" else admin["auth"]
        response = client.post(url, headers=auth)
        assert response.status_code == 200, response.text
        if release_by == "admin":
            assert client.post(url, headers=auth).json()["already"] is True

    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        assert row.status == "created" and row.courier_id is None and row.pickup_pending
        assert (row.pickup_fee_kop, row.waiting_sender_kop, row.waiting_receiver_kop) == (0, 0, 0)
        assert row.waiting_started_at is None and row.pickup_km == 0
        old = session.exec(select(ParcelCourierRelease).where(ParcelCourierRelease.parcel_id == pid)).one()
        assert (old.source, old.courier_id, old.pickup_fee_kop) == (release_by, first["id"], old_pickup)
        assert old.waiting_started_at == old_wait_start
        assert old.open_waiting_kop == capped_waiting_kop(0, old_wait_start, old.released_at)
        assert old.service_price_kop == base
        # Bring the synthetic order back into the active feed after testing timeout.
        row.created_at = utcnow()
        session.commit()

    available = client.get("/courier/available", headers=second["auth"])
    assert available.status_code == 200, available.text
    assert next(parcel["price_kop"] for parcel in available.json() if parcel["id"] == pid) == base
    reassigned = client.post(f"/parcels/{pid}/accept", headers=second["auth"])
    assert reassigned.status_code == 200, reassigned.text
    assert (reassigned.json()["price_kop"], reassigned.json()["courier_id"]) == (base, second["id"])
    card = sender_card()
    assert (card["price_kop"], card["courier_service_price_kop"]) == (frozen, base)
    assert "courier_expense_review" not in card
    assert card["cancel_fee_parts"]["pickup_kop"] == card["cancel_fee_parts"]["waiting_kop"] == 0
    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        assert row.pickup_fee_kop == new_pickup
        assert row.waiting_started_at is None and row.waiting_sender_kop == 0
        new_wait_start = utcnow() - timedelta(minutes=settings.wait_free_minutes + 5)
        row.waiting_started_at = new_wait_start
        session.commit()
    transit = client.post(f"/parcels/{pid}/status", json={"status": "in_transit"}, headers=second["auth"])
    assert transit.status_code == 200, transit.text
    blocked = client.post(f"/admin/parcels/{pid}/release-courier", headers=admin["auth"])
    assert blocked.status_code == 409, blocked.text
    done = client.post(f"/parcels/{pid}/status", headers=second["auth"],
                       json={"status": "delivered", "code": code})
    assert done.status_code == 200, done.text

    assert sender_card()["price_kop"] == frozen
    for participant in (sender, second):
        receipt = client.get(f"/parcels/{pid}/receipt", headers=participant["auth"])
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["quoted_delivery_price_kop"] == frozen
        assert receipt.json()["total_kop"] == base
        assert receipt.json()["pickup_fee_kop"] == receipt.json()["waiting_fee_kop"] == 0
    assert client.get("/admin/parcels", headers=sender["auth"]).status_code == 403
    dashboard = client.get("/admin/parcels", headers=admin["auth"])
    assert dashboard.status_code == 200, dashboard.text
    card = next(parcel for parcel in dashboard.json()["parcels"] if parcel["id"] == pid)
    review = card["courier_expense_review"]
    assert review["released"][0]["courier_id"] == first["id"]
    assert review["released"][0]["pickup_fee_kop"] == old_pickup
    assert review["current"]["courier_id"] == second["id"]
    assert review["current"]["pickup_fee_kop"] == new_pickup
    assert review["current"]["waiting_sender_kop"] > 0

    earnings = client.get("/courier/earnings?period=all", headers=second["auth"])
    assert earnings.status_code == 200, earnings.text
    assert earnings.json()["deliveries"] == 1
    assert earnings.json()["net_kop"] == base - done.json()["commission_kop"]


def test_legacy_unassigned_expenses_are_kept_without_attributing_them_to_next_courier(
        client, user_factory, monkeypatch):
    from app.parcel_reassignment import ParcelCourierRelease

    monkeypatch.setattr(settings, "courier_enabled", True)
    courier = _make_courier(client, user_factory)
    sender = user_factory()
    created = _order(client, sender)
    assert created.status_code == 200, created.text
    pid, base = created.json()["id"], created.json()["price_kop"]
    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        row.pickup_pending = False
        row.pickup_fee_kop = 7_000
        row.waiting_sender_kop = 700
        row.waiting_started_at = utcnow() - timedelta(hours=1)
        row.delivery_price_kop += 7_700
        session.commit()

    available = client.get("/courier/available", headers=courier["auth"])
    assert available.status_code == 200, available.text
    quote = next(parcel for parcel in available.json() if parcel["id"] == pid)
    assert quote["price_kop"] == base
    with Session(engine) as session:
        percent, _tier = courier_routes.courier_commission_percent(session, courier["id"], "courier", utcnow())
        row = session.get(ParcelDelivery, pid)
        commission_base = base - row.weather_fee_kop
    assert quote["commission_kop"] == courier_routes.courier_commission_kop(commission_base, percent)

    accepted = client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["price_kop"] == base
    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        assert row.delivery_price_kop == base + 7_700
        assert row.waiting_started_at is None and row.waiting_sender_kop == 0
        old = session.exec(select(ParcelCourierRelease).where(ParcelCourierRelease.parcel_id == pid)).one()
        assert old.source == "legacy" and old.courier_id is None and old.open_waiting_kop is None
        assert (old.pickup_fee_kop, old.waiting_sender_kop) == (7_000, 700)


def test_admin_and_worker_keep_purchased_goods_with_assigned_courier(client, user_factory, monkeypatch):
    from app.models import UserRole
    from app.parcel_reassignment import ParcelCourierRelease
    from app.taxi_worker import close_stuck_parcels

    monkeypatch.setattr(settings, "courier_enabled", True)
    courier, sender = _make_courier(client, user_factory), user_factory()
    admin = user_factory(role=UserRole.admin)
    created = _order(client, sender, delivery_type="buy_bring", cod_amount_kop=50_000)
    assert created.status_code == 200, created.text
    pid = created.json()["id"]
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"]).status_code == 200

    def release_allowed():
        response = client.get("/admin/parcels", headers=admin["auth"])
        assert response.status_code == 200, response.text
        return next(parcel["can_release_courier"] for parcel in response.json()["parcels"] if parcel["id"] == pid)

    assert release_allowed() is True
    bought = client.post(f"/courier/orders/{pid}/goods-cost", headers=courier["auth"],
                         json={"actual_kop": 30_000})
    assert bought.status_code == 200, bought.text
    assert bought.json()["settlement"]["goods_actual_kop"] == 30_000
    assert release_allowed() is False
    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        row.created_at = row.accepted_at = utcnow() - timedelta(hours=settings.parcel_stuck_hours + 1)
        session.commit()
    response = client.post(f"/admin/parcels/{pid}/release-courier", headers=admin["auth"])
    assert response.status_code == 409, response.text
    with Session(engine) as session:
        assert pid not in close_stuck_parcels(session, dry_run=True)
        assert pid not in close_stuck_parcels(session)
        row = session.get(ParcelDelivery, pid)
        assert (row.status, row.courier_id, row.goods_actual_kop) == ("accepted", courier["id"], 30_000)
        assert session.exec(select(ParcelCourierRelease).where(ParcelCourierRelease.parcel_id == pid)).first() is None

    # Старые версии могли вернуть такую покупку в поиск. Не выдаём её повторно.
    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        row.status, row.courier_id, row.accepted_at = "created", None, None
        row.created_at = utcnow()
        session.commit()
    available = client.get("/courier/available", headers=courier["auth"])
    assert available.status_code == 200, available.text
    assert all(parcel["id"] != pid for parcel in available.json())
    refused = client.post(f"/parcels/{pid}/accept", headers=courier["auth"])
    assert refused.status_code == 409, refused.text


@pytest.mark.parametrize("return_to_sender", [False, True])
def test_reassigned_courier_costs_stay_in_review_on_cancel_and_return(
        client, user_factory, monkeypatch, return_to_sender):
    from app.models import UserRole

    monkeypatch.setattr(settings, "courier_enabled", True)
    sender = user_factory()
    admin = user_factory(role=UserRole.admin)
    first = _make_courier(client, user_factory)
    second = _make_courier(client, user_factory)
    assert client.post("/courier/online", headers=second["auth"],
                       json={"zone": "region", "work_city": "Сибай"}).status_code == 200
    monkeypatch.setattr(courier_routes, "courier_pickup_fee_kop", lambda _distance, _zone: 7_000)
    created = _order(client, sender)
    assert created.status_code == 200, created.text
    pid = created.json()["id"]
    for courier, action in [(first, "accept"), (first, "release"), (second, "accept")]:
        response = client.post(f"/parcels/{pid}/{action}", headers=courier["auth"])
        assert response.status_code == 200, response.text
    if return_to_sender:
        response = client.post(f"/parcels/{pid}/status", headers=second["auth"], json={"status": "in_transit"})
        assert response.status_code == 200, response.text
        response = client.post(f"/parcels/{pid}/attempt-failed", headers=second["auth"])
        assert response.status_code == 200, response.text

    with Session(engine) as session:
        row = session.get(ParcelDelivery, pid)
        assert row.pickup_fee_kop == 7_000
        row.waiting_started_at = utcnow() - timedelta(minutes=settings.wait_free_minutes + 5)
        session.commit()

    if return_to_sender:
        response = client.post(f"/parcels/{pid}/return-start", headers=second["auth"], json={})
        assert response.status_code == 200, response.text
        return_fee = response.json()["return_fee_kop"]
        assert return_fee > 0
        with Session(engine) as session:
            row = session.get(ParcelDelivery, pid)
            row.waiting_started_at = utcnow() - timedelta(minutes=settings.wait_free_minutes + 5)
            session.commit()
        response = client.post(f"/parcels/{pid}/return-done", headers=second["auth"])
        assert response.status_code == 200, response.text
        assert response.json()["return_fee_kop"] == return_fee
        assert response.json()["status"] == "returned"
    else:
        response = client.post(f"/parcels/{pid}/cancel", headers=sender["auth"])
        assert response.status_code == 200, response.text
        assert response.json()["cancel_fee_kop"] == settings.courier_cancel_fee_kop
        assert response.json()["status"] == "canceled"

    dashboard = client.get("/admin/parcels", headers=admin["auth"])
    assert dashboard.status_code == 200, dashboard.text
    parcel = next(record for record in dashboard.json()["parcels"] if record["id"] == pid)
    review = parcel["courier_expense_review"]
    assert review["current"]["courier_id"] == second["id"]
    assert review["current"]["pickup_fee_kop"] == 7_000
    assert review["current"]["waiting_started_at"] is None
    assert review["current"]["waiting_sender_kop"] > 0
    if return_to_sender:
        assert review["current"]["waiting_receiver_kop"] > 0


def test_reassigned_return_receipt_includes_already_fixed_sender_cancellation_fee(
        client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "courier_enabled", True)
    sender = user_factory()
    first = _make_courier(client, user_factory)
    second = _make_courier(client, user_factory)
    online = client.post("/courier/online", headers=second["auth"],
                         json={"zone": "region", "work_city": "Сибай"})
    assert online.status_code == 200, online.text
    monkeypatch.setattr(courier_routes, "courier_pickup_fee_kop", lambda _distance, _zone: 7_000)
    created = _order(client, sender)
    assert created.status_code == 200, created.text
    pid = created.json()["id"]
    for courier, action in [(first, "accept"), (first, "release"), (second, "accept")]:
        response = client.post(f"/parcels/{pid}/{action}", headers=courier["auth"])
        assert response.status_code == 200, response.text
    started = client.post(f"/parcels/{pid}/status", headers=second["auth"], json={"status": "in_transit"})
    assert started.status_code == 200, started.text

    canceled = client.post(f"/parcels/{pid}/cancel", headers=sender["auth"])
    assert canceled.status_code == 200, canceled.text
    assert canceled.json()["status"] == "returning"
    compensation = canceled.json()["cancel_fee_kop"]
    assert compensation == settings.courier_cancel_fee_kop > 0
    returned = client.post(f"/parcels/{pid}/return-done", headers=second["auth"])
    assert returned.status_code == 200, returned.text
    assert returned.json()["status"] == "returned"

    for party in (sender, second):
        receipt = client.get(f"/parcels/{pid}/receipt", headers=party["auth"])
        assert receipt.status_code == 200, receipt.text
        row = receipt.json()
        assert row["cancel_fee_kop"] == compensation
        assert row["return_fee_kop"] == row["goods_kop"] == row["commission_kop"] == 0
        assert row["total_kop"] == compensation
        assert row["quoted_delivery_price_kop"] == created.json()["price_kop"]


def test_worker_batches_only_orders_it_can_handle(client, user_factory):
    from app.taxi_worker import close_stuck_parcels

    sender, courier = user_factory(), user_factory()
    old = utcnow() - timedelta(hours=settings.parcel_stuck_hours + 1)
    with Session(engine) as session:
        session.add_all([
            ParcelDelivery(
                sender_id=sender["id"], courier_id=courier["id"], status="accepted",
                delivery_type="buy_bring", goods_actual_kop=300, created_at=old, accepted_at=old,
            )
            for _ in range(500)
        ])
        session.flush()
        ready = ParcelDelivery(sender_id=sender["id"], courier_id=courier["id"], status="accepted",
                               delivery_type="courier", created_at=old, accepted_at=old)
        session.add(ready)
        session.flush()
        ready_id = ready.id
        session.commit()
        assert ready_id in close_stuck_parcels(session, dry_run=True)
        assert ready_id in close_stuck_parcels(session)
        assert session.get(ParcelDelivery, ready_id).status == "created"


def test_reassigned_buy_bring_keeps_quote_and_uses_service_price_in_both_receipts(
        client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "courier_enabled", True)
    sender = user_factory()
    first = _make_courier(client, user_factory)
    second = _make_courier(client, user_factory)
    for courier in (first, second):
        response = client.post("/courier/online", headers=courier["auth"],
                               json={"zone": "region", "work_city": "Сибай"})
        assert response.status_code == 200, response.text
    fees = iter([7_000, 4_000])
    monkeypatch.setattr(courier_routes, "courier_pickup_fee_kop", lambda _distance, _zone: next(fees))

    created = _order(client, sender, delivery_type="buy_bring", cod_amount_kop=50_000)
    assert created.status_code == 200, created.text
    pid, price, code = (created.json()[key] for key in ("id", "price_kop", "confirm_code"))
    first_accept = client.post(f"/parcels/{pid}/accept", headers=first["auth"])
    assert first_accept.status_code == 200, first_accept.text
    frozen_quote = first_accept.json()["price_kop"]
    assert frozen_quote == price + 7_000
    assert client.post(f"/parcels/{pid}/release", headers=first["auth"]).status_code == 200
    second_accept = client.post(f"/parcels/{pid}/accept", headers=second["auth"])
    assert second_accept.status_code == 200, second_accept.text
    assert second_accept.json()["price_kop"] == price

    purchase = 30_000
    bought = client.post(f"/courier/orders/{pid}/goods-cost", headers=second["auth"],
                         json={"actual_kop": purchase})
    assert bought.status_code == 200, bought.text
    assert bought.json()["settlement"]["total_due_kop"] == price + purchase
    mine = client.get("/parcels/mine", headers=sender["auth"])
    assert mine.status_code == 200, mine.text
    parcel = next(parcel for parcel in mine.json() if parcel["id"] == pid)
    assert parcel["price_kop"] == frozen_quote
    assert parcel["settlement"] == bought.json()["settlement"]

    for status in ("in_transit", "delivered"):
        response = client.post(f"/parcels/{pid}/status", headers=second["auth"],
                               json={"status": status, "code": code})
        assert response.status_code == 200, response.text
    for participant in (sender, second):
        response = client.get(f"/parcels/{pid}/receipt", headers=participant["auth"])
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert (receipt["quoted_delivery_price_kop"], receipt["delivery_price_kop"]) == (frozen_quote, price)
        assert (receipt["goods_kop"], receipt["total_kop"], receipt["pickup_fee_kop"]) == (purchase, price + purchase, 0)


def test_return_before_purchase_does_not_show_estimated_goods_on_receipt(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "courier_enabled", True)
    sender = user_factory()
    first, second = _make_courier(client, user_factory), _make_courier(client, user_factory)
    created = _order(client, sender, delivery_type="buy_bring", cod_amount_kop=50_000)
    assert created.status_code == 200, created.text
    pid = created.json()["id"]
    accepted = client.post(f"/parcels/{pid}/accept", headers=first["auth"])
    assert accepted.status_code == 200, accepted.text
    quote = accepted.json()["price_kop"]
    assert client.post(f"/parcels/{pid}/release", headers=first["auth"]).status_code == 200
    assert client.post(f"/parcels/{pid}/accept", headers=second["auth"]).status_code == 200
    assert client.post(f"/parcels/{pid}/return-start", headers=second["auth"], json={}).status_code == 200
    assert client.post(f"/parcels/{pid}/return-done", headers=second["auth"]).status_code == 200
    for participant in (sender, second):
        response = client.get(f"/parcels/{pid}/receipt", headers=participant["auth"])
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert receipt["status"] == "returned"
        assert receipt["quoted_delivery_price_kop"] == quote
        assert receipt["goods_kop"] == receipt["return_fee_kop"] == receipt["total_kop"] == 0
