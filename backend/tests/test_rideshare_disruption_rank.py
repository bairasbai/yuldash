"""Public passenger feed rank from independently moderated late cancellations."""

from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app import rideshare_disruption as disruption
from app.config import settings
from app.db import engine
from app.models import Notification, RideCategory, UserRole
from app.routers import rides
from app.workday import local_now
from test_rideshare_disruption import appeal, confirm, new_case, publish, resolve, revision
from test_rideshare_disruption import clock as disruption_clock
from test_rideshare_overbooking import booking_of, file_overbooking, listed, ride_of, verdict


clock = disruption_clock


def selected(client, ids, path="/rides", **kwargs):
    return [ride_id for ride_id in listed(client, path, **kwargs) if ride_id in ids]


def last_decision(driver, incident_id):
    with Session(engine) as session:
        return session.exec(select(Notification).where(
            Notification.user_id == driver["id"], Notification.ref_kind == "incident",
            Notification.ref_id == incident_id,
        ).order_by(Notification.id.desc())).first()


@pytest.mark.parametrize("overturn", [True, False])
def test_late_disruption_reorders_both_feeds_and_warm_cache_without_moving_boost_group(
    client, user_factory, clock, monkeypatch, overturn,
):
    monkeypatch.setattr(settings, "rideshare_overbooking_rank_enabled", False)
    driver = user_factory("Водитель с поздней отменой", role=UserRole.driver)
    other = user_factory("Другой водитель", role=UserRole.driver)
    admin = user_factory("Модератор поздней отмены", role=UserRole.admin)
    now = clock[0]
    early = now + timedelta(days=9)
    late = early + timedelta(hours=1)
    boost_end = now + timedelta(days=8)
    paid = ride_of(driver, early, boosted=boost_end)
    paid_peer = ride_of(other, late, boosted=boost_end)
    free = ride_of(driver, early)
    free_peer = ride_of(other, late)
    cargo = ride_of(driver, early, category=RideCategory.cargo)
    cargo_peer = ride_of(other, late, category=RideCategory.cargo)
    incident_id = new_case(client, user_factory, driver, now)
    cache = {}
    monkeypatch.setattr(rides, "cache_get_json", cache.get)
    monkeypatch.setattr(rides, "cache_set_json", lambda key, value, *_: cache.__setitem__(key, value))

    ordinary = [paid, paid_peer, free, free_peer]
    lowered = [paid_peer, paid, free_peer, free]
    for path in ("/rides", "/rides/near"):
        assert selected(client, ordinary, path) == ordinary

    orig_revision = revision(client, admin, incident_id)
    confirm(client, admin, incident_id)
    due = local_now(now + disruption.RANK_PERIOD).strftime("%d.%m.%Y %H:%M")
    notice = last_decision(driver, incident_id)
    assert due in notice.body_ru and due in notice.body_ba
    for path in ("/rides", "/rides/near"):
        assert selected(client, ordinary, path) == lowered
        assert selected(client, [cargo, cargo_peer], path) == [cargo, cargo_peer]
    assert selected(client, ordinary, "/driver/rides", headers=driver["auth"]) == [paid, free]
    assert len(cache) == 2

    with monkeypatch.context() as flags:
        flags.setattr(settings, "rideshare_disruption_enabled", False)
        assert selected(client, ordinary) == ordinary
    assert selected(client, ordinary) == lowered

    clock[0] += timedelta(days=2)
    assert resolve(client, admin, incident_id, expected=orig_revision).status_code == 409
    assert appeal(client, driver, incident_id).status_code == 200
    assert selected(client, ordinary) == lowered
    result = resolve(client, admin, incident_id, confirmed=not overturn)
    assert result.status_code == 200, result.text
    if overturn:
        assert selected(client, ordinary) == ordinary
        assert selected(client, ordinary, "/rides/near") == ordinary
        assert "Ограничение приоритета за поздний срыв снято" in last_decision(driver, incident_id).body_ru
    else:
        assert due in last_decision(driver, incident_id).body_ru
        clock[0] = now + disruption.RANK_PERIOD - timedelta(seconds=1)
        assert selected(client, ordinary) == lowered
        clock[0] += timedelta(seconds=1)
        assert selected(client, ordinary) == ordinary
        assert selected(client, ordinary, "/rides/near") == ordinary


def test_publication_reopens_while_other_late_disruption_still_lowers_rank(client, user_factory, clock):
    driver = user_factory("Водитель двух срывов", role=UserRole.driver)
    admin = user_factory("Модератор двух срывов", role=UserRole.admin)
    now = clock[0]
    first = new_case(client, user_factory, driver, now)
    confirm(client, admin, first)
    clock[0] += timedelta(days=1)
    second = new_case(client, user_factory, driver, clock[0])
    confirm(client, admin, second)
    expected = clock[0] + disruption.RANK_PERIOD

    clock[0] += disruption.RESTRICTION
    assert publish(client, driver, clock[0]).status_code == 200
    assert appeal(client, driver, first).status_code == 200
    assert resolve(client, admin, first, confirmed=False).status_code == 200
    with Session(engine) as session:
        assert disruption.active_rank_penalties(session, clock[0]) == {driver["id"]: expected}
    notice = last_decision(driver, first)
    assert local_now(expected).strftime("%d.%m.%Y %H:%M") in notice.body_ru
    assert "снято" not in notice.body_ru


def test_overbooking_and_late_disruption_use_one_penalty_and_keep_distinct_vehicle_filters(
    client, user_factory, clock, monkeypatch,
):
    monkeypatch.setattr(settings, "rideshare_overbooking_rank_enabled", True)
    both = user_factory("Два основания понижения", role=UserRole.driver)
    late_driver = user_factory("Одно основание понижения", role=UserRole.driver)
    peer = user_factory("Без основания понижения", role=UserRole.driver)
    passenger = user_factory("Пассажир без места")
    admin = user_factory("Модератор обоих оснований", role=UserRole.admin)
    now = clock[0]
    early = now + timedelta(days=9)
    both_ride = ride_of(both, early)
    late_ride = ride_of(late_driver, early + timedelta(hours=1))
    peer_ride = ride_of(peer, early + timedelta(hours=2))
    both_cargo = ride_of(both, early, category=RideCategory.cargo)
    late_cargo = ride_of(late_driver, early, category=RideCategory.cargo)
    peer_cargo = ride_of(peer, early + timedelta(hours=1), category=RideCategory.cargo)

    confirm(client, admin, new_case(client, user_factory, both, now))
    confirm(client, admin, new_case(client, user_factory, late_driver, now))
    verdict(client, admin, file_overbooking(client, passenger, both, booking_of(both_ride, passenger)))
    order = [peer_ride, both_ride, late_ride]
    # Only the existing overbooking rule can lower cargo rides.
    cargo = [late_cargo, peer_cargo, both_cargo]
    for path in ("/rides", "/rides/near"):
        assert selected(client, order, path) == order
        assert selected(client, cargo, path) == cargo
