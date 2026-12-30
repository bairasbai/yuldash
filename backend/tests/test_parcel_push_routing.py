# -*- coding: utf-8 -*-
"""Пуши по посылке ведут человека НА ЭКРАН посылки, а не «просто в приложение».

Было: уведомления «Курьер найден» и «Посылка доставлена» уходили без data-payload. Клиент по
тапу открывал приложение и всё — отправитель узнавал статус, только если сам догадывался
переключить вкладку. Android умеет открывать «Посылки», когда в data приходит `type`,
начинающийся на `parcel`.

Здесь проверяем контракт, на который опирается клиент: на каждом шаге жизни доставки обе
стороны получают уведомление, а в data лежит тип «parcel*» и id посылки.
"""
import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Notification, ParcelDelivery, UserRole
from conftest import upload_doc


@pytest.fixture(autouse=True)
def _courier_on():
    prev = settings.courier_enabled
    settings.courier_enabled = True
    yield
    settings.courier_enabled = prev


@pytest.fixture
def pushes(monkeypatch):
    """Перехватываем FCM: важно не «дошло ли», а ЧТО мы кладём в data."""
    sent: list = []

    def fake_send_push(session, user_id, title, body, data=None, data_only=False):
        sent.append({"user_id": user_id, "title": title, "body": body, "data": data})

    monkeypatch.setattr("app.services.send_push", fake_send_push)
    return sent


def _make_courier(client, user_factory, name):
    admin = user_factory(name=f"Админ{name}", role=UserRole.admin)
    c = user_factory(name=name)
    application = client.post("/courier/apply", headers=c["auth"],
                              json={"transport": "car", "selfie_url": upload_doc(client, c["auth"])})
    assert application.status_code == 200, application.text
    aid = application.json()["id"]
    assert client.post(f"/admin/courier-applications/{aid}/approve",
                       headers=admin["auth"]).status_code == 200
    assert client.post("/courier/online", headers=c["auth"],
                       json={"zone": "region"}).status_code == 200
    return c


def _order(client, sender):
    r = client.post("/courier/orders", headers=sender["auth"], json={
        "from_city": "Уфа", "to_city": "Стерлитамак",
        "from_lat": 54.735, "from_lng": 55.958, "to_lat": 53.630, "to_lng": 55.950,
        "size": "small", "description": "Документы", "receiver_name": "Айгүл",
        "receiver_phone": "+79990001166", "rules_accepted": True,
        "delivery_type": "courier", "urgency": "bypath",
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _assert_routes_to_parcel(sent, user_id, parcel_id, missing_message):
    received = [push for push in sent if push["user_id"] == user_id]
    assert received, missing_message
    for push in received:
        data = push["data"]
        assert isinstance(data, dict) and data, f"пуш без data: {push['title']}"
        assert str(data.get("type", "")).startswith("parcel"), data
        assert str(data.get("id")) == str(parcel_id), data


def test_full_parcel_lifecycle_pushes_carry_routing_data(client, user_factory, pushes):
    """Курьер найден → забрал → вручил: отправитель на каждом шаге получает пуш с маршрутом."""
    sender = _make_courier(client, user_factory, "ОтправительПуш")
    courier = _make_courier(client, user_factory, "КурьерПуш")
    pid = _order(client, sender)

    pushes.clear()
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"]).status_code == 200
    _assert_routes_to_parcel(
        pushes, sender["id"], pid, "«Курьер найден» обязан дойти до отправителя",
    )

    pushes.clear()
    assert client.post(f"/parcels/{pid}/status", headers=courier["auth"],
                       json={"status": "in_transit"}).status_code == 200
    _assert_routes_to_parcel(
        pushes, sender["id"], pid, "«курьер забрал и повёз» раньше не сообщалось вообще",
    )

    with Session(engine) as s:
        code = s.get(ParcelDelivery, pid).confirm_code
    pushes.clear()
    assert client.post(f"/parcels/{pid}/status", headers=courier["auth"],
                       json={"status": "delivered", "code": code}).status_code == 200
    _assert_routes_to_parcel(
        pushes, sender["id"], pid, "«доставлено» обязано дойти до отправителя",
    )


def test_release_and_cancel_pushes_carry_routing_data(client, user_factory, pushes):
    """Ветка «что-то пошло не так»: снятие курьера и отмена отправителем — тоже с маршрутом."""
    sender = _make_courier(client, user_factory, "ОтправительОтмена")
    courier = _make_courier(client, user_factory, "КурьерОтмена")

    pid = _order(client, sender)
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"]).status_code == 200
    pushes.clear()
    assert client.post(f"/parcels/{pid}/release", headers=courier["auth"],
                       json={"reason": "Сломалась машина"}).status_code == 200
    _assert_routes_to_parcel(
        pushes, sender["id"], pid, "отправителю обязаны сказать, что курьер снялся",
    )

    pid2 = _order(client, sender)
    assert client.post(f"/parcels/{pid2}/accept", headers=courier["auth"]).status_code == 200
    pushes.clear()
    assert client.post(f"/parcels/{pid2}/cancel", headers=sender["auth"]).status_code == 200
    _assert_routes_to_parcel(
        pushes, courier["id"], pid2, "курьеру обязаны сказать об отмене — он уже выехал",
    )


def test_return_pushes_carry_routing_data(client, user_factory, pushes):
    """Возврат: «везут обратно» и «вернулась» — обе новости с маршрутом на экран посылки."""
    sender = _make_courier(client, user_factory, "ОтправительВозвратПуш")
    courier = _make_courier(client, user_factory, "КурьерВозвратПуш")
    pid = _order(client, sender)
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"]).status_code == 200

    pushes.clear()
    assert client.post(f"/parcels/{pid}/return-start", headers=courier["auth"],
                       json={"reason": "Получателя нет дома"}).status_code == 200
    _assert_routes_to_parcel(
        pushes, sender["id"], pid, "отправитель должен узнать, что посылку возвращают",
    )

    pushes.clear()
    assert client.post(f"/parcels/{pid}/return-done", headers=courier["auth"]).status_code == 200
    _assert_routes_to_parcel(
        pushes, sender["id"], pid, "отправитель должен узнать о завершении возврата",
    )


def test_new_parcel_broadcast_routes_couriers_to_the_screen(client, user_factory, pushes):
    """Рассылка «новая доставка рядом» тоже ведёт на экран, а не в пустоту."""
    sender = _make_courier(client, user_factory, "ОтправительРассылка")
    courier = _make_courier(client, user_factory, "КурьерНаЛинии")

    pushes.clear()
    pid = _order(client, sender)
    _assert_routes_to_parcel(
        pushes, courier["id"], pid, "курьер на линии должен узнать о новой заявке",
    )


def test_notification_feed_stays_bilingual(client, user_factory, pushes):
    """Пуш пушем, но запись в Центре уведомлений обязана остаться на двух языках."""
    sender = _make_courier(client, user_factory, "ОтправительЛента")
    courier = _make_courier(client, user_factory, "КурьерЛента")
    pid = _order(client, sender)
    assert client.post(f"/parcels/{pid}/accept", headers=courier["auth"]).status_code == 200

    with Session(engine) as s:
        notes = s.exec(select(Notification).where(Notification.ref_id == pid,
                                                  Notification.user_id == sender["id"])).all()
    assert notes, "событие должно попасть и в ленту, не только в пуш"
    assert all(n.title_ru and n.title_ba and n.body_ru and n.body_ba for n in notes)
