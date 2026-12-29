"""Server-side ceilings and renewed consent for v2 taxi orders."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app import instant_service as isv, pricing, promo_ride, quality, taxi_worker
from app.config import settings
from app.db import engine
from app.models import InstantOrder, InstantOrderStatus as S, TaxiOrderAttempt, UserRole
from app.timeutil import utcnow
from test_destination_api import _body as _destination_body
from test_destination_api import _make_order as _make_destination_order
from test_instant import _create_order, _driver_online, _heartbeat, _order_body, fake_redis  # noqa: F401
from test_instant_scheduled import scheduled_market  # noqa: F401
from test_pickup_fee import ORIG, _driver_at, _north_of
from test_promo_taxi import _pax_with_discount, _redemption

NOW = "/instant/orders/attempt/v2"
SCHEDULE = "/instant/scheduled/v2"


@pytest.fixture
def user_factory(user_factory):
    # База общая для сессии. Не оставляем синтетический спрос и заказы воркеру.
    owners = []

    def create(*args, **kwargs):
        user = user_factory(*args, **kwargs)
        owners.append(user["id"])
        return user

    yield create
    with Session(engine) as session:
        for order in session.exec(select(InstantOrder).where(InstantOrder.passenger_id.in_(owners))):
            order.wait_until = None
            order.status = S.cancelled
        session.commit()


def _error(response, code):
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == code


def _passenger_order(client, passenger, path):
    response = client.get(path, headers=passenger["auth"])
    assert response.status_code == 200, response.text
    return response.json()


def _consent(client, passenger, path, proposal, **changes):
    data = {"proposal_id": proposal["id"], "max_price_kop": proposal["total_kop"]}
    return client.post(path + "/price-consent", headers=passenger["auth"], json={**data, **changes})


@pytest.mark.usefixtures("fake_redis")
def test_pg_scheduled_price_consent_waits_before_locking_order(client, user_factory, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL transaction locks")

    passenger = user_factory("PriceConsentCancelRace")
    passenger_id = passenger["id"]
    proposal = {"id": str(uuid4()), "reason": "scheduled", "previous_kop": 50000, "total_kop": 60000}
    with Session(engine) as session:
        order = InstantOrder(
            passenger_id=passenger_id, status=S.scheduled, price_estimate=500,
            from_lat=ORIG[0], from_lng=ORIG[1], to_lat=ORIG[0] + 0.1, to_lng=ORIG[1] + 0.1,
            scheduled_at=utcnow() + timedelta(hours=1), fare_consent=json.dumps(proposal),
        )
        session.add(order)
        session.commit()
        order_id = order.id

    monkeypatch.setattr(quality, "passenger_pause_until", lambda *_: utcnow() + timedelta(hours=1))
    monkeypatch.setattr(isv, "_notify_cancel", lambda *_: None)
    approval_pid = Queue()
    original_lock = promo_ride.lock_for_order_change

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as cancellation:
        original_lock(cancellation, passenger_id)

        def identify_approval(session, user_id):
            if session is not cancellation:
                approval_pid.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return original_lock(session, user_id)

        monkeypatch.setattr(promo_ride, "lock_for_order_change", identify_approval)
        approval = executor.submit(_consent, client, passenger, f"/instant/orders/{order_id}", proposal)
        try:
            pid = approval_pid.get(timeout=5)
            with Session(engine) as observer:
                deadline = time.monotonic() + 5
                while not observer.execute(
                    text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid}
                ).scalar_one():
                    assert not approval.done() and time.monotonic() < deadline
                    time.sleep(0.02)
            cancellation.execute(text("SET LOCAL lock_timeout = '2s'"))
            cancelled = isv.cancel_order(cancellation, order_id, isv.Actor.passenger, passenger_id)
            assert cancelled.status == S.cancelled
        finally:
            cancellation.rollback()
        _error(approval.result(timeout=8), "price_changed")


@pytest.mark.usefixtures("scheduled_market")
@pytest.mark.parametrize("close_by", ["cancel", "timeout"])
def test_pg_priced_replacement_waits_for_promo_before_locking_old_queue(
        client, user_factory, monkeypatch, close_by):
    if engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL transaction locks")

    admin = user_factory("PromoQueueAdmin", role=UserRole.admin)
    passenger = _pax_with_discount(client, user_factory, admin, f"QUEUE{uuid4().hex[:12].upper()}")
    passenger_id = passenger["id"]
    queued = _create_order(client, passenger)
    order_id = queued["id"]
    response = client.post(f"/instant/orders/{order_id}/wait", headers=passenger["auth"])
    assert response.status_code == 200 and response.json()["wait_until"]
    assert _redemption(passenger_id).used_order_id == order_id
    if close_by == "timeout":
        with Session(engine) as session:
            order = session.get(InstantOrder, order_id)
            order.wait_until = utcnow() - timedelta(seconds=1)
            session.add(order)
            session.commit()

    monkeypatch.setattr(isv, "_notify_cancel", lambda *_: None)
    monkeypatch.setattr(taxi_worker, "push_notification", lambda *_a, **_kw: None)
    submitted = Queue()
    original_lock = promo_ride.lock_for_order_change

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as closer:
        original_lock(closer, passenger_id)
        closer_pid = closer.execute(text("SELECT pg_backend_pid()")).scalar_one()

        def identify_replacement(session, user_id):
            if session is not closer and user_id == passenger_id and submitted.empty():
                submitted.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return original_lock(session, user_id)

        monkeypatch.setattr(promo_ride, "lock_for_order_change", identify_replacement)
        body = _order_body(request_key=str(uuid4()), max_price_kop=10_000_000)
        creation = executor.submit(client.post, NOW, headers=passenger["auth"], json=body)
        try:
            pid = submitted.get(timeout=5)
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
                deadline = time.monotonic() + 5
                while closer_pid not in observer.execute(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": pid},
                ).scalar_one():
                    assert not creation.done() and time.monotonic() < deadline
                    time.sleep(0.02)

            locked = closer.exec(select(InstantOrder.id).where(InstantOrder.id == order_id)
                                 .with_for_update(nowait=True)).one()
            assert locked == order_id
            if close_by == "cancel":
                assert isv.cancel_order(closer, order_id, isv.Actor.passenger, passenger_id).status == S.cancelled
            else:
                assert taxi_worker.finish_expired_waits(closer).count(order_id) == 1
        finally:
            closer.rollback()
        created = creation.result(timeout=8)

    assert created.status_code == 200, created.text
    new_id = created.json()["id"]
    assert new_id != order_id
    with Session(engine) as session:
        old, new = session.get(InstantOrder, order_id), session.get(InstantOrder, new_id)
        assert old.wait_until is None and old.promo_discount_kop == 0
        assert old.status == (S.cancelled if close_by == "cancel" else S.expired)
        assert new.promo_discount_kop > 0
    assert _redemption(passenger_id).used_order_id == new_id


@pytest.mark.parametrize("path", [NOW, SCHEDULE])
def test_v2_rejected_ceiling_preserves_wait_queue_and_creates_nothing(
    client, user_factory, scheduled_market, path,
):
    passenger = user_factory("CeilingOwner")
    queued = _create_order(client, passenger)
    wait = client.post(f"/instant/orders/{queued['id']}/wait", headers=passenger["auth"])
    assert wait.status_code == 200 and wait.json()["wait_until"]
    key = str(uuid4())
    extra = ({"request_key": key} if path == NOW else
             {"scheduled_at": (utcnow() + timedelta(hours=1)).isoformat()})
    body = _order_body(**extra)
    assert client.post(path, headers=passenger["auth"], json=body).status_code == 422
    _error(client.post(path, headers=passenger["auth"], json={**body, "max_price_kop": 1}),
           "price_changed")
    with Session(engine) as session:
        rows = session.exec(select(InstantOrder).where(InstantOrder.passenger_id == passenger["id"])).all()
        assert [row.id for row in rows] == [queued["id"]]
        assert rows[0].wait_until is not None
        assert session.get(TaxiOrderAttempt, (passenger["id"], key)) is None


def test_successful_v2_attempt_replays_before_repricing(client, user_factory, scheduled_market, monkeypatch):
    passenger = user_factory("ReplayOwner")
    body = _order_body(request_key=str(uuid4()))
    estimate = client.post("/instant/estimate", headers=passenger["auth"], json=body)
    assert estimate.status_code == 200, estimate.text
    body["max_price_kop"] = estimate.json()["price"] * 100
    first = client.post(NOW, headers=passenger["auth"], json=body)
    assert first.status_code == 200, first.text
    monkeypatch.setattr(isv, "estimate", lambda *a, **kw: pytest.fail("committed attempt repriced"))
    replay = client.post(NOW, headers=passenger["auth"], json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first.json()["id"]


@pytest.mark.parametrize("endpoint", [SCHEDULE, "/instant/schedule"])
def test_scheduled_price_change_preserves_lower_price_and_legacy_behavior(
    client, user_factory, scheduled_market, endpoint,
):
    passenger = user_factory("ScheduledCompatibility")
    guarded = endpoint == SCHEDULE
    scheduled_market["demand"] = 1.3 if guarded else 1.0
    body = _order_body(scheduled_at=(utcnow() + timedelta(hours=1)).isoformat())
    if guarded:
        estimate = client.post("/instant/estimate", headers=passenger["auth"], json=body)
        assert estimate.status_code == 200, estimate.text
        body["max_price_kop"] = estimate.json()["price"] * 100
    response = client.post(endpoint, headers=passenger["auth"], json=body)
    assert response.status_code == 200, response.text
    scheduled = response.json()
    scheduled_market["demand"] = 1.0 if guarded else 1.3
    response = client.post(f"/instant/scheduled/{scheduled['id']}/activate", headers=passenger["auth"])
    assert response.status_code == 200, response.text
    activated = response.json()
    assert activated["status"] != "scheduled" and activated.get("price_consent") is None
    if guarded:
        assert activated["price_estimate"] < scheduled["price_estimate"]
    else:
        assert activated["price_estimate"] > scheduled["price_estimate"]


def test_scheduled_increase_stays_scheduled_until_current_price_is_confirmed(
    client, user_factory, scheduled_market,
):
    passenger = user_factory("ScheduledOwner")
    stranger = user_factory("ScheduledStranger")
    body = _order_body(scheduled_at=(utcnow() + timedelta(hours=1)).isoformat())
    estimate = client.post("/instant/estimate", headers=passenger["auth"], json=body)
    assert estimate.status_code == 200, estimate.text
    ceiling = estimate.json()["price"] * 100
    created = client.post(SCHEDULE, headers=passenger["auth"], json={**body, "max_price_kop": ceiling})
    assert created.status_code == 200, created.text
    order = created.json()
    retry = client.post(SCHEDULE, headers=passenger["auth"], json={**body, "max_price_kop": ceiling})
    assert retry.status_code == 200 and retry.json()["id"] == order["id"]
    path = f"/instant/orders/{order['id']}"
    scheduled_market["demand"] = 1.3
    client.post(f"/instant/scheduled/{order['id']}/activate", headers=passenger["auth"])
    held = _passenger_order(client, passenger, path)
    assert held["status"] == "scheduled"
    assert held["price_estimate"] == order["price_estimate"]
    assert scheduled_market["matches"] == []
    proposal = held["price_consent"]
    assert proposal["id"] and proposal["reason"] == "scheduled"
    assert proposal["previous_kop"] == ceiling < proposal["total_kop"]
    assert _consent(client, stranger, path, proposal).status_code in (403, 404)
    assert _consent(client, passenger, path, proposal, max_price_kop=proposal["total_kop"] + 1).status_code == 409
    scheduled_market["routes"][(ORIG, (body["to_lat"], body["to_lng"]))] = (65.0, 52.0)
    _consent(client, passenger, path, proposal)
    repriced = _passenger_order(client, passenger, path)
    assert repriced["status"] == "scheduled"
    fresh = repriced["price_consent"]
    assert fresh["id"] != proposal["id"] and fresh["total_kop"] > proposal["total_kop"]
    assert _consent(client, passenger, path, proposal).status_code == 409
    approved = _consent(client, passenger, path, fresh)
    assert approved.status_code == 200, approved.text
    activated = _passenger_order(client, passenger, path)
    assert activated["status"] != "scheduled" and activated.get("price_consent") is None
    assert activated["price_estimate"] * 100 == fresh["total_kop"]
    assert scheduled_market["matches"] == [order["id"]]


@pytest.mark.parametrize("replace_driver", [False, True], ids=["same-offer", "new-offer"])
def test_pickup_increase_needs_passenger_consent_before_driver_can_accept(
    client, user_factory, fake_redis, monkeypatch, replace_driver,
):
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(35.0, 30.0))
    monkeypatch.setattr(pricing, "weather_metrics", lambda *_: pricing.WeatherMetrics())
    monkeypatch.setattr(isv, "winter_road_kind", lambda *_: "")
    passenger = user_factory("PickupOwner")
    body = _order_body(request_key=str(uuid4()))
    estimate = client.post("/instant/estimate", headers=passenger["auth"], json=body)
    assert estimate.status_code == 200, estimate.text
    body["max_price_kop"] = estimate.json()["price"] * 100
    response = client.post(NOW, headers=passenger["auth"], json=body)
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting["status"] == "expired" and waiting["pickup_pending"]
    path = f"/instant/orders/{waiting['id']}"
    assert client.post(path + "/wait", headers=passenger["auth"]).status_code == 200
    driver = _driver_at(client, user_factory, _north_of(ORIG, 9.0), "PickupDriver")
    with Session(engine) as session:
        order = session.get(InstantOrder, waiting["id"])
        order.searching_at = utcnow() - timedelta(minutes=settings.order_retry_every_min + 1)
        session.commit()
        assert order.id in taxi_worker.retry_waiting_orders(session)

    _error(client.post(path + "/accept", headers=driver["auth"]), "price_consent_required")
    held = _passenger_order(client, passenger, path)
    assert held["status"] == "offered" and held["price_estimate"] == waiting["price_estimate"]
    proposal = held["price_consent"]
    assert proposal["id"] and proposal["reason"] == "pickup"
    assert proposal["previous_kop"] == body["max_price_kop"] < proposal["total_kop"]
    offer = client.get("/instant/driver/offer", headers=driver["auth"])
    assert offer.status_code == 200, offer.text
    assert offer.json()["offer"]["price_consent_waiting"] is True
    assert proposal["id"] not in offer.text

    approved = _consent(client, passenger, path, proposal)
    assert approved.status_code == 200, approved.text
    assert _passenger_order(client, passenger, path)["status"] == "offered"
    if replace_driver:
        successor = _driver_at(client, user_factory, _north_of(ORIG, 9.0), "NextPickupDriver")
        decline = client.post(path + "/decline", headers=driver["auth"])
        assert decline.status_code == 200, decline.text
        driver = successor
        _error(client.post(path + "/accept", headers=driver["auth"]), "price_consent_required")
        updated = _passenger_order(client, passenger, path)
        assert updated["status"] == "offered"
        fresh = updated["price_consent"]
        assert fresh["id"] != proposal["id"]
        assert fresh["total_kop"] == proposal["total_kop"]
        assert _consent(client, passenger, path, proposal).status_code == 409
        assert _consent(client, passenger, path, fresh).status_code == 200
        proposal = fresh

    accepted = client.post(path + "/accept", headers=driver["auth"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    assert accepted.json()["price_estimate"] * 100 == proposal["total_kop"]


@pytest.mark.parametrize("route_part", ["destination", "waypoints"])
@pytest.mark.parametrize("ride_rub", [100, 250], ids=["decrease", "increase"])
def test_route_edit_preview_and_price_ceiling(client, user_factory, fake_redis, monkeypatch, route_part, ride_rub):
    passenger = user_factory("RouteOwner")
    driver = user_factory("RouteDriver", role=UserRole.driver)
    pickup_kop, option_kop, weather_kop, discount_kop = 2_000, 1_500, 1_000, 500
    oid = _make_destination_order(
        passenger["id"], driver["id"], fare_consent="{}",
        pickup_fee_kop=pickup_kop, options_fee_kop=option_kop,
        weather_fee_kop=weather_kop, promo_discount_kop=discount_kop,
    )
    monkeypatch.setattr(isv, "_tariff_price", lambda *_: ride_rub)
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(4.0, 5.0))
    path = f"/instant/orders/{oid}"
    route_fields = ("to_lat", "to_lng", "stops", "price_estimate", "pending_destination")
    before = _passenger_order(client, passenger, path)
    endpoint = f"{path}/{route_part}"
    if route_part == "destination":
        payload = _destination_body()
        preview = client.post(endpoint, headers=passenger["auth"], json={**payload, "preview": True})
    else:
        payload = {"waypoints": [{"lat": 54.74, "lng": 55.96, "text": "Аптека"}]}
        preview = client.post(endpoint + "/preview", headers=passenger["auth"], json=payload)
    assert preview.status_code == 200, preview.text
    total = ride_rub * 100 + pickup_kop + option_kop + weather_kop - discount_kop
    assert preview.json()["total_kop"] == total
    after_preview = _passenger_order(client, passenger, path)
    assert [after_preview.get(k) for k in route_fields] == [before.get(k) for k in route_fields]

    _error(client.post(endpoint, headers=passenger["auth"], json={**payload, "max_price_kop": total - 1}),
           "price_changed")
    if ride_rub == 250:
        _error(client.post(endpoint, headers=passenger["auth"], json=payload), "price_changed")
        payload["max_price_kop"] = total
    after_denial = _passenger_order(client, passenger, path)
    assert [after_denial.get(k) for k in route_fields] == [before.get(k) for k in route_fields]
    approved = client.post(endpoint, headers=passenger["auth"], json=payload)
    assert approved.status_code == 200 and approved.json()["applied"], approved.text
    order = approved.json()["order"]
    assert order["passenger_price_kop"] == total
    if route_part == "destination":
        assert order["to_lat"] == pytest.approx(payload["to_lat"])
    else:
        assert order["stops"] == [{**payload["waypoints"][0], "done": False}]


def test_driver_cannot_accept_repriced_destination_above_passenger_ceiling(
    client, user_factory, fake_redis, monkeypatch,
):
    passenger = user_factory("DestinationOwner")
    driver = user_factory("DestinationDriver", role=UserRole.driver)
    oid = _make_destination_order(passenger["id"], driver["id"], fare_consent="{}")
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(200.0, 120.0))
    monkeypatch.setattr(isv, "_tariff_price", lambda *_: 500)
    path = f"/instant/orders/{oid}"
    body = {"to_lat": 52.716, "to_lng": 58.663, "to_text": "Сибай"}
    response = client.post(path + "/destination", headers=passenger["auth"],
                           json={**body, "max_price_kop": 500 * 100})
    assert response.status_code == 200 and response.json()["waiting_driver"], response.text
    pending = _passenger_order(client, passenger, path)
    monkeypatch.setattr(isv, "_tariff_price", lambda *_: 600)
    version = pending["pending_destination"]["asked_at"]
    stale = client.post(path + "/destination/accept", headers=driver["auth"], json={"asked_at": "old"})
    assert stale.status_code == 409
    declined = client.post(path + "/destination/accept", headers=driver["auth"], json={"asked_at": version})
    _error(declined, "price_changed")
    assert declined.status_code == 409, declined.text
    after = _passenger_order(client, passenger, path)
    for field in ("to_lat", "to_lng", "price_estimate", "pending_destination"):
        assert after[field] == pending[field]


def test_v2_scheduled_order_cannot_take_discount_from_live_wait_queue(client, user_factory, scheduled_market):
    admin = user_factory("PromoAdmin", role=UserRole.admin)
    passenger = _pax_with_discount(client, user_factory, admin, "TAXIWAITV2", rub=50)
    body = _order_body(request_key=str(uuid4()))
    estimate = client.post("/instant/estimate", headers=passenger["auth"], json=body).json()
    body["max_price_kop"] = estimate["price_with_discount"] * 100
    response = client.post(NOW, headers=passenger["auth"], json=body)
    assert response.status_code == 200, response.text
    original = response.json()
    assert original["status"] == "expired" and original["promo_discount_kop"] == 50 * 100
    path = f"/instant/orders/{original['id']}"
    response = client.post(path + "/wait", headers=passenger["auth"])
    assert response.status_code == 200 and response.json()["wait_until"], response.text

    body = _order_body(scheduled_at=(utcnow() + timedelta(hours=1)).isoformat())
    estimate = client.post("/instant/estimate", headers=passenger["auth"], json=body).json()
    body["max_price_kop"] = estimate["price"] * 100
    response = client.post(SCHEDULE, headers=passenger["auth"], json=body)
    assert response.status_code == 200, response.text
    assert response.json()["promo_discount_kop"] == 0
    queued = _passenger_order(client, passenger, path)
    assert queued["wait_until"] and queued["promo_discount_kop"] == original["promo_discount_kop"]
    assert _redemption(passenger["id"]).used_order_id == original["id"]


@pytest.mark.parametrize("route_part", ["destination", "waypoints"])
def test_reoffer_reads_changed_route_from_database(client, user_factory, fake_redis, monkeypatch, route_part):
    monkeypatch.setattr(pricing, "route_metrics", lambda *_: pricing.RouteMetrics(7.0, 10.0))
    passenger = user_factory("ChangingOfferedRoute")
    driver = _driver_online(client, user_factory, "OriginalOfferDriver")
    _heartbeat(client, driver, ORIG)
    response = client.post(NOW, headers=passenger["auth"],
                           json=_order_body(max_price_kop=100_000, request_key=str(uuid4())))
    assert response.status_code == 200 and response.json()["status"] == "offered", response.text
    order = response.json()
    path = f"/instant/orders/{order['id']}/{route_part}"
    point = {"lat": 52.65, "lng": 58.44, "text": "Аптека"}
    body = ({"to_lat": point["lat"], "to_lng": point["lng"], "to_text": point["text"]}
            if route_part == "destination" else {"waypoints": [point]})
    observed = []

    def record_offer(_session, offered, *_args, **_kwargs):
        with Session(engine) as session:
            stored = session.get(InstantOrder, offered.id)
            observed.append((stored.to_lat, stored.to_lng, isv.parse_waypoints(stored.waypoints_json)))
        return offered

    monkeypatch.setattr(isv, "try_offer_next", record_offer)
    response = client.post(path, headers=passenger["auth"], json={**body, "max_price_kop": 100_000})
    assert response.status_code == 200 and response.json()["applied"], response.text
    expected = ((point["lat"], point["lng"], []) if route_part == "destination"
                else (order["to_lat"], order["to_lng"], [{**point, "done": False}]))
    assert observed == [expected]


@pytest.mark.parametrize("round_trip", [False, True])
def test_reviewed_scheduled_batch_yields_to_unreviewed_order(user_factory, round_trip):
    passenger = user_factory("ScheduledRotation")
    due = utcnow() - timedelta(minutes=10)

    def scheduled_at(when, **kwargs):
        return InstantOrder(
            passenger_id=passenger["id"], status=S.scheduled, scheduled_at=when,
            from_lat=52.591, from_lng=58.317, to_lat=52.716, to_lng=58.664,
            price_estimate=300, fare_consent="{}", round_trip=round_trip, **kwargs,
        )

    with Session(engine) as session:
        session.add_all([
            scheduled_at(due, fare_reviewed_at=due + timedelta(minutes=2)) for _ in range(200)
        ])
        newer = scheduled_at(due + timedelta(minutes=1), search_round=int(round_trip))
        session.add(newer)
        session.flush()  # dry_run видит строки, после выхода фикстура откатывается
        selected = taxi_worker.activate_due_scheduled(session, dry_run=True)
        assert len(selected) == 200 and selected[0] == newer.id


@pytest.mark.parametrize("path", [NOW, SCHEDULE])
def test_v2_limit_is_net_of_promo_and_consumption_is_atomic(client, user_factory, fake_redis, monkeypatch, path):
    from app import promo_ride
    from test_promo_taxi import _order_body as promo_body

    admin = user_factory("ConsentAdmin", role=UserRole.admin)
    code = "NETNOW" if path == NOW else "NETSCHED"
    pax = _pax_with_discount(client, user_factory, admin, code, rub=100)
    body = promo_body()
    if path == SCHEDULE:
        body["scheduled_at"] = (utcnow() + timedelta(hours=1)).isoformat()
    estimate = client.post("/instant/estimate", headers=pax["auth"], json=body).json()
    assert estimate["promo_discount_kop"] == 10000
    limit = estimate["price_with_discount"] * 100
    if path == NOW:
        body["request_key"] = str(uuid4())
    body["max_price_kop"] = limit
    # Скидка исчезла после preview. Никакого заказа по полной цене и зависшего ключа.
    with monkeypatch.context() as ctx:
        ctx.setattr(promo_ride, "consume", lambda *a, **kw: 0)
        _error(client.post(path, headers=pax["auth"], json=body), "price_changed")
    with Session(engine) as session:
        assert session.exec(select(InstantOrder).where(InstantOrder.passenger_id == pax["id"])).first() is None
    created = client.post(path, headers=pax["auth"], json=body)
    assert created.status_code == 200, created.text
    assert created.json()["passenger_price_kop"] == limit
    assert created.json()["promo_discount_kop"] == 10000
