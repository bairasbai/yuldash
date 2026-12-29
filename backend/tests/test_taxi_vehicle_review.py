"""Данные машины и актуальность решения в очереди модератора такси."""
import re

import pytest
from sqlmodel import Session, select

from app.db import engine
from app.models import DriverProfile, UserRole
from app.routers import taxi
from app.timeutil import utcnow
from test_taxi_gate import VALID_APPLY


@pytest.fixture
def pending(client, user_factory):
    d = user_factory("Vehicle", role=UserRole.driver, taxi_approved=False)
    admin = user_factory("Reviewer", role=UserRole.admin)
    year = utcnow().year - 2
    facts = dict(car_year=year, car_ac=True, seats=4, car_color="Белый", car_sedan=True)
    result = client.post("/taxi/apply", headers=d["auth"], json={**VALID_APPLY, **facts})
    assert result.status_code == 200
    return d, admin, result.json()["id"]


def read_card(client, admin, app_id):
    response = client.get("/admin/taxi-applications?status=all", headers=admin["auth"])
    assert response.status_code == 200
    return next(row for row in response.json() if row["id"] == app_id)


def test_admin_sees_vehicle_facts_without_extra_private_data(client, pending):
    d, admin, app_id = pending
    row = read_card(client, admin, app_id)
    assert re.fullmatch("[0-9a-f]{64}", row["review_version"])
    assert row["review_version"] == read_card(client, admin, app_id)["review_version"]
    car = row["vehicle"]
    assert set(car) == {"make", "model", "color", "year", "seats", "ac", "sedan", "leather", "light_salon", "classes"}
    assert car["color"] == "Белый" and car["year"] == utcnow().year - 2
    assert car["seats"] == 4 and car["ac"] and car["sedan"] and not car["leather"]
    assert "economy" in car["classes"]
    assert not {"vehicle", "review_version"} & client.get("/taxi/application", headers=d["auth"]).json().keys()
    assert client.get("/admin/taxi-applications", headers=d["auth"]).status_code == 403


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("body", [{}, {"review_version": None}])
def test_legacy_decision_cannot_change_resubmitted_application(client, pending, action, body, monkeypatch):
    driver, admin, app_id = pending
    old = read_card(client, admin, app_id)
    updated = client.post("/taxi/apply", headers=driver["auth"], json={
        **VALID_APPLY, "permit_number": "TEST-2026-REVISION",
    })
    assert updated.status_code == 200 and updated.json()["id"] == app_id
    current = read_card(client, admin, app_id)
    assert current["status"] == "pending" and current["review_version"] != old["review_version"]

    calls = []
    monkeypatch.setattr(taxi, "admin_action", lambda *args, **kwargs: calls.append("audit"))
    monkeypatch.setattr(taxi, "push_notification", lambda *args, **kwargs: calls.append("push"))
    monkeypatch.setattr(taxi.taxi_mod, "refresh_permit_from_registry", lambda *args, **kwargs: calls.append("registry"))
    path = f"/admin/taxi-applications/{app_id}/{action}"
    response = client.post(path, headers=admin["auth"], json=body)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "taxi_review_version_required"
    assert read_card(client, admin, app_id) == current
    assert calls == []


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_review_with_malformed_version_preserves_queue(client, pending, action):
    _, admin, app_id = pending
    old = read_card(client, admin, app_id)
    path = f"/admin/taxi-applications/{app_id}/{action}"
    response = client.post(path, headers=admin["auth"], json={"review_version": "invalid"})
    assert response.status_code == 422
    assert read_card(client, admin, app_id) == old


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("change", ["plate", "submission", "photo", "seat"])
def test_outdated_review_must_reload(client, pending, action, change):
    d, admin, app_id = pending
    old = read_card(client, admin, app_id)
    if change == "submission":
        assert client.post("/taxi/apply", headers=d["auth"], json=VALID_APPLY).status_code == 200
    else:
        with Session(engine) as s:
            dp = s.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"])).one()
            if change == "plate":
                dp.car_plate = "А002АА02"
            elif change == "seat":
                dp.seats = 6
            else:
                dp.car_photo_url = "/secure/docs/fixture.jpg"
            s.commit()
    path = f"/admin/taxi-applications/{app_id}/{action}"
    response = client.post(path, headers=admin["auth"], json={"review_version": old["review_version"]})
    assert response.status_code == 409
    row = read_card(client, admin, app_id)
    assert row["status"] == "pending" and row["review_version"] != old["review_version"]
    body = {"review_version": row["review_version"]}
    saved = client.post(path, headers=admin["auth"], json=body)
    assert saved.status_code == 200
    assert read_card(client, admin, app_id)["status"] == ("approved" if action == "approve" else "rejected")
    assert client.post(path, headers=admin["auth"], json=body).status_code == 409


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL row locks")
def test_latest_card_must_still_match_after_waiting_for_profile(client, pending):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import text
    d, admin, app_id = pending
    old = read_card(client, admin, app_id)
    url = f"/admin/taxi-applications/{app_id}/approve"
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as locker:
        dp = locker.exec(select(DriverProfile).where(DriverProfile.user_id == d["id"]).with_for_update()).one()
        result = pool.submit(client.post, url, headers=admin["auth"], json={
            "review_version": old["review_version"], "confirmed_classes": ["comfort"],
        })
        deadline = time.monotonic() + 10
        while not locker.connection().execute(text(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
        )).scalar_one():
            assert not result.done() and time.monotonic() < deadline
            time.sleep(0.02)
        dp.car_color = "Чёрный"
        locker.commit()
        assert result.result(timeout=10).status_code == 409
    changed = read_card(client, admin, app_id)
    assert changed["status"] == "pending"
    assert changed["vehicle"]["color"] == "Чёрный"
