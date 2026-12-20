"""Повторное решение о допуске не должно забывать просрочку и отзыв проверки."""
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from test_driver_review_version import review_version
from app import doc_check, taxi
from app.config import settings
from app.db import engine
from app.models import DriverProfile, TaxiApplication, TaxiApplicationStatus, User, UserRole
from app.timeutil import local_date, utcnow
from conftest import upload_doc
from test_instant import _offered_order, fake_redis as fake_redis


def application(session, driver):
    return session.exec(select(TaxiApplication).where(TaxiApplication.user_id == driver["id"])).one()


@pytest.fixture
def renewal(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "taxi_enabled", True)
    driver = user_factory("Renewal", role=UserRole.driver)
    with Session(engine) as s:
        app = application(s, driver)
        app.osago_until = local_date(utcnow()) - timedelta(days=1)
        app.docs_expired = True
        s.commit()
    return driver


def update(client, driver, **body):
    result = client.post("/taxi/documents", headers=driver["auth"], json=body)
    assert result.status_code == 200, result.text
    return result.json()


def renew(client, driver):
    return update(client, driver, osago_until=(local_date(utcnow()) + timedelta(days=90)).isoformat())


def miss_deadline(client, driver):
    assert not renew(client, driver)["docs_expired"]
    with Session(engine) as s:
        app = application(s, driver)
        assert app.docs_photo_due_at
        app.docs_photo_due_at = utcnow() - timedelta(minutes=1)
        s.commit()
        return app.id


@pytest.mark.parametrize("swept", [False, True])
def test_old_policy_photo_cannot_prove_renewal(client, renewal, swept):
    previous = upload_doc(client, renewal["auth"])
    with Session(engine) as s:
        app = application(s, renewal)
        app.osago_url = previous
        app.docs_expired = swept
        s.commit()
    assert not renew(client, renewal)["docs_expired"]
    with Session(engine) as s:
        deadline = application(s, renewal).docs_photo_due_at
        assert deadline is not None
    update(client, renewal, osago_url=previous)
    with Session(engine) as s:
        assert application(s, renewal).docs_photo_due_at == deadline


@pytest.mark.parametrize("action", ["night", "empty", "date"])
def test_no_implicit_reinstatement(client, renewal, action):
    aid = miss_deadline(client, renewal)
    with Session(engine) as s:
        assert aid in doc_check.expire_unconfirmed_docs(s)
    if action == "night":
        with Session(engine) as s:
            assert aid not in doc_check.restore_renewed(s)
    elif action == "date":
        renew(client, renewal)
    else:
        update(client, renewal)
    with Session(engine) as s:
        assert application(s, renewal).docs_expired
        assert not taxi.is_approved_taxi_driver(s, renewal["id"])
    fresh = upload_doc(client, renewal["auth"])
    assert not update(client, renewal, osago_url=fresh)["docs_expired"]
    with Session(engine) as s:
        assert application(s, renewal).docs_photo_due_at is None
        assert taxi.is_approved_taxi_driver(s, renewal["id"])


def test_deadline_is_effective_before_background_job(client, renewal):
    miss_deadline(client, renewal)
    with Session(engine) as s:
        uid = renewal["id"]
        assert not taxi.is_approved_taxi_driver(s, uid)
        assert uid not in taxi.approved_taxi_driver_ids(s, [uid])
    assert client.get("/taxi/application", headers=renewal["auth"]).json()["docs_expired"]


@pytest.mark.parametrize("action", ["line", "poll", "accept"])
def test_revoked_verification_stops_new_work(client, user_factory, fake_redis, action):
    driver, _, order = _offered_order(client, user_factory, fake_redis)
    auth = driver["auth"]
    with Session(engine) as s:
        s.get(User, driver["id"]).verified = False
        s.commit()
    if action == "line":
        assert client.post("/driver/online", headers=auth, json={"online": True}).status_code == 403
        assert client.post("/driver/online", headers=auth, json={"online": False}).status_code == 200
    elif action == "poll":
        assert client.get("/instant/driver/offer", headers=auth).json()["offer"] is None
    else:
        result = client.post(f"/instant/orders/{order['id']}/accept", headers=auth)
        assert result.status_code == 403


def test_shift_requirement_rechecked_when_polling_offer(client, user_factory, fake_redis, monkeypatch):
    driver, _, order = _offered_order(client, user_factory, fake_redis)
    monkeypatch.setattr(settings, "pretrip_check_required", True)
    auth = driver["auth"]
    assert client.get("/instant/driver/offer", headers=auth).json()["offer"] is None
    result = client.post(f"/instant/orders/{order['id']}/accept", headers=auth)
    assert result.status_code == 403


def test_existing_trip_can_finish_after_revocation(client, user_factory, fake_redis):
    driver, _, order = _offered_order(client, user_factory, fake_redis)
    url = f"/instant/orders/{order['id']}/"
    auth = driver["auth"]
    assert client.post(url + "accept", headers=auth).status_code == 200
    with Session(engine) as s:
        s.get(User, driver["id"]).verified = False
        s.commit()
    for action in ("arrived", "onboard", "done"):
        assert client.post(url + action, headers=auth).status_code == 200


@pytest.mark.parametrize("days_left", [0, 14])
def test_early_extension_keeps_coverage_but_needs_new_photo(client, renewal, days_left):
    from app.timeutil import local_day_bounds_utc

    old_date = local_date(utcnow()) + timedelta(days=days_left)
    with Session(engine) as s:
        app = application(s, renewal)
        app.osago_until = old_date
        app.docs_expired = False
        s.commit()
    assert renew(client, renewal)["osago_photo_required"] is True
    with Session(engine) as s:
        deadline = application(s, renewal).docs_photo_due_at
        assert deadline == local_day_bounds_utc(old_date)[1] + timedelta(days=settings.taxi_doc_photo_grace_days)
    update(client, renewal, osago_until=(old_date + timedelta(days=180)).isoformat())
    with Session(engine) as s:
        assert application(s, renewal).docs_photo_due_at == deadline
        assert taxi.is_approved_taxi_driver(s, renewal["id"])


def test_pending_replacement_requires_new_decision(client, user_factory, fake_redis, monkeypatch):
    driver, _, order = _offered_order(client, user_factory, fake_redis)
    auth = driver["auth"]
    with Session(engine) as s:
        dp = s.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        dp.docs_status = "verified"
        s.commit()
    monkeypatch.setattr("app.routers.drivers._run_autocheck", lambda *args: None)
    response = client.post("/driver/verify", headers=auth, json={
        "license_url": upload_doc(client, auth), "car_photo_url": upload_doc(client, auth),
    })
    assert response.status_code == 200 and response.json()["docs_status"] == "pending"
    with Session(engine) as s:
        uid = driver["id"]
        assert not taxi.is_approved_taxi_driver(s, uid)
        assert uid not in taxi.approved_taxi_driver_ids(s, [uid])
    assert client.get("/instant/driver/offer", headers=auth).json()["offer"] is None
    assert client.post(f"/instant/orders/{order['id']}/accept", headers=auth).status_code == 403


def test_policy_replay_and_parallel_upload_do_not_confirm_next_policy(client, renewal, user_factory):
    h = renewal["auth"]
    first = upload_doc(client, h)
    update(client, renewal, osago_url=first, osago_until=local_date(utcnow()).isoformat())
    current, parallel = upload_doc(client, h), upload_doc(client, h)
    update(client, renewal, osago_url=current)
    miss_deadline(client, renewal)
    with Session(engine) as s:
        assert doc_check.expire_unconfirmed_docs(s)
    other = upload_doc(client, user_factory("Other")["auth"])
    for url, code in ((first, 409), (parallel, 409), (other, 403)):
        result = client.post("/taxi/documents", headers=h, json={"osago_url": url})
        assert result.status_code == code
    unchanged = update(client, renewal, osago_url=current + "?repeat=1")
    assert unchanged["docs_expired"] and unchanged["osago_photo_required"]
    assert unchanged["osago_url"] == current
    confirmed = update(client, renewal, osago_url=upload_doc(client, h))
    assert not confirmed["docs_expired"] and not confirmed["osago_photo_required"]


def test_resubmission_preserves_policy_and_accepts_last_local_day(client, user_factory):
    from test_taxi_gate import VALID_APPLY
    d = user_factory("Resubmit", role=UserRole.driver, taxi_approved=False)
    h = d["auth"]
    today = local_date(utcnow())
    photo = upload_doc(client, h)

    def apply(**fields):
        return client.post("/taxi/apply", headers=h, json=dict(VALID_APPLY, **fields))

    assert apply(osago_url=photo, osago_until=today.isoformat(), osgop_until=today.isoformat()).status_code == 200
    assert update(client, d, osgop_until=today.isoformat())["osgop_until"] == today.isoformat()
    assert apply(osgop_until=(today - timedelta(days=1)).isoformat()).status_code == 400
    with Session(engine) as s:
        app = application(s, d)
        app.status = TaxiApplicationStatus.rejected
        s.commit()
    later = (today + timedelta(days=90)).isoformat()
    for url in (photo, ""):
        assert apply(osago_url=url, osago_until=later).status_code == 400
    kept = apply().json()
    assert kept["osago_url"] == photo and kept["osago_until"] == today.isoformat()
    assert kept["osgop_until"] == today.isoformat()
    new = upload_doc(client, h)
    assert apply(osago_url=new, osago_until=later).json()["osago_url"] == new


@pytest.mark.parametrize("state", ["pending", "verified", "rejected"])
def test_changed_car_needs_another_photo(client, user_factory, monkeypatch, state):
    d = user_factory("Auto", role=UserRole.driver)
    h = d["auth"]
    monkeypatch.setattr("app.routers.drivers._run_autocheck", lambda *args: None)
    vehicle = dict(car_make="Lada", car_model="Granta", car_color="Белый", car_plate="А001АА02")
    assert client.post("/driver/profile", headers=h, json=vehicle).status_code == 200
    pair = dict(license_url=upload_doc(client, h), car_photo_url=upload_doc(client, h))
    assert client.post("/driver/verify", headers=h, json=pair).status_code == 200
    admin = user_factory("Review", role=UserRole.admin)
    version = review_version(client, admin, d["id"])
    with Session(engine) as s:
        s.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"])).one().docs_status = state
        s.commit()
    vehicle["car_plate"] = "А002АА02"
    assert client.post("/driver/profile", headers=h, json=vehicle).status_code == 200
    status = client.get("/driver/status", headers=h).json()
    assert not status["car_photo_url"] and not status["verified"]
    pair["car_photo_url"] += "?same=1"
    assert client.post("/driver/verify", headers=h, json=pair).status_code == 400

    url = f"/admin/drivers/{d['id']}/moderate"
    assert client.post(url, headers=admin["auth"], json={"review_version": version, "approve": True}).status_code == 409
    pair["car_photo_url"] = upload_doc(client, h)
    assert client.post("/driver/verify", headers=h, json=pair).json()["docs_status"] == "pending"
    assert client.post(url, headers=admin["auth"], json={"review_version": review_version(client, admin, d["id"]), "approve": True}).status_code == 200


def test_deleted_documents_cannot_be_approved_after_car_change(client, user_factory, monkeypatch):
    d = user_factory("RetiredCar", role=UserRole.driver)
    admin = user_factory("ReviewDeleted", role=UserRole.admin)
    uid, h = d["id"], d["auth"]
    monkeypatch.setattr("app.routers.drivers._run_autocheck", lambda *args: None)
    monkeypatch.setattr(settings, "telegram_webhook_secret", "local-only")
    monkeypatch.setattr(settings, "admin_telegram_chat_id", "1234567")
    monkeypatch.setattr("app.routers.auth._telegram_api", lambda *args: None)
    car = dict(car_make="Lada", car_model="Granta", car_color="Белый", car_plate="А001АА02")
    assert client.post("/driver/profile", headers=h, json=car).status_code == 200
    pair = dict(license_url=upload_doc(client, h), car_photo_url=upload_doc(client, h))
    assert client.post("/driver/verify", headers=h, json=pair).status_code == 200
    version = review_version(client, admin, uid)
    calls = []

    def after_commit(session, driver_id, *args):
        calls.append((session.in_transaction(), driver_id))

    monkeypatch.setattr("app.routers.drivers.push_notification", after_commit)
    car["car_plate"] = "А003АА02"
    assert client.post("/driver/profile", headers=h, json=car).status_code == 200
    assert calls == [(False, uid)]
    assert client.post("/me/driver-docs/delete", headers=h).status_code == 200
    url = f"/admin/drivers/{uid}/moderate"
    assert client.post(url, headers=admin["auth"], json={"review_version": version, "approve": True}).status_code == 409
    callback = {"id": "old-car", "from": {"id": 1234567}, "data": f"drv:ok:{uid}:{version}",
                "message": {"message_id": 21, "chat": {"id": 1234567}}}
    assert client.post("/telegram/webhook", headers={"x-telegram-bot-api-secret-token": "local-only"},
                       json={"callback_query": callback}).status_code == 200
    with Session(engine) as s:
        assert not s.get(User, uid).verified
        assert s.exec(select(DriverProfile).where(DriverProfile.user_id == uid)).one().docs_status == "none"


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
@pytest.mark.parametrize("via", ["telegram", "admin"])
def test_moderation_reads_car_after_profile_lock(client, user_factory, monkeypatch, via):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import text
    uid = user_factory("CarLock", role=UserRole.driver)["id"]
    admin = user_factory("CarReviewer", role=UserRole.admin)
    monkeypatch.setattr(settings, "telegram_webhook_secret", "local-only")
    monkeypatch.setattr(settings, "admin_telegram_chat_id", "1234567")
    monkeypatch.setattr("app.routers.auth._telegram_api", lambda *args: None)
    with Session(engine) as s:
        s.get(User, uid).verified = False
        s.add(DriverProfile(user_id=uid, docs_status="pending", license_url="/secure/docs/license.jpg",
                            car_photo_url="/secure/docs/old.jpg"))
        s.commit()

    version = review_version(client, admin, uid)

    def approve():
        if via == "admin":
            return client.post(f"/admin/drivers/{uid}/moderate", headers=admin["auth"], json={"review_version": version, "approve": True})
        callback = {"id": "pending-car", "from": {"id": 1234567}, "data": f"drv:ok:{uid}:{version}",
                    "message": {"message_id": 21, "chat": {"id": 1234567}}}
        return client.post("/telegram/webhook", headers={"x-telegram-bot-api-secret-token": "local-only"},
                           json={"callback_query": callback})

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as locker:
        dp = locker.exec(select(DriverProfile).where(DriverProfile.user_id == uid).with_for_update()).one()
        pending = pool.submit(approve)
        deadline = time.monotonic() + 8
        while not locker.connection().execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
        )).scalar_one():
            assert not pending.done() and time.monotonic() < deadline
            time.sleep(0.02)
        dp.docs_status = "car_changed"
        locker.commit()
        assert pending.result(timeout=8).status_code == (409 if via == "admin" else 200)
    with Session(engine) as s:
        assert not s.get(User, uid).verified
        assert s.exec(select(DriverProfile).where(DriverProfile.user_id == uid)).one().docs_status == "car_changed"


def test_taxi_cannot_change_shared_vehicle(client, user_factory):
    from test_taxi_gate import VALID_APPLY
    d = user_factory("Color", role=UserRole.driver, taxi_approved=False)
    h = d["auth"]
    assert client.post("/driver/profile", headers=h, json={"car_color": "Белый", "seats": 5}).status_code == 200
    for change in (dict(car_color="Чёрный"), dict(seats=4)):
        assert client.post("/taxi/apply", headers=h, json={**VALID_APPLY, **change}).status_code == 400
    assert client.post("/taxi/apply", headers=h, json=VALID_APPLY).status_code == 200
    status = client.get("/driver/status", headers=h).json()
    assert status["car_color"] == "Белый" and status["seats"] == 5 and status["verified"]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
@pytest.mark.parametrize("reason", ["revoked", "policy"])
def test_accept_rechecks_after_order_lock(client, user_factory, fake_redis, reason):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import text
    from app.models import InstantOrder
    d, _, order = _offered_order(client, user_factory, fake_redis)
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as locker:
        locker.exec(select(InstantOrder).where(InstantOrder.id == order["id"]).with_for_update()).one()
        url = f"/instant/orders/{order['id']}/accept"
        pending = pool.submit(client.post, url, headers=d["auth"])
        deadline = time.monotonic() + 8
        while not locker.connection().execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
        )).scalar_one():
            assert not pending.done() and time.monotonic() < deadline
            time.sleep(0.02)
        with Session(engine) as moderator:
            moderator.connection().execute(text("SET LOCAL lock_timeout = '3s'"))
            if reason == "revoked":
                moderator.get(User, d["id"]).verified = False
            else:
                application(moderator, d).docs_photo_due_at = utcnow() - timedelta(seconds=1)
            moderator.commit()
        locker.commit()
        assert pending.result(timeout=8).status_code == 403


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_simultaneous_policy_replacements_have_one_winner(client, renewal):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    h = renewal["auth"]
    update(client, renewal, osago_url=upload_doc(client, h))
    choices = [upload_doc(client, h), upload_doc(client, h)]
    start = Barrier(2)

    def submit(photo):
        start.wait(timeout=8)
        return client.post("/taxi/documents", headers=h, json={"osago_url": photo})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, choices))
    assert sorted(r.status_code for r in results) == [200, 409]
    saved = next(r.json()["osago_url"] for r in results if r.status_code == 200)
    assert client.get("/taxi/application", headers=h).json()["osago_url"] == saved


@pytest.mark.parametrize("with_photo", [False, True])
def test_inspecting_legacy_without_deadline_changes_nothing(client, renewal, with_photo):
    h = renewal["auth"]
    photo = upload_doc(client, h) if with_photo else ""
    with Session(engine) as s:
        row = application(s, renewal)
        row.osago_url = photo
        row.osago_until = local_date(utcnow()) + timedelta(days=60)
        row.docs_photo_due_at = None
        s.commit()
        assert row.id in doc_check.restore_renewed(s, dry_run=True)
    state = client.get("/taxi/application", headers=h).json()
    assert state["docs_expired"] and not state["osago_photo_required"]
    with Session(engine) as s:
        row = application(s, renewal)
        assert row.docs_expired and row.docs_photo_due_at is None and row.osago_url == photo
        assert not taxi.is_approved_taxi_driver(s, renewal["id"])


def test_missed_photo_does_not_block_rideshare(client, renewal):
    miss_deadline(client, renewal)
    result = client.post("/rides", headers=renewal["auth"], json={
        "from_city": "Баймак", "to_city": "Сибай",
        "depart_at": (utcnow() + timedelta(days=1)).isoformat(), "seats_total": 3, "price": 200,
    })
    assert result.status_code in (200, 201)
