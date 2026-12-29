"""Решение относится к показанной заявке водителя в очереди и в Telegram."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import re
from threading import Event
import time
from urllib.parse import urlparse

import pytest
from sqlalchemy import text
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import DriverProfile, Notification, User, UserRole
from app.routers import drivers
from conftest import upload_doc


def review_version(client, admin, uid):
    queue = client.get("/admin/drivers/pending", headers=admin["auth"])
    assert queue.status_code == 200
    [version] = [row["review_version"] for row in queue.json() if row["user_id"] == uid]
    assert re.fullmatch("[0-9a-fA-F]{32}", version)
    return version


def _submit(client, driver, pair):
    response = client.post("/driver/verify", headers=driver["auth"], json=pair)
    assert response.status_code == 200 and response.json()["docs_status"] == "pending"


def prepare_review(client, user_factory, driver):
    admin = user_factory("Reviewer", role=UserRole.admin)
    _submit(client, driver, {key: upload_doc(client, driver["auth"]) for key in ("license_url", "car_photo_url")})
    return review_version(client, admin, driver["id"])


def resubmit_car(client, driver):
    """Новая заявка с теми же правами сохраняет подтверждение пола до решения."""
    status = client.get("/driver/status", headers=driver["auth"]).json()
    _submit(client, driver, {"license_url": status["license_url"], "car_photo_url": upload_doc(client, driver["auth"])})
    assert client.get("/driver/status", headers=driver["auth"]).json()["gender_verified"] is True


@pytest.fixture
def pending_review(client, user_factory, monkeypatch, caplog):
    driver = user_factory("ReviewDriver", role=UserRole.driver, gender="female")
    admin = user_factory("Reviewer", role=UserRole.admin)
    with Session(engine) as session:
        session.get(User, driver["id"]).verified = False
        session.commit()
    caplog.set_level("INFO", logger="yuldash")
    messages, answers = [], []
    monkeypatch.setattr(settings, "admin_telegram_chat_id", "1234567")
    monkeypatch.setattr(settings, "telegram_webhook_secret", "local-only")
    monkeypatch.setattr("app.routers.drivers._run_autocheck", lambda *args: None)
    monkeypatch.setattr("app.routers.drivers.notify_admin_telegram",
                        lambda *args, **kw: messages.append(kw["reply_markup"]["inline_keyboard"][0]))
    monkeypatch.setattr("app.routers.auth._telegram_api", lambda method, data: answers.append((method, data)))
    pair = {key: upload_doc(client, driver["auth"]) for key in ("license_url", "car_photo_url")}
    _submit(client, driver, pair)
    return driver, admin, pair, messages, answers


def _tap(client, data, answers):
    answers.clear()
    callback = {"id": "review", "from": {"id": 1234567}, "data": data,
                "message": {"message_id": 21, "chat": {"id": 1234567}}}
    result = client.post("/telegram/webhook", headers={"x-telegram-bot-api-secret-token": "local-only"},
                         json={"callback_query": callback})
    assert result.status_code == 200
    [answer] = [payload["text"] for method, payload in answers if method == "answerCallbackQuery"]
    assert answer and answer != "Неизвестная команда"
    return answer


def _check(uid, caplog, status, *, gender=False):
    with Session(engine) as session:
        dp = session.exec(select(DriverProfile).where(DriverProfile.user_id == uid)).one()
        assert dp.docs_status == status
        assert session.get(User, uid).verified is (status == "verified")
        assert dp.gender_verified is gender
        notifications = session.exec(select(Notification).where(
            Notification.user_id == uid, Notification.type == "docs")).all()
        titles = {"pending": [], "verified": ["Документы проверены"], "rejected": ["Документы не приняты"]}
        assert [n.title_ru for n in notifications] == titles[status]
    actions = [m for m in caplog.messages if "[ADMIN]" in m and ("driver.moderate" in m or "telegram.drv" in m)]
    assert len(actions) == (0 if status == "pending" else 1)


@pytest.mark.parametrize("photo", ["license_url", "car_photo_url"])
def test_replacement_invalidates_both_admin_and_bot_buttons(client, pending_review, caplog, photo, monkeypatch):
    driver, admin, pair, messages, answers = pending_review
    uid = driver["id"]
    url = f"/admin/drivers/{uid}/moderate"
    old = review_version(client, admin, uid)
    with Session(engine) as session:
        sent = session.exec(select(DriverProfile.verify_submitted_at).where(DriverProfile.user_id == uid)).one()
    # Через пять минут дубликат всё ещё молчит, а другое фото уже требует нового сообщения.
    monkeypatch.setattr("app.routers.drivers.utcnow", lambda: sent + timedelta(minutes=5))
    ocr_checks = []

    def degraded_ocr(_session, profile):
        ocr_checks.append(profile.user_id)
        profile.autocheck_result = "error"

    monkeypatch.setattr("app.routers.drivers._run_autocheck", degraded_ocr)
    _submit(client, driver, pair)
    assert review_version(client, admin, uid) == old
    assert len(messages) == 1
    assert not ocr_checks
    _submit(client, driver, {**pair, photo: upload_doc(client, driver["auth"])})
    new = review_version(client, admin, uid)
    assert old != new
    assert len(messages) == 2
    assert ocr_checks == [uid]
    for buttons, version in [(messages[0], old), (messages[-1], new)]:
        assert [b["callback_data"] for b in buttons] == [f"drv:{op}:{uid}:{version}" for op in ("ok", "no")]
    for approve, op in [(True, "ok"), (False, "no")]:
        for extra in ({}, {"review_version": old}):
            response = client.post(url, headers=admin["auth"], json={"approve": approve, **extra})
            assert response.status_code == 409
            detail = response.json()["detail"]
            assert detail["code"] == ("driver_review_stale" if extra else "driver_review_version_required")
            assert detail["ru"] and detail["ba"]
            _check(uid, caplog, "pending")
        for data in [f"drv:{op}:{uid}", f"drv:{op}:{uid}:{old}"]:
            answer = _tap(client, data, answers)
            assert " / " in answer and ("очередь" in answer or "Обнови" in answer)
            _check(uid, caplog, "pending")
    assert review_version(client, admin, uid) == new
    body = {"approve": True, "review_version": new, "gender_verified": True}
    for _ in range(2):
        assert client.post(url, headers=admin["auth"], json=body).status_code == 200
        _check(uid, caplog, "verified", gender=True)
    for conflict in ({"approve": False}, {"approve": True, "gender_verified": False}):
        result = client.post(url, headers=admin["auth"], json={"review_version": new, **conflict})
        assert result.status_code == 409 and result.json()["detail"]["code"] == "driver_review_closed"
    _tap(client, messages[-1][1]["callback_data"], answers)
    _check(uid, caplog, "verified", gender=True)


@pytest.mark.parametrize("path", ["/driver/gender", "/me/update"])
def test_changed_gender_requires_a_new_review(client, pending_review, caplog, path):
    driver, admin, _, messages, answers = pending_review
    uid = driver["id"]
    url = f"/admin/drivers/{uid}/moderate"
    old = review_version(client, admin, uid)
    assert client.post(path, headers=driver["auth"], json={"gender": "male"}).status_code == 200
    new = review_version(client, admin, uid)
    assert new != old
    body = {"approve": True, "gender_verified": True, "review_version": old}
    stale = client.post(url, headers=admin["auth"], json=body)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "driver_review_stale"
    _check(uid, caplog, "pending")
    _tap(client, messages[0][0]["callback_data"], answers)
    _check(uid, caplog, "pending")
    current = client.post(url, headers=admin["auth"], json={**body, "review_version": new})
    assert current.status_code == 200
    _check(uid, caplog, "verified", gender=True)


def test_returned_gender_does_not_restore_a_stale_confirmation(client, pending_review):
    driver, admin, _, _, _ = pending_review
    uid = driver["id"]
    url = f"/admin/drivers/{uid}/moderate"
    approved = client.post(url, headers=admin["auth"], json={
        "review_version": review_version(client, admin, uid), "approve": True, "gender_verified": True,
    })
    assert approved.status_code == 200
    resubmit_car(client, driver)
    old = review_version(client, admin, uid)
    assert client.post("/driver/gender", headers=driver["auth"], json={"gender": "male"}).status_code == 200
    assert client.post("/me/update", headers=driver["auth"], json={"gender": "female"}).status_code == 200
    fresh = review_version(client, admin, uid)
    assert fresh != old
    response = client.post(url, headers=admin["auth"], json={
        "review_version": old, "approve": True, "gender_verified": True,
    })
    assert response.status_code == 409 and response.json()["detail"]["code"] == "driver_review_stale"
    state = client.get("/driver/status", headers=driver["auth"]).json()
    assert state["docs_status"] == "pending" and state["gender_verified"] is False
    response = client.post(url, headers=admin["auth"], json={"review_version": fresh, "approve": True})
    assert response.status_code == 200 and response.json()["gender_verified"] is False


def test_bot_rejection_is_final_until_resubmission(client, pending_review, caplog):
    driver, admin, pair, messages, answers = pending_review
    uid = driver["id"]
    version = review_version(client, admin, uid)
    approve, reject = [b["callback_data"] for b in messages[0]]
    for data in [reject, reject, approve]:
        _tap(client, data, answers)
        _check(uid, caplog, "rejected")
    url = f"/admin/drivers/{uid}/moderate"
    for decision, code in [(False, 200), (True, 409)]:
        response = client.post(url, headers=admin["auth"], json={"approve": decision, "review_version": version})
        assert response.status_code == code
        _check(uid, caplog, "rejected")
    _submit(client, driver, pair)
    assert review_version(client, admin, uid) != version
    _tap(client, approve, answers)
    assert client.get("/driver/status", headers=driver["auth"]).json()["docs_status"] == "pending"
    _tap(client, messages[-1][0]["callback_data"], answers)
    assert client.get("/driver/status", headers=driver["auth"]).json()["docs_status"] == "verified"


def test_rejection_cannot_confirm_gender(client, pending_review, caplog):
    driver, admin, *_ = pending_review
    uid = driver["id"]
    body = {"review_version": review_version(client, admin, uid), "approve": False, "gender_verified": True}
    result = client.post(f"/admin/drivers/{uid}/moderate", headers=admin["auth"], json=body)
    assert result.status_code == 200 and result.json()["gender_verified"] is False
    _check(uid, caplog, "rejected")


def test_keeps_both_photos_when_their_order_changes(client, pending_review):
    driver, admin, pair, *_ = pending_review
    license_path = urlparse(pair["license_url"]).path
    car_path = urlparse(pair["car_photo_url"]).path
    original = {path: client.get(path, headers=admin["auth"]).content for path in (license_path, car_path)}
    _submit(client, driver, {"license_url": pair["car_photo_url"], "car_photo_url": pair["license_url"]})
    for path, content in original.items():
        response = client.get(path, headers=admin["auth"])
        assert response.status_code == 200
        assert response.content == content


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны блокировки строк PostgreSQL")
def test_cleanup_checks_a_photo_kept_by_a_later_submission(client, pending_review, monkeypatch):
    driver, admin, pair, *_ = pending_review
    replace = upload_doc(client, driver["auth"])
    after_commit, continue_cleanup = Event(), Event()
    cleanup = drivers._drop_unused_driver_photos

    def overlap(session, submitted, previous):
        if submitted.license_url == replace:
            after_commit.set()
            assert continue_cleanup.wait(8)
        return cleanup(session, submitted, previous)

    monkeypatch.setattr(drivers, "_drop_unused_driver_photos", overlap)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(_submit, client, driver, {**pair, "license_url": replace})
        try:
            assert after_commit.wait(8)
            _submit(client, driver, pair)
        finally:
            continue_cleanup.set()
        first.result(timeout=8)
    for url in pair.values():
        assert client.get(urlparse(url).path, headers=admin["auth"]).status_code == 200
    assert client.get(urlparse(replace).path, headers=admin["auth"]).status_code == 404


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Нужны блокировки строк PostgreSQL")
def test_admin_and_bot_cannot_both_win(client, pending_review, caplog):
    driver, admin, _, messages, answers = pending_review
    uid = driver["id"]
    body = {"review_version": review_version(client, admin, uid), "approve": True}
    with ThreadPoolExecutor(max_workers=2) as pool, Session(engine) as locker:
        locker.exec(select(DriverProfile).where(DriverProfile.user_id == uid).with_for_update()).one()
        api = pool.submit(client.post, f"/admin/drivers/{uid}/moderate", headers=admin["auth"], json=body)
        bot = pool.submit(_tap, client, messages[0][1]["callback_data"], answers)
        deadline = time.monotonic() + 8
        while locker.connection().execute(text("""
            WITH RECURSIVE blocked(pid) AS (
                SELECT pg_backend_pid()
                UNION
                SELECT a.pid FROM pg_stat_activity a JOIN blocked b ON b.pid = ANY(pg_blocking_pids(a.pid))
            ) SELECT count(*) FROM blocked
        """)).scalar_one() < 3:
            assert not api.done() and not bot.done() and time.monotonic() < deadline
            locker.connection().execute(text("SELECT pg_stat_clear_snapshot()"))
            time.sleep(0.02)
        locker.commit()
        bot.result(timeout=8)
        result = api.result(timeout=8)
    assert result.status_code in (200, 409)
    _check(uid, caplog, "verified" if result.status_code == 200 else "rejected")
