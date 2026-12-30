"""Приоритет в ленте курьера зависит от видимости конкретного заказа."""
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import carphoto, geo, priority, quality, workday
from app.config import settings
from app.db import engine
from app.ledger import driver_balance
from app.models import (
    Block, CourierApplication, CourierProfile, DriverProfile, InstantOrder, InstantOrderStatus,
    LedgerEntry, LedgerKind, ParcelDelivery, Payment, PreTripCheck, SafetyProfile, Settlement, TaxiApplication,
    TaxiApplicationStatus, TaxiWorkDay,
)
from app.routers import courier
from app.timeutil import utcnow


@pytest.fixture
def feed(client, user_factory, monkeypatch, request):
    viewer = user_factory("Курьер смотрит ленту")
    contender = user_factory("Приоритетный курьер")
    sender = user_factory("Отправитель")
    origin = f"Район тестовой ленты {viewer['id']}"
    outside = f"Соседний район {viewer['id']}"
    now = utcnow()
    clock = [now]
    calls = []

    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "courier_priority_min_points", 2)
    monkeypatch.setattr(settings, "courier_feed_delay_sec", 30)
    monkeypatch.setattr(settings, "pretrip_check_required", False)
    monkeypatch.setattr(courier, "utcnow", lambda: clock[0])
    monkeypatch.setattr(geo, "area_by_name", lambda _session, name: geo.Area(None, name, "Тестовый регион"))

    def points(_session, user_id, _now=None):
        if user_id in (viewer["id"], contender["id"]):
            calls.append(user_id)
        return {"points": 2 if user_id == contender["id"] else 0}

    if getattr(request, "param", None) != "real":
        monkeypatch.setattr(priority, "courier_points", points)
        monkeypatch.setattr(
            priority, "_courier_points_for",
            lambda session, ids, now, _stages: {uid: points(session, uid, now) for uid in ids},
        )
    with Session(engine) as session:
        session.add_all([
            CourierApplication(
                user_id=viewer["id"], status="approved",
                reviewed_at=now - timedelta(days=settings.priority_newbie_days + 2),
            ),
            CourierApplication(user_id=contender["id"], status="approved", reviewed_at=now),
            CourierProfile(user_id=viewer["id"], zone="city", online=True),
            CourierProfile(user_id=contender["id"], zone="district", work_district=origin,
                           online=True, paused_until=now),
        ])
        shared = ParcelDelivery(
            sender_id=sender["id"], from_city=origin, to_city=origin,
            delivery_type="courier", created_at=now,
        )
        other = ParcelDelivery(
            sender_id=sender["id"], from_city=origin, to_city=outside,
            delivery_type="buy_bring", created_at=now,
        )
        old = ParcelDelivery(
            sender_id=sender["id"], from_city=origin, to_city=origin,
            delivery_type="courier", created_at=now - timedelta(seconds=30),
        )
        session.add_all([shared, other, old])
        session.commit()
        shared_id, other_id, old_id = shared.id, other.id, old.id

    def fetch(user=viewer, order_ids=(shared_id, other_id, old_id), **params):
        response = client.get("/courier/available", headers=user["auth"], params={"from_city": origin, **params})
        assert response.status_code == 200, response.text
        rows = [row for row in response.json() if row["id"] in order_ids]
        assert all(not row.get("receiver_phone") for row in rows)
        return [row["id"] for row in rows]

    try:
        yield fetch, viewer, contender, sender, clock, calls, shared_id, other_id, old_id
    finally:
        with Session(engine) as session:
            profiles = session.exec(select(CourierProfile).where(
                CourierProfile.user_id.in_([viewer["id"], contender["id"]]),
            )).all()
            for profile in profiles:
                profile.online = False
            for order_id in (shared_id, other_id, old_id):
                session.get(ParcelDelivery, order_id).status = "canceled"
            session.commit()


def test_only_fresh_orders_in_competitors_zone_are_delayed(feed):
    fetch, viewer, contender, _, clock, calls, shared, other, old = feed
    assert fetch() == [old, other]
    assert calls == [viewer["id"], contender["id"]]
    assert fetch(contender) == [old, shared]

    clock[0] += timedelta(seconds=30)
    calls.clear()
    assert fetch() == [old, other, shared]
    assert calls == []


@pytest.mark.parametrize("reason", [
    "accepted_parcel", "in_transit_parcel", "returning_parcel", "active_taxi",
    "pretrip", "expired_document", "severe_review", "unmarked_rest", "marked_rest", "week_rest",
])
def test_competitor_unable_to_accept_does_not_delay_the_order(feed, monkeypatch, reason):
    fetch, _, contender, sender, clock, _, shared, other, old = feed
    courier_id, now = contender["id"], clock[0]
    today = workday.local_day(now)
    day_id = None

    def unexpected_notification(*args, **kwargs):
        pytest.fail("Reading availability must not send a workday notification")

    monkeypatch.setattr(workday, "push_bilingual", unexpected_notification)
    with Session(engine) as session:
        if reason.endswith("_parcel"):
            monkeypatch.setattr(settings, "flood_carrying_parcels_max", 1)
            session.add(ParcelDelivery(
                sender_id=sender["id"], courier_id=courier_id, delivery_type="courier",
                status=reason.removesuffix("_parcel"), accepted_at=now - timedelta(minutes=1),
            ))
        elif reason == "active_taxi":
            session.add(InstantOrder(
                passenger_id=sender["id"], driver_id=courier_id, status=InstantOrderStatus.onboard,
                from_lat=52.59, from_lng=58.31, to_lat=52.72, to_lng=58.66,
            ))
        elif reason == "pretrip":
            monkeypatch.setattr(settings, "pretrip_check_required", True)
        elif reason == "expired_document":
            session.add(TaxiApplication(
                user_id=courier_id, status=TaxiApplicationStatus.approved, inn="123456789012",
                permit_number="Т-1", birth_date=date(1990, 1, 1), license_since_year=2010,
                osago_until=today - timedelta(days=1),
            ))
        elif reason == "severe_review":
            session.add(DriverProfile(
                user_id=courier_id, taxi_pause_reason=quality.PAUSE_REASON_REVIEW,
                taxi_paused_until=now + timedelta(hours=1),
            ))
        elif reason == "week_rest":
            for offset in range(1, 7):
                session.add(TaxiWorkDay(
                    driver_id=courier_id, day=today - timedelta(days=offset),
                    seconds_online=workday.shift_limit_sec(),
                ))
            monkeypatch.setattr(settings, "taxi_week_limit_hours", 8)
        else:
            day = TaxiWorkDay(
                driver_id=courier_id, day=today, seconds_online=workday.shift_limit_sec(),
                limit_reached_at=now if reason == "marked_rest" else None,
            )
            session.add(day)
            session.flush()
            day_id = day.id
        session.commit()

    assert fetch() == [old, other, shared]
    assert fetch() == [old, other, shared]
    if reason == "unmarked_rest":
        with Session(engine) as session:
            assert session.get(TaxiWorkDay, day_id).limit_reached_at is None


@pytest.mark.parametrize(("policy", "delayed"), [
    ("payable", True), ("at_threshold", False), ("fifo", False),
    ("exact_snapshot", False), ("legacy_snapshot", False), ("damaged_snapshot", False),
])
def test_competitor_wallet_is_projected_without_ledger_changes(feed, monkeypatch, policy, delayed):
    fetch, _, contender, sender, clock, _, shared, other, old = feed
    now = clock[0]
    courier_id = contender["id"]
    monkeypatch.setattr(settings, "courier_debt_block_threshold_kop", 1500)
    if policy == "at_threshold":
        amounts, balance = (300, 1500), 300
    elif policy == "fifo":
        amounts, balance = (1200, 600), 600
    else:
        amounts, balance = (600, 1200), 600
    with Session(engine) as session:
        delivered = [
            ParcelDelivery(
                sender_id=sender["id"], courier_id=courier_id, delivery_type="courier",
                status="delivered", commission_kop=amount, commission_paid=False,
                delivered_at=now - timedelta(days=2 - index),
            )
            for index, amount in enumerate(amounts)
        ]
        session.add_all(delivered)
        session.add(LedgerEntry(driver_id=courier_id, kind=LedgerKind.adj, amount_kop=balance))
        session.flush()
        delivered_ids = [parcel.id for parcel in delivered]
        pending_id = None
        if policy.endswith("_snapshot"):
            tier = {
                "exact_snapshot": courier._courier_snapshot_tier((delivered_ids[0],)),
                "legacy_snapshot": "courier",
                "damaged_snapshot": "courier_snapshot_ids:v1:",
            }[policy]
            pending = Payment(
                user_id=courier_id, purpose="courier_commission", status="pending", tier=tier,
                created_at=now - timedelta(days=1, hours=12), amount_kop=600,
            )
            session.add(pending)
            session.flush()
            pending_id = pending.id
        session.commit()

    expected = [old, other] if delayed else [old, other, shared]
    assert fetch() == expected
    assert fetch() == expected
    with Session(engine) as session:
        assert driver_balance(session, courier_id) == balance
        assert all(not session.get(ParcelDelivery, parcel_id).commission_paid for parcel_id in delivered_ids)
        entries = session.exec(select(LedgerEntry).where(LedgerEntry.driver_id == courier_id)).all()
        assert [(entry.kind, entry.amount_kop) for entry in entries] == [(LedgerKind.adj, balance)]
        if pending_id is not None:
            assert session.get(Payment, pending_id).status == "pending"


@pytest.mark.parametrize("rested", [False, True])
def test_competitor_rest_counts_unfinished_shift_across_midnight(feed, monkeypatch, rested):
    fetch, _, contender, _, clock, _, shared, other, old = feed
    today = workday.local_day(clock[0])
    midnight = datetime.combine(today, time()) - timedelta(hours=settings.local_tz_offset_hours)
    clock[0] = midnight + timedelta(hours=2)
    monkeypatch.setattr(settings, "rest_hours", 8)
    monkeypatch.setattr(settings, "taxi_week_limit_hours", 40)
    with Session(engine) as session:
        for parcel_id in (shared, other, old):
            age = timedelta(seconds=30 if parcel_id == old else 0)
            session.get(ParcelDelivery, parcel_id).created_at = clock[0] - age
        for day, stamp in (
            (today, clock[0]),
            (today - timedelta(days=1), midnight - timedelta(hours=7 if rested else 1)),
        ):
            session.add(TaxiWorkDay(
                driver_id=contender["id"], day=day, last_heartbeat_at=stamp,
                seconds_online=workday.shift_limit_sec() // 2,
            ))
        profile = session.exec(select(CourierProfile).where(CourierProfile.user_id == contender["id"])).one()
        profile.paused_until = None
        session.commit()

    assert fetch() == ([old, other] if rested else [old, other, shared])


@pytest.mark.parametrize("feed", ["real"], indirect=True)
@pytest.mark.parametrize("indebted", [False, True])
def test_full_availability_query_count_is_stable_with_ten_ranked_rivals(
    feed, user_factory, monkeypatch, record_property, indebted,
):
    fetch, viewer, contender, sender, clock, _, shared, other, old = feed
    now = clock[0]
    today = workday.local_day(now)
    origin = f"Район тестовой ленты {viewer['id']}"
    monkeypatch.setattr(settings, "priority_newbie_points", 2)
    monkeypatch.setattr(settings, "pretrip_check_required", True)
    monkeypatch.setattr(settings, "courier_debt_block_threshold_kop", 1500)

    def seed_work_conditions(session, courier_id):
        session.add(PreTripCheck(
            driver_id=courier_id, day=today, created_at=now,
            health_ok=True, car_ok=True, no_alcohol=True,
        ))
        if indebted:
            session.add(ParcelDelivery(
                sender_id=sender["id"], courier_id=courier_id, delivery_type="courier",
                status="delivered", delivered_at=now - timedelta(days=1),
                commission_paid=False, commission_kop=1500,
            ))

    def count_selects():
        selects = []

        def note_select(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                selects.append(statement)

        event.listen(engine, "before_cursor_execute", note_select)
        try:
            assert fetch() == ([old, other, shared] if indebted else [old, other])
        finally:
            event.remove(engine, "before_cursor_execute", note_select)
        return len(selects)

    with Session(engine) as session:
        seed_work_conditions(session, contender["id"])
        session.commit()
    single = count_selects()

    others = [user_factory(f"Курьер {viewer['id']} {index}")["id"] for index in range(9)]
    with Session(engine) as session:
        for courier_id in others:
            session.add(CourierApplication(user_id=courier_id, status="approved", reviewed_at=now))
            session.add(CourierProfile(
                user_id=courier_id, zone="district", work_district=origin, online=True,
            ))
            seed_work_conditions(session, courier_id)
        session.commit()
    try:
        ten = count_selects()
        record_property("one_competitor_selects", single)
        record_property("ten_competitors_selects", ten)
        assert 0 < single == ten
    finally:
        with Session(engine) as session:
            for profile in session.exec(select(CourierProfile).where(CourierProfile.user_id.in_(others))):
                profile.online = False
            session.commit()


def test_no_competitor_score_when_only_other_zone_is_shown(feed):
    fetch, viewer, _, _, _, calls, _, other, _ = feed
    assert fetch(to_city=f"Соседний район {viewer['id']}") == [other]
    assert calls == [viewer["id"]]


def test_priority_requires_card_to_fit_in_competitors_feed_window(feed, monkeypatch):
    fetch, viewer, contender, _, clock, calls, shared, other, old = feed
    monkeypatch.setattr(courier, "FEED_MAX", 1)
    with Session(engine) as session:
        session.get(ParcelDelivery, other).status = "canceled"
        session.get(ParcelDelivery, old).status = "canceled"
        newer = ParcelDelivery(
            sender_id=viewer["id"], from_city=f"Район тестовой ленты {viewer['id']}",
            to_city=f"Район тестовой ленты {viewer['id']}",
            delivery_type="courier", created_at=clock[0],
        )
        session.add(newer)
        session.commit()
        newer_id = newer.id

    try:
        assert fetch() == [shared]
        assert calls == [viewer["id"]]
        assert fetch(contender, order_ids=(shared, newer_id)) == [newer_id]
    finally:
        with Session(engine) as session:
            session.get(ParcelDelivery, newer_id).status = "canceled"
            session.commit()


def test_competitor_directions_are_loaded_in_a_single_query(feed, user_factory):
    fetch, viewer, contender, _, _, _, _, other, old = feed
    another = user_factory("Ещё один курьер с направлением")
    origin = f"Район тестовой ленты {viewer['id']}"
    with Session(engine) as session:
        targets = [
            Settlement(name_ru=f"Направление {viewer['id']}-{index}", district=origin, kind="village")
            for index in range(2)
        ]
        session.add_all(targets)
        session.flush()
        target_ids = tuple(target.id for target in targets)
        contender_profile = session.exec(select(CourierProfile).where(
            CourierProfile.user_id == contender["id"],
        )).one()
        contender_profile.work_direction_id = target_ids[0]
        contender_profile.work_intercity = True
        session.add(CourierApplication(user_id=another["id"], status="approved"))
        session.add(CourierProfile(
            user_id=another["id"], zone="district", work_district=origin, online=True,
            work_direction_id=target_ids[1], work_intercity=True,
        ))
        session.commit()

    direction_queries = []

    def record_direction(_conn, _cursor, statement, parameters, _context, _many):
        if "from settlement where settlement.id in (" in " ".join(statement.lower().split()):
            direction_queries.append(parameters)

    event.listen(engine, "before_cursor_execute", record_direction)
    try:
        assert fetch() == [old, other]
        assert len(direction_queries) == 1
        bound = direction_queries[0]
        assert set(bound.values() if isinstance(bound, dict) else bound) == set(target_ids)
    finally:
        event.remove(engine, "before_cursor_execute", record_direction)
        with Session(engine) as session:
            other_profile = session.exec(select(CourierProfile).where(
                CourierProfile.user_id == another["id"],
            )).one()
            other_profile.online = False
            session.commit()


@pytest.mark.parametrize("reason", [
    "offline", "application", "paused", "account", "photo",
    "sender_blocks", "courier_blocks", "sender_is_courier",
])
def test_competitor_who_cannot_see_the_order_does_not_delay_it(feed, reason, monkeypatch):
    fetch, viewer, contender, sender, clock, calls, shared, other, old = feed
    courier_id = contender["id"]
    with Session(engine) as session:
        profile = session.exec(select(CourierProfile).where(CourierProfile.user_id == courier_id)).one()
        if reason == "offline":
            profile.online = False
        elif reason == "application":
            session.add(CourierApplication(user_id=courier_id, status="pending"))
        elif reason == "paused":
            profile.paused_until = clock[0] + timedelta(days=1)
        elif reason == "account":
            session.add(SafetyProfile(user_id=courier_id, suspended_until=clock[0] + timedelta(days=1)))
        elif reason == "sender_blocks":
            session.add(Block(user_id=sender["id"], blocked_user_id=courier_id))
        elif reason == "courier_blocks":
            session.add(Block(user_id=courier_id, blocked_user_id=sender["id"]))
        elif reason == "sender_is_courier":
            session.get(ParcelDelivery, shared).sender_id = courier_id
        session.commit()
    if reason == "photo":
        monkeypatch.setattr(carphoto, "stages_for", lambda *_: {courier_id: "blocked"})

    assert fetch() == [old, other, shared]
    assert calls == [viewer["id"]]
