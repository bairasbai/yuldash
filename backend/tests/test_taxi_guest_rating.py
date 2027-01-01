"""A driver cannot rate the account that booked a taxi for a different passenger."""
import pytest
from sqlmodel import Session, select

from app import instant_service as isv
from app.db import engine
from app.models import InstantOrder, Rating
from test_instant import ORIG, _create_order, _driver_online, _heartbeat
from test_instant import fake_redis as fake_redis


@pytest.mark.parametrize("details", [
    {"for_name": "Fixture guest"}, {"for_phone": "+70000000000"}, {"for_other": True}, {},
])
def test_driver_rating_uses_only_the_direct_passenger(client, user_factory, fake_redis, monkeypatch, details):
    guest = bool(details)
    monkeypatch.setattr(isv, "passenger_stats", lambda *_: (4.7, 31))
    driver = _driver_online(client, user_factory, "Fixture driver")
    _heartbeat(client, driver, ORIG)
    buyer = user_factory("Fixture purchaser")
    order = _create_order(client, buyer, payment_method="cash", **details)
    oid = order["id"]
    url = f"/instant/orders/{oid}"
    offer = client.get(url, headers=driver["auth"]).json()
    assert (offer["passenger_rating"], offer["passenger_trips"]) == ((None, 0) if guest else (4.7, 31))
    pushed = {}
    with Session(engine) as session, monkeypatch.context() as patch:
        patch.setattr(isv, "send_push", lambda *args, data, **kwargs: pushed.update(data))
        isv._push_offer(session, session.get(InstantOrder, oid), driver["id"])
    assert (pushed["passenger_rating"], pushed["passenger_trips"]) == (("", "0") if guest else ("4.7", "31"))
    for transition in ("accept", "arrived", "onboard", "done"):
        assert client.post(f"{url}/{transition}", headers=driver["auth"]).status_code == 200
    completed = client.get(url, headers=driver["auth"]).json()
    assert (completed["passenger_rating"], completed["passenger_trips"]) == ((None, 0) if guest else (4.7, 31))
    receipt = client.get(f"{url}/receipt", headers=driver["auth"]).json()
    review = client.post(f"{url}/rate", headers=driver["auth"], json={"stars": 2, "tags": "late"})
    assert review.status_code == (403 if guest else 200)
    if guest:
        detail = review.json()["detail"]
        assert detail["code"] == "taxi_cannot_rate_guest_booking" and detail["ru"] and detail["ba"]
    for response in (completed, receipt):
        assert response["for_other"] is guest
        assert response["can_rate"] is not guest
    assert receipt["price_kop"] > 0 and receipt["driver_net_kop"] >= 0
    with Session(engine) as check:
        row = check.exec(select(Rating).where(Rating.order_id == oid, Rating.rater_id == driver["id"])).first()
        if guest:
            assert row is None
        else:
            assert row.ratee_id == buyer["id"] and row.stars == 2 and row.tags == "late"
    # Only the actual traveller can review the driver of a guest order.
    rider_feedback = client.post(f"{url}/rate", headers=buyer["auth"], json={"stars": 5, "tags": "safe"})
    if guest:
        assert rider_feedback.status_code == 403
        assert rider_feedback.json()["detail"]["code"] == "taxi_rating_requires_traveller"
        assert client.get(f"{url}/receipt", headers=buyer["auth"]).json()["can_rate"] is False
    else:
        assert rider_feedback.status_code == 200 and rider_feedback.json()["ratee_id"] == driver["id"]
    if guest:
        with Session(engine) as session:
            session.add(Rating(order_id=oid, rater_id=driver["id"], ratee_id=buyer["id"], stars=1, tags="late"))
            session.commit()
        assert client.get(url, headers=driver["auth"]).json()["my_stars"] == 0
        historical = client.get(f"{url}/receipt", headers=driver["auth"]).json()
        assert historical["my_stars"] == 0 and not historical["my_rating_tags"]
