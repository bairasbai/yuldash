"""A replacement courier starts their own approach and unfinished waiting clock."""
from datetime import timedelta

import pytest
from sqlmodel import Session

from app.config import settings
from app.db import engine
from app.models import ParcelDelivery, UserRole
from app.timeutil import utcnow
from test_courier_c4 import _make_courier, _order
from test_courier_catches_up import _далёкий_город, _куда, _посылка


@pytest.fixture(autouse=True)
def courier_mode(monkeypatch):
    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "taxi_external_pricing_enabled", False)


def _release(client, user_factory, mode, courier, parcel_id):
    if mode == "self":
        response = client.post(f"/parcels/{parcel_id}/release", headers=courier["auth"])
    else:
        admin = user_factory(name="ЗаменаКурьераАдмин", role=UserRole.admin)
        response = client.post(f"/admin/parcels/{parcel_id}/release-courier", headers=admin["auth"])
    assert response.status_code == 200, response.text


def _local_order(client, sender):
    response = _order(client, sender, from_city="Уфа", to_city="Уфа",
                      from_lat=54.735, from_lng=55.958, to_lat=54.750, to_lng=55.970)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("release_mode", ["self", "admin"])
def test_replacement_does_not_inherit_open_waiting(client, user_factory, release_mode):
    first = _make_courier(client, user_factory, name="ПервыйЖдёт")
    replacement = _make_courier(client, user_factory, name="ВторойНеЖдёт")
    for courier in (first, replacement):
        _куда(courier["id"], "Уфа")
    sender = user_factory(name="ОтправительОжиданиеЗамены")
    order = _local_order(client, sender)
    parcel_id = order["id"]
    assert client.post(f"/parcels/{parcel_id}/accept", headers=first["auth"]).status_code == 200
    assert client.post(f"/parcels/{parcel_id}/arrived", headers=first["auth"]).status_code == 200
    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, parcel_id)
        parcel.waiting_started_at = utcnow() - timedelta(minutes=settings.wait_free_minutes + 10)
        session.add(parcel)
        session.commit()
    _release(client, user_factory, release_mode, first, parcel_id)
    assert client.post(f"/parcels/{parcel_id}/accept", headers=replacement["auth"]).status_code == 200
    collected = client.post(f"/parcels/{parcel_id}/status", headers=replacement["auth"],
                            json={"status": "in_transit"})
    assert collected.status_code == 200, collected.text
    saved = _посылка(parcel_id)
    assert saved.waiting_sender_kop == 0, "начислено ожидание предыдущего курьера"
    assert saved.waiting_started_at is None
    assert saved.delivery_price_kop == order["price_kop"]


@pytest.mark.parametrize("release_mode", ["self", "admin"])
@pytest.mark.parametrize("first_far", [True, False], ids=["far-to-near", "near-to-far"])
def test_replacement_has_its_own_approach(client, user_factory, release_mode, first_far):
    first = _make_courier(client, user_factory, name="ПервыйПодача")
    replacement = _make_courier(client, user_factory, name="ВторойПодача")
    far_city = _далёкий_город()
    _куда(first["id"], far_city if first_far else "Уфа")
    _куда(replacement["id"], "Уфа" if first_far else far_city)
    sender = user_factory(name="ОтправительПодачаЗамены")
    order = _local_order(client, sender)
    parcel_id = order["id"]
    assert client.post(f"/parcels/{parcel_id}/accept", headers=first["auth"]).status_code == 200
    first_assignment = _посылка(parcel_id)
    assert (first_assignment.pickup_fee_kop > 0) == first_far
    _release(client, user_factory, release_mode, first, parcel_id)
    assert client.post(f"/parcels/{parcel_id}/accept", headers=replacement["auth"]).status_code == 200
    saved = _посылка(parcel_id)
    assert (saved.pickup_fee_kop > 0) == (not first_far)
    assert (saved.pickup_km > 0) == (not first_far)
    assert saved.pickup_pending is False
    assert saved.delivery_price_kop == order["price_kop"] + saved.pickup_fee_kop


@pytest.mark.parametrize("status", ["accepted", "in_transit"])
def test_admin_release_preserves_recorded_amounts(client, user_factory, status):
    courier = _make_courier(client, user_factory, name="СохранитьНачисления")
    sender = user_factory(name="ОтправительСохранитьНачисления")
    order = _local_order(client, sender)
    parcel_id = order["id"]
    assert client.post(f"/parcels/{parcel_id}/accept", headers=courier["auth"]).status_code == 200
    recorded = {
        "waiting_sender_kop": 700, "waiting_receiver_kop": 800,
        "goods_actual_kop": 12000, "commission_kop": 1234, "commission_paid": True,
        "settled": True, "settled_at": utcnow(), "cancel_fee_kop": 900,
        "return_fee_kop": 1000, "weather_fee_kop": 300,
    }
    waiting_started = utcnow() - timedelta(minutes=20)
    with Session(engine) as session:
        parcel = session.get(ParcelDelivery, parcel_id)
        parcel.status = status
        parcel.delivery_type = "buy_bring"
        parcel.delivery_price_kop = 50000
        parcel.pickup_fee_kop = 5000
        parcel.pickup_km = 12.0
        parcel.pickup_pending = False
        parcel.distance_km = 10.0
        parcel.waiting_started_at = waiting_started
        for field, value in recorded.items():
            setattr(parcel, field, value)
        session.add(parcel)
        session.commit()
    _release(client, user_factory, "admin", courier, parcel_id)
    saved = _посылка(parcel_id)
    for field, value in recorded.items():
        assert getattr(saved, field) == value, field
    if status == "accepted":
        assert saved.delivery_price_kop == 45000
        assert saved.pickup_fee_kop == 0 and saved.pickup_km == 0
        assert saved.pickup_pending is True
        assert saved.waiting_started_at is None
    else:
        assert saved.delivery_price_kop == 50000
        assert saved.pickup_fee_kop == 5000 and saved.pickup_km == 12.0
        assert saved.pickup_pending is False
        assert saved.waiting_started_at == waiting_started
