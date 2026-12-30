from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Block, Booking, BookingStatus, Notification, Ride, RideCategory, UserRole
from app.rideshare_replacement import OriginalSegment
from app.routers import bookings, rides
from app.timeutil import local_date, local_day_bounds_utc
from test_ride_reschedule import propose


@pytest.fixture
def clock(monkeypatch):
    now = [datetime(2074, 6, 9, 8)]
    for module in (bookings, rides):
        monkeypatch.setattr(module, "utcnow", lambda: now[0])
    monkeypatch.setattr(settings, "rideshare_replacement_enabled", True)
    return now


def publish(driver, depart_at, route, **attributes):
    with Session(engine) as session:
        ride = Ride(
            driver_id=driver["id"], depart_at=depart_at, from_city=route[0], to_city=route[1],
            seats_total=4, seats_left=attributes.pop("seats_left", 4), price=500, **attributes,
        )
        session.add(ride)
        session.flush()
        result = ride.id
        session.commit()
    return result


def reserved(passenger, rid, now, **attributes):
    with Session(engine) as session:
        booking = Booking(
            passenger_id=passenger["id"], ride_id=rid, status=attributes.pop("status", BookingStatus.confirmed),
            confirmed_at=now, seats=attributes.pop("seats", 2), price=500, pay_amount=500,
            pickup_stop=attributes.pop("pickup_stop", ""), dropoff_stop=attributes.pop("dropoff_stop", ""),
            **attributes,
        )
        session.add(booking)
        session.flush()
        result = booking.id
        session.commit()
    return result


def cancel(client, actor, bid, rid, *, whole=False, keyed=False, reason="not_going"):
    prefix = f"/rides/{rid}" if whole else f"/bookings/{bid}"
    path = prefix + ("/commands/v1/cancel" if keyed else "/cancel")
    headers = {**actor["auth"]}
    if keyed:
        headers["Idempotency-Key"] = "cmd1_" + uuid4().hex
    body = {} if whole else {"json": {"reason": reason}}
    result = client.post(path, headers=headers, **body)
    assert result.status_code == 200, result.text
    retry = client.post(path, headers=headers, **body)
    assert retry.status_code == 200, retry.text


def get_replacement(client, passenger, bid):
    result = client.get(f"/bookings/{bid}/replacement-rides", headers=passenger["auth"])
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


def persisted(bid):
    with Session(engine) as session:
        return session.get(Booking, bid).replacement_snapshot_json


@pytest.mark.parametrize("whole,keyed", [(False, False), (False, True), (True, False), (True, True)])
def test_qualifying_cancellation_captures_once_and_reads_privately(client, user_factory, clock, whole, keyed):
    driver = user_factory("Водитель замены", role=UserRole.driver)
    passenger = user_factory("Заказчик замены")
    other = user_factory("Посторонний")
    route = (f"Точка замены {driver['id']} А", f"Точка замены {driver['id']} Б")
    original = publish(driver, clock[0] + timedelta(hours=3), route)
    bid = reserved(passenger, original, clock[0], traveler_name="Тестовый попутчик")
    cancel(client, driver, bid, original, whole=whole, keyed=keyed)
    assert get_replacement(client, passenger, bid) == {"state": "ready", "seats": 2, "items": []}
    assert get_replacement(client, passenger, bid)["items"] == []
    for actor in (driver, other):
        assert client.get(f"/bookings/{bid}/replacement-rides", headers=actor["auth"]).status_code == 404
    assert client.get(f"/bookings/{bid}/replacement-rides").status_code == 401
    with Session(engine) as session:
        notes = session.exec(select(Notification).where(
            Notification.user_id == passenger["id"], Notification.ref_id == bid,
            Notification.ref_kind == "booking",
        )).all()
        assert len(notes) == 1
        assert "Открой бронь, чтобы посмотреть варианты" in notes[0].body_ru
        assert session.exec(select(Booking.id).where(Booking.passenger_id == passenger["id"])).all() == [bid]
    assert "Тестовый попутчик" not in persisted(bid)


@pytest.mark.parametrize("case", ["too_early", "too_late", "pending", "own_cancel", "no_show", "flag_off", "onboard"])
def test_unrelated_cancellations_keep_the_standard_flow(client, user_factory, clock, monkeypatch, case):
    driver = user_factory("Водитель обычной отмены", role=UserRole.driver)
    passenger = user_factory("Пассажир обычной отмены")
    ahead = timedelta(hours=3) + timedelta(seconds=1) if case == "too_early" else timedelta(seconds=-1 if case == "too_late" else 900)
    rid = publish(driver, clock[0] + ahead, ("Тест отмена А", "Тест отмена Б"))
    status = {"pending": BookingStatus.pending, "onboard": BookingStatus.onboard}.get(case, BookingStatus.confirmed)
    bid = reserved(passenger, rid, clock[0], status=status)
    if case == "flag_off":
        monkeypatch.setattr(settings, "rideshare_replacement_enabled", False)
    actor = passenger if case == "own_cancel" else driver
    cancel(client, actor, bid, rid, reason="no_show" if case == "no_show" else "not_going")
    assert persisted(bid) is None
    assert get_replacement(client, passenger, bid) == {"state": "unavailable", "seats": 0, "items": []}


def test_cancelling_a_booked_series_date_looks_for_replacement_only_on_that_day(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(rides, "_ride_coordinates", lambda *_: {})
    driver = user_factory("Водитель серии", role=UserRole.driver)
    substitute = user_factory("Водитель альтернативы серии", role=UserRole.driver)
    passenger = user_factory("Пассажир выбранной даты")
    route = ("Кумертау", "Исянгулово")
    first = clock[0] + timedelta(days=2)
    next_day = first + timedelta(days=1)
    published = client.post(
        "/rides/series", headers={**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex},
        json={
            "ride": {"from_city": route[0], "to_city": route[1], "seats_total": 3, "price": 500},
            "departures": [first.replace(tzinfo=timezone.utc).isoformat(), next_day.replace(tzinfo=timezone.utc).isoformat()],
        },
    )
    assert published.status_code == 200, published.text
    chosen, other = [item["ride_id"] for item in published.json()["items"]]
    booking = reserved(passenger, chosen, clock[0])
    other_booking = reserved(user_factory("Пассажир другой даты"), other, clock[0])
    matching = publish(substitute, first + timedelta(hours=1), route)
    publish(substitute, next_day + timedelta(hours=1), route)
    cancel(client, driver, booking, chosen, whole=True, keyed=True)
    target_day = local_date(first)
    assert OriginalSegment.model_validate_json(persisted(booking)).same_day_as == target_day
    assert [item["ride_id"] for item in get_replacement(client, passenger, booking)["items"]] == [matching]
    with Session(engine) as session:
        assert session.get(Booking, booking).status == BookingStatus.cancelled
        assert session.get(Booking, other_booking).status == BookingStatus.confirmed
    clock[0] = local_day_bounds_utc(target_day)[1]
    assert get_replacement(client, passenger, booking) == {"state": "ready", "seats": 2, "items": []}


def test_open_schedule_offer_keeps_old_stop_time_and_cancellation_snapshot(client, user_factory, clock, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    driver = user_factory("Водитель исходного участка", role=UserRole.driver)
    later_driver = user_factory("Водитель варианта", role=UserRole.driver)
    passenger = user_factory("Пассажир на остановке")
    old_departure = clock[0] + timedelta(hours=2)
    route = ("Сибай", "Акъяр")
    original = publish(driver, old_departure, route, waypoints="Ургаза", stop_boarding_minutes_json="[30]")
    bid = reserved(passenger, original, clock[0], pickup_stop="Ургаза")
    changed = propose(client, driver, original, old_departure + timedelta(hours=5))
    assert changed.status_code == 200, changed.text
    # Новый выезд за пределами трёх часов, прежняя согласованная посадка за 2,5 часа.
    cancel(client, driver, bid, original)
    saved = OriginalSegment.model_validate_json(persisted(bid))
    assert (saved.from_city, saved.to_city, saved.pickup_at) == (
        "Ургаза", "Акъяр", old_departure + timedelta(minutes=30),
    )
    # После индивидуальной отмены водитель может изменить свой рейс без живых броней.
    with Session(engine) as session:
        source = session.get(Ride, original)
        source.from_city, source.to_city, source.waypoints = "Уфа", "Казань", ""
        session.add(source)
        session.commit()
    departure = clock[0] + timedelta(minutes=25)
    publish(later_driver, departure - timedelta(minutes=2), route, waypoints="Ургаза",
            stop_boarding_minutes_json="[30]", leg_free="4,1", seats_left=1, seats_free_max=4)
    candidate = publish(later_driver, departure, route, waypoints="Ургаза",
                        stop_boarding_minutes_json="[30]", leg_free="1,4", seats_left=1, seats_free_max=4)
    output = get_replacement(client, passenger, bid)
    assert output["items"][0] == {
        "ride_id": candidate, "from_city": "Ургаза", "to_city": "Акъяр",
        "pickup_at": (departure + timedelta(minutes=30)).replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
        "pickup_stop": "Ургаза", "dropoff_stop": "",
    }


def test_missing_stop_timetable_offers_manual_help(client, user_factory, clock):
    driver = user_factory("Водитель старого рейса", role=UserRole.driver)
    passenger = user_factory("Пассажир старого рейса")
    rid = publish(driver, clock[0] + timedelta(hours=1), ("Сибай", "Акъяр"), waypoints="Ургаза")
    bid = reserved(passenger, rid, clock[0], pickup_stop="Ургаза")
    cancel(client, driver, bid, rid)
    assert get_replacement(client, passenger, bid) == {"state": "unknown_pickup", "seats": 2, "items": []}


def test_availability_filters_are_applied_before_limiting(client, user_factory, clock):
    driver = user_factory("Водитель снятого рейса", role=UserRole.driver)
    passenger = user_factory("Пассажир с багажом")
    blocked = user_factory("Скрытый кандидат", role=UserRole.driver)
    other = user_factory("Водитель подходящего рейса", role=UserRole.driver)
    route = (f"Поиск {driver['id']} А", f"Поиск {driver['id']} Б")
    depart = clock[0] + timedelta(minutes=20)
    original = publish(driver, depart, route)
    bid = reserved(passenger, original, clock[0], large_baggage=True, front_seat=True)
    cancel(client, driver, bid, original, whole=True)
    publish(other, depart, route, seats_left=1, baggage=True)
    publish(other, depart, route, baggage=False)
    publish(other, depart, route, baggage=True, front_seat_available=False)
    publish(other, depart, route, baggage=True, boarding_closed=True)
    publish(other, depart, route, baggage=True, category=RideCategory.parcel)
    publish(other, clock[0], route, baggage=True)
    publish(passenger, depart, route, baggage=True)
    publish(blocked, depart, route, baggage=True)
    with Session(engine) as session:
        session.add(Block(user_id=passenger["id"], blocked_user_id=blocked["id"]))
        session.commit()
    valid = publish(other, depart + timedelta(minutes=5), tuple(city.lower() for city in route), baggage=True)
    output = get_replacement(client, passenger, bid)
    assert [item["ride_id"] for item in output["items"]] == [valid]
    with Session(engine) as session:
        session.get(Ride, valid).boarding_closed = True
        session.commit()
    assert get_replacement(client, passenger, bid)["items"] == []


@pytest.mark.parametrize("assisted", [False, True])
def test_replacement_respects_manual_deadline_for_boarding_assistance(
    client, user_factory, clock, monkeypatch, assisted,
):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "rideshare_boarding_assistance_enabled", True)
    monkeypatch.setattr(settings, "rideshare_replacement_support_enabled", True)
    original_driver = user_factory(role=UserRole.driver)
    replacement_driver = user_factory(role=UserRole.driver)
    passenger = user_factory()
    route = (f"Посадка для замены {original_driver['id']}", "Высадка для замены")
    original = publish(original_driver, clock[0] + timedelta(minutes=20), route)
    bid = reserved(passenger, original, clock[0], boarding_assistance=assisted)
    cancel(client, original_driver, bid, original, whole=True)

    at_deadline = publish(replacement_driver, clock[0] + timedelta(minutes=10), route)
    deadline_result = get_replacement(client, passenger, bid)
    assert deadline_result["state"] == "ready"
    assert [item["ride_id"] for item in deadline_result["items"]] == ([] if assisted else [at_deadline])
    assert deadline_result["can_create_support_ticket"] is assisted

    earlier = publish(replacement_driver, clock[0] + timedelta(minutes=11), route)
    expected = [earlier] if assisted else [at_deadline, earlier]
    result = get_replacement(client, passenger, bid)
    assert [item["ride_id"] for item in result["items"]] == expected
    assert result["can_create_support_ticket"] is False
    support_path = f"/bookings/{bid}/replacement-support"
    denied = client.post(support_path, headers=passenger["auth"])
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "replacement_support_unavailable"

    monkeypatch.setattr(settings, "rideshare_boarding_assistance_enabled", False)
    disabled = get_replacement(client, passenger, bid)
    assert [item["ride_id"] for item in disabled["items"]] == ([] if assisted else expected)
    assert disabled["can_create_support_ticket"] is assisted
    if assisted:
        opened = client.post(support_path, headers=passenger["auth"])
        assert opened.status_code == 200
        ticket_id = opened.json()["ticket_id"]
        assert type(ticket_id) is int and ticket_id > 0
        replay = client.post(support_path, headers=passenger["auth"])
        assert replay.status_code == 200
        assert replay.json() == {"ticket_id": ticket_id}


def test_replacement_snapshot_follows_winning_booking_state_on_postgres(client, user_factory, clock):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires row locks in two PostgreSQL transactions")
    driver = user_factory("Водитель гонки с отменой", role=UserRole.driver)
    passenger = user_factory("Пассажир гонки с отменой")
    rid = publish(driver, clock[0] + timedelta(minutes=15), ("Гонка отмены А", "Гонка отмены Б"))
    bid = reserved(passenger, rid, clock[0])
    gate = Barrier(2, timeout=8)

    def board():
        gate.wait()
        return client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"], json={"status": "boarded"})

    def drop():
        gate.wait()
        return client.post(f"/bookings/{bid}/cancel", headers=driver["auth"], json={"reason": "not_going"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        boarding, cancellation = pool.submit(board), pool.submit(drop)
        board_result, cancel_result = boarding.result(timeout=15), cancellation.result(timeout=15)
    assert cancel_result.status_code == 200, cancel_result.text
    assert board_result.status_code in (200, 409), board_result.text
    assert (persisted(bid) is None) == (board_result.status_code == 200)
