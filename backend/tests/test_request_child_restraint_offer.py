"""A displayed promise on an existing ride survives only the matching acceptance."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Block, Booking, BookingStatus, Payment, RequestResponse, Ride, RideRequest, UserRole
from app.routers.requests import accept_request_response
from fastapi import HTTPException
from test_rideshare_child_restraint_driver import CAR, SEAT, _stock, scene  # noqa: F401


PRICE = 375


@pytest.fixture
def opportunity(client, scene, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_child_restraint_offer_enabled", True)
    driver, passenger, rid = scene
    assert _stock(client, driver, rid, SEAT).status_code == 200
    return driver, passenger, rid


def add_request(client, passenger, frm="Ургаза", to="Бурибай", **child_fields):
    body = {"from_city": frm, "to_city": to, "seats": 1, **child_fields}
    result = client.post("/requests", headers=passenger["auth"], json=body)
    assert result.status_code == 200, result.text
    return result.json()


def review(client, driver, request_id, rid, price=PRICE):
    return client.get(f"/requests/{request_id}/child-restraint-offer", headers=driver["auth"],
                      params={"ride_id": rid, "price": price})


def respond(client, driver, request_id, rid, version=None, price=PRICE):
    body = {"ride_id": rid, "price": price}
    if version is not None:
        body.update(child_restraint_confirmed=True, child_restraint_offer_version=version)
    return client.post(f"/requests/{request_id}/respond", headers=driver["auth"], json=body)


def displayed_offer(client, driver, passenger, rid, request_id):
    quote = review(client, driver, request_id, rid)
    assert quote.status_code == 200, quote.text
    preview = quote.json()
    assert preview["child_restraint_request"] == SEAT
    assert preview["price"] == PRICE and preview["ride_id"] == rid
    assert preview["vehicle"] == f'{CAR["car_make"]} {CAR["car_model"]}'
    sent = respond(client, driver, request_id, rid, preview["version"])
    assert sent.status_code == 200, sent.text
    again = respond(client, driver, request_id, rid, preview["version"])
    assert again.json() == sent.json()
    resp_id = sent.json()["id"]
    rows = client.get(f"/requests/{request_id}/responses", headers=passenger["auth"]).json()
    shown = next(item for item in rows if item["id"] == resp_id)
    assert shown["child_restraint_confirmed"] and shown["can_accept"]
    assert shown["child_restraint_request"] == SEAT
    return resp_id, shown["offer_version"]


def accept(client, actor, offer, version=None):
    resp_id, shown = offer
    return client.post(f"/responses/{resp_id}/accept", headers=actor["auth"],
                       json={"offer_version": shown if version is None else version})


def assert_no_booking(rid, request_id):
    with Session(engine) as session:
        assert session.get(RideRequest, request_id).status == "active"
        assert session.get(Ride, rid).seats_left == 4
        assert session.exec(select(Booking).where(Booking.ride_id == rid)).first() is None


def test_review_is_private_unlisted_and_does_not_reserve_a_booking(client, opportunity, user_factory):
    driver, passenger, rid = opportunity
    outsider = user_factory("Other driver", role=UserRole.driver)
    reqid = add_request(client, passenger, child_restraint_request=SEAT)["id"]
    path = f"/requests/{reqid}/child-restraint-offer"
    assert client.get(path, params={"ride_id": rid, "price": PRICE}).status_code == 401
    assert review(client, passenger, reqid, rid).status_code == 409
    mismatch = review(client, outsider, reqid, rid)
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "request_child_restraint_ride_required"

    quote = review(client, driver, reqid, rid)
    assert quote.status_code == 200, quote.text
    assert quote.headers["cache-control"] == "no-store"
    reviewed = quote.json()
    assert reviewed["ride_id"] == rid and reviewed["child_restraint_request"] == SEAT
    assert_no_booking(rid, reqid)
    with Session(engine) as session:
        assert session.exec(select(RequestResponse).where(RequestResponse.request_id == reqid)).first() is None


@pytest.mark.parametrize("driver_blocks", [True, False])
def test_review_rejects_a_block_in_either_direction(client, opportunity, driver_blocks):
    driver, passenger, rid = opportunity
    reqid = add_request(client, passenger, child_restraint_request=SEAT)["id"]
    blocker, blocked = (driver, passenger) if driver_blocks else (passenger, driver)
    with Session(engine) as session:
        session.add(Block(user_id=blocker["id"], blocked_user_id=blocked["id"]))
        session.commit()

    assert review(client, driver, reqid, rid).status_code == 409
    assert_no_booking(rid, reqid)


def test_owner_accepts_reviewed_device_at_same_price_and_replays_exactly(client, opportunity, user_factory):
    driver, passenger, rid = opportunity
    row = add_request(client, passenger, child_restraint_request=SEAT)
    assert row["child_seat"] and row["child_restraint_request"] == SEAT and row["can_request_child_restraint"]
    reqid = row["id"]
    offer = displayed_offer(client, driver, passenger, rid, reqid)
    admin = user_factory("Администратор проверки", role=UserRole.admin)
    assert accept(client, admin, offer).status_code == 409
    assert accept(client, driver, offer).status_code == 409
    with Session(engine) as session, pytest.raises(HTTPException) as automatic:
        accept_request_response(session, session.get(RequestResponse, offer[0]))
    assert automatic.value.status_code == 409
    assert_no_booking(rid, reqid)

    accepted = accept(client, passenger, offer)
    assert accepted.status_code == 200, accepted.text
    booking_id = accepted.json()["booking_id"]
    assert accept(client, passenger, offer).json() == {"booking_id": booking_id}
    assert accept(client, passenger, offer, version="0" * 32).status_code == 409
    assert accept(client, admin, offer).status_code == 409
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert (booking.status, booking.price, booking.child_restraint_mode) == (BookingStatus.confirmed, PRICE, "driver")
        assert (booking.child_restraint_request_seats, booking.child_restraint_request_boosters) == (1, 0)
        assert (booking.pickup_stop, booking.dropoff_stop) == ("Ургаза", "Бурибай")
        assert session.get(Ride, rid).seats_left == 3
        assert session.get(RideRequest, reqid).status == "matched"
        assert session.get(RequestResponse, offer[0]).child_restraint_accepted_version == offer[1]
        assert session.exec(select(Payment).where(Payment.booking_id == booking_id)).first() is None


def test_changed_displayed_price_or_request_never_creates_an_offer(client, opportunity):
    driver, passenger, rid = opportunity
    reqid = add_request(client, passenger, child_restraint_request=SEAT)["id"]
    original = review(client, driver, reqid, rid).json()["version"]
    wrong_price = respond(client, driver, reqid, rid, original, price=PRICE + 1)
    assert wrong_price.status_code == 409
    assert wrong_price.json()["detail"]["code"] == "request_child_restraint_offer_changed"
    changed = client.patch(f"/requests/{reqid}", headers=passenger["auth"], json={"comment": "Любая удобная точка"})
    assert changed.status_code == 200, changed.text
    refused = respond(client, driver, reqid, rid, original)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "request_child_restraint_offer_changed"
    assert_no_booking(rid, reqid)
    with Session(engine) as session:
        assert session.exec(select(RequestResponse).where(RequestResponse.request_id == reqid)).first() is None


@pytest.mark.parametrize("reason", ["off", "vehicle", "terms"])
def test_stale_or_disabled_offer_is_refused_without_claiming_request(client, opportunity, monkeypatch, reason):
    driver, passenger, rid = opportunity
    reqid = add_request(client, passenger, child_restraint_request=SEAT)["id"]
    offer = displayed_offer(client, driver, passenger, rid, reqid)
    if reason == "off":
        monkeypatch.setattr(settings, "rideshare_child_restraint_offer_enabled", False)
    elif reason == "vehicle":
        changed = client.post("/driver/profile", headers=driver["auth"], json={**CAR, "car_model": "Vesta"})
        assert changed.status_code == 200, changed.text
    else:
        with Session(engine) as session:
            ride = session.get(Ride, rid)
            ride.depart_at += timedelta(minutes=5)
            ride.terms_version += 1
            session.commit()
    result = accept(client, passenger, offer)
    assert result.status_code == 409, result.text
    assert_no_booking(rid, reqid)
    with Session(engine) as session:
        assert session.get(RequestResponse, offer[0]).status == "offered"


def test_legacy_child_request_cannot_create_or_accept_an_unverified_offer(client, opportunity):
    driver, passenger, rid = opportunity
    reqid = add_request(client, passenger, child_seat=True)["id"]
    result = respond(client, driver, reqid, rid)
    assert result.status_code == 409
    assert result.json()["detail"]["code"] == "request_child_restraint_details_required"
    with Session(engine) as session:
        old = RequestResponse(request_id=reqid, driver_id=driver["id"], price=PRICE, current_price=PRICE, ride_id=rid)
        session.add(old)
        session.commit()
        respid = old.id
    shown = client.get(f"/requests/{reqid}/responses", headers=passenger["auth"]).json()[0]
    assert shown["child_seat"] and shown["child_restraint_request"] is None
    assert not shown["can_accept"]
    result = accept(client, passenger, (respid, shown["offer_version"]))
    assert result.status_code == 409
    assert_no_booking(rid, reqid)


def test_price_only_edit_keeps_device_request_and_explicit_null_clears_it(client, opportunity):
    _, passenger, _ = opportunity
    reqid = add_request(client, passenger, child_restraint_request=SEAT)["id"]
    path = f"/requests/{reqid}"
    edited = client.patch(path, headers=passenger["auth"], json={"max_price": 400})
    assert edited.status_code == 200, edited.text
    assert edited.json()["child_restraint_request"] == SEAT
    clear = client.patch(path, headers=passenger["auth"], json={"child_restraint_request": None})
    assert clear.status_code == 200, clear.text
    assert clear.json()["child_restraint_request"] is None and not clear.json()["child_seat"]


def test_full_route_review_returns_both_displayable_endpoints(client, opportunity):
    driver, passenger, rid = opportunity
    reqid = add_request(client, passenger, frm="Сибай", to="Акъяр", child_restraint_request=SEAT)["id"]
    result = review(client, driver, reqid, rid)
    assert result.status_code == 200, result.text
    assert (result.json()["pickup_stop"], result.json()["dropoff_stop"]) == ("Сибай", "Акъяр")
    assert_no_booking(rid, reqid)


def test_offer_requests_do_not_reserve_and_disjoint_legs_can_reuse_the_device(client, opportunity, user_factory):
    driver, first, rid = opportunity
    second = user_factory("Второй синтетический пассажир")
    first_request = add_request(client, first, frm="Сибай", to="Ургаза", child_restraint_request=SEAT)["id"]
    second_request = add_request(client, second, frm="Бурибай", to="Акъяр", child_restraint_request=SEAT)["id"]
    assert review(client, driver, first_request, rid).json()["pickup_stop"] == "Сибай"
    assert review(client, driver, second_request, rid).json()["dropoff_stop"] == "Акъяр"
    first_offer = displayed_offer(client, driver, first, rid, first_request)
    second_offer = displayed_offer(client, driver, second, rid, second_request)
    assert_no_booking(rid, first_request)
    first_accepted = accept(client, first, first_offer)
    assert first_accepted.status_code == 200, first_accepted.text
    second_accepted = accept(client, second, second_offer)
    assert second_accepted.status_code == 200, second_accepted.text
    with Session(engine) as session:
        bookings = session.exec(select(Booking).where(Booking.ride_id == rid)).all()
        assert len(bookings) == 2 and all(b.child_restraint_request_seats == 1 for b in bookings)


def test_postgres_concurrent_accepts_take_the_last_overlapping_device_once(client, opportunity, user_factory):
    if engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL row locks")
    driver, first, rid = opportunity
    second = user_factory("Синтетическая гонка за кресло")
    pair = []
    for passenger in (first, second):
        reqid = add_request(client, passenger, child_restraint_request=SEAT)["id"]
        pair.append((passenger, displayed_offer(client, driver, passenger, rid, reqid)))
    barrier = Barrier(2, timeout=10)

    def race(actor_and_offer):
        passenger, offer = actor_and_offer
        barrier.wait()
        return accept(client, passenger, offer)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(race, pair))
    assert sorted(res.status_code for res in outcomes) == [200, 409]
    with Session(engine) as session:
        bookings = session.exec(select(Booking).where(Booking.ride_id == rid)).all()
        assert len(bookings) == 1
        assert bookings[0].child_restraint_request_seats == 1
