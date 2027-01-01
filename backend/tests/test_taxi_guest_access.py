from datetime import timezone

import pytest
from app import instant_service as isv
from app.db import engine
from app.models import Incident, Rating
from app.safety_logic import _exclude_linked_ratings
from app.services import driver_rating, user_rating, users_rating_agg
from app.timeutil import utcnow
from sqlmodel import Session, select
from test_instant import ORIG, _create_order, _driver_online, _heartbeat
from test_instant import fake_redis as fake_redis


@pytest.fixture
def guest_scene(client, user_factory, fake_redis):
    driver = _driver_online(client, user_factory, "Fixture driver")
    _heartbeat(client, driver, ORIG)
    buyer = user_factory("Fixture purchaser")
    order = _create_order(client, buyer, for_other=True, payment_method="cash")
    return order, buyer, driver


def _view(client, key, session_key=None):
    return client.post("/instant/guest/view", json={"key": key, "session_key": session_key})


def _issue(client, path, actor, revision=0, key="a" * 64):
    return client.post(path, headers=actor["auth"], json={"revision": revision, "key": key})


def _key(response):
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["url"].split("#")[1]


def _transition(client, order_id, driver, *transitions):
    for step in transitions:
        response = client.post(f"/instant/orders/{order_id}/{step}", headers=driver["auth"])
        assert response.status_code == 200, response.text


def test_guest_sees_breakdown_without_stop_point_or_receipt(client, guest_scene):
    order, buyer, driver = guest_scene
    oid = order["id"]
    route = f"/instant/orders/{oid}"
    key = _key(_issue(client, route + "/guest-access", buyer))
    _transition(client, oid, driver, "accept", "arrived", "onboard")
    measured_at = utcnow().replace(tzinfo=timezone.utc).isoformat()
    result = client.post(route + "/breakdown", headers=driver["auth"], json={
        "boarding_revision": 0, "reassigns": 0,
        "stop": {"lat": 52.7, "lng": 58.5, "shared": True, "measured_at": measured_at},
    })
    assert result.status_code == 200
    view = _view(client, key).json()
    assert view["status"] == "done" and view["early_finish_reason"] == "breakdown"
    assert not (set(view) & {"breakdown_stop", "amount_kop", "passenger_price_kop", "to_lat", "to_lng"})
    assert not view["to_text"] and not view["driver_phone"]
    assert client.get(route, headers=buyer["auth"]).json()["breakdown_stop"] == {"lat": 52.7, "lng": 58.5}


def test_customer_link_and_boarding_proof_allow_one_guest_rating(client, guest_scene, monkeypatch):
    order, buyer, driver = guest_scene
    oid = order["id"]
    path = f"/instant/orders/{oid}/guest-access"
    notified = []
    monkeypatch.setattr(isv, "push_bilingual", lambda _, uid, *args, data=None: notified.append((uid, data)))
    key = _key(_issue(client, path, buyer))
    assert _key(_issue(client, path, buyer)) == key
    early = _view(client, key)
    assert early.status_code == 200
    assert not early.json()["from_text"]
    assert not early.json()["driver_phone"]
    assert not early.json()["can_claim"]
    assert set(early.json()) == {
        "status", "reference", "from_text", "to_text", "vehicle", "plate",
        "driver_phone", "rating", "stars", "can_claim", "confirmed", "price_consent_waiting",
    }
    _transition(client, oid, driver, "accept", "arrived")
    claim_body = {"key": key, "session_key": "b" * 64}
    live = _view(client, **claim_body).json()
    assert live["from_text"] == order["from_text"] and live["can_claim"]
    assert not live["driver_phone"]  # Telegram placeholder is not a callable number.
    claim = client.post("/instant/guest/claim", json=claim_body)
    assert claim.status_code == 200, claim.text
    code = claim.json()["code"]
    assert client.post("/instant/guest/claim", json=claim_body).json()["code"] == code
    _transition(client, oid, driver, "onboard")
    confirmation = client.post(path + "/confirm", headers=driver["auth"], json={"code": code})
    assert confirmation.status_code == 200 and confirmation.json()["confirmed"] is True
    assert confirmation.json()["confirm_allowed"] is False
    assert client.post(path + "/confirm", headers=driver["auth"], json={"code": code}).json() == confirmation.json()
    assert _view(client, **claim_body).json()["confirmed"] is True
    _transition(client, oid, driver, "done")
    assert len(notified) == 4 and all(uid == buyer["id"] for uid, _ in notified)
    assert _view(client, key).json()["rating"] == "unverified"
    after = _view(client, **claim_body).json()
    assert after["rating"] == "available"
    assert not after["from_text"] and not after["driver_phone"]
    assert client.get(f"/instant/orders/{oid}/receipt", headers=buyer["auth"]).status_code == 200
    assert client.post("/instant/guest/rate", json={**claim_body, "stars": 4, "text": "Fixture"}).status_code == 422
    feedback = client.post("/instant/guest/rate", json={**claim_body, "stars": 4})
    assert feedback.status_code == 200, feedback.text
    assert client.post("/instant/guest/rate", json={**claim_body, "stars": 2}).json()["stars"] == 4
    assert _view(client, **claim_body).json()["rating"] == "submitted"
    with Session(engine) as session:
        rating, = session.exec(select(Rating).where(Rating.order_id == oid)).all()
        assert rating.rater_id is None and rating.ratee_id == driver["id"] and rating.stars == 4
        assert user_rating(session, driver["id"]) == driver_rating(session, driver["id"]) == (4.0, 1)
        assert users_rating_agg(session, {driver["id"]}) == {driver["id"]: (4.0, 1)}
        _exclude_linked_ratings(session, Incident(
            order_id=oid, reporter_id=buyer["id"], respondent_id=driver["id"], type="harassment",
        ))
        assert driver_rating(session, driver["id"]) == (0.0, 0)


def test_driver_fallback_only_exposes_trip_and_customer_can_revoke_it(client, guest_scene):
    order, buyer, driver = guest_scene
    oid = order["id"]
    path = f"/instant/orders/{oid}/guest-access"
    _transition(client, oid, driver, "accept", "arrived", "onboard")
    driver_key = _key(_issue(client, path, driver))
    assert _view(client, driver_key).json()["status"] == "onboard"
    assert not _view(client, driver_key).json()["can_claim"]
    customer_key = _key(_issue(client, path, buyer, revision=1))
    assert driver_key != customer_key
    assert _view(client, driver_key).status_code == 404
    assert client.delete(path + "?revision=1", headers=buyer["auth"]).status_code == 409
    assert _view(client, customer_key).status_code == 200
    assert client.delete(path + "?revision=2", headers=buyer["auth"]).status_code == 200
    assert client.delete(path + "?revision=2", headers=buyer["auth"]).status_code == 200
    assert _view(client, customer_key).status_code == 404
    assert _issue(client, path, driver, revision=3).status_code == 409
