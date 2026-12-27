"""Один загруженный снимок может оставаться документом в другой заявке владельца."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from urllib.parse import urlparse
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlmodel import Session, select

from app.db import engine
from app.models import DriverProfile, UserRole
from app.routers import drivers, taxi
from app.security import lock_refresh_user
from app.storage import get_storage
from conftest import upload_doc
from test_driver_review_version import review_version


def _verify(client, driver, pair):
    result = client.post("/driver/verify", headers=driver["auth"], json=pair)
    assert result.status_code == 200 and result.json()["docs_status"] == "pending"


@pytest.fixture
def pending_docs(client, user_factory, monkeypatch):
    driver = user_factory("SharedDocDriver", role=UserRole.driver, taxi_approved=False, gender="female")
    admin = user_factory("SharedDocReviewer", role=UserRole.admin)
    monkeypatch.setattr(drivers, "_run_autocheck", lambda *args: None)
    for router in ("drivers", "taxi", "courier"):
        monkeypatch.setattr(f"app.routers.{router}.notify_admin_telegram", lambda *args, **kwargs: None)
    pair = {key: upload_doc(client, driver["auth"]) for key in ("license_url", "car_photo_url")}
    _verify(client, driver, pair)
    return driver, admin, pair


def _taxi_payload(photo):
    return {
        "inn": "123456789012", "permit_number": "TEST-0777", "birth_date": "1990-01-01",
        "license_since_year": 2010, "permit_photo_url": photo,
    }


def _courier_payload(photo):
    return {
        "transport": "car", "full_name": "Synthetic Courier", "car_plate": "А123АА02",
        "rules_accepted": True, "selfie_url": photo,
    }


def _apply_taxi(client, driver, photo):
    result = client.post("/taxi/apply", headers=driver["auth"], json=_taxi_payload(photo))
    assert result.status_code == 200 and result.json()["permit_photo_url"] == photo


def _apply_courier(client, driver, photo):
    result = client.post("/courier/apply", headers=driver["auth"], json=_courier_payload(photo))
    assert result.status_code == 200 and result.json()["selfie_url"] == photo


def _photo(client, admin, url):
    response = client.get(urlparse(url).path, headers=admin["auth"])
    assert response.status_code == 200 and response.content.startswith(b"\xff\xd8\xff")
    return response.content


@pytest.mark.parametrize("first", ["driver", "taxi"])
def test_only_last_replacement_removes_the_shared_photo(client, pending_docs, first):
    driver, admin, pair = pending_docs
    shared = pair["license_url"]
    _apply_taxi(client, driver, shared)
    original = _photo(client, admin, shared)
    new_license = upload_doc(client, driver["auth"])
    new_permit = upload_doc(client, driver["auth"])

    if first == "driver":
        _verify(client, driver, {**pair, "license_url": new_license})
        assert client.get("/taxi/application", headers=driver["auth"]).json()["permit_photo_url"] == shared
    else:
        _apply_taxi(client, driver, new_permit)
        assert client.get("/driver/status", headers=driver["auth"]).json()["license_url"] == shared
    assert _photo(client, admin, shared) == original

    if first == "driver":
        _apply_taxi(client, driver, new_permit)
    else:
        _verify(client, driver, {**pair, "license_url": new_license})
    assert client.get(urlparse(shared).path, headers=admin["auth"]).status_code == 404
    for url in (new_permit, new_license, pair["car_photo_url"]):
        _photo(client, admin, url)


def test_driver_replacement_preserves_courier_selfie(client, pending_docs):
    driver, admin, pair = pending_docs
    shared = pair["license_url"]
    _apply_courier(client, driver, shared)
    original = _photo(client, admin, shared)
    _verify(client, driver, {**pair, "license_url": upload_doc(client, driver["auth"])})
    application = client.get("/courier/application", headers=driver["auth"]).json()["application"]
    assert application["selfie_url"] == shared
    assert _photo(client, admin, shared) == original


@pytest.fixture
def approved_docs(client, pending_docs):
    driver, admin, pair = pending_docs
    uid = driver["id"]
    result = client.post(f"/admin/drivers/{uid}/moderate", headers=admin["auth"], json={
        "review_version": review_version(client, admin, uid), "approve": True, "gender_verified": True,
    })
    assert result.status_code == 200 and result.json()["docs_status"] == "verified"
    return driver, admin, pair


def _assert_delete_refused(client, driver, admin, pair):
    before = client.get("/driver/status", headers=driver["auth"]).json()
    assert before["verified"] is True and before["gender_verified"] is True
    photos = {url: _photo(client, admin, url) for url in pair.values()}
    assert client.post("/me/driver-docs/delete", headers=driver["auth"]).status_code == 409
    assert client.get("/driver/status", headers=driver["auth"]).json() == before
    for url, content in photos.items():
        assert _photo(client, admin, url) == content


def test_delete_refused_until_taxi_releases_shared_car_photo(client, approved_docs):
    driver, admin, pair = approved_docs
    _apply_taxi(client, driver, pair["car_photo_url"])
    _assert_delete_refused(client, driver, admin, pair)
    replacement = upload_doc(client, driver["auth"])
    _apply_taxi(client, driver, replacement)
    _photo(client, admin, pair["car_photo_url"])

    result = client.post("/me/driver-docs/delete", headers=driver["auth"])
    assert result.status_code == 200 and result.json()["verified"] is False
    status = client.get("/driver/status", headers=driver["auth"]).json()
    assert status["license_url"] == status["car_photo_url"] == ""
    assert status["docs_status"] == "none" and status["gender_verified"] is False
    for url in pair.values():
        assert client.get(urlparse(url).path, headers=admin["auth"]).status_code == 404
    _photo(client, admin, replacement)


def test_delete_refused_for_courier_selfie(client, approved_docs):
    driver, admin, pair = approved_docs
    _apply_courier(client, driver, pair["license_url"])
    _assert_delete_refused(client, driver, admin, pair)


def test_failed_delete_commit_keeps_links_badges_and_both_files(client, approved_docs, monkeypatch):
    driver, admin, pair = approved_docs
    before = client.get("/driver/status", headers=driver["auth"]).json()
    photos = {url: _photo(client, admin, url) for url in pair.values()}
    clear = drivers.clear_driver_docs

    def fail_commit(session):
        session.flush()
        raise RuntimeError("synthetic driver docs commit failure")

    def clear_then_fail(session, user, profile):
        clear(session, user, profile)
        assert profile.license_url == profile.car_photo_url == ""
        event.listen(session, "before_commit", fail_commit, once=True)

    monkeypatch.setattr(drivers, "clear_driver_docs", clear_then_fail)
    with pytest.raises(RuntimeError, match="synthetic driver docs commit failure"):
        client.post("/me/driver-docs/delete", headers=driver["auth"])
    assert client.get("/driver/status", headers=driver["auth"]).json() == before
    for url, content in photos.items():
        assert _photo(client, admin, url) == content


def test_legacy_document_without_owner_prefix_blocks_deletion_only_while_present(client, approved_docs):
    driver, admin, pair = approved_docs
    name = f"legacy-{uuid4().hex}.jpg"
    legacy = f"/secure/docs/{name}"
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        profile.car_photo_url = legacy
        session.commit()
    storage = get_storage()
    storage.save(f"docs/{name}", b"\xff\xd8\xfflegacy")
    try:
        _assert_delete_refused(client, driver, admin, {**pair, "car_photo_url": legacy})
    finally:
        storage.delete(f"docs/{name}")
    assert client.post("/me/driver-docs/delete", headers=driver["auth"]).status_code == 200
    assert client.get(urlparse(pair["license_url"]).path, headers=admin["auth"]).status_code == 404


def test_legacy_document_in_storage_root_blocks_deletion_even_with_owner_prefix(client, approved_docs):
    driver, admin, pair = approved_docs
    name = f"{driver['id']}_legacy-{uuid4().hex}.jpg"
    legacy = f"/media/{name}"
    content = b"\xff\xd8\xfflegacy-root"
    with Session(engine) as session:
        profile = session.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()
        profile.car_photo_url = legacy
        session.commit()
    storage = get_storage()
    storage.save(name, content)
    try:
        refusal = client.post("/me/driver-docs/delete", headers=driver["auth"])
        assert refusal.status_code == 409
        assert storage.load(name) == content
        assert client.get("/driver/status", headers=driver["auth"]).json()["car_photo_url"] == legacy
        _photo(client, admin, pair["license_url"])
    finally:
        storage.delete(name)
    assert client.post("/me/driver-docs/delete", headers=driver["auth"]).status_code == 200


def test_each_taxi_submission_returns_its_own_photo_after_commit(client, pending_docs, monkeypatch):
    driver, _, pair = pending_docs
    first = pair["license_url"]
    second = upload_doc(client, driver["auth"])
    assert first != second
    committed, resume = Event(), Event()
    cleanup = taxi.drop_unreferenced_docs

    def pause_first_cleanup(session, user_id, previous):
        if not committed.is_set():
            committed.set()
            assert resume.wait(8)
        return cleanup(session, user_id, previous)

    monkeypatch.setattr(taxi, "drop_unreferenced_docs", pause_first_cleanup)
    with ThreadPoolExecutor(max_workers=1) as pool:
        delayed = pool.submit(_apply_taxi, client, driver, first)
        try:
            assert committed.wait(8)
            _apply_taxi(client, driver, second)
        finally:
            resume.set()
        delayed.result(timeout=8)
    current = client.get("/taxi/application", headers=driver["auth"])
    assert current.status_code == 200 and current.json()["permit_photo_url"] == second


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны блокировки строк PostgreSQL")
def test_cleanup_rechecks_courier_submission_after_driver_commit(client, pending_docs, monkeypatch):
    driver, admin, pair = pending_docs
    shared = pair["license_url"]
    original = _photo(client, admin, shared)
    replacement = {**pair, "license_url": upload_doc(client, driver["auth"])}
    committed, resume = Event(), Event()
    cleanup = drivers._drop_unused_driver_photos

    def pause_cleanup(session, submitted, previous):
        committed.set()
        assert resume.wait(8)
        return cleanup(session, submitted, previous)

    monkeypatch.setattr(drivers, "_drop_unused_driver_photos", pause_cleanup)
    with ThreadPoolExecutor(max_workers=1) as pool:
        replacing = pool.submit(_verify, client, driver, replacement)
        try:
            assert committed.wait(8)
            _apply_courier(client, driver, shared)
        finally:
            resume.set()
        replacing.result(timeout=8)
    assert _photo(client, admin, shared) == original


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны блокировки строк PostgreSQL")
@pytest.mark.parametrize(("mode", "payload"), [("taxi", _taxi_payload), ("courier", _courier_payload)])
def test_application_waits_for_cleanup_before_checking_file(client, pending_docs, monkeypatch, mode, payload):
    driver, _, _ = pending_docs
    photo = upload_doc(client, driver["auth"])
    key = "docs/" + urlparse(photo).path.rsplit("/", 1)[-1]
    storage = get_storage()
    exists = storage.exists
    assert exists(key)
    checked = Event()

    def observe_exists(candidate):
        if candidate == key:
            checked.set()
        return exists(candidate)

    monkeypatch.setattr(storage, "exists", observe_exists)
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as holder:
        assert lock_refresh_user(holder, driver["id"], no_key_update=True) is not None
        request = pool.submit(client.post, f"/{mode}/apply", headers=driver["auth"], json=payload(photo))
        # Удерживаем замок, как при очистке. PostgreSQL должен увидеть ожидающий запрос
        # раньше, чем сервер сможет принять решение о наличии файла.
        deadline = monotonic() + 8
        while not holder.execute(text("""
            SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                           WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))
        """)).scalar_one():
            assert not request.done() and monotonic() < deadline
            holder.execute(text("SELECT pg_stat_clear_snapshot()"))
            sleep(0.02)
        assert not checked.is_set()
        storage.delete(key)
        holder.commit()
        result = request.result(timeout=8)
    assert checked.is_set() and result.status_code == 404
    application = client.get(f"/{mode}/application", headers=driver["auth"])
    if mode == "taxi":
        assert application.status_code == 404
    else:
        assert application.status_code == 200 and application.json()["application"] is None
