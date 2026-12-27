"""Приоритет в ленте курьера зависит от видимости конкретного заказа."""
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import carphoto, geo, priority
from app.config import settings
from app.db import engine
from app.models import Block, CourierApplication, CourierProfile, ParcelDelivery, SafetyProfile, Settlement
from app.routers import courier, parcels
from app.timeutil import utcnow


@pytest.fixture
def feed(client, user_factory, monkeypatch):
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
    monkeypatch.setattr(courier, "utcnow", lambda: clock[0])
    monkeypatch.setattr(geo, "area_by_name", lambda _session, name: geo.Area(None, name, "Тестовый регион"))

    def points(_session, user_id, _now=None):
        if user_id in (viewer["id"], contender["id"]):
            calls.append(user_id)
        return {"points": 2 if user_id == contender["id"] else 0}

    monkeypatch.setattr(priority, "courier_points", points)
    monkeypatch.setattr(
        priority, "_courier_points_for",
        lambda session, ids, now, _stages: {uid: points(session, uid, now) for uid in ids},
    )
    with Session(engine) as session:
        session.add_all([
            CourierApplication(user_id=viewer["id"], status="approved"),
            CourierApplication(user_id=contender["id"], status="approved"),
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


def _submit_courier_order(client, sender, **cities):
    return client.post("/courier/orders", headers=sender["auth"], json={
        "from_city": "Сибай", "to_city": "Баймак",
        "receiver_name": "Получатель", "receiver_phone": "+79990001234",
        "rules_accepted": True, **cities,
    })


def test_courier_requires_an_exact_district_before_saving(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "courier_enabled", True)
    sender = user_factory("Автор доставки с районом")
    place = f"Село для проверки {sender['id']}"
    with Session(engine) as session:
        session.add(Settlement(name_ru=place, district="Первый р-н", region="РБ",
                               kind="village", lat=54.1, lng=56.1))
        session.commit()

    for field in ("from_city", "to_city"):
        response = _submit_courier_order(client, sender, **{field: f"{place} (Второй р-н)"})
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "settlement_district_unresolved" and detail["field"] == field
        assert detail["ru"] and detail["ba"]

    with Session(engine) as session:
        assert session.exec(select(ParcelDelivery.id).where(ParcelDelivery.sender_id == sender["id"])).first() is None


@pytest.mark.parametrize("literal_name", [False, True], ids=["village-prefix", "literal-parentheses"])
def test_courier_order_preserves_the_district_in_feed_and_push(client, user_factory, monkeypatch, literal_name):
    sender = user_factory("Автор доставки")
    viewer = user_factory("Курьер в районе")
    contender = user_factory("Курьер в другом районе")
    place = f"Тестовка {sender['id']}"
    home, outside = f"Второй р-н {sender['id']}", f"Первый р-н {sender['id']}"
    if literal_name:
        label = f"{place} ({outside})"
        correct_name = label
    else:
        label = f"д. {place} ({home})"
        correct_name = place

    monkeypatch.setattr(settings, "courier_enabled", True)
    monkeypatch.setattr(settings, "courier_priority_min_points", 2)
    monkeypatch.setattr(settings, "courier_feed_delay_sec", 30)
    sent = []
    monkeypatch.setattr(parcels, "push_notification", lambda _s, uid, *_args, **kwargs: sent.append((uid, kwargs["ref_id"])))

    def points(_session, user_id, _now=None):
        return {"points": 2 if user_id == contender["id"] else 0}

    monkeypatch.setattr(priority, "courier_points", points)
    monkeypatch.setattr(priority, "_courier_points_for",
                        lambda session, ids, now, _stages: {uid: points(session, uid, now) for uid in ids})
    with Session(engine) as session:
        session.add_all([
            Settlement(name_ru=correct_name, district=home, region="РБ", kind="village", lat=54.2, lng=56.2),
            Settlement(name_ru=place, district=outside, region="РБ", kind="village", lat=54.1, lng=56.1),
        ])
        for person, district in ((viewer, home), (contender, outside)):
            session.add(CourierApplication(user_id=person["id"], status="approved"))
            session.add(CourierProfile(user_id=person["id"], zone="district", work_district=district, online=True))
        session.commit()

    order_id = None
    try:
        response = _submit_courier_order(client, sender, from_city=label, to_city=label)
        assert response.status_code == 200, response.text
        order_id = response.json()["id"]

        for person, expected in ((viewer, True), (contender, False)):
            feed = client.get("/courier/available", headers=person["auth"], params={"from_city": label})
            assert feed.status_code == 200, feed.text
            assert any(row["id"] == order_id for row in feed.json()) == expected
        assert (viewer["id"], order_id) in sent
        assert (contender["id"], order_id) not in sent
    finally:
        with Session(engine) as session:
            profiles = session.exec(select(CourierProfile).where(
                CourierProfile.user_id.in_([viewer["id"], contender["id"]]),
            )).all()
            for profile in profiles:
                profile.online = False
            if order_id is not None:
                session.get(ParcelDelivery, order_id).status = "canceled"
            session.commit()
