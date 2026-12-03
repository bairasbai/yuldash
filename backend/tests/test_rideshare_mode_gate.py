from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

from app.config import Settings, settings
from app.db import engine
from app.models import (
    Booking, BookingStatus, Notification, Payment, RequestResponse, Ride, RideRequest, TripShare, User, UserRole,
)
from app.routers import requests, rides
from test_command_trip_transitions import _family_share, _make_booking, _post
from test_last_seat_race import _ride


ROUTE = {"from_city": "Баймак", "to_city": "Сибай"}
PUBLICATION = {**ROUTE, "depart_at": "2030-01-01T10:00:00Z", "seats_total": 3, "price": 300}


@pytest.fixture
def trip(client, user_factory):
    driver = user_factory("Водитель поездки", role=UserRole.driver)
    passenger = user_factory("Пассажир поездки")
    ride = _ride(client, driver, seats=4)
    return driver, passenger, ride, _make_booking(client, passenger, ride)


def _assert_off(response):
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "rideshare_unavailable"


def _rows():
    with Session(engine) as session:
        return tuple(session.exec(select(model.id).order_by(model.id)).all()
                     for model in (Ride, RideRequest, RequestResponse, Booking, Notification, Payment, User))


def test_default_is_closed_and_feature_response_follows_only_rideshare(client, monkeypatch):
    assert Settings.model_fields["rideshare_enabled"].default is False
    original = client.get("/config/features").json()
    assert original["rides"] is True
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    expected = {**original, "rides": False}
    assert client.get("/config/features").json() == expected
    assert client.get("/api/v1/config/features").json() == expected


@pytest.mark.parametrize("prefix", ["", "/api/v1"])
def test_selling_new_places_and_legacy_admin_request_are_closed(client, user_factory, trip, monkeypatch, prefix):
    driver, passenger, rid, pending = trip
    another = user_factory("Новый пассажир")
    admin = user_factory("Дежурный", role=UserRole.admin)
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    before = _rows()
    _assert_off(client.post(prefix + "/rides", headers=driver["auth"], json=PUBLICATION))
    _assert_off(_post(client, driver, prefix + "/rides/commands/v1", "cmd1_" + uuid4().hex, PUBLICATION))
    _assert_off(client.post(prefix + "/bookings", headers=another["auth"], json={"ride_id": rid}))
    _assert_off(_post(client, another, prefix + "/bookings/commands/v1", "cmd1_" + uuid4().hex,
                      {"ride_id": rid, "seats": 1}))
    _assert_off(client.post(f"{prefix}/bookings/{pending}/confirm", headers=driver["auth"]))
    _assert_off(client.post(prefix + "/requests", headers=passenger["auth"], json=ROUTE))
    _assert_off(client.post(prefix + "/requests/for-another", headers=passenger["auth"],
                            json={**ROUTE, "for_relative_name": "Радик"}))
    _assert_off(client.post(prefix + "/admin/request-for-phone", headers=admin["auth"],
                            json={**ROUTE, "phone": "+79990009000"}))
    _assert_off(client.post(prefix + "/boost/free", headers=driver["auth"], json={"ride_id": rid}))
    assert _rows() == before
    with Session(engine) as session:
        assert session.get(Booking, pending).status == BookingStatus.pending
    cancelled = client.post(f"{prefix}/bookings/{pending}/cancel", headers=passenger["auth"])
    assert cancelled.status_code == 200, cancelled.text
    monkeypatch.setattr(settings, "rideshare_enabled", True)
    assert _make_booking(client, another, rid) != pending


def test_legacy_replays_return_the_previous_publication_and_request_without_effects(client, user_factory, monkeypatch):
    driver = user_factory("Водитель", role=UserRole.driver)
    passenger = user_factory("Пассажир")
    requests_to_replay = [("/rides", driver, PUBLICATION), ("/requests", passenger, ROUTE)]
    replies = [client.post(path, headers=user["auth"], json=body) for path, user, body in requests_to_replay]
    assert all(reply.status_code == 200 for reply in replies)
    before = _rows()
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    for (path, user, body), previous in zip(requests_to_replay, replies):
        same = client.post(path, headers=user["auth"], json=body)
        assert same.status_code == 200 and same.json()["id"] == previous.json()["id"], same.text
        _assert_off(client.post(path, headers=user["auth"], json={**body, "comment": "Другой рейс"}))
    assert _rows() == before


def test_series_preserves_published_dates_and_returns_the_off_reason_for_new_dates(client, user_factory, monkeypatch):
    driver = user_factory("Водитель серии", role=UserRole.driver)
    key = "cmd1_" + uuid4().hex
    first = "2030-01-01T10:00:00Z"
    second = "2030-01-02T10:00:00Z"
    initial = {"ride": PUBLICATION, "departures": [first]}
    published = _post(client, driver, "/rides/series", key, initial)
    assert published.status_code == 200, published.text
    previous_id = published.json()["items"][0]["ride_id"]
    assert previous_id is not None
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    answer = _post(client, driver, "/rides/series", key, {**initial, "departures": [first, second]})
    assert answer.status_code == 200, answer.text
    replay, denied = answer.json()["items"]
    assert replay["ride_id"] == previous_id and replay["already"] is True
    assert denied["outcome"] == "rejected" and denied["code"] == "rideshare_unavailable"
    monkeypatch.setattr(settings, "rideshare_enabled", True)
    remainder = {**initial, "departures": [second]}
    same_key = _post(client, driver, "/rides/series", key, remainder)
    assert same_key.json()["items"][0]["code"] == "rideshare_unavailable", same_key.text
    new_key = _post(client, driver, "/rides/series", "cmd1_" + uuid4().hex, remainder)
    assert new_key.json()["items"][0]["outcome"] == "applied", new_key.text


def test_a_lost_success_response_can_be_replayed_and_existing_trip_completed(client, trip, monkeypatch):
    driver, passenger, rid, booking = trip
    share = _family_share(client, driver, passenger, rid, booking)
    with Session(engine) as session:
        token = session.get(TripShare, share).token
    key = "cmd1_" + uuid4().hex
    path = "/rides/commands/v1"
    published = _post(client, driver, path, key, PUBLICATION)
    assert published.status_code == 200, published.text
    before = _rows()
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    again = _post(client, driver, path, key, PUBLICATION)
    assert again.status_code == 200 and again.json()["id"] == published.json()["id"], again.text
    assert _rows() == before
    assert client.get(f"/bookings/{booking}/details", headers=passenger["auth"]).status_code == 200
    assert client.get(f"/t/{token}/state.json").status_code == 200
    complete = client.post(f"/rides/{rid}/complete", headers=driver["auth"])
    assert complete.status_code == 200, complete.text
    with Session(engine) as session:
        assert session.get(Booking, booking).status == BookingStatus.done


def test_public_rides_filter_before_the_cache_and_page_but_preserve_own_history(client, trip, monkeypatch):
    driver, passenger, rid, _ = trip
    monkeypatch.setattr(settings, "parcels_enabled", True)
    parcel = _ride(client, driver, category="parcel", from_city="Акъяр")
    monkeypatch.setattr(rides, "cache_get_json", lambda *_: [{"id": rid, "category": "regular"}])
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    assert parcel in {item["id"] for item in client.get("/rides").json()}
    assert rid not in {item["id"] for item in client.get("/rides").json()}
    monkeypatch.setattr(settings, "parcels_enabled", False)
    assert client.get("/rides").json() == []
    assert client.get(f"/r/{parcel}/preview").status_code == 404
    assert client.get(f"/rides/{parcel}", headers=driver["auth"]).status_code == 200
    page = client.get("/rides/near", params={"from_city": "Баймак", "limit": 1}).json()
    assert page["count"] == 0 and page["items"] == []
    assert client.get(f"/rides/{rid}").status_code == 404
    assert client.get(f"/r/{rid}/preview").status_code == 404
    assert client.get(f"/rides/{rid}", headers=passenger["auth"]).status_code == 200
    assert client.get(f"/rides/{rid}", headers=driver["auth"]).status_code == 200


def test_telegram_automation_and_http_share_the_gate_for_pending_offers(client, user_factory, monkeypatch):
    passenger = user_factory("Владелец заявки")
    driver = user_factory("Водитель отклика", role=UserRole.driver)
    pending_rid = client.post("/requests", headers=passenger["auth"], json=ROUTE).json()["id"]
    offer_path = f"/requests/{pending_rid}/respond"
    offered = client.post(offer_path, headers=driver["auth"], json={"price": 200})
    assert offered.status_code == 200, offered.text
    offer = offered.json()["id"]
    shown = client.get(f"/requests/{pending_rid}/responses", headers=passenger["auth"]).json()
    version = next(item["offer_version"] for item in shown if item["id"] == offer)
    acceptance = {"offer_version": version}
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    before = _rows()
    closed_items = client.get(f"/requests/{pending_rid}/responses", headers=passenger["auth"]).json()
    closed_offer = next(item for item in closed_items if item["id"] == offer)
    assert not closed_offer["can_accept"] and not closed_offer["can_counter"]
    _assert_off(client.post(f"/responses/{offer}/accept", headers=passenger["auth"]))
    _assert_off(client.post(f"/responses/{offer}/counter", headers=passenger["auth"], json={"price": 180}))
    _assert_off(client.post(offer_path, headers=driver["auth"], json={"price": 220}))
    retried = client.post(offer_path, headers=driver["auth"], json={"price": 200})
    assert retried.status_code == 200 and retried.json()["id"] == offer, retried.text
    with Session(engine) as session:
        response = session.get(RequestResponse, offer)
        with pytest.raises(HTTPException) as exc:
            requests.accept_request_response(session, response)
        assert exc.value.detail["code"] == "rideshare_unavailable"
    assert _rows() == before
    monkeypatch.setattr(settings, "rideshare_enabled", True)
    accepted = client.post(f"/responses/{offer}/accept", headers=passenger["auth"], json=acceptance)
    assert accepted.status_code == 200, accepted.text
    monkeypatch.setattr(settings, "rideshare_enabled", False)
    replayed = client.post(f"/responses/{offer}/accept", headers=passenger["auth"], json=acceptance)
    assert replayed.status_code == 200 and replayed.json() == accepted.json(), replayed.text
