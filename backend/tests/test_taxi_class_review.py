"""Новая заявка, явное подтверждение и повторный осмотр машины."""
import pytest
from sqlmodel import Session, select

from app.db import engine
from app.models import DriverProfile
from app.timeutil import utcnow
from test_taxi_vehicle_review import pending as pending, read_card


def profile(driver):
    with Session(engine) as s:
        return s.exec(select(DriverProfile).where(DriverProfile.user_id == driver["id"])).one()


def approve(client, case, **body):
    _, admin, app_id = case
    return client.post(f"/admin/taxi-applications/{app_id}/approve", headers=admin["auth"], json=body)


def version(client, case):
    return read_card(client, case[1], case[2])["review_version"]


@pytest.mark.parametrize("body", [None, {}, {"car_class": "economy"}, {"car_ac": True}])
def test_old_approval_is_refused_and_fresh_approval_grants_economy(client, pending, body):
    d, admin, app_id = pending
    assert profile(d).car_classes_available == "economy"
    assert read_card(client, admin, app_id)["class_review_supported"] is True
    with Session(engine) as s:
        old = profile(d)
        old.car_classes_available = "economy,comfort,business"
        old.car_class = "business"
        old.car_premium_verified = True
        s.add(old)
        s.commit()
    r = client.post(f"/admin/taxi-applications/{app_id}/approve", headers=admin["auth"], json=body)
    assert r.status_code == 409
    assert read_card(client, admin, app_id)["status"] == "pending"
    assert profile(d).car_class == "business"
    fresh = version(client, pending)
    assert approve(client, pending, review_version=fresh, **(body or {})).status_code == 200
    p = profile(d)
    assert p.car_class == p.car_classes_available == "economy"
    assert not p.car_premium_verified


@pytest.mark.parametrize("body", [
    {"car_class": "comfort"}, {"confirmed_classes": ["comfort"]},
    {"car_class": "business", "car_premium_verified": True},
])
def test_no_upgrade_without_current_card(client, pending, body):
    assert approve(client, pending, **body).status_code == 409
    assert profile(pending[0]).car_classes_available == "economy"


@pytest.mark.parametrize("body", [
    {"confirmed_classes": ["minivan"]},
    {"confirmed_classes": ["comfort"], "car_ac": False},
    {"confirmed_classes": ["business"], "car_leather": True},
    {"confirmed_classes": ["business"], "car_premium_verified": True},
    {"confirmed_classes": [], "car_clean": False},
    {"confirmed_classes": ["comfort"], "car_year": utcnow().year + 2},
    {"confirmed_classes": [], "seats": 9},
    {"confirmed_classes": ["comfort"], "car_class": "economy"},
])
def test_review_checks_facts_and_rolls_back(client, pending, body):
    old = version(client, pending)
    assert approve(client, pending, review_version=old, **body).status_code == 400
    assert version(client, pending) == old
    assert profile(pending[0]).car_classes_available == "economy"


def test_approved_edit_is_not_another_admission(client, pending, monkeypatch):
    d, admin, app_id = pending
    v = version(client, pending)
    assert approve(client, pending, review_version=v, confirmed_classes=["comfort"]).status_code == 200
    assert profile(d).car_classes_available == "economy,comfort"
    calls = []
    monkeypatch.setattr("app.routers.taxi.push_notification", lambda *a, **kw: calls.append("push"))
    monkeypatch.setattr("app.routers.taxi.taxi_mod.refresh_permit_from_registry",
                        lambda *a, **kw: calls.append("registry"))
    assert approve(client, pending, review_version=v, confirmed_classes=[]).status_code == 409
    admitted_at = read_card(client, admin, app_id)["reviewed_at"]
    current = version(client, pending)
    assert approve(client, pending).status_code == 409
    assert approve(client, pending, review_version=current).status_code == 200
    assert version(client, pending) == current
    assert approve(client, pending, review_version=current, confirmed_classes=[]).status_code == 200
    assert profile(d).car_class == profile(d).car_classes_available == "economy"
    assert approve(client, pending, review_version=current, confirmed_classes=["comfort"]).status_code == 409
    assert read_card(client, admin, app_id)["status"] == "approved"
    assert read_card(client, admin, app_id)["reviewed_at"] == admitted_at
    assert not calls


@pytest.mark.parametrize("change", [{"car_plate": "А001АА02"}, {"seats": 6}, {"car_color": "Чёрный"}])
def test_change_requires_fresh_review(client, pending, change):
    d, _, _ = pending
    assert approve(client, pending, review_version=version(client, pending),
                   confirmed_classes=["comfort", "business"], car_leather=True,
                   car_premium_verified=True).status_code == 200
    assert profile(d).car_classes_available == "economy,comfort,business"
    before = version(client, pending)
    vehicle = dict(car_color="Белый", seats=4)
    assert client.post("/driver/profile", headers=d["auth"], json=vehicle).status_code == 200
    assert profile(d).car_class == "business"
    vehicle.update(change)
    assert client.post("/driver/profile", headers=d["auth"], json=vehicle).status_code == 200
    p = profile(d)
    assert p.car_classes_available == p.car_class == "economy" and not p.car_premium_verified
    assert approve(client, pending, review_version=before, confirmed_classes=["comfort"]).status_code == 409
    if "seats" not in change:
        assert p.car_year is None and not p.car_ac and not p.car_leather
    chosen = ["comfort", "minivan"] if "seats" in change else ["comfort"]
    assert approve(client, pending, review_version=version(client, pending), confirmed_classes=chosen,
                   car_year=utcnow().year, car_ac=True).status_code == 200
    assert profile(d).car_classes_available == ",".join(["economy", *chosen])


def test_initial_vehicle_entry_cannot_inherit_old_classes(client, pending):
    d, _, _ = pending
    with Session(engine) as s:
        dp = profile(d)
        dp.car_color = ""
        dp.car_classes_available = "economy,business"
        dp.car_class = "business"
        dp.car_premium_verified = True
        s.add(dp)
        s.commit()
    assert client.post("/driver/profile", headers=d["auth"], json={"car_make": "Lada"}).status_code == 200
    p = profile(d)
    assert p.car_class == p.car_classes_available == "economy" and not p.car_premium_verified


def test_future_model_year_cannot_bypass_classifier(client, pending):
    from test_taxi_gate import VALID_APPLY
    d, _, _ = pending
    future = utcnow().year + 2
    assert client.post("/taxi/apply", headers=d["auth"],
                       json={**VALID_APPLY, "car_year": future}).status_code == 400
    with Session(engine) as s:
        dp = profile(d)
        dp.car_year = future
        s.add(dp)
        s.commit()
    assert approve(client, pending, review_version=version(client, pending),
                   confirmed_classes=["comfort"]).status_code == 400
    assert profile(d).car_classes_available == "economy"


def test_driver_cannot_enable_a_class_by_changing_preferences(client, pending):
    d, _, _ = pending
    assert approve(client, pending, review_version=version(client, pending), confirmed_classes=[]).status_code == 200
    result = client.post("/taxi/classes", headers=d["auth"],
                         json={"car_classes_enabled": ["comfort"], "confirmed_classes": ["comfort"]})
    assert result.status_code == 200
    row = next(c for c in result.json()["classes"] if c["car_class"] == "comfort")
    assert row["available"] is False and row["enabled"] is False and row["missing"] == []
    assert profile(d).car_classes_available == "economy"
