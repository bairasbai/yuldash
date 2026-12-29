from datetime import timedelta

import pytest
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select, update

from app import route_watch_dispatch as dispatch, route_watch_worker, services
from app.db import engine
from app.geo import settlements_snapshot
from app.models import Notification, Ride, RideStatus, RouteWatch, UserRole
from app.routers import rides
from app.route_watch_models import RouteWatchEvent
from app.stop_search import request_snapshot
from app.timeutil import local_date, utcnow
from test_route_watch_dispatch import _route, _watch


@pytest.fixture(autouse=True)
def allow_push(monkeypatch):
    monkeypatch.setattr(services, "_is_quiet_hour", lambda *_: False)


def _publish(client, driver, depart_at):
    response = client.post("/rides", headers=driver["auth"], json={
        **_route(driver["id"]), "seats_total": 3, "price": 500,
        "depart_at": depart_at.isoformat() + "Z",
    })
    assert response.status_code == 200, response.text
    ride_id = response.json()["id"]
    with Session(engine) as session:
        event = session.exec(select(RouteWatchEvent).where(RouteWatchEvent.ride_id == ride_id)).one()
        assert event.finished_at is None
        return ride_id, event.id


def _close(client, driver, ride_id):
    response = client.post(f"/rides/{ride_id}/close-boarding", headers=driver["auth"])
    assert response.status_code == 200, response.text
    with Session(engine) as session:
        ride = session.get(Ride, ride_id)
        assert ride.boarding_closed and ride.seats_left == 3


def _notice_state(watch_id, user_id):
    with Session(engine) as session:
        notices = session.exec(select(Notification).where(
            Notification.type == "route_watch", Notification.user_id == user_id,
        ).order_by(Notification.id)).all()
        return [n.ref_id for n in notices], session.get(RouteWatch, watch_id).last_notified_at


def test_closed_boarding_is_not_a_match_and_does_not_spend_quota(client, user_factory, monkeypatch):
    driver, passenger = user_factory(role=UserRole.driver), user_factory()
    now = utcnow()
    depart_at = now + timedelta(days=2)
    watch_id = _watch(passenger["id"], driver["id"], now)
    monkeypatch.setattr(rides, "notify_route_watchers", lambda *_: 0)
    attempted = []

    def capture(_session, item):
        user_id, _title, _body, data, still_current = item
        if user_id == passenger["id"] and still_current():
            attempted.append(int(data["id"]))

    monkeypatch.setattr(route_watch_worker, "send_push_item", capture)
    closed_id, closed_event_id = _publish(client, driver, depart_at)
    _close(client, driver, closed_id)

    criteria = {**_route(driver["id"]), "date": local_date(depart_at).isoformat()}
    for path in ("/rides", "/rides/near"):
        result = client.get(path, headers=passenger["auth"], params=criteria)
        assert result.status_code == 200, result.text
        rows = result.json() if path == "/rides" else result.json()["items"]
        assert closed_id not in {row["id"] for row in rows}

    route_watch_worker.run_due(engine, now=utcnow() + timedelta(seconds=1))
    with Session(engine) as session:
        assert session.get(RouteWatchEvent, closed_event_id).finished_at is not None
    assert _notice_state(watch_id, passenger["id"]) == ([], None)
    assert attempted == []

    next_id, _ = _publish(client, driver, depart_at + timedelta(hours=2))
    route_watch_worker.run_due(engine, now=utcnow() + timedelta(seconds=1))
    route_watch_worker.run_due(engine, now=utcnow() + timedelta(seconds=2))
    notices, quota = _notice_state(watch_id, passenger["id"])
    assert notices == attempted == [next_id]
    assert quota is not None


@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("ride_change", [{"boarding_closed": True}, {"status": RideStatus.cancelled}])
def test_rechecks_ride_availability_before_charging_quota(client, user_factory, monkeypatch, one_shot, ride_change):
    driver, passenger = user_factory(role=UserRole.driver), user_factory()
    depart_at = utcnow() + timedelta(days=2)
    watch = client.post("/route-watch", headers=passenger["auth"], json={
        **_route(driver["id"]), "notify_once": one_shot,
        "watch_date": depart_at.isoformat() + "Z",
    })
    assert watch.status_code == 200, watch.text
    assert watch.json()["notify_once"] is one_shot
    watch_id = watch.json()["id"]
    monkeypatch.setattr(rides, "notify_route_watchers", lambda *_: 0)
    ride_id, event_id = _publish(client, driver, depart_at)
    with Session(engine) as session:
        entry = request_snapshot(settlements_snapshot(session))
    match = dispatch._matching_rides
    checked = []

    def change_after_matching(session, *args):
        matched = match(session, *args)
        assert [ride.id for ride, _ in matched] == [ride_id]
        # Emulate a newer database value without updating the identity map.
        session.execute(update(Ride).where(Ride.id == ride_id).values(**ride_change)
                        .execution_options(synchronize_session=False))
        checked.append(ride_id)
        return matched

    monkeypatch.setattr(dispatch, "_matching_rides", change_after_matching)
    group = dispatch.EventGroup(event_id, None)
    result = dispatch._announce_watch(engine, group, watch_id, utcnow(), entry)
    assert checked == [ride_id]
    assert result is None
    assert _notice_state(watch_id, passenger["id"]) == ([], None)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("close_commits", [True, False])
def test_one_shot_retries_after_boarding_transaction(client, user_factory, monkeypatch, close_commits):
    driver, passenger = user_factory(role=UserRole.driver), user_factory()
    watch = client.post("/route-watch", headers=passenger["auth"], json=_route(driver["id"]))
    assert watch.status_code == 200, watch.text
    assert watch.json()["notify_once"] is True
    watch_id = watch.json()["id"]
    monkeypatch.setattr(rides, "notify_route_watchers", lambda *_: 0)
    ride_id, event_id = _publish(client, driver, utcnow() + timedelta(days=2))
    attempts = []

    def capture(_session, item):
        user_id, _title, _body, data, still_current = item
        if user_id == passenger["id"] and still_current():
            attempts.append(int(data["id"]))

    monkeypatch.setattr(route_watch_worker, "send_push_item", capture)
    with Session(engine) as closing:
        closing.execute(update(Ride).where(Ride.id == ride_id).values(boarding_closed=True))
        current = utcnow() + timedelta(seconds=1)
        route_watch_worker.run_due(engine, now=current)
        assert attempts == []
        assert _notice_state(watch_id, passenger["id"]) == ([], None)
        with Session(engine) as read:
            event = read.get(RouteWatchEvent, event_id)
            assert event.finished_at is None
            retry_time = event.next_attempt_at
            assert retry_time > current
        if close_commits:
            closing.commit()
        else:
            closing.rollback()

    if close_commits:
        route_watch_worker.run_due(engine, now=retry_time)
        assert _notice_state(watch_id, passenger["id"]) == ([], None)
        assert attempts == []
        expected_id, _ = _publish(client, driver, utcnow() + timedelta(days=3))
        retry_time += timedelta(seconds=1)
    else:
        expected_id = ride_id

    route_watch_worker.run_due(engine, now=retry_time)
    assert _notice_state(watch_id, passenger["id"]) == ([expected_id], retry_time)
    assert attempts == [expected_id]

    route_watch_worker.run_due(engine, now=retry_time + timedelta(seconds=1))
    assert _notice_state(watch_id, passenger["id"]) == ([expected_id], retry_time)
    assert attempts == [expected_id]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_boarding_update_cannot_pass_quota_transaction(client, user_factory, monkeypatch):
    driver, passenger = user_factory(role=UserRole.driver), user_factory()
    watch = client.post("/route-watch", headers=passenger["auth"], json=_route(driver["id"]))
    assert watch.status_code == 200, watch.text
    assert watch.json()["notify_once"] is True
    watch_id = watch.json()["id"]
    monkeypatch.setattr(rides, "notify_route_watchers", lambda *_: 0)
    ride_id, event_id = _publish(client, driver, utcnow() + timedelta(days=2))
    with Session(engine) as session:
        entry = request_snapshot(settlements_snapshot(session))

    content = dispatch._notice_content
    observed = []

    def try_boarding_update(matched):
        with Session(engine) as competing:
            with pytest.raises(OperationalError) as locked:
                competing.exec(select(Ride.id).where(Ride.id == ride_id).with_for_update(nowait=True)).one()
            assert locked.value.orig.pgcode == "55P03"
            observed.append(ride_id)
        return content(matched)

    monkeypatch.setattr(dispatch, "_notice_content", try_boarding_update)
    current = utcnow()
    result = dispatch._announce_watch(engine, dispatch.EventGroup(event_id, None), watch_id, current, entry)
    assert result is not None and result.ride_ids == (ride_id,)
    assert observed == [ride_id]
    assert _notice_state(watch_id, passenger["id"]) == ([ride_id], current)
    _close(client, driver, ride_id)


@pytest.mark.parametrize("prepare_payload_first", [False, True])
def test_closure_after_inbox_write_suppresses_stale_transport(
    client, user_factory, monkeypatch, prepare_payload_first,
):
    driver, passenger = user_factory(role=UserRole.driver), user_factory()
    now = utcnow()
    watch_id = _watch(passenger["id"], driver["id"], now)
    monkeypatch.setattr(rides, "notify_route_watchers", lambda *_: 0)
    ride_id, event_id = _publish(client, driver, now + timedelta(days=2))
    current = utcnow() + timedelta(seconds=1)
    notices = dispatch.dispatch_event(engine, event_id, now=current)
    assert [n.watch_id for n in notices] == [watch_id]
    prior_state = _notice_state(watch_id, passenger["id"])
    assert prior_state[0] == [ride_id]

    check = None
    if prepare_payload_first:
        item, = dispatch.push_items(engine, notices, now=current)
        check = item[-1]
        assert check()
    _close(client, driver, ride_id)
    if check is not None:
        assert not check()
    assert list(dispatch.push_items(engine, notices, now=current)) == []
    assert _notice_state(watch_id, passenger["id"]) == prior_state


@pytest.mark.parametrize("closed_index", [None, 0, 1, 2], ids=["both-open", "first-closed", "second-closed", "both-closed"])
def test_series_partial_closure_after_inbox_commit_targets_open_rides(
    client, user_factory, monkeypatch, closed_index,
):
    """Keep the saved inbox and quota stable; refresh only the external push."""
    from uuid import uuid4

    from test_route_watch_dispatch import _group, _notices

    driver, passenger = user_factory(role=UserRole.driver), user_factory()
    now = utcnow()
    watch_id = _watch(passenger["id"], driver["id"], now)
    monkeypatch.setattr(services, "_is_quiet_hour", lambda *_: False)
    events, ride_ids = _group(
        driver["id"], now, group=dispatch.GroupKey("series", uuid4().hex), size=2,
    )
    current = utcnow() + timedelta(seconds=1)

    notices = dispatch.dispatch_event(engine, events[0], now=current)
    assert [notice.ride_ids for notice in notices if notice.watch_id == watch_id] == [tuple(ride_ids)]
    recorded = _notices(watch_id, ride_ids)
    assert [row.ride_id for row in recorded] == ride_ids
    assert len({row.notification_id for row in recorded}) == 1
    assert _notice_state(watch_id, passenger["id"]) == ([ride_ids[0]], current)
    item, = dispatch.push_items(engine, notices, now=current)
    assert item[0] == passenger["id"] and item[3]["id"] == str(ride_ids[0])
    assert item[-1]()

    if closed_index is not None:
        if closed_index == 2:
            for ride_id in ride_ids:
                _close(client, driver, ride_id)
        else:
            closed_id = ride_ids[closed_index]
            _close(client, driver, closed_id)
            with Session(engine) as session:
                closed_ride = session.get(Ride, closed_id)
                closed_ride.seats_left = 0
                session.add(closed_ride)
                session.commit()
        assert not item[-1]()
        refreshed = list(dispatch.push_items(engine, notices, now=current))
        if closed_index == 2:
            assert refreshed == []
        else:
            survivor = ride_ids[1 - closed_index]
            new_item, = refreshed
            assert new_item[0] == passenger["id"]
            assert new_item[1] in ("Появилась поездка", "Сәфәр барлыҡҡа килде")
            assert new_item[3] == {"type": "ride", "id": str(survivor)}
            assert new_item[-1]()

            # The surviving ride must still be visible to this subscriber.
            with Session(engine) as session:
                ride = session.get(Ride, survivor)
                ride.only_trusted = True
                session.add(ride)
                session.commit()
            assert not new_item[-1]()
            assert list(dispatch.push_items(engine, notices, now=current)) == []

        response = client.get("/notifications", headers=passenger["auth"])
        assert response.status_code == 200, response.text
        inbox = [n for n in response.json()["items"] if n["type"] == "route_watch"]
        assert [(n["ref_kind"], n["ref_id"]) for n in inbox] == [("ride", ride_ids[0])]

    for event_id in events:
        assert dispatch.dispatch_event(engine, event_id, now=current + timedelta(days=1)) == []
    assert _notice_state(watch_id, passenger["id"]) == ([ride_ids[0]], current)
    assert [(row.ride_id, row.notification_id) for row in _notices(watch_id, ride_ids)] == [
        (row.ride_id, row.notification_id) for row in recorded
    ]
