"""Parcel assignment and waiting changes are atomic."""
from conftest import upload_evidence
from test_parcels import _create_parcel
from test_courier import _make_courier, _order
from app.config import settings
from app.db import engine
from app.models import ParcelDelivery
from app.routers import courier as courier_routes
from app.timeutil import utcnow
from sqlmodel import Session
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
