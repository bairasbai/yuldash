"""Такси: окно «Забыл вещь» одинаково для REST и живого чата."""
from datetime import timedelta

import pytest
from sqlmodel import Session
from starlette.websockets import WebSocketDisconnect

from app.db import engine
from app.models import InstantOrder, InstantOrderStatus, UserRole
from app.timeutil import utcnow


@pytest.mark.parametrize("sender_role", ["passenger", "driver"])
def test_lost_item_opens_both_transports_and_expires(client, user_factory, monkeypatch, sender_role):
    driver = user_factory("LostTaxiDrv", role=UserRole.driver)
    passenger = user_factory("LostTaxiPax")
    sender = passenger if sender_role == "passenger" else driver
    monkeypatch.setattr("app.routers.chat.send_push", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("app.services.push_notification", lambda *_args, **_kwargs: None)
    with Session(engine) as session:
        order = InstantOrder(
            passenger_id=passenger["id"], driver_id=driver["id"], status=InstantOrderStatus.done,
            from_lat=52.59, from_lng=58.31, to_lat=52.72, to_lng=58.66,
            from_text="Баймак", to_text="Сибай",
        )
        session.add(order)
        session.commit()
        order_id = order.id

    path = f"/instant/orders/{order_id}"
    socket_path = f"/ws/instant/{order_id}/chat"
    assert client.post(path + "/messages", headers=sender["auth"], json={"text": "Закрыто"}).status_code == 409
    with pytest.raises(WebSocketDisconnect) as denied, client.websocket_connect(socket_path) as ws:
        ws.send_json({"type": "auth", "token": sender["token"]})
        ws.receive_json()
    assert denied.value.code == 1008

    reopened = client.post(path + "/lost-item", headers=sender["auth"])
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["chat_open_until"]
    with client.websocket_connect(socket_path) as ws:
        ws.send_json({"type": "auth", "token": sender["token"]})
        ws.send_json({"type": "message", "text": "Ищу перчатки"})
        saved = ws.receive_json()
        assert saved["type"] == "message"
        assert saved["sender_id"] == sender["id"]
        assert saved["text"] == "Ищу перчатки"

        # REST-fallback in the same window must also persist.
        peer = driver if sender_role == "passenger" else passenger
        result = client.post(path + "/messages", headers=peer["auth"], json={"text": "Посмотрю"})
        assert result.status_code == 200, result.text
        assert ws.receive_json()["text"] == "Посмотрю"

        with Session(engine) as session:
            order = session.get(InstantOrder, order_id)
            order.lost_item_until = utcnow() - timedelta(seconds=1)
            session.commit()

        ws.send_json({"type": "message", "text": "Срок истёк", "temp_id": -3})
        assert ws.receive_json() == {
            "type": "rejected", "reason": "read_only", "status_code": 409, "temp_id": -3,
        }
        assert client.post(path + "/messages", headers=sender["auth"], json={"text": "Закрыто"}).status_code == 409
        history = client.get(path + "/messages", headers=peer["auth"])
        assert [message["text"] for message in history.json()] == ["Ищу перчатки", "Посмотрю"]
