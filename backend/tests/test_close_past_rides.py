"""Прошедшие поездки должны закрываться сами.

На проде 2026-08-03 нашлись три поездки от 5, 6 и 15 июля со статусом active. Состояния
«просрочена» не существовало вовсе, а лента прячет поездку через 2 часа после выезда — но
статус ей не менял никто. Пассажирам не видно, у водителя навсегда числятся текущими.

Главное, что здесь проверяется, — РАЗДЕЛЕНИЕ done и expired. На done строится статистика
поездок и рейтинг водителя; записать туда несостоявшуюся поездку значит соврать в цифрах.
"""
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.cleanup import RIDE_CLOSE_GRACE_HOURS, close_past_rides
from app.db import engine
from app.models import Booking, BookingStatus, Ride, RideStatus, User, UserRole
from app.timeutil import utcnow


@pytest.fixture(autouse=True)
def _db(client):
    """Схему поднимает фикстура client (через lifespan приложения) — без неё таблиц нет."""
    return client


def _person(session: Session, marker: str, role: UserRole) -> int:
    """Настоящий пользователь для посева — по одному на роль.

    Раньше тут стояли голые номера (`driver_id=1`, `passenger_id=2`): пользователей с такими
    номерами в базе может не быть. SQLite это пропускал (проверка связей выключена), Postgres
    отказывал — тест был зелёным дома и красным в CI.
    """
    u = session.exec(select(User).where(User.phone == marker)).first()
    if u is None:
        u = User(phone=marker, name="Посев", telegram_id=marker, verified=True, role=role)
        session.add(u)
        session.commit()
        session.refresh(u)
    return u.id


def _ride(session: Session, hours_ago: float, status=RideStatus.active) -> int:
    """Возвращает id, а не объект: после закрытия сессии объект отвязывается и обращение
    к его полям падает DetachedInstanceError. id — обычное число, оно переживёт что угодно."""
    r = Ride(
        driver_id=_person(session, "seed-drv-close", UserRole.driver),
        from_city="Баймак", to_city="Сибай",
        depart_at=utcnow() - timedelta(hours=hours_ago),
        seats_total=3, seats_left=3, price=300, status=status,
    )
    session.add(r)
    session.commit()
    session.refresh(r)
    return r.id


def _status(rid: int) -> str:
    with Session(engine) as s:
        return s.exec(select(Ride).where(Ride.id == rid)).one().status


def test_past_ride_without_bookings_becomes_expired():
    """Никто не поехал — «выполненной» называть нечестно."""
    with Session(engine) as s:
        rid = _ride(s, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10)
    close_past_rides()
    assert _status(rid) == RideStatus.expired


def test_past_ride_with_confirmed_booking_becomes_done():
    """Поездка состоялась, её просто забыли закрыть."""
    with Session(engine) as s:
        rid = _ride(s, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10)
        pid = _person(s, "seed-pass-close", UserRole.passenger)
        s.add(Booking(ride_id=rid, passenger_id=pid, seats=1, status=BookingStatus.confirmed))
        s.commit()
    close_past_rides()
    assert _status(rid) == RideStatus.done


def test_pending_booking_is_not_enough_for_done():
    """Бронь висела неподтверждённой — значит поездки не было."""
    with Session(engine) as s:
        rid = _ride(s, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10)
        pid = _person(s, "seed-pass-close", UserRole.passenger)
        s.add(Booking(ride_id=rid, passenger_id=pid, seats=1, status=BookingStatus.pending))
        s.commit()
    close_past_rides()
    assert _status(rid) == RideStatus.expired


def test_future_ride_untouched():
    with Session(engine) as s:
        rid = _ride(s, hours_ago=-48)   # выезд через двое суток
    close_past_rides()
    assert _status(rid) == RideStatus.active


def test_ride_inside_grace_untouched():
    """Запас нужен: выехать могли позже, чем объявили, и бронь возможна впритык."""
    with Session(engine) as s:
        rid = _ride(s, hours_ago=RIDE_CLOSE_GRACE_HOURS - 1)
    close_past_rides()
    assert _status(rid) == RideStatus.active


def test_cancelled_stays_cancelled():
    """Отменённую не переписываем: причина закрытия важна для разбора спора."""
    with Session(engine) as s:
        rid = _ride(s, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10, status=RideStatus.cancelled)
    close_past_rides()
    assert _status(rid) == RideStatus.cancelled


def test_second_run_changes_nothing():
    """Задача идёт по расписанию — повторный проход не должен ничего перекраивать."""
    with Session(engine) as s:
        rid = _ride(s, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10)
    close_past_rides()
    first = _status(rid)
    done, expired = close_past_rides()
    assert _status(rid) == first
    assert done == 0 and expired == 0

@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="READ COMMITTED race requires PostgreSQL")
@pytest.mark.parametrize(("change", "original", "expected"), [
    ("cancel", BookingStatus.confirmed, RideStatus.expired),
    ("confirm", BookingStatus.pending, RideStatus.done),
    ("reschedule", BookingStatus.confirmed, RideStatus.active),
    ("review", BookingStatus.confirmed, RideStatus.done),
])
def test_closeout_uses_fresh_ride_and_booking_after_lock_wait(monkeypatch, change, original, expected):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from time import monotonic, sleep

    from sqlalchemy import event, text

    from app import cleanup

    now = utcnow()
    with Session(engine) as session:
        rid = _ride(session, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10)
        person = _person(session, "seed-racing-closeout", UserRole.passenger)
        booking = Booking(ride_id=rid, passenger_id=person, status=original)
        session.add(booking)
        session.commit()
        bid = booking.id
    notices = []
    monkeypatch.setattr(cleanup, "_notify_closed", lambda kind, rows: notices.extend((kind, row[0]) for row in rows))
    waiting = Queue()

    def observe(conn, cursor, statement, params, context, many):
        normalized = " ".join(statement.lower().split())
        if normalized.startswith("update ride set") or (
            normalized.startswith("select ride.id ") and "for update" in normalized
        ):
            waiting.put(cursor.connection.get_backend_pid())

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as competing:
        holder = competing.execute(text("SELECT pg_backend_pid()")).scalar_one()
        ride = competing.exec(select(Ride).where(Ride.id == rid).with_for_update()).one()
        booking = competing.exec(select(Booking).where(Booking.id == bid).with_for_update()).one()
        event.listen(engine, "before_cursor_execute", observe)
        try:
            job = pool.submit(cleanup.close_past_rides, now)
            pid = waiting.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                blockers = competing.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one()
                if holder in blockers:
                    break
                assert not job.done()
                sleep(0.02)
            else:
                pytest.fail("The closeout did not wait for the concurrent ride change")
            if change == "cancel":
                booking.status = BookingStatus.cancelled
                booking.cancel_reason = "plans_changed"
                booking.cancelled_at = now
            elif change == "review":
                booking.control_call_review_pending = True
                booking.control_call_review_continued = True
            elif change == "confirm":
                booking.status = BookingStatus.confirmed
                booking.confirmed_at = now
            else:
                ride.depart_at = now + timedelta(hours=1)
            competing.commit()
        finally:
            competing.rollback()
            event.remove(engine, "before_cursor_execute", observe)
        job.result(timeout=10)

    with Session(engine) as session:
        assert session.get(Ride, rid).status == expected
        booking = session.get(Booking, bid)
        if change == "cancel":
            assert booking.status == BookingStatus.cancelled and booking.cancel_reason == "plans_changed"
            assert booking.cancelled_at == now
        if change == "confirm":
            assert booking.status == BookingStatus.done and booking.confirmed_at == now
        if change in ("reschedule", "review"):
            assert booking.status == BookingStatus.confirmed
        if change == "review":
            assert booking.control_call_review_pending and booking.done_at is None
    assert [entry for entry in notices if entry[1] == bid and entry[0] == "booking_closed"] == []
    assert [entry[0] for entry in notices if entry == ("ride", rid)] == (["ride"] if change == "cancel" else [])
    assert cleanup.close_past_rides(now) == (0, 0)


@pytest.mark.parametrize(("ride_status", "booking_status", "expected"), [
    (RideStatus.done, BookingStatus.pending, BookingStatus.cancelled),
    (RideStatus.done, BookingStatus.confirmed, BookingStatus.done),
    (RideStatus.expired, BookingStatus.confirmed, BookingStatus.cancelled),
    (RideStatus.expired, BookingStatus.onboard, BookingStatus.onboard),
])
def test_closeout_reconciles_old_terminal_rides_only_as_before(ride_status, booking_status, expected):
    now = utcnow()
    with Session(engine) as session:
        rid = _ride(session, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10, status=ride_status)
        person = _person(session, "seed-terminal-closeout", UserRole.passenger)
        booking = Booking(ride_id=rid, passenger_id=person, status=booking_status)
        session.add(booking)
        session.commit()
        bid = booking.id
    close_past_rides(now)
    with Session(engine) as session:
        ride = session.get(Ride, rid)
        booking = session.get(Booking, bid)
        assert ride.status == ride_status and booking.status == expected
        if expected == BookingStatus.cancelled:
            assert booking.cancel_reason == "ride_closed" and booking.cancelled_at is not None

def test_batches_commit_before_notifying_and_do_not_repeat(monkeypatch):
    from app import cleanup, ride_closeout

    now = utcnow()
    with Session(engine) as session:
        first = _ride(session, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10)
        second = _ride(session, hours_ago=RIDE_CLOSE_GRACE_HOURS + 10)
        passenger = _person(session, "seed-closeout-batches", UserRole.passenger)
        confirmed = Booking(ride_id=first, passenger_id=passenger, status=BookingStatus.confirmed)
        pending = Booking(ride_id=second, passenger_id=passenger, status=BookingStatus.pending)
        session.add_all([confirmed, pending])
        session.commit()
        expected = (confirmed.id, pending.id)

    seen = []

    def observe_committed(kind, rows):
        with Session(engine) as session:
            for object_id, _ in rows:
                if kind == "ride":
                    assert session.get(Ride, object_id).status == RideStatus.expired
                else:
                    assert session.get(Booking, object_id).status == BookingStatus.cancelled
                seen.append((kind, object_id))

    monkeypatch.setattr(ride_closeout, "_BATCH_SIZE", 1)
    monkeypatch.setattr(cleanup, "_notify_closed", observe_committed)
    done, expired = cleanup.close_past_rides(now)
    assert done >= 1 and expired >= 1
    with Session(engine) as session:
        assert session.get(Ride, first).status == RideStatus.done
        assert session.get(Booking, expected[0]).status == BookingStatus.done
    own_ids = {"ride": (first, second), "booking_closed": expected}
    actual_notices = [(kind, object_id) for kind, object_id in seen if object_id in own_ids[kind]]
    assert actual_notices == [("ride", second), ("booking_closed", expected[1])]
    notice_count = len(seen)
    assert cleanup.close_past_rides(now) == (0, 0)
    assert len(seen) == notice_count
