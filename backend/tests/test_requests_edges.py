"""Regression tests for passenger request matching and response flows."""

from datetime import timedelta

import pytest
from offer_consent_support import accept_displayed_offer
from sqlmodel import Session, select

from app import automatch
from app.config import settings
from app.db import engine
from app.models import (
    Block, Booking, BookingStatus, DeviceToken, DriverProfile, Rating, RequestResponse, Ride, RideRequest, SafetyProfile, User, UserRole,
)
from app.routers import requests as requests_router
from app.services import clear_driver_docs, set_driver_docs_verdict
from app.timeutil import utcnow


def _create_request(client, passenger, **overrides):
    body = {
        "from_city": "ReqCityA",
        "to_city": "ReqCityB",
        "seats": 2,
        "max_price": 500,
        "comment": "Need a calm ride",
        "women_only": True,
        "child_seat": False,
        "pets": True,
        "wheelchair": False,
        "baggage": True,
        "non_smoking": True,
        "air_conditioner": True,
        **overrides,
    }
    response = client.post("/requests", headers=passenger["auth"], json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_admin_request_for_phone_creates_request_for_target_user(client, user_factory):
    user = user_factory("RequestRegular")
    admin = user_factory("RequestAdmin", role=UserRole.admin)

    assert client.post(
        "/admin/request-for-phone",
        headers=user["auth"],
        json={"phone": "+79990000100", "name": "No access", "from_city": "A", "to_city": "B"},
    ).status_code == 403
    assert client.post(
        "/admin/request-for-phone",
        headers=admin["auth"],
        json={"phone": " ", "name": "No phone", "from_city": "A", "to_city": "B"},
    ).status_code == 400

    created = client.post(
        "/admin/request-for-phone",
        headers=admin["auth"],
        json={"phone": "+79990000101", "name": "Phone Passenger", "from_city": "A", "to_city": "B", "seats": 3},
    )
    assert created.status_code == 200
    body = created.json()
    assert body["from_city"] == "A"
    assert body["to_city"] == "B"
    assert body["seats"] == 3
    assert body["for_relative_name"] == "Phone Passenger"

    with Session(engine) as session:
        target = session.exec(select(User).where(User.phone == "+79990000101")).first()
        assert target is not None
        assert session.get(RideRequest, body["id"]).passenger_id == target.id


def test_request_response_acceptance_flow(client, user_factory):
    passenger = user_factory("RequestPassenger")
    driver = user_factory("RequestDriver", role=UserRole.driver, gender="female")
    outsider = user_factory("RequestOutsider")
    request = _create_request(client, passenger)
    child_request = _create_request(client, passenger, child_seat=True)

    feed = client.get("/requests/feed", headers=driver["auth"])
    assert feed.status_code == 200
    row = next(item for item in feed.json() if item["id"] == request["id"])
    assert row["responded"] is False
    assert set(row["prefs"]) == {"women", "pets", "baggage", "nosmoke", "ac"}
    child_row = next(item for item in feed.json() if item["id"] == child_request["id"])
    assert set(child_row["prefs"]) == set(row["prefs"]) | {"child"}

    assert client.post(f"/requests/{request['id']}/respond", headers=passenger["auth"], json={}).status_code == 400
    response = client.post(
        f"/requests/{request['id']}/respond",
        headers=driver["auth"],
        json={"price": 450, "comment": "I can help"},
    )
    assert response.status_code == 200
    response_id = response.json()["id"]

    duplicate = client.post(
        f"/requests/{request['id']}/respond",
        headers=driver["auth"],
        json={"price": 999, "comment": "duplicate"},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == response_id

    assert client.get(f"/requests/{request['id']}/responses", headers=outsider["auth"]).status_code == 403
    responses = client.get(f"/requests/{request['id']}/responses", headers=passenger["auth"])
    assert responses.status_code == 200
    assert responses.json()[0]["id"] == response_id
    assert responses.json()[0]["driver_name"] == "RequestDriver"

    accepted = accept_displayed_offer(client, response_id, passenger["auth"])
    assert accepted.status_code == 200
    booking_id = accepted.json()["booking_id"]
    repeated = client.post(f"/responses/{response_id}/accept", headers=passenger["auth"])
    assert repeated.status_code == 200
    assert repeated.json() == accepted.json()

    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        request_db = session.get(RideRequest, request["id"])
        response_db = session.get(RequestResponse, response_id)
        ride = session.get(Ride, booking.ride_id)
        assert booking.status == BookingStatus.confirmed
        assert request_db.status == "matched"
        assert response_db.status == "accepted"
        assert ride.driver_id == driver["id"]
        assert ride.seats_total == 2
        assert ride.seats_left == 0


@pytest.mark.parametrize("wheelchair_type", [None, "folded", "seated"])
def test_wheelchair_request_needs_confirmed_vehicle(client, user_factory, wheelchair_type, monkeypatch):
    owner = user_factory("WheelchairRequestOwner")
    driver = user_factory("WheelchairRequestDriver", role=UserRole.driver, gender="female")
    outsider = user_factory("WheelchairRequestOutsider", gender="female")
    notified = []
    monkeypatch.setattr(requests_router, "notify_request_watchers", lambda _, request: notified.append(request.id))
    request = _create_request(client, owner, women_only=False,
                              wheelchair=wheelchair_type is None, wheelchair_type=wheelchair_type,
                              child_seat=wheelchair_type == "seated")
    request_id = request["id"]
    assert request["wheelchair"] is True and request["wheelchair_type"] == wheelchair_type
    assert notified == []
    for viewer, visible_type in ((driver, wheelchair_type), (outsider, None)):
        feed = client.get("/requests/feed", headers=viewer["auth"])
        assert feed.status_code == 200
        row = next(item for item in feed.json() if item["id"] == request_id)
        assert "wheelchair" in row["prefs"]
        assert row["wheelchair_type"] == visible_type and row["wheelchair_vehicle_unconfirmed"]
    markers = client.get("/requests/near", headers=driver["auth"])
    assert markers.status_code == 200
    assert all(marker["id"] != request_id for marker in markers.json()["items"])
    denied = client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json={"price": 425})
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "request_wheelchair_vehicle_unconfirmed"
    with Session(engine) as session:
        assert session.exec(select(RequestResponse.id).where(RequestResponse.request_id == request_id)).first() is None
        legacy = RequestResponse(request_id=request_id, driver_id=driver["id"], price=425)
        session.add(legacy)
        session.commit()
        offer_id = legacy.id

    found = client.get(f"/requests/{request_id}/responses", headers=owner["auth"]).json()[0]
    assert found["id"] == offer_id and found["wheelchair_vehicle_unconfirmed"]
    assert not found["can_accept"] and not found["can_counter"]
    refused = accept_displayed_offer(client, offer_id, owner["auth"])
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "request_wheelchair_vehicle_unconfirmed"
    monkeypatch.setattr(settings, "automatch_enabled", True)
    monkeypatch.setattr(settings, "automatch_grace_sec", 0)
    with Session(engine) as session:
        assert (request_id, offer_id) not in automatch.automatch_once(session, dry_run=True)
        stored = session.get(RequestResponse, offer_id)
        assert stored.price == 425 and stored.status == "offered" and stored.booking_id is None
        assert session.get(RideRequest, request_id).status == "active"
        assert session.exec(select(Booking.id).where(Booking.passenger_id == owner["id"])).first() is None
        assert session.exec(select(Ride.id).where(Ride.driver_id == driver["id"])).first() is None

    for method, suffix in (("PATCH", ""), ("POST", "/edit")):
        remove = client.request(method, f"/requests/{request_id}{suffix}", headers=owner["auth"],
                                json={"wheelchair": False, "wheelchair_type": None})
        assert remove.status_code == 409
        assert remove.json()["detail"]["code"] == "request_wheelchair_type_change_requires_new_request"


@pytest.mark.parametrize("role", [UserRole.passenger, UserRole.driver])
def test_wheelchair_type_in_feed_follows_driver_document_verdict(client, user_factory, role):
    owner = user_factory("WheelchairFeedOwner")
    driver = user_factory("WheelchairFeedDriver", role=role)
    request = _create_request(client, owner, women_only=False, wheelchair_type="seated")

    def visible_type():
        response = client.get("/requests/feed", headers=driver["auth"])
        assert response.status_code == 200
        row = next(item for item in response.json() if item["id"] == request["id"])
        assert row["wheelchair_vehicle_unconfirmed"]
        return row["wheelchair_type"]

    with Session(engine) as session:
        profile = DriverProfile(user_id=driver["id"], docs_status="pending")
        session.add(profile)
        session.commit()
    assert visible_type() is None

    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        set_driver_docs_verdict(session, session.get(User, driver["id"]), profile, approved=True)
        session.commit()
    assert visible_type() == "seated"

    with Session(engine) as session:
        pause = SafetyProfile(user_id=driver["id"], suspended_until=utcnow() + timedelta(hours=1))
        session.add(pause)
        session.commit()
    assert visible_type() is None

    with Session(engine) as session:
        pause = session.exec(select(SafetyProfile).where(SafetyProfile.user_id == driver["id"])).one()
        session.delete(pause)
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        set_driver_docs_verdict(session, session.get(User, driver["id"]), profile, approved=False)
        session.commit()
    assert visible_type() is None

    with Session(engine) as session:
        driver_user = session.get(User, driver["id"])
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        set_driver_docs_verdict(session, driver_user, profile, approved=True)
        session.commit()
    assert visible_type() == "seated"
    with Session(engine) as session:
        driver_user = session.get(User, driver["id"])
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        clear_driver_docs(session, driver_user, profile)
        session.commit()
    assert visible_type() is None


def test_previously_accepted_wheelchair_booking_stays_available(client, user_factory):
    owner = user_factory("WheelchairHistoryOwner")
    driver = user_factory("WheelchairHistoryDriver", role=UserRole.driver, gender="female")
    request = _create_request(client, owner)
    offer_id = _respond(client, request["id"], driver, 425)
    accepted = accept_displayed_offer(client, offer_id, owner["auth"])
    assert accepted.status_code == 200
    booking_id = accepted.json()["booking_id"]
    with Session(engine) as session:
        historical = session.get(RideRequest, request["id"])
        historical.wheelchair = True
        session.commit()
    assert accept_displayed_offer(client, offer_id, owner["auth"]).json()["booking_id"] == booking_id
    offers = client.get(f"/requests/{request['id']}/responses", headers=owner["auth"]).json()
    assert offers[0]["accepted_booking_id"] == booking_id and not offers[0]["wheelchair_vehicle_unconfirmed"]


def test_blocked_request_is_hidden_and_cannot_be_responded_to(client, user_factory):
    passenger = user_factory("BlockedRequestPassenger")
    driver = user_factory("BlockedRequestDriver", role=UserRole.driver, gender="female")
    request = _create_request(client, passenger, from_city="BlockA", to_city="BlockB")

    with Session(engine) as session:
        session.add(Block(user_id=driver["id"], blocked_user_id=passenger["id"]))
        session.commit()

    feed = client.get("/requests/feed", headers=driver["auth"])
    assert feed.status_code == 200
    assert all(item["id"] != request["id"] for item in feed.json())
    assert client.post(f"/requests/{request['id']}/respond", headers=driver["auth"], json={}).status_code == 403


def test_requests_near_filters_paginates_and_keeps_phone_private(client, user_factory):
    passenger = user_factory("NearRequestPassenger")
    viewer = user_factory("NearRequestViewer", role=UserRole.driver, gender="female")
    first = _create_request(client, passenger, from_city="Уфа", to_city="Сибай", comment="first")
    _create_request(client, passenger, from_city="Уфа", to_city="Сибай", comment="second")

    near = client.get(
        "/requests/near",
        headers=viewer["auth"],
        params={"from_city": "Уфа", "to_city": "Сибай", "lat": 54.735, "lng": 55.958, "radius_km": 5, "limit": 1},
    )
    assert near.status_code == 200
    body = near.json()
    assert body["count"] >= 2
    assert len(body["items"]) == 1
    assert "phone" not in body["items"][0]
    assert body["items"][0]["from_lat"] is not None
    assert body["items"][0]["from_lng"] is not None
    assert body["items"][0]["distance_km"] is not None

    far = client.get(
        "/requests/near",
        headers=viewer["auth"],
        params={"from_city": "Уфа", "to_city": "Сибай", "lat": 52.0, "lng": 58.0, "radius_km": 1},
    )
    assert far.status_code == 200
    assert all(item["id"] != first["id"] for item in far.json()["items"])


def test_missing_request_endpoints_return_404(client, user_factory):
    user = user_factory("MissingRequestUser")
    assert client.get("/match/rides", headers=user["auth"], params={"request_id": 99999999}).status_code == 404
    assert client.get("/requests/99999999/responses", headers=user["auth"]).status_code == 404
    assert client.post("/requests/99999999/respond", headers=user["auth"], json={}).status_code == 404
    assert client.post("/responses/99999999/accept", headers=user["auth"]).status_code == 404


def test_admin_telegram_callback_accepts_request_response(client, user_factory, monkeypatch):
    """Кнопка ✅ Принять под откликом в Telegram = приём отклика: Ride+Booking, заявка matched.
    Только от admin_telegram_chat_id; чужой id ничего не меняет."""
    passenger = user_factory("TgRespPassenger")
    driver = user_factory("TgRespDriver", role=UserRole.driver, gender="female")
    request = _create_request(client, passenger)
    telegram = []
    monkeypatch.setattr("app.routers.requests.notify_admin_telegram", lambda message, **data: telegram.append(data))
    response_id = client.post(
        f"/requests/{request['id']}/respond", headers=driver["auth"], json={"price": 300, "comment": "еду"},
    ).json()["id"]

    monkeypatch.setattr(settings, "telegram_webhook_secret", "secret")
    monkeypatch.setattr(settings, "admin_telegram_chat_id", "5141534025")
    monkeypatch.setattr("app.routers.auth._telegram_api", lambda method, payload: None)
    headers = {"x-telegram-bot-api-secret-token": "secret"}

    # Чужой Telegram-id → нет доступа, отклик остаётся offered.
    forbidden = client.post("/telegram/webhook", headers=headers, json={"callback_query": {
        "id": "r0", "from": {"id": 1}, "data": f"resp:ok:{response_id}",
        "message": {"message_id": 30, "chat": {"id": 1}}}})
    assert forbidden.status_code == 200
    with Session(engine) as s:
        assert s.get(RequestResponse, response_id).status == "offered"

    old_button = client.post("/telegram/webhook", headers=headers, json={"callback_query": {
        "id": "legacy", "from": {"id": 5141534025}, "data": f"resp:ok:{response_id}",
    }})
    assert old_button.status_code == 200
    with Session(engine) as s:
        assert s.get(RequestResponse, response_id).status == "offered"

    callback = telegram[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert callback.startswith(f"resp:ok:{response_id}:") and len(callback.encode()) <= 64
    approved = client.post("/telegram/webhook", headers=headers, json={"callback_query": {
        "id": "r1", "from": {"id": 5141534025}, "data": callback,
        "message": {"message_id": 31, "chat": {"id": 5141534025}}}})
    assert approved.status_code == 200
    with Session(engine) as s:
        resp = s.get(RequestResponse, response_id)
        req = s.get(RideRequest, request["id"])
        assert resp.status == "accepted"
        assert req.status == "matched"
        booking = s.get(Booking, resp.booking_id)
        assert booking.passenger_id == passenger["id"]
        assert booking.confirmed_at is not None


def test_admin_telegram_callback_declines_request_response(client, user_factory, monkeypatch):
    """Кнопка ❌ Отклонить → отклик declined, заявка остаётся active (можно принять другого)."""
    passenger = user_factory("TgDeclinePassenger")
    driver = user_factory("TgDeclineDriver", role=UserRole.driver, gender="female")
    request = _create_request(client, passenger)
    response_id = client.post(
        f"/requests/{request['id']}/respond", headers=driver["auth"], json={"price": 200},
    ).json()["id"]

    monkeypatch.setattr(settings, "telegram_webhook_secret", "secret")
    monkeypatch.setattr(settings, "admin_telegram_chat_id", "5141534025")
    monkeypatch.setattr("app.routers.auth._telegram_api", lambda method, payload: None)

    declined = client.post("/telegram/webhook", headers={"x-telegram-bot-api-secret-token": "secret"},
                           json={"callback_query": {
                               "id": "r2", "from": {"id": 5141534025}, "data": f"resp:no:{response_id}",
                               "message": {"message_id": 32, "chat": {"id": 5141534025}}}})
    assert declined.status_code == 200
    with Session(engine) as s:
        assert s.get(RequestResponse, response_id).status == "declined"
        assert s.get(RideRequest, request["id"]).status == "active"


def test_admin_telegram_leaves_named_request_for_owner_confirmation(client, user_factory, monkeypatch):
    passenger = user_factory("Synthetic applicant")
    driver = user_factory("Synthetic driver", role=UserRole.driver)
    named = client.post("/requests", headers=passenger["auth"], json={
        "from_city": "Сибай", "to_city": "Уфа", "for_relative_name": "Тест Пассажир",
    })
    assert named.status_code == 200
    request_id = named.json()["id"]
    reply = client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json={"price": 300})
    assert reply.status_code == 200
    response_id = reply.json()["id"]
    messages = []
    monkeypatch.setattr(settings, "telegram_webhook_secret", "secret")
    monkeypatch.setattr(settings, "admin_telegram_chat_id", "900000001")
    monkeypatch.setattr("app.routers.auth._telegram_api", lambda method, payload: messages.append((method, payload)))

    result = client.post("/telegram/webhook", headers={"x-telegram-bot-api-secret-token": "secret"},
                         json={"callback_query": {"id": "named-request", "from": {"id": 900000001},
                                                  "data": f"resp:ok:{response_id}"}})
    assert result.status_code == 200
    assert messages == [("answerCallbackQuery", {"callback_query_id": "named-request", "text":
                         f"Отклик #{response_id} ждёт подтверждения пассажира владельцем заявки."})]
    with Session(engine) as s:
        response = s.get(RequestResponse, response_id)
        assert response.status == "offered" and response.booking_id is None and response.traveler_owner_waiting
        assert s.get(RideRequest, request_id).status == "active"
        assert s.exec(select(Booking).where(Booking.passenger_id == passenger["id"])).first() is None
    offer = client.get(f"/responses/{response_id}/traveler-confirmation", headers=passenger["auth"])
    assert offer.json()["state"] == "waiting_for_owner" and offer.json()["for_another"] is False


def _seed_rating(ratee_id: int, stars: int) -> None:
    with Session(engine) as s:
        # rater_id — реальный пользователь (не сам ratee): FK rating.rater_id→user.id PostgreSQL
        # проверяет (SQLite — нет), поэтому прежний хардкод rater_id=1 падал на pg-прогоне CI.
        # booking_id не задаём: агрегат рейтинга фильтрует только по ratee_id, а FK на booking.id
        # с фиктивным booking_id=1 иначе тоже упал бы. Оценка анонимна — личность rater роли не играет.
        rater_id = s.exec(select(User.id).where(User.id != ratee_id)).first()
        s.add(Rating(rater_id=rater_id, ratee_id=ratee_id, stars=stars))
        s.commit()


def _add_device(user_id: int) -> None:
    with Session(engine) as s:
        s.add(DeviceToken(user_id=user_id, token=f"tok-{user_id}"))
        s.commit()


def _respond(client, request_id, driver, price):
    response = client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json={"price": price})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_automatch_picks_best_response_for_no_app_passenger(client, user_factory, monkeypatch):
    """«Помощь»-заявка (пассажир без приложения): авто-подбор сам принимает ЛУЧШИЙ отклик
    (выше рейтинг водителя), без админа. Проигравший отклик остаётся offered."""
    passenger = user_factory("AutoPax")   # user_factory не создаёт DeviceToken → «без приложения»
    driver_hi = user_factory("AutoDriverHi", role=UserRole.driver, gender="female")
    driver_lo = user_factory("AutoDriverLo", role=UserRole.driver, gender="female")
    _seed_rating(driver_hi["id"], 5)
    _seed_rating(driver_lo["id"], 3)
    request = _create_request(client, passenger)
    resp_hi = _respond(client, request["id"], driver_hi, 300)
    resp_lo = _respond(client, request["id"], driver_lo, 300)

    monkeypatch.setattr(settings, "automatch_enabled", True)
    monkeypatch.setattr(settings, "automatch_grace_sec", 0)   # без ожидания — сразу зрелая
    with Session(engine) as s:
        matched = automatch.automatch_once(s, dry_run=False)

    assert (request["id"], resp_hi) in matched
    with Session(engine) as s:
        assert s.get(RequestResponse, resp_hi).status == "accepted"
        # Проигравший отклик теперь ЗАКРЫВАЕТСЯ, а водителю уходит «Заявку закрыли»
        # (волна 118): раньше он оставался «offered», и человек держал это время
        # под пассажира, который уже уехал с другим.
        assert s.get(RequestResponse, resp_lo).status == "closed"
        assert s.get(RideRequest, request["id"]).status == "matched"
        assert s.exec(select(Booking).where(Booking.passenger_id == passenger["id"])).first() is not None


def test_automatch_skips_passenger_with_app(client, user_factory, monkeypatch):
    """У пассажира есть приложение (DeviceToken) → он выбирает сам, авто-подбор НЕ вмешивается."""
    passenger = user_factory("AppPax")
    _add_device(passenger["id"])
    driver = user_factory("AppDriver", role=UserRole.driver, gender="female")
    request = _create_request(client, passenger)
    resp_id = _respond(client, request["id"], driver, 250)

    monkeypatch.setattr(settings, "automatch_enabled", True)
    monkeypatch.setattr(settings, "automatch_grace_sec", 0)
    with Session(engine) as s:
        matched = automatch.automatch_once(s, dry_run=False)
        assert request["id"] not in [r for r, _ in matched]   # эту заявку авто-подбор не трогает
        assert s.get(RideRequest, request["id"]).status == "active"
        assert s.get(RequestResponse, resp_id).status == "offered"


def test_automatch_respects_grace_and_disabled(client, user_factory, monkeypatch):
    """Свежий отклик в пределах паузы не берём; при выключенном флаге — вообще ничего."""
    passenger = user_factory("GracePax")
    driver = user_factory("GraceDriver", role=UserRole.driver, gender="female")
    request = _create_request(client, passenger)
    _respond(client, request["id"], driver, 400)

    monkeypatch.setattr(settings, "automatch_enabled", True)
    monkeypatch.setattr(settings, "automatch_grace_sec", 120)   # пауза не прошла
    with Session(engine) as s:
        matched = automatch.automatch_once(s, dry_run=False)
        assert request["id"] not in [r for r, _ in matched]
        assert s.get(RideRequest, request["id"]).status == "active"

    monkeypatch.setattr(settings, "automatch_enabled", False)   # выключено → детерминированно пусто
    with Session(engine) as s:
        assert automatch.automatch_once(s, dry_run=False) == []
        assert s.get(RideRequest, request["id"]).status == "active"
