from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlmodel import Session

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, RideCategory, UserRole
from app.rideshare_bank_models import RideshareBankCheckout, RideshareBankOperation
from app.timeutil import utcnow
from test_segment_price import _booking, _post_ride
from test_segment_seats import _book, _mkride, _pax, _state


@pytest.fixture
def future_price(monkeypatch):
    monkeypatch.setattr(settings, "rideshare_future_booking_price_enabled", True)


@pytest.mark.parametrize(("method", "suffix"), [("PATCH", ""), ("POST", "/edit")])
def test_mixed_segment_prices_protect_existing_and_charge_new(
    client, user_factory, future_price, method, suffix,
):
    driver = _pax(user_factory, "Водитель с ценами по участкам", role=UserRole.driver)
    rid = _mkride(driver, seats=4, price=500, stop_prices_json="[300, 400]")
    early = _book(client, _pax(user_factory, "Первый участок"), rid,
                  pickup_stop="Сибай", dropoff_stop="Ургаза", expected_price=300)
    middle = _book(client, _pax(user_factory, "Второй участок"), rid,
                   pickup_stop="Ургаза", dropoff_stop="Бурибай", expected_price=100)
    with Session(engine) as session:
        booked = session.get(Booking, early)
        booked.pay_amount = 275
        session.add(booked)
        session.commit()
    version = _state(rid)[3]
    updated = client.request(method, f"/rides/{rid}{suffix}", headers=driver["auth"], json={
        "price": 600, "stop_prices": [350, 420],
        "price_new_bookings_only": True, "expected_terms_version": version,
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["terms_version"] == version + 1
    assert (_booking(early).price, _booking(early).pay_amount) == (300, 275)
    assert (_booking(middle).price, _booking(middle).pay_amount) == (70, 70)
    fresh = _book(client, _pax(user_factory, "Новая бронь"), rid, expected_price=600)
    assert (_booking(fresh).price, _booking(fresh).pay_amount) == (600, 600)
    owned = client.get("/driver/rides", headers=driver["auth"]).json()
    assert next(ride for ride in owned if ride["id"] == rid)["can_price_new_bookings_only"] is True
    assert not client.get(f"/rides/{rid}").json().get("can_price_new_bookings_only")


@pytest.mark.parametrize(("enabled", "opt_in", "version_kind", "category", "code"), [
    (False, True, "fresh", RideCategory.regular, "price_up_with_bookings"),
    (True, False, "fresh", RideCategory.regular, "price_up_with_bookings"),
    (True, True, "absent", RideCategory.regular, "price_up_with_bookings"),
    (True, True, "stale", RideCategory.regular, "ride_terms_changed"),
    (True, True, "fresh", RideCategory.parcel, "price_up_with_bookings"),
    (True, True, "fresh", RideCategory.cargo, "price_up_with_bookings"),
])
def test_future_price_is_explicit_current_and_passenger_only(
    client, user_factory, monkeypatch, enabled, opt_in, version_kind, category, code,
):
    monkeypatch.setattr(settings, "rideshare_future_booking_price_enabled", enabled)
    driver = _pax(user_factory, "Водитель проверяемой категории", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир проверки")
    rid = _mkride(driver, price=500, category=category)
    with Session(engine) as session:
        booking = Booking(ride_id=rid, passenger_id=passenger["id"], status=BookingStatus.confirmed,
                          price=500, pay_amount=500)
        session.add(booking)
        session.commit()
    body = {"price": 630, "price_new_bookings_only": opt_in}
    if version_kind != "absent":
        body["expected_terms_version"] = _state(rid)[3] + (1 if version_kind == "stale" else 0)
    response = client.patch(f"/rides/{rid}", headers=driver["auth"], json=body)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == code
    with Session(engine) as session:
        assert session.get(Ride, rid).price == 500


def test_raise_does_not_reprice_a_manual_request_when_it_gets_confirmed(client, user_factory, monkeypatch, future_price):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver = _pax(user_factory, "Водитель ручной заявки", role=UserRole.driver)
    passenger = _pax(user_factory, "Просит по старой цене")
    published = _post_ride(client, driver, price=700, waypoints="Ургаза", stop_boarding_minutes=[20])
    assert published.status_code == 200, published.text
    rid = published.json()["id"]
    bid = _book(client, passenger, rid, pickup_stop="Ургаза", dropoff_stop="Акъяр", large_baggage=True)
    original = _booking(bid)
    assert original.status == BookingStatus.pending and original.manual_request_expires_at is not None
    edited = client.patch(f"/rides/{rid}", headers=driver["auth"], json={
        "price": 820, "price_new_bookings_only": True, "expected_terms_version": _state(rid)[3],
    })
    assert edited.status_code == 200, edited.text
    assert _booking(bid).manual_request_expires_at == original.manual_request_expires_at
    confirmed = client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200, confirmed.text
    assert (_booking(bid).status, _booking(bid).price) == (BookingStatus.confirmed, 700)


@pytest.mark.parametrize("payment_state", ["dispatched", "succeeded"])
def test_edit_cannot_change_an_existing_bank_obligation(client, user_factory, future_price, payment_state):
    driver = _pax(user_factory, "Водитель с тестовой банковской записью", role=UserRole.driver)
    rid = _mkride(driver, price=500, stop_prices_json="[300, 400]")
    bid = _book(client, _pax(user_factory, "Оплата в сверке"), rid, pickup_stop="Ургаза", dropoff_stop="Бурибай")
    with Session(engine) as session:
        checkout = RideshareBankCheckout(booking_id=bid, amount_kop=10000, payout_kop=10000, test_mode=True)
        session.add(checkout)
        session.flush()
        session.add(RideshareBankOperation(
            checkout_id=checkout.id, resource="payments", state=payment_state,
            amount_kop=10000, settlement_kop=10000, dispatched_at=utcnow(),
        ))
        session.commit()
    version = _state(rid)[3]
    body = {"price": 600, "price_new_bookings_only": True, "expected_terms_version": version}
    legacy_discount = client.patch(f"/rides/{rid}", headers=driver["auth"], json={
        "price": 480, "stop_prices": [330, 400], "expected_terms_version": version,
    })
    assert legacy_discount.status_code == 409
    # The old guard can reject an increase on a booked segment; a pure D7
    # decrease must also respect a dispatched or successful bank operation.
    assert legacy_discount.json()["detail"]["code"] == "booking_bank_in_progress"
    refused = client.patch(f"/rides/{rid}", headers=driver["auth"], json={**body, "stop_prices": [350, 420]})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "booking_bank_in_progress", refused.text
    assert _state(rid)[3] == version
    with Session(engine) as session:
        assert session.get(Ride, rid).price == 500
    pure_raise = client.patch(f"/rides/{rid}", headers=driver["auth"], json=body)
    assert pure_raise.status_code == 200, pure_raise.text
    assert (_booking(bid).price, _booking(bid).pay_amount) == (100, 100)


def test_concurrent_raise_and_booking_cannot_charge_a_stale_price(client, user_factory, future_price):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires two PostgreSQL transactions")
    driver = _pax(user_factory, "Водитель при гонке цены", role=UserRole.driver)
    passenger = _pax(user_factory, "Пассажир при гонке цены")
    rid = _mkride(driver, price=500)
    version = _state(rid)[3]
    start = Barrier(2, timeout=10)

    def raise_price():
        start.wait()
        return client.patch(f"/rides/{rid}", headers=driver["auth"], json={
            "price": 600, "price_new_bookings_only": True, "expected_terms_version": version,
        })

    def book_old_terms():
        start.wait()
        return client.post("/bookings", headers=passenger["auth"], json={
            "ride_id": rid, "expected_price": 500, "expected_terms_version": version,
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        edit = pool.submit(raise_price)
        book = pool.submit(book_old_terms)
        edited, booked = edit.result(timeout=15), book.result(timeout=15)
    assert sorted([edited.status_code, booked.status_code]) == [200, 409], (edited.text, booked.text)
    if booked.status_code == 200:
        assert (_booking(booked.json()["id"]).price, _booking(booked.json()["id"]).pay_amount) == (500, 500)
    else:
        fresh = _book(client, passenger, rid, expected_price=600)
        assert (_booking(fresh).price, _booking(fresh).pay_amount) == (600, 600)
