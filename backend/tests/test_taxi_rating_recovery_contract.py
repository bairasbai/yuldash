"""Реальный HTTP-контракт восстановления оценки обеих сторон такси."""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from queue import Queue
from threading import Event
from time import monotonic

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app import rating_service, safety_logic, services
from app.db import engine
from app.models import DriverProfile, Incident, InstantOrder, Rating, SafetyProfile, User, UserRole
from app.rating_service import RATING_WINDOW_DAYS
from app.routers.reviews import RatingExcludeIn, exclude_rating
from app.timeutil import utcnow
from test_rating_works_the_same_everywhere import _done_order


def _trip(user_factory, hours_ago=1):
    pax = user_factory("RecoveryPax")
    driver = user_factory("RecoveryDriver", role=UserRole.driver)
    with Session(engine) as session:
        oid = _done_order(session, pax["id"], driver["id"], hours_ago)
    return pax, driver, oid


def test_each_participant_recovers_only_own_stars(client, user_factory):
    pax, driver, oid = _trip(user_factory)
    url = f"/instant/orders/{oid}"

    def assert_views(order_id, pax_stars, driver_stars, to_text, amount_kop):
        order_url = f"/instant/orders/{order_id}"
        for actor, peer, role, stars in (
            (pax, driver, "passenger", pax_stars),
            (driver, pax, "driver", driver_stars),
        ):
            order = client.get(order_url, headers=actor["auth"])
            receipt = client.get(order_url + "/receipt", headers=actor["auth"])
            assert order.status_code == 200, order.text
            assert receipt.status_code == 200, receipt.text
            assert order.json()["status"] == "done"
            for response in (order, receipt):
                assert response.json()["my_stars"] == stars
                assert response.json()["can_rate"] is True
            body = receipt.json()
            assert body["order_id"] == order_id
            assert body["role"] == role
            assert body["counterparty_id"] == peer["id"]
            assert (body["from_text"], body["to_text"], body["amount_kop"]) == ("Сибай", to_text, amount_kop)

    def rate(actor, peer, stars):
        response = client.post(url + "/rate", headers=actor["auth"], json={"stars": stars})
        assert response.status_code == 200, response.text
        assert response.json() == {"ratee_id": peer["id"], "rating": stars, "count": 1}

    def rating_rows():
        with Session(engine) as session:
            return session.exec(
                select(Rating.rater_id, Rating.ratee_id, Rating.id, Rating.stars)
                .where(Rating.order_id == oid).order_by(Rating.rater_id)
            ).all()

    assert_views(oid, 0, 0, "Уфа", 30_000)
    rate(pax, driver, 4)
    assert_views(oid, 4, 0, "Уфа", 30_000)
    rate(driver, pax, 2)
    assert_views(oid, 4, 2, "Уфа", 30_000)
    passenger_rating, driver_rating = rating_rows()
    assert tuple(passenger_rating) == (pax["id"], driver["id"], passenger_rating.id, 4)
    assert tuple(driver_rating) == (driver["id"], pax["id"], driver_rating.id, 2)

    rate(pax, driver, 4)
    rate(pax, driver, 5)
    rate(driver, pax, 2)
    rate(driver, pax, 3)
    assert_views(oid, 5, 3, "Уфа", 30_000)
    assert [tuple(row) for row in rating_rows()] == [
        (pax["id"], driver["id"], passenger_rating.id, 5),
        (driver["id"], pax["id"], driver_rating.id, 3),
    ]

    with Session(engine) as session:
        next_id = _done_order(session, pax["id"], driver["id"], 0)
        next_order = session.get(InstantOrder, next_id)
        next_order.to_text = "Стерлитамак"
        next_order.price_estimate = 425
        session.commit()
    assert_views(next_id, 0, 0, "Стерлитамак", 42_500)
    assert_views(oid, 5, 3, "Уфа", 30_000)

    stranger = user_factory("RecoveryStranger")
    assert client.get(url, headers=stranger["auth"]).status_code == 403
    assert client.get(url + "/receipt", headers=stranger["auth"]).status_code == 403
    assert client.post(url + "/rate", headers=stranger["auth"], json={"stars": 1}).status_code == 403


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires real concurrent PostgreSQL transactions")
@pytest.mark.parametrize("scenario", ["same-order-edit", "different-orders", "admin-exclusion", "incident-shield", "guest-vs-normal"])
def test_concurrent_rating_edits_keep_driver_profile_in_sync(client, user_factory, monkeypatch, scenario):
    first_pax, driver, first_oid = _trip(user_factory)
    same_order = scenario == "same-order-edit"
    excluding = scenario in {"admin-exclusion", "incident-shield"}
    guest = scenario == "guest-vs-normal"
    admin = user_factory("RecoveryAdmin", role=UserRole.admin) if scenario == "admin-exclusion" or guest else None
    second_pax, second_oid = first_pax, first_oid
    if not same_order:
        second_pax = user_factory("RecoverySecondPax")
    first_rating_id = None
    with Session(engine) as session:
        if not same_order:
            second_oid = _done_order(session, second_pax["id"], driver["id"])
        if guest:
            first_order = session.get(InstantOrder, first_oid)
            first_order.for_other = True
            session.add(first_order)
        profile = DriverProfile(user_id=driver["id"])
        if excluding:
            profile.rating = 3.0
            initial = Rating(order_id=first_oid, rater_id=first_pax["id"], ratee_id=driver["id"], stars=3)
            session.add(initial)
            session.flush()
            first_rating_id = initial.id
        session.add(profile)
        session.commit()

    first_calculated = Queue()
    second_connected = Queue()
    release_first = Event()
    real_driver_rating = services.driver_rating
    timeout = 10

    def pause_first_calculation(session, driver_id):
        value = real_driver_rating(session, driver_id)
        if driver_id == driver["id"] and session.info.get("first_rating"):
            first_calculated.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert release_first.wait(2 * timeout), "first aggregate was never released"
        return value

    def submit_rating(pax, order_id, stars, *, first=False):
        # Use one connection per submission so its backend PID stays stable across commits.
        with engine.connect() as connection, Session(connection) as session:
            session.execute(text("SET LOCAL statement_timeout = '20s'"))
            if first:
                session.info["first_rating"] = True
                if guest:
                    order = session.exec(select(InstantOrder).where(InstantOrder.id == order_id).with_for_update()).one()
                    return rating_service.apply_guest_taxi_rating(session, order, stars)
                if scenario == "admin-exclusion":
                    admin_user = session.get(User, admin["id"])
                    result = exclude_rating(first_rating_id, RatingExcludeIn(), user=admin_user, session=session)
                    assert result["excluded"] is True
                    return None
                if scenario == "incident-shield":
                    incident = Incident(
                        order_id=first_oid, reporter_id=first_pax["id"],
                        respondent_id=driver["id"], type="harassment",
                    )
                    safety_logic._exclude_linked_ratings(session, incident)
                    session.commit()
                    return None
            else:
                second_connected.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            rater = session.get(User, pax["id"])
            order = session.get(InstantOrder, order_id)
            return rating_service.apply_rating(
                session, rater, driver["id"], stars=stars, order_id=order_id,
                happened_at=order.done_at, advise=False,
            )

    monkeypatch.setattr(services, "driver_rating", pause_first_calculation)
    expected_aggregate = (4.0, 1) if same_order or excluding else (3.5, 2)
    expected_first = None if excluding else (3 if guest else (3.0, 1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit_rating, first_pax, first_oid, 3, first=True)
        try:
            first_pid = first_calculated.get(timeout=timeout)
            second = pool.submit(submit_rating, second_pax, second_oid, 4)
            second_pid = second_connected.get(timeout=timeout)
            deadline = monotonic() + timeout
            blocked = False
            with engine.connect() as observer:
                # A correct implementation may serialize the second submission. If it
                # doesn't, wait for it to finish before resuming the stale calculation.
                while not second.done():
                    blocked = observer.execute(
                        text("SELECT :first = ANY(pg_blocking_pids(:second))"),
                        {"first": first_pid, "second": second_pid},
                    ).scalar_one()
                    if blocked:
                        break
                    assert monotonic() < deadline, "second rating neither completed nor waited for the first"
                    wait((second,), timeout=0.02)
            if guest:
                assert blocked, "ordinary rating did not wait for the guest profile lock"
        finally:
            release_first.set()
        assert first.result(timeout=timeout) == expected_first
        assert second.result(timeout=timeout) == expected_aggregate

    expected_ratings = [(second_pax, second_oid, 4)]
    if not same_order:
        expected_ratings.insert(0, (None if guest else first_pax, first_oid, 3))
    for pax, order_id, stars in expected_ratings:
        if pax is None or (excluding and order_id == first_oid):
            continue
        receipt = client.get(f"/instant/orders/{order_id}/receipt", headers=pax["auth"])
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["order_id"] == order_id
        assert receipt.json()["my_stars"] == stars
    with Session(engine) as session:
        ratings = session.exec(
            select(Rating).where(Rating.order_id.in_((first_oid, second_oid))).order_by(Rating.order_id)
        ).all()
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        average, count = real_driver_rating(session, driver["id"])
        assert [(row.order_id, row.rater_id, row.ratee_id, row.stars) for row in ratings] == [
            (order_id, pax["id"] if pax is not None else None, driver["id"], stars)
            for pax, order_id, stars in expected_ratings
        ]
        assert [row.id for row in ratings if row.excluded] == ([first_rating_id] if excluding else [])
        assert (average, count) == expected_aggregate
        assert profile.rating == round(average, 1)
        if guest:
            assert not any(row.excluded for row in ratings)
            incident = Incident(
                order_id=first_oid, reporter_id=first_pax["id"],
                respondent_id=driver["id"], type="harassment",
            )
            safety_logic._exclude_linked_ratings(session, incident)
            session.commit()
            assert ratings[0].excluded
            assert not ratings[1].excluded
            assert real_driver_rating(session, driver["id"]) == (4.0, 1)
            assert profile.rating == 4.0

            admin_user = session.get(User, admin["id"])
            exclude_rating(ratings[1].id, RatingExcludeIn(), user=admin_user, session=session)
            assert real_driver_rating(session, driver["id"]) == (0.0, 0)
            assert profile.rating == 5.0



def test_guest_rating_limit_uses_buyer_only_for_counting(user_factory):
    buyer_a = user_factory("First fixture purchaser")
    buyer_b = user_factory("Second fixture purchaser")
    driver = user_factory("Fixture driver", role=UserRole.driver)
    entries = [(buyer_a, stars) for stars in (3, 3, 3, 1)] + [(buyer_b, 4)]
    with Session(engine) as session:
        started = utcnow() - timedelta(minutes=1)
        for index, (buyer, stars) in enumerate(entries):
            oid = _done_order(session, buyer["id"], driver["id"])
            order = session.get(InstantOrder, oid)
            order.for_other = True
            session.add(order)
            session.add(Rating(
                order_id=oid, rater_id=None, ratee_id=driver["id"], stars=stars,
                created_at=started + timedelta(seconds=index),
            ))
        session.commit()
        rows = session.exec(
            select(Rating).where(Rating.ratee_id == driver["id"]).order_by(Rating.created_at)
        ).all()
        assert [(row.rater_id, row.stars) for row in rows] == [(None, stars) for _, stars in entries]
        assert services.user_rating(session, driver["id"]) == (3.25, 4)
        assert services.users_rating_agg(session, {driver["id"]}) == {driver["id"]: (3.25, 4)}
        assert services.driver_rating(session, driver["id"]) == (3.25, 4)

@pytest.mark.parametrize("side", [0, 1])
def test_repeat_and_change_do_not_duplicate_rating(client, user_factory, side):
    pax, driver, oid = _trip(user_factory)
    actor = (pax, driver)[side]
    url = f"/instant/orders/{oid}"
    for stars in (3, 3, 5):
        result = client.post(url + "/rate", headers=actor["auth"], json={"stars": stars})
        assert result.status_code == 200, result.text
        assert result.json()["count"] == 1
        view = client.get(url, headers=actor["auth"]).json()
        assert view["my_stars"] == stars
        assert view["can_rate"] is True
        with Session(engine) as session:
            ratings = session.exec(select(Rating).where(Rating.order_id == oid)).all()
            assert len(ratings) == 1
            assert ratings[0].stars == stars


def test_failed_driver_rating_recalculation_keeps_previous_rating(user_factory, monkeypatch):
    pax, driver, order_id = _trip(user_factory)

    def submit(stars):
        with Session(engine) as session:
            passenger = session.get(User, pax["id"])
            order = session.get(InstantOrder, order_id)
            return rating_service.apply_rating(
                session, passenger, driver["id"], stars=stars, order_id=order_id,
                happened_at=order.done_at, advise=False,
            )

    with Session(engine) as session:
        session.add(DriverProfile(user_id=driver["id"]))
        session.commit()
    assert submit(3) == (3.0, 1)

    def fail_recalculation(session, driver_id):
        raise RuntimeError("driver rating recalculation failed")

    with monkeypatch.context() as patch:
        patch.setattr(services, "driver_rating", fail_recalculation)
        with pytest.raises(RuntimeError, match="driver rating recalculation failed"):
            submit(4)

    with Session(engine) as session:
        saved = session.exec(select(Rating).where(Rating.order_id == order_id)).one()
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        assert (saved.stars, profile.rating) == (3, 3.0)


@pytest.mark.parametrize("side", [0, 1])
def test_expired_window_disables_and_rejects_rating(client, user_factory, side):
    pax, driver, oid = _trip(user_factory, (RATING_WINDOW_DAYS + 1) * 24)
    auth = (pax, driver)[side]["auth"]
    url = f"/instant/orders/{oid}"
    assert client.get(url, headers=auth).json()["can_rate"] is False
    assert client.post(url + "/rate", headers=auth, json={"stars": 4}).status_code == 409


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("hours_ago,allowed", [(1, True), (72, False)])
def test_pause_get_permission_matches_post(client, user_factory, side, hours_ago, allowed):
    pax, driver, oid = _trip(user_factory, hours_ago)
    actor = (pax, driver)[side]
    with Session(engine) as session:
        session.add(SafetyProfile(user_id=actor["id"], strikes=1,
                                  suspended_until=utcnow() + timedelta(days=7)))
        session.commit()
    url = f"/instant/orders/{oid}"
    view = client.get(url, headers=actor["auth"])
    assert view.status_code == 200, view.text
    result = client.post(url + "/rate", headers=actor["auth"], json={"stars": 4})
    assert result.status_code == (200 if allowed else 403), result.text
    assert view.json()["can_rate"] is allowed
