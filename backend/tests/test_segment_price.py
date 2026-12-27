# -*- coding: utf-8 -*-
"""RS-02 Б: цена до своей остановки (целые рубли, D7).

Сибай → Ургаза → Бурибай → Акъяр за 500 ₽, цены до остановок [300, 400]:
Сибай→Ургаза 300, Ургаза→Бурибай 100, Бурибай→Акъяр 100, Ургаза→Акъяр 200.
Бронь платит за СВОЙ участок × места; с живыми бронями цену можно только снижать —
и целиком, и по участку каждой брони. Нигде никаких копеек: 300 — это 300 ₽, не 30000.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import ride_seats
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, UserRole
from test_segment_seats import _book, _mkride, _pax, _state


def _post_ride(client, driver, **fields):
    body = {"from_city": "Сибай", "to_city": "Акъяр", "depart_at": "2030-01-01T10:00:00",
            "seats_total": 3, "price": 500, **fields}
    return client.post("/rides", headers=driver["auth"], json=body)


def _booking(bid):
    with Session(engine) as session:
        return session.get(Booking, bid)


# ---------- разбор и математика ----------

def test_segment_price_math():
    """Без цен — полная; остановка 300/конец 500 → второй участок 200; NULL/«» — края."""
    пустой = SimpleNamespace(waypoints="Ургаза | Бурибай", price=500, stop_prices_json="")
    assert ride_seats.segment_price(пустой, "Ургаза", "Бурибай") == 500     # цен нет → полная
    рейс = SimpleNamespace(waypoints="Ургаза | Бурибай", price=500, stop_prices_json="[300, 400]")
    assert ride_seats.segment_price(рейс, "", "Ургаза") == 300              # Сибай→Ургаза
    assert ride_seats.segment_price(рейс, "Ургаза", "Акъяр") == 200         # Ургаза→Акъяр
    assert ride_seats.segment_price(рейс, "Ургаза", "Бурибай") == 100
    assert ride_seats.segment_price(рейс, None, None) == 500                # старый клиент — весь путь
    assert ride_seats.segment_price(рейс, "ЧужоеСело", None) == 500         # незнакомая посадка — от начала
    битый = SimpleNamespace(waypoints="Ургаза", price=500, stop_prices_json="{не json")
    assert ride_seats.segment_price(битый, None, None) == 500               # битое хранилище → полная


def test_validate_stop_prices_codes(client, user_factory):
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    случаи = [
        (_post_ride(client, driver, waypoints="Ургаза", price=0, stop_prices=[100]),
         "stop_prices_need_price"),
        (_post_ride(client, driver, waypoints="Ургаза", price=500, stop_prices=[300, 400]),
         "stop_prices_count"),
        (_post_ride(client, driver, waypoints="Ургаза", price=500, stop_prices=[500]),
         "stop_prices_order"),
        (_post_ride(client, driver, waypoints="Ургаза | Бурибай", price=500, stop_prices=[300, 250]),
         "stop_prices_order"),
        (_post_ride(client, driver, waypoints="Ургаза | Ургаза", price=500, stop_prices=[300, 400]),
         "stop_prices_count"),
    ]
    for r, код in случаи:
        assert r.status_code == 400, (код, r.text)
        detail = r.json()["detail"]
        assert detail["code"] == код and detail["ru"] and detail["ba"]


# ---------- публикация: контракт ----------

def test_publish_get_contract(client, user_factory):
    # Отдельный день, чтобы общие фикстуры не вытеснили поездку с первой страницы.
    trip_date = "2030-07-19"
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    r = _post_ride(client, driver, waypoints="Ургаза", price=500, stop_prices=[300],
                   depart_at=f"{trip_date}T10:00:00")
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    # Хранение — JSON-список в порядке частей.
    with Session(engine) as session:
        assert session.get(Ride, rid).stop_prices_json == "[300]"
    # Выход строго один: [{stop, price}] в обоих выдачах.
    card = client.get(f"/rides/{rid}")
    assert card.status_code == 200, card.text
    assert card.json()["stop_prices"] == [{"stop": "Ургаза", "price": 300}]
    assert card.json()["segment_price"] == 500   # участок не выбран — полная цена
    feed = client.get("/rides", params={"from_city": "Ургаза", "to_city": "Акъяр", "date": trip_date})
    assert feed.status_code == 200, feed.text
    hits = [x for x in feed.json() if x["id"] == rid]
    assert hits and hits[0]["stop_prices"] == [{"stop": "Ургаза", "price": 300}]
    assert hits[0]["segment_price"] == 200       # участок запроса Ургаза→Акъяр

    nearby = client.get("/rides/near", params={
        "from_cities": "Ургаза", "to_cities": "Акъяр", "date": trip_date,
    })
    assert nearby.status_code == 200, nearby.text
    found, = (item for item in nearby.json()["items"] if item["id"] == rid)
    assert (found["price"], found["segment_price"]) == (500, 200)


def test_publish_twin_and_series(client, user_factory):
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    first = _post_ride(client, driver, waypoints="Ургаза", price=500, stop_prices=[300])
    assert first.status_code == 200, first.text
    # Повтор с ТЕМИ ЖЕ ценами — тот же рейс (дедуп); с другими — новый.
    twin = _post_ride(client, driver, waypoints="Ургаза", price=500, stop_prices=[300])
    assert twin.status_code == 200 and twin.json()["id"] == first.json()["id"]
    other = _post_ride(client, driver, waypoints="Ургаза", price=500, stop_prices=[250])
    assert other.status_code == 200 and other.json()["id"] != first.json()["id"]
    # Серия — цены копируются во все рейсы.
    series = _post_ride(client, driver, waypoints="Ургаза", price=500, stop_prices=[300],
                        recurrence="daily", depart_at="2030-02-01T10:00:00")
    assert series.status_code == 200, series.text
    with Session(engine) as session:
        rides = session.exec(select(Ride).where(Ride.driver_id == driver["id"],
                                                Ride.recurrence == "daily")).all()
        assert len(rides) >= 5 and all(r.stop_prices_json == "[300]" for r in rides)


# ---------- бронь ----------

def test_booking_pays_own_segment_times_seats(client, user_factory):
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    rid = _mkride(driver, seats=4, price=500, stop_prices_json="[300, 400]")
    булат = _pax(user_factory, "Price bulat")
    # Ургаза → Акъяр, одно место: 200 ₽; два места с подтверждённой ценой: 400 ₽.
    b1 = _book(client, булат, rid, pickup_stop="Ургаза", dropoff_stop="Акъяр", seats=1)
    assert _booking(b1).price == 200 and _booking(b1).pay_amount == 200
    b2 = _book(client, _pax(user_factory, "Price p2"), rid,
               pickup_stop="Ургаза", dropoff_stop="Акъяр", seats=2, expected_price=200)
    assert _booking(b2).price == 400 and _booking(b2).pay_amount == 400
    # Сибай → Ургаза: 300 ₽; весь путь: 500 ₽.
    b3 = _book(client, _pax(user_factory, "Price p3"), rid, pickup_stop="Сибай", dropoff_stop="Ургаза")
    assert _booking(b3).price == 300
    b4 = _book(client, _pax(user_factory, "Price p4"), rid, seats=1)
    assert _booking(b4).price == 500
    # Подтверждённая цена не сошлась — 409 price_changed с актуальной в теле.
    r = client.post("/bookings", headers=_pax(user_factory, "Price p5")["auth"], json={
        "ride_id": rid, "seats": 1, "pickup_stop": "Ургаза", "dropoff_stop": "Акъяр",
        "expected_price": 500})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "price_changed"
    assert r.json()["detail"]["price"] == 200
    # Квитанция — в тех же рублях, никаких 20000.
    with Session(engine) as session:
        b = session.get(Booking, b2)
        b.status = BookingStatus.done
        session.add(b)
        session.commit()
    receipt = client.get(f"/trips/{b2}/receipt", headers=_receipt_auth(b2))
    assert receipt.status_code == 200 and receipt.json()["amount"] == 400


def _receipt_auth(bid):
    with Session(engine) as session:
        b = session.get(Booking, bid)
        from app.security import make_token
        return {"Authorization": f"Bearer {make_token(b.passenger_id)}"}


# ---------- правка цен ----------

def test_edit_lowers_every_segment_and_rewrites_bookings(client, user_factory):
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    rid = _mkride(driver, seats=4, price=500, stop_prices_json="[300, 400]")
    b1 = _book(client, _pax(user_factory, "Price p1"), rid, pickup_stop="Сибай", dropoff_stop="Ургаза")
    b2 = _book(client, _pax(user_factory, "Price p2"), rid,
               pickup_stop="Ургаза", dropoff_stop="Акъяр", seats=2)
    # 500→450 и остановки [280, 380]: участки дешевеют у всех — проходит; брони пересчитаны.
    ok = client.patch(f"/rides/{rid}", headers=driver["auth"],
                      json={"price": 450, "stop_prices": [280, 380]})
    assert ok.status_code == 200, ok.text
    assert _booking(b1).price == 280
    assert _booking(b2).price == (450 - 280) * 2   # 340
    with Session(engine) as session:
        assert session.get(Ride, rid).stop_prices_json == "[280, 380]"


@pytest.mark.parametrize(("method", "suffix"), [("PATCH", ""), ("POST", "/edit")])
def test_ride_discount_preserves_lower_existing_booking(client, user_factory, method, suffix):
    driver = _pax(user_factory, "Discount driver", role=UserRole.driver)
    ride = _post_ride(client, driver, price=700)
    assert ride.status_code == 200, ride.text
    ride_id = ride.json()["id"]
    booking_ids = [
        _book(client, _pax(user_factory, f"Discount passenger {index}"), ride_id)
        for index in range(3)
    ]
    with Session(engine) as session:
        # Импортируем старые цены брони и согласованные суммы только в тестовую базу.
        for booking_id, agreement in zip(booking_ids, (430, 350, None)):
            booking = session.get(Booking, booking_id)
            booking.price, booking.pay_amount = 450, agreement
        session.commit()

    for new_price, expected_price, expected_agreements in (
        (600, 450, (430, 350, None)),
        (400, 400, (400, 350, None)),
        (400, 400, (400, 350, None)),
    ):
        reply = client.request(method, f"/rides/{ride_id}{suffix}", headers=driver["auth"], json={"price": new_price})
        assert reply.status_code == 200, reply.text
        assert reply.json()["price"] == new_price
        for booking_id, agreement in zip(booking_ids, expected_agreements):
            booking = _booking(booking_id)
            assert (booking.price, booking.pay_amount) == (expected_price, agreement)


def test_manual_request_discount_keeps_deadline_and_reserves_only_at_confirmation(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    driver = _pax(user_factory, "Manual discount driver", role=UserRole.driver)
    passenger = _pax(user_factory, "Manual discount passenger")
    ride = _post_ride(client, driver, price=700, waypoints="Ургаза", stop_boarding_minutes=[20])
    assert ride.status_code == 200, ride.text
    ride_id = ride.json()["id"]
    ride_path = f"/rides/{ride_id}"
    request = client.post("/bookings", headers=passenger["auth"], json={
        "ride_id": ride_id, "pickup_stop": "Ургаза", "dropoff_stop": "Акъяр", "large_baggage": True,
    })
    assert request.status_code == 200, request.text
    assert request.json()["status"] == "pending"
    booking_id = request.json()["id"]
    deadline = _booking(booking_id).manual_request_expires_at
    assert deadline is not None

    agreement = client.post(f"/bookings/{booking_id}/pay-agreement", headers=driver["auth"], json={"pay_amount": 350})
    assert agreement.status_code == 200, agreement.text
    rejected = client.patch(ride_path, headers=driver["auth"], json={"price": 450, "stop_boarding_minutes": [25]})
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"]["code"] == "stop_boarding_times_with_bookings"
    assert client.get(ride_path).json()["price"] == 700
    assert _booking(booking_id).price == 700

    edited = client.patch(ride_path, headers=driver["auth"], json={"price": 400})
    assert edited.status_code == 200, edited.text
    pending = _booking(booking_id)
    assert (pending.price, pending.pay_amount) == (400, 350)
    assert pending.manual_request_expires_at == deadline
    assert pending.status == BookingStatus.pending
    assert client.get(ride_path).json()["seats_left"] == 3

    confirmed = client.post(f"/bookings/{booking_id}/confirm", headers=driver["auth"])
    assert confirmed.status_code == 200, confirmed.text
    booking = _booking(booking_id)
    assert booking.status == BookingStatus.confirmed
    assert (booking.price, booking.pay_amount) == (400, 350)
    assert client.get(ride_path).json()["seats_left"] == 2


def test_stop_discount_caps_group_price_and_leaves_terminal_bookings_unchanged(client, user_factory):
    driver = _pax(user_factory, "Segment discount driver", role=UserRole.driver)
    ride_id = _mkride(driver, seats=4, price=700, stop_prices_json="[250, 450]")
    passengers = [_pax(user_factory, f"Segment discount passenger {index}") for index in range(3)]
    bookings = [
        _book(client, pax, ride_id, pickup_stop="Ургаза", dropoff_stop="Бурибай", seats=2)
        for pax in passengers[:2]
    ]
    terminal = _book(client, passengers[2], ride_id, pickup_stop="Бурибай", dropoff_stop="Акъяр")
    with Session(engine) as session:
        cheaper = session.get(Booking, bookings[0])
        cheaper.price, cheaper.pay_amount = 300, 280
        session.get(Booking, terminal).status = BookingStatus.done
        session.commit()

    reply = client.patch(f"/rides/{ride_id}", headers=driver["auth"], json={"price": 620, "stop_prices": [250, 420]})
    assert reply.status_code == 200, reply.text
    assert [(_booking(b).price, _booking(b).pay_amount) for b in bookings + [terminal]] == [
        (300, 280), (340, 340), (250, 250),
    ]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Проверяет параллельные транзакции PostgreSQL")
def test_ride_discount_keeps_new_payment_agreement_from_concurrent_command(client, user_factory):
    driver = _pax(user_factory, "Concurrent discount driver", role=UserRole.driver)
    passenger = _pax(user_factory, "Concurrent discount passenger")
    ride_id = _mkride(driver, price=700)
    booking_id = _book(client, passenger, ride_id)
    read_bookings = Event()
    continue_edit = Event()

    def hold_after_booking_snapshot(_conn, _cursor, statement, *_args):
        if statement.startswith("SELECT") and "WHERE booking.ride_id" in statement and "ORDER BY booking.id" in statement:
            read_bookings.set()
            assert continue_edit.wait(10), "Не получили ответ отдельной команды оплаты"

    event.listen(engine, "after_cursor_execute", hold_after_booking_snapshot)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            edit = pool.submit(client.patch, f"/rides/{ride_id}", headers=driver["auth"], json={"price": 400})
            try:
                assert read_bookings.wait(10), "Редактор не прочитал действующие брони"
                agreement = client.post(
                    f"/bookings/{booking_id}/pay-agreement", headers=driver["auth"], json={"pay_amount": 350},
                )
            finally:
                continue_edit.set()
            edited = edit.result(timeout=10)
    finally:
        event.remove(engine, "after_cursor_execute", hold_after_booking_snapshot)

    assert agreement.status_code == 200, agreement.text
    assert edited.status_code == 200, edited.text
    booking = _booking(booking_id)
    assert (booking.price, booking.pay_amount) == (400, 350)


def test_edit_refuses_any_price_rise_with_bookings(client, user_factory):
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    rid = _mkride(driver, seats=4, price=500, stop_prices_json="[300, 400]")
    _book(client, _pax(user_factory, "Price p1"), rid, pickup_stop="Сибай", dropoff_stop="Ургаза")
    # Полная вверх с живыми бронями — 409 price_up_with_bookings.
    r = client.patch(f"/rides/{rid}", headers=driver["auth"], json={"price": 600})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "price_up_with_bookings", r.text
    # Перестановка цен остановок, поднимающая чей-то участок, — тоже 409.
    r = client.patch(f"/rides/{rid}", headers=driver["auth"], json={"stop_prices": [350, 400]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "price_up_with_bookings", r.text
    # И ничего не записалось.
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        assert ride.price == 500 and ride.stop_prices_json == "[300, 400]"


def test_edit_terms_version_guard(client, user_factory):
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    rid = _mkride(driver, price=500, stop_prices_json="[300, 400]")
    version = _state(rid)[3]
    r = client.patch(f"/rides/{rid}", headers=driver["auth"],
                     json={"price": 450, "expected_terms_version": version + 5})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ride_terms_changed", r.text
    ok = client.patch(f"/rides/{rid}", headers=driver["auth"],
                      json={"price": 450, "expected_terms_version": version})
    assert ok.status_code == 200, ok.text


# ---------- подсказка цены по остановкам ----------

def test_price_hint_with_stops(client, user_factory):
    driver = _pax(user_factory, "Price driver", role=UserRole.driver)
    _post_ride(client, driver, from_city="Сибай", to_city="Ургаза", price=400)
    r = client.get("/rides/price_hint", params={"from_city": "Сибай", "stops": "Ургаза,Бурибай"})
    assert r.status_code == 200, r.text
    legs = r.json()["stops"]
    assert [leg["stop"] for leg in legs] == ["Ургаза", "Бурибай"]
    assert legs[0]["distance_km"] and legs[0]["distance_km"] > 0   # свой справочник, не Яндекс
    assert legs[0]["avg"] == 400 and legs[0]["count"] == 1         # прошлая поездка до Ургазы
