from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from sqlalchemy import update
from sqlmodel import Session, select

from app import ride_seat_review, services, taxi_worker
from app.config import settings
from app.db import engine
from app.models import Notification, Ride, RideCategory, RideStatus, User, UserRole


@pytest.fixture
def review_setup(user_factory, monkeypatch):
    driver = user_factory("Водитель проверки мест", role=UserRole.driver)
    other = user_factory("Другой пользователь")
    now = datetime(2089, 1, 1) + timedelta(days=driver["id"])
    monkeypatch.setattr("app.routers.rides.utcnow", lambda: now)
    monkeypatch.setattr(settings, "rideshare_seat_review_enabled", True)
    monkeypatch.setattr(ride_seat_review, "utcnow", lambda: now)
    return driver, other, now


def _ride(driver, depart_at, **fields):
    with Session(engine) as session:
        ride = Ride(driver_id=driver["id"], from_city="Сибай", to_city="Акъяр",
                    depart_at=depart_at, **fields)
        session.add(ride)
        session.commit()
        return ride.id


def _notices(driver):
    with Session(engine) as session:
        return session.exec(select(Notification).where(
            Notification.user_id == driver["id"], Notification.type == "ride_seat_review"
        ).order_by(Notification.id)).all()


def _tick(dry_run=False):
    with Session(engine) as session:
        return ride_seat_review.remind_due(session, dry_run)


def _concurrent_ticks():
    gate = Barrier(2)

    def run():
        gate.wait(timeout=5)
        return _tick()

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(run), pool.submit(run)]
        return sorted(task.result(timeout=10) for task in tasks)


def test_worker_boundary_language_and_rollout(client, review_setup, monkeypatch):
    driver, _, now = review_setup
    due = _ride(driver, now + timedelta(hours=2))
    _ride(driver, now + timedelta(hours=2, seconds=1))
    _ride(driver, now)
    _ride(driver, now + timedelta(hours=1), category=RideCategory.parcel)
    _ride(driver, now + timedelta(hours=1), status=RideStatus.cancelled)
    _ride(driver, now + timedelta(hours=1), boarding_closed=True)
    _ride(driver, now + timedelta(hours=1), actual_departed_at=now)
    sent = []
    monkeypatch.setattr(ride_seat_review, "send_recorded_notification",
                        lambda _, note: sent.append((note.user_id, note.ref_id)))
    with monkeypatch.context() as opts:
        opts.setattr(settings, "rideshare_seat_review_enabled", False)
        assert _tick() == 0
    assert _tick(dry_run=True) == 1 and not _notices(driver)
    tasks = tuple(spec for spec in taxi_worker.ЗАДАЧИ if spec[0] == "rideshare_seat_reviews")
    assert len(tasks) == 1
    with monkeypatch.context() as only_review, Session(engine) as session:
        only_review.setattr(taxi_worker, "ЗАДАЧИ", tasks)
        result = taxi_worker.run_once(session)
    assert result["rideshare_seat_reviews"] == 1
    assert _tick() == 0
    notes = _notices(driver)
    assert len(notes) == 1 and sent == [(driver["id"], due)]
    assert notes[0].title_ru and notes[0].title_ba and notes[0].body_ru and notes[0].body_ba
    assert notes[0].ref_kind == "ride"
    assert services._web_push_url({"type": notes[0].ref_kind, "id": due}) == f"/rides/{due}"


def test_reminder_rolls_back_with_notification_and_is_rescheduled_once(client, review_setup, monkeypatch):
    driver, _, now = review_setup
    start = now + timedelta(minutes=100)
    ride_id = _ride(driver, start)
    monkeypatch.setattr(ride_seat_review, "send_recorded_notification", lambda *_: None)

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic failure to write the notification")

    with monkeypatch.context() as opts:
        opts.setattr(ride_seat_review, "stage_notification", fail)
        with pytest.raises(RuntimeError, match="synthetic"):
            _tick()
    assert not _notices(driver)
    with Session(engine) as session:
        assert session.get(Ride, ride_id).seat_review_notice_depart_at is None
    assert _tick() == 1

    with Session(engine) as session:
        session.execute(update(Ride).where(Ride.id == ride_id).values(terms_version=1))
        session.commit()
    assert _tick() == 0
    with Session(engine) as session:
        session.execute(update(Ride).where(Ride.id == ride_id).values(
            depart_at=start + timedelta(minutes=10), terms_version=2,
        ))
        session.commit()
    assert _tick() == 1 and _tick() == 0
    assert [note.ref_id for note in _notices(driver)] == [ride_id, ride_id]


@pytest.mark.parametrize("edit_path", ["reschedule", "edit"])
@pytest.mark.parametrize("reviewed,intermediate_tick", [(True, False), (False, False), (True, True)])
def test_reminder_when_departure_returns_to_previous_time(
    client, review_setup, monkeypatch, edit_path, reviewed, intermediate_tick,
):
    driver, _, now = review_setup
    start = now + timedelta(minutes=75)
    ride_id = _ride(driver, start)
    url = f"/rides/{ride_id}"
    sent = []
    monkeypatch.setattr(settings, "rideshare_schedule_change_enabled", True)
    monkeypatch.setattr("app.routers.ride_reschedule.utcnow", lambda: now)
    monkeypatch.setattr(ride_seat_review, "send_recorded_notification", lambda _, note: sent.append(note.ref_id))

    def review():
        response = client.get(url, headers=driver["auth"])
        assert response.status_code == 200, response.text
        return response.json()["seat_review"]

    def move(departure, version):
        payload = {"depart_at": departure.replace(tzinfo=timezone.utc).isoformat(),
                   "expected_terms_version": version}
        response = client.post(f"{url}/{edit_path}", json=payload, headers=driver["auth"])
        assert response.status_code == 200, response.text

    assert _tick() == 1
    initial = review()["terms_version"]
    if reviewed:
        response = client.post(f"{url}/seat-review", json={"terms_version": initial}, headers=driver["auth"])
        assert response.status_code == 200 and response.json()["confirmed"]
    postponed = start + timedelta(minutes=40)
    move(postponed, initial)
    if intermediate_tick:
        assert _tick() == 1
    move(start, initial + 1)
    assert not review()["confirmed"] and review()["terms_version"] == initial + 2
    response = client.post(f"{url}/seat-review", json={"terms_version": initial}, headers=driver["auth"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "ride_seat_review_stale"
    if reviewed and engine.dialect.name == "postgresql":
        assert _concurrent_ticks() == [0, 1]
    else:
        assert _tick() == int(reviewed)
    if edit_path == "reschedule":
        move(start, initial + 1)  # same request after lost response
        assert review()["terms_version"] == initial + 2
    assert _tick() == 0
    assert [note.ref_id for note in _notices(driver)] == sent == [ride_id] * (1 + reviewed + intermediate_tick)


def test_only_owner_can_confirm_the_current_full_route_count(client, review_setup, monkeypatch):
    driver, other, now = review_setup
    ride_id = _ride(driver, now + timedelta(hours=1), seats_left=0, seats_free_max=2,
                    leg_free="[0,2]", waypoints="Баймак", terms_version=5)
    url = f"/rides/{ride_id}"
    review_url = f"{url}/seat-review"
    monkeypatch.setattr(ride_seat_review, "send_recorded_notification", lambda *_: None)

    public = client.get(url, headers=other["auth"])
    own = client.get(url, headers=driver["auth"])
    assert public.status_code == 200 and public.json()["seat_review"] is None, public.text
    assert own.status_code == 200 and own.json()["seat_review"] == {
        "seats": 0, "terms_version": 5, "confirmed": False,
    }
    listed = client.get("/driver/rides", headers=driver["auth"]).json()
    assert next(row for row in listed if row["id"] == ride_id)["seat_review"] == own.json()["seat_review"]
    assert client.post(review_url, json={"terms_version": 5}, headers=other["auth"]).status_code == 403

    with Session(engine) as session:
        session.execute(update(Ride).where(Ride.id == ride_id).values(
            seats_left=1, leg_free="[1,2]", terms_version=6,
        ))
        session.commit()
    stale = client.post(review_url, json={"terms_version": 5}, headers=driver["auth"])
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "ride_seat_review_stale"

    for _ in range(2):
        confirmed = client.post(review_url, json={"terms_version": 6}, headers=driver["auth"])
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json() == {"seats": 1, "terms_version": 6, "confirmed": True}
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        assert (ride.seats_left, ride.leg_free, ride.terms_version) == (1, "[1,2]", 6)
    assert _tick() == 0

    closed = client.post(f"{url}/close-boarding", headers=driver["auth"])
    assert closed.status_code == 200, closed.text
    response = client.post(review_url, json={"terms_version": 6}, headers=driver["auth"])
    assert response.status_code == 409 and response.json()["detail"]["code"] == "ride_seat_review_unavailable"


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
def test_two_workers_send_one_notice(client, review_setup, monkeypatch):
    driver, _, now = review_setup
    ride_id = _ride(driver, now + timedelta(minutes=90))
    monkeypatch.setattr(ride_seat_review, "send_recorded_notification", lambda *_: None)
    assert _concurrent_ticks() == [0, 1]
    assert [note.ref_id for note in _notices(driver)] == [ride_id]


def test_inbox_survives_quiet_hours_and_push_uses_driver_language(client, review_setup, user_factory, monkeypatch):
    driver, _, now = review_setup
    quiet_driver = user_factory("Водитель в тихие часы", role=UserRole.driver)
    with Session(engine) as session:
        user = session.get(User, driver["id"])
        user.language = "ba"
        session.commit()
    sent = []
    monkeypatch.setattr(services, "send_push",
                        lambda _, user_id, title, body, **kw: sent.append((user_id, title, kw["data"])))

    monkeypatch.setattr(services, "_is_quiet_hour", lambda: True)
    quiet_ride = _ride(quiet_driver, now + timedelta(minutes=90))
    assert _tick() == 1
    assert sent == []
    assert [note.ref_id for note in _notices(quiet_driver)] == [quiet_ride]

    ride_id = _ride(driver, now + timedelta(minutes=45))
    monkeypatch.setattr(services, "_is_quiet_hour", lambda: False)
    assert _tick() == 1
    [note] = _notices(driver)
    assert sent == [(driver["id"], note.title_ba, {"type": "ride", "id": str(ride_id)})]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="real PostgreSQL row locks")
def test_close_and_review_of_the_same_ride_are_serialized(client, review_setup):
    driver, _, now = review_setup
    ride_id = _ride(driver, now + timedelta(hours=1), seats_left=1, terms_version=7)
    path = f"/rides/{ride_id}"
    gate = Barrier(2)

    def close():
        gate.wait(timeout=5)
        return client.post(f"{path}/close-boarding", headers=driver["auth"])

    def confirm():
        gate.wait(timeout=5)
        return client.post(f"{path}/seat-review", json={"terms_version": 7}, headers=driver["auth"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        closing, confirming = pool.submit(close), pool.submit(confirm)
        closed, confirmed = closing.result(timeout=10), confirming.result(timeout=10)
    assert closed.status_code == 200 and closed.json()["boarding_closed"]
    assert confirmed.status_code in (200, 409), confirmed.text
    if confirmed.status_code == 409:
        assert confirmed.json()["detail"]["code"] == "ride_seat_review_unavailable"
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        assert (ride.seats_left, ride.terms_version) == (1, 7)
        assert ride.seat_review_confirmed_version == (7 if confirmed.status_code == 200 else None)
