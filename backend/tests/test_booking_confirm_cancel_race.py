"""Подтверждение и отмена в одну секунду; повтор брони с «едет подросток» (приёмка PR #189).

Что было. Водитель жал «Подтвердить», пассажир в ту же секунду — «Отменить». Статус подтверждение
читало без замка, а записывало безусловно: отмена успевала вернуть места в продажу, а потом бронь
«воскресала» подтверждённой. На трёх местах — три чужих места в машине, которые уже можно купить.
И повтор брони после потерянного ответа молча отдавал старую бронь, даже если человек теперь отметил
«едет подросток»: водитель не узнавал о ребёнке.
"""
from datetime import timedelta

import pytest
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app import safety_logic, services
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, SafetyProfile, Trust, UserRole
from app.routers import bookings as bookings_mod
from app.timeutil import utcnow
from app.trust_service import INSIDER_LEVEL
from test_last_seat_race import _ride, _seats_left


def test_confirm_does_not_resurrect_a_booking_cancelled_in_the_same_second(client, user_factory, monkeypatch):
    driver = user_factory("ConfirmRaceDriver", role=UserRole.driver)
    passenger = user_factory("ConfirmRacePassenger")
    ride_id = _ride(client, driver, seats=4)
    booked = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 3})
    assert booked.status_code == 200, booked.text
    bid = booked.json()["id"]
    assert _seats_left(ride_id) == 1

    def cancel():
        reply = client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"], json={})
        assert reply.status_code == 200, reply.text

    if engine.dialect.name == "postgresql":
        real_read = services.booking_and_ride_for_user

        def cancel_before_lock(session, booking_id, user):
            booking, ride = real_read(session, booking_id, user)
            assert booking.status == BookingStatus.pending
            # Отмена фиксируется между первым чтением и блокировкой Ride → Booking.
            cancel()
            return booking, ride

        monkeypatch.setattr(services, "booking_and_ride_for_user", cancel_before_lock)
        expected_status = 400  # под блокировкой подтверждение перечитывает уже отменённую бронь
    else:
        real_ensure_active = bookings_mod.ensure_active

        def cancel_before_update(session, user_id, **kwargs):
            real_ensure_active(session, user_id, **kwargs)
            cancel()

        # SQLite не держит FOR UPDATE. Проверяем условную запись после чтения pending.
        monkeypatch.setattr(bookings_mod, "ensure_active", cancel_before_update)
        expected_status = 409

    reply = client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    assert reply.status_code == expected_status, reply.text
    with Session(engine) as s:
        assert s.get(Booking, bid).status == BookingStatus.cancelled, "отменённая бронь ожила"
    assert _seats_left(ride_id) == 4, "места вернулись один раз и остались свободными"


def assert_row_locked(model, row_id):
    with Session(engine) as other, pytest.raises(OperationalError) as locked:
        other.exec(select(model.id).where(model.id == row_id).with_for_update(nowait=True))
    assert locked.value.orig.pgcode == "55P03"


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
@pytest.mark.parametrize("confirm", [False, True], ids=["create", "confirm"])
def test_legacy_booking_retains_row_locks_after_expired_driver_pause(client, user_factory, monkeypatch, confirm):
    driver = user_factory("ExpiredPauseDriver", role=UserRole.driver)
    passenger = user_factory("ExpiredPausePassenger")
    ride_id = _ride(client, driver, seats=2)
    incoming = {"ride_id": ride_id, "seats": 1}
    booking_id = None
    if confirm:
        pending = client.post("/bookings", headers=passenger["auth"], json=incoming)
        assert pending.status_code == 200 and pending.json()["status"] == "pending", pending.text
        booking_id = pending.json()["id"]

    with Session(engine) as session:
        profile = session.exec(select(SafetyProfile).where(SafetyProfile.user_id == driver["id"])).first()
        if profile is None:
            profile = SafetyProfile(user_id=driver["id"])
        profile.standing = "suspended"
        profile.suspended_until = utcnow() - timedelta(minutes=1)
        session.add(profile)
        session.commit()

    lock_checks = []

    def check_locks():
        target_rows = [(Ride, ride_id)]
        if booking_id is not None:
            target_rows.append((Booking, booking_id))
        for model, row_id in target_rows:
            assert_row_locked(model, row_id)
        lock_checks.append(True)

    if confirm:
        real_ensure_active = bookings_mod.ensure_active

        def check_confirm(session, user_id, **kwargs):
            real_ensure_active(session, user_id, **kwargs)
            check_locks()

        monkeypatch.setattr(bookings_mod, "ensure_active", check_confirm)
        reply = client.post(f"/bookings/{booking_id}/confirm", headers=driver["auth"])
        assert reply.status_code == 200 and reply.json()["status"] == "confirmed", reply.text
    else:
        real_account_paused = bookings_mod.account_paused

        def check_create(session, user_id, **kwargs):
            paused = real_account_paused(session, user_id, **kwargs)
            if user_id == driver["id"]:
                check_locks()
            return paused

        monkeypatch.setattr(bookings_mod, "account_paused", check_create)
        reply = client.post("/bookings", headers=passenger["auth"], json=incoming)
        assert reply.status_code == 200, reply.text

    assert lock_checks == [True]
    assert _seats_left(ride_id) == 1


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
def test_legacy_trusted_booking_retains_ride_lock_when_warning_decays(client, user_factory, monkeypatch):
    driver = user_factory("TrustedRideDriver", role=UserRole.driver)
    passenger = user_factory("TrustedRidePassenger")
    ride_id = _ride(client, driver, seats=2, only_trusted=True)
    before = utcnow()
    cutoff = before + timedelta(seconds=1)
    with Session(engine) as session:
        session.add(Trust(user_id=passenger["id"], level=INSIDER_LEVEL))
        session.add(SafetyProfile(
            user_id=passenger["id"], standing="warned", warnings=1,
            last_strike_at=cutoff - timedelta(days=settings.safety_strike_decay_days),
        ))
        session.commit()

    monkeypatch.setattr(safety_logic, "utcnow", lambda: before)
    real_trust_level = bookings_mod.trust_level
    checked = []

    def check_trust(session, user, **kwargs):
        monkeypatch.setattr(safety_logic, "utcnow", lambda: cutoff)
        level = real_trust_level(session, user, **kwargs)
        assert_row_locked(Ride, ride_id)
        checked.append(level)
        return level

    monkeypatch.setattr(bookings_mod, "trust_level", check_trust)
    reply = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 1})
    assert reply.status_code == 200, reply.text
    assert checked == [INSIDER_LEVEL]
    assert _seats_left(ride_id) == 1


def test_retry_with_minor_flag_is_refused_instead_of_losing_it(client, user_factory):
    driver = user_factory("MinorRetryDriver", role=UserRole.driver)
    passenger = user_factory("MinorRetryPassenger")
    ride_id = _ride(client, driver, seats=3)
    first = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 1})
    assert first.status_code == 200, first.text
    reply = client.post("/bookings", headers=passenger["auth"], json={
        "ride_id": ride_id, "seats": 1, "minor_passenger": True,
        "minor_guardian_name": "Гульнара", "minor_guardian_phone": "+79027770001"})
    assert reply.status_code == 409, reply.text
    detail = reply.json()["detail"]
    assert detail["code"] == "booking_minor_conflict" and detail["ru"] and detail["ba"]
    assert detail["booking_id"] == first.json()["id"], "клиент откроет свою бронь, а не оставит человека с отказом"
    with Session(engine) as s:
        assert s.get(Booking, first.json()["id"]).minor_passenger is False
    same = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 1})
    assert same.status_code == 200 and same.json()["id"] == first.json()["id"], "обычный повтор — та же бронь"


def test_seats_conflict_names_the_own_booking(client, user_factory):
    """Бронь на 2 места уже есть (например, по заявке), человек открыл ту же поездку из ленты и жмёт
    «Забронировать место»: отказ называет его бронь — приложение откроет её."""
    driver = user_factory("SeatsConflictDriver", role=UserRole.driver)
    passenger = user_factory("SeatsConflictPassenger")
    ride_id = _ride(client, driver, seats=3)
    first = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 2})
    assert first.status_code == 200, first.text
    reply = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 1})
    assert reply.status_code == 409, reply.text
    detail = reply.json()["detail"]
    assert detail["code"] == "booking_seats_conflict" and detail["booking_id"] == first.json()["id"]
    assert _seats_left(ride_id) == 1


def test_no_show_and_cancel_in_the_same_second_return_seats_once(client, user_factory, monkeypatch):
    """Водитель жмёт «Не пришёл», пассажир в ту же секунду — «Отменить» (приёмка #189): места возвращаются
    один раз, причина отмены пассажира не затирается «неявкой»."""
    from datetime import timedelta

    from app.routers.bookings import NO_SHOW_WAIT
    from app.timeutil import utcnow
from app.trust_service import INSIDER_LEVEL

    driver = user_factory("NoShowRaceDriver", role=UserRole.driver)
    passenger = user_factory("NoShowRacePassenger")
    other = user_factory("NoShowRaceOther")
    ride = client.post("/rides", headers=driver["auth"], json={
        "from_city": "Баймак", "to_city": "Уфа", "waypoints": "", "seats_total": 5, "price": 500,
        "depart_at": (utcnow() - NO_SHOW_WAIT - timedelta(minutes=1)).isoformat() + "+00:00"})
    assert ride.status_code == 200, ride.text
    ride_id = ride.json()["id"]
    late = client.post("/bookings", headers=passenger["auth"], json={"ride_id": ride_id, "seats": 3})
    assert late.status_code == 200, late.text
    bid = late.json()["id"]
    assert client.post(f"/bookings/{bid}/confirm", headers=driver["auth"]).status_code == 200
    assert client.post("/bookings", headers=other["auth"], json={"ride_id": ride_id, "seats": 1}).status_code == 200
    assert _seats_left(ride_id) == 1

    real_lock = bookings_mod.ride_reschedule.lock_sqlite_ride
    cancellations = []

    def cancel_before_lock(session, locked_ride_id):
        assert locked_ride_id == ride_id
        # Водитель уже прочитал подтверждённую бронь. Пассажир выигрывает захват
        # до повторного чтения водителем. Вложенная отмена использует настоящее блокирование.
        monkeypatch.setattr(bookings_mod.ride_reschedule, "lock_sqlite_ride", real_lock)
        cancelled = client.post(f"/bookings/{bid}/cancel", headers=passenger["auth"], json={"reason": "plans_changed"})
        assert cancelled.status_code == 200, cancelled.text
        cancellations.append(cancelled.json()["id"])
        real_lock(session, locked_ride_id)

    monkeypatch.setattr(bookings_mod.ride_reschedule, "lock_sqlite_ride", cancel_before_lock)
    reply = client.post(f"/bookings/{bid}/no-show", headers=driver["auth"])
    assert reply.status_code == 200, reply.text
    assert cancellations == [bid]
    assert reply.json()["status"] == "cancelled"
    with Session(engine) as s:
        b = s.get(Booking, bid)
        assert b.status == BookingStatus.cancelled and b.no_show is False and b.cancel_reason == "plans_changed"
    assert _seats_left(ride_id) == 4, "места брони вернулись один раз: 5 − 1 чужое"
