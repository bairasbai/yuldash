"""Напоминание оценить поездку (фоновая задача app/rate_reminder.py).

Проверяем: напоминаем ТОЛЬКО не оценившей стороне завершённой брони; один раз на бронь
(флаг rate_reminded → второй проход молчит, без спама); активные брони не трогаем;
выключенный флаг — детерминированно ничего.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Event, current_thread

import pytest

from app import rate_reminder, services
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Notification, Rating, Ride, UserRole
from app.rate_reminder import rate_reminder_once
from app.timeutil import utcnow
from sqlmodel import Session, select


def _done_booking(passenger_id, driver_id, status=BookingStatus.done):
    with Session(engine) as s:
        ride = Ride(driver_id=driver_id, from_city="A", to_city="B", depart_at=utcnow())
        s.add(ride)
        s.commit()
        s.refresh(ride)
        b = Booking(ride_id=ride.id, passenger_id=passenger_id, status=status)
        s.add(b)
        s.commit()
        s.refresh(b)
        return b.id


def _seed_rating(booking_id, rater_id, ratee_id, stars=5):
    with Session(engine) as s:
        s.add(Rating(booking_id=booking_id, rater_id=rater_id, ratee_id=ratee_id, stars=stars))
        s.commit()


def test_reminds_only_unrated_party_once(client, user_factory):
    """Пассажир оценил, водитель нет → напоминание уходит ТОЛЬКО водителю; второй проход молчит."""
    drv = user_factory("RRDrv", role=UserRole.driver)
    pax = user_factory("RRPax")
    bid = _done_booking(pax["id"], drv["id"])
    _seed_rating(bid, pax["id"], drv["id"])          # пассажир оценил водителя
    with Session(engine) as s:
        reminded = rate_reminder_once(s)
    assert (bid, drv["id"]) in reminded              # водитель ещё не оценил → напомнили
    assert (bid, pax["id"]) not in reminded          # пассажир уже оценил → не трогаем
    # второй проход: бронь помечена rate_reminded → никого не дёргаем (без спама)
    with Session(engine) as s:
        assert rate_reminder_once(s) == []
        assert s.get(Booking, bid).rate_reminded is True


def test_skips_active_bookings(client, user_factory):
    """Незавершённую (confirmed) бронь не трогаем — рано напоминать."""
    drv = user_factory("RRActDrv", role=UserRole.driver)
    pax = user_factory("RRActPax")
    bid = _done_booking(pax["id"], drv["id"], status=BookingStatus.confirmed)
    with Session(engine) as s:
        reminded = rate_reminder_once(s)
    assert all(b != bid for b, _ in reminded)
    with Session(engine) as s:
        assert s.get(Booking, bid).rate_reminded is False   # активную не помечали


def test_both_rated_marks_without_reminding(client, user_factory):
    """Оба оценили → напоминать некого, но бронь помечаем (не пере-сканируем каждый проход)."""
    drv = user_factory("RRBothDrv", role=UserRole.driver)
    pax = user_factory("RRBothPax")
    bid = _done_booking(pax["id"], drv["id"])
    _seed_rating(bid, pax["id"], drv["id"])
    _seed_rating(bid, drv["id"], pax["id"])
    with Session(engine) as s:
        reminded = rate_reminder_once(s)
    assert all(b != bid for b, _ in reminded)           # никому по этой броне не напомнили
    with Session(engine) as s:
        assert s.get(Booking, bid).rate_reminded is True   # но помечено


def test_disabled_flag_noop(client, user_factory, monkeypatch):
    """rate_reminder_enabled=False → детерминированно ничего и бронь не помечаем."""
    drv = user_factory("RROffDrv", role=UserRole.driver)
    pax = user_factory("RROffPax")
    bid = _done_booking(pax["id"], drv["id"])
    monkeypatch.setattr(settings, "rate_reminder_enabled", False)
    with Session(engine) as s:
        assert rate_reminder_once(s) == []
        assert s.get(Booking, bid).rate_reminded is False   # задача выключена — не трогали


@pytest.mark.parametrize("failure", ["record", "storm", "push"])
def test_each_rating_reminder_recovers_independently(client, user_factory, monkeypatch, failure):
    driver = user_factory("Synthetic Reminder Driver", role=UserRole.driver)
    passenger = user_factory("Synthetic Reminder Passenger")
    bid = _done_booking(passenger["id"], driver["id"])
    parties = {passenger["id"], driver["id"]}
    recorded = services.stage_notification
    pushed = []
    first_attempt = True
    storm = services._notify_storm

    def stage(session, user_id, *args, **kwargs):
        if failure == "record" and first_attempt and user_id == passenger["id"]:
            raise RuntimeError("synthetic recording failure")
        return recorded(session, user_id, *args, **kwargs)

    def deliver(_session, user_id, _kind, _title_ru, _title_ba, _body_ru, _body_ba, ref_kind, ref_id, **kwargs):
        if (ref_kind, ref_id) != ("booking", bid):
            return
        pushed.append(user_id)
        if failure == "push" and first_attempt and user_id == passenger["id"]:
            raise RuntimeError("synthetic push failure")

    def suppress(session, user_id, ref_kind, ref_id):
        if failure == "storm" and first_attempt and (user_id, ref_kind, ref_id) == (passenger["id"], "booking", bid):
            return True
        return storm(session, user_id, ref_kind, ref_id)

    def center(session):
        return session.exec(select(Notification.user_id).where(
            Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.title_ru == "Оцени поездку",
        )).all()

    monkeypatch.setattr(services, "stage_notification", stage)
    monkeypatch.setattr(services, "_notify_storm", suppress)
    monkeypatch.setattr(services, "_send_notification_push", deliver)
    monkeypatch.setattr(settings, "rate_reminder_enabled", True)
    monkeypatch.setattr(rate_reminder, "_is_quiet_hour", lambda _now: False)
    first_recipients = parties if failure == "push" else {driver["id"]}
    with Session(engine) as session:
        assert {uid for ref, uid in rate_reminder_once(session) if ref == bid} == first_recipients
        assert set(center(session)) == first_recipients
        assert session.get(Booking, bid).rate_reminded is (failure == "push")
    first_attempt = False
    with Session(engine) as session:
        pending = set() if failure == "push" else {passenger["id"]}
        assert {uid for ref, uid in rate_reminder_once(session, dry_run=True) if ref == bid} == pending
        assert {uid for ref, uid in rate_reminder_once(session) if ref == bid} == pending
        assert sorted(center(session)) == sorted(parties)
        assert session.get(Booking, bid).rate_reminded is True
    assert sorted(pushed) == sorted(parties)

def test_cancelled_booking_is_not_finished_between_reminders(client, user_factory, monkeypatch):
    driver = user_factory("Synthetic Changed Driver", role=UserRole.driver)
    passenger = user_factory("Synthetic Changed Passenger")
    bid = _done_booking(passenger["id"], driver["id"])

    def deliver(_session, user_id, _ntype, _tru, _tba, _bru, _bba, ref_kind, ref_id, **_kwargs):
        if (ref_kind, ref_id, user_id) != ("booking", bid, passenger["id"]):
            return
        with Session(engine) as separate:
            item = separate.get(Booking, bid)
            item.status = BookingStatus.cancelled
            separate.commit()
        raise RuntimeError("synthetic push failure after cancellation")

    monkeypatch.setattr(settings, "rate_reminder_enabled", True)
    monkeypatch.setattr(rate_reminder, "_is_quiet_hour", lambda _now: False)
    monkeypatch.setattr(services, "_send_notification_push", deliver)
    with Session(engine) as session:
        assert (bid, passenger["id"]) in rate_reminder_once(session)
        item = session.get(Booking, bid)
        assert item.status == BookingStatus.cancelled
        assert item.rate_reminded is False
        assert session.exec(select(Notification.user_id).where(
            Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.title_ru == "Оцени поездку",
        )).all() == [passenger["id"]]


def test_read_rating_reminder_counts_but_other_ride_notification_does_not(client, user_factory, monkeypatch):
    driver = user_factory("Synthetic Notified Driver", role=UserRole.driver)
    passenger = user_factory("Synthetic Notified Passenger")
    bid = _done_booking(passenger["id"], driver["id"])
    already_closed = _done_booking(passenger["id"], driver["id"])
    service = next(item for item in rate_reminder.СЕРВИСЫ if item.ключ == "booking")

    monkeypatch.setattr(settings, "rate_reminder_enabled", True)
    monkeypatch.setattr(rate_reminder, "_is_quiet_hour", lambda _now: False)
    monkeypatch.setattr(services, "_send_notification_push", lambda *_args, **_kwargs: None)
    with Session(engine) as session:
        session.get(Booking, already_closed).rate_reminded = True
        stored = services.stage_notification(
            session, passenger["id"], "ride", *service.заголовок, *service.текст,
            ref_kind="booking", ref_id=bid,
        )
        stored.read_at = utcnow()
        services.stage_notification(
            session, driver["id"], "ride", *service.заголовок, "Другая запись", "Башҡа яҙыу",
            ref_kind="booking", ref_id=bid,
        )
        session.commit()

        assert [(ref, uid) for ref, uid in rate_reminder_once(session, dry_run=True)
                if ref in {bid, already_closed}] == [(bid, driver["id"])]
        assert [(ref, uid) for ref, uid in rate_reminder_once(session)
                if ref in {bid, already_closed}] == [(bid, driver["id"])]
        assert session.get(Booking, bid).rate_reminded is True
        assert len(session.exec(select(Notification.id).where(
            Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.title_ru == service.заголовок[0], Notification.body_ru == service.текст[0],
        )).all()) == 2


def test_two_rating_reminder_workers_report_each_recipient_once(client, user_factory, monkeypatch):
    driver = user_factory("Synthetic Concurrent Driver", role=UserRole.driver)
    passenger = user_factory("Synthetic Concurrent Passenger")
    bid = _done_booking(passenger["id"], driver["id"])
    service = next(item for item in rate_reminder.СЕРВИСЫ if item.ключ == "booking")
    entrance = Barrier(2)
    reserve = rate_reminder._reserve_reminder
    delivered = []

    def synchronize(session, **kwargs):
        if kwargs["user_id"] == passenger["id"]:
            entrance.wait(timeout=5)
        return reserve(session, **kwargs)

    def capture(_session, user_id, _ntype, _tru, _tba, _bru, _bba, ref_kind, ref_id, **_kwargs):
        if (ref_kind, ref_id) == ("booking", bid):
            delivered.append(user_id)

    def work():
        with Session(engine) as session:
            return rate_reminder_once(session)

    monkeypatch.setattr(settings, "rate_reminder_enabled", True)
    monkeypatch.setattr(rate_reminder, "_is_quiet_hour", lambda _now: False)
    monkeypatch.setattr(rate_reminder, "СЕРВИСЫ", (
        replace(service, найти=lambda session: [session.get(Booking, bid)]),
    ))
    monkeypatch.setattr(rate_reminder, "_reserve_reminder", synchronize)
    monkeypatch.setattr(services, "_send_notification_push", capture)

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(work) for _ in range(2)]
        reported = [uid for task in tasks for ref, uid in task.result(timeout=15) if ref == bid]
    with Session(engine) as session:
        recorded = session.exec(select(Notification.user_id).where(
            Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.title_ru == service.заголовок[0], Notification.body_ru == service.текст[0],
        )).all()
        assert session.get(Booking, bid).rate_reminded is True
    assert sorted(recorded) == sorted(delivered) == sorted(reported) == sorted((passenger["id"], driver["id"]))

def test_only_the_worker_that_committed_reports_the_recipient(client, user_factory, monkeypatch):
    driver = user_factory("Synthetic Committing Driver", role=UserRole.driver)
    passenger = user_factory("Synthetic Committing Passenger")
    bid = _done_booking(passenger["id"], driver["id"])
    service = next(item for item in rate_reminder.СЕРВИСЫ if item.ключ == "booking")
    failure_returned = Event()
    successful_pass = Event()
    stage = services.stage_notification
    send = rate_reminder.push_notification

    def stage_with_failure(session, user_id, *args, **kwargs):
        if current_thread().name.startswith("rating-failed") and user_id == passenger["id"]:
            raise RuntimeError("synthetic recording failure after acquiring the reservation")
        return stage(session, user_id, *args, **kwargs)

    def wait_after_failure(session, user_id, *args, **kwargs):
        send(session, user_id, *args, **kwargs)
        if current_thread().name.startswith("rating-failed") and user_id == passenger["id"]:
            failure_returned.set()
            assert successful_pass.wait(timeout=10)

    def work():
        with Session(engine) as session:
            return rate_reminder_once(session)

    monkeypatch.setattr(settings, "rate_reminder_enabled", True)
    monkeypatch.setattr(rate_reminder, "_is_quiet_hour", lambda _now: False)
    monkeypatch.setattr(rate_reminder, "СЕРВИСЫ", (
        replace(service, найти=lambda session: [session.get(Booking, bid)]),
    ))
    monkeypatch.setattr(services, "stage_notification", stage_with_failure)
    monkeypatch.setattr(services, "_send_notification_push", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(rate_reminder, "push_notification", wait_after_failure)
    with (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="rating-failed") as first,
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="rating-success") as second,
    ):
        failed = first.submit(work)
        try:
            assert failure_returned.wait(timeout=5)
            committed = second.submit(work).result(timeout=10)
        finally:
            successful_pass.set()
        assert failed.result(timeout=10) == []

    assert committed == [(bid, passenger["id"]), (bid, driver["id"])]
    with Session(engine) as session:
        assert session.get(Booking, bid).rate_reminded is True
        assert sorted(session.exec(select(Notification.user_id).where(
            Notification.ref_kind == "booking", Notification.ref_id == bid,
            Notification.title_ru == service.заголовок[0], Notification.body_ru == service.текст[0],
        )).all()) == sorted((passenger["id"], driver["id"]))
