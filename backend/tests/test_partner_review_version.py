from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest
from sqlmodel import Session

from app.db import engine
from app.models import Coupon, Partner, UserRole
from app.routers import coupons
from app.timeutil import utcnow
from conftest import partner_review_version


def test_legacy_or_stale_decision_cannot_change_partner_or_send_notification(client, user_factory, monkeypatch):
    owner = user_factory(name="Владелец")
    admin = user_factory(name="Администратор", role=UserRole.admin)
    admin_headers = admin["auth"]
    owner_headers = owner["auth"]
    submitted = {"name": "Кафе", "city": "Уфа", "address": "Ленина 10"}
    created = client.post("/partner", headers=owner_headers, json=submitted)
    assert created.status_code == 200, created.text
    partner_id = created.json()["id"]
    with Session(engine) as session:
        partner = session.get(Partner, partner_id)
        partner.subscription_until = utcnow() + timedelta(days=30)
        coupon = Coupon(partner_id=partner_id, title="Кофе", city="Уфа", status="active", review="approved")
        session.add(coupon)
        session.commit()
        session.refresh(coupon)
        coupon_id = coupon.id

    notices = []
    monkeypatch.setattr("app.routers.coupons.push_notification", lambda *args, **kwargs: notices.append(args[3]))
    root = f"/admin/partners/{partner_id}"
    initial = partner_review_version(client, admin_headers, partner_id)
    for action, options in [("approve", {}), ("reject", {"json": {"reason": "Проверь адрес"}})]:
        assert client.post(f"{root}/{action}", headers=admin_headers, **options).status_code == 409
    assert client.post(f"{root}/approve", headers=owner_headers, json={"review_version": initial}).status_code == 403
    assert notices == []

    # Even when text returns to the original value, an older displayed version is stale.
    for address in ("Ленина 12", "Ленина 10"):
        edit = client.post(f"/partner/{partner_id}", headers=owner_headers, json={**submitted, "address": address})
        assert edit.status_code == 200, edit.text
    fresh = partner_review_version(client, admin_headers, partner_id)
    assert fresh > initial
    assert client.post(f"{root}/approve", headers=admin_headers, json={"review_version": initial}).status_code == 409
    assert client.get(f"/coupons/{coupon_id}").status_code == 404

    approved = client.post(f"{root}/approve", headers=admin_headers, json={"review_version": fresh})
    assert approved.status_code == 200, approved.text
    assert approved.json()["review_version"] > fresh
    stale = client.post(f"{root}/reject", headers=admin_headers, json={"review_version": fresh, "reason": "Старое решение"})
    assert stale.status_code == 409
    assert client.get(f"/coupons/{coupon_id}").status_code == 200
    assert notices == ["Бизнес одобрен"]

    rejected = client.post(
        f"{root}/reject", headers=admin_headers,
        json={"review_version": approved.json()["review_version"], "reason": "Новая причина"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["reject_reason"] == "Новая причина"
    assert client.get(f"/coupons/{coupon_id}").status_code == 404
    assert notices == ["Бизнес одобрен", "Бизнес отклонён"]


def test_simultaneous_decisions_share_one_winning_revision(client, user_factory, monkeypatch):
    if engine.dialect.name != "postgresql":
        pytest.skip("Independent concurrent moderation transactions use PostgreSQL")
    owner = user_factory(name="Владелец")
    admin = user_factory(name="Администратор", role=UserRole.admin)
    created = client.post("/partner", headers=owner["auth"], json={"name": "Кафе", "city": "Уфа"})
    assert created.status_code == 200, created.text
    partner_id = created.json()["id"]
    version = partner_review_version(client, admin["auth"], partner_id)
    barrier = Barrier(2)
    notices = []
    monkeypatch.setattr("app.routers.coupons.push_notification", lambda *args, **kwargs: notices.append(args[3]))

    def submit(action):
        barrier.wait(timeout=10)
        return client.post(f"/admin/partners/{partner_id}/{action}", headers=admin["auth"],
                           json={"review_version": version, "reason": "Версия проверяется"})

    with ThreadPoolExecutor(max_workers=2) as executor:
        replies = list(executor.map(submit, ("approve", "reject")))
    assert sorted(reply.status_code for reply in replies) == [200, 409]
    winner = next(reply.json() for reply in replies if reply.status_code == 200)
    assert partner_review_version(client, admin["auth"], partner_id) == winner["review_version"]
    assert notices == ["Бизнес одобрен" if winner["status"] == "active" else "Бизнес отклонён"]


@pytest.mark.parametrize("winner", ["owner", "admin"])
def test_owner_edit_and_moderation_cannot_commit_the_same_version(client, user_factory, monkeypatch, winner):
    if engine.dialect.name != "postgresql":
        pytest.skip("Independent concurrent moderation transactions use PostgreSQL")
    owner = user_factory(name="Владелец")
    admin = user_factory(name="Администратор", role=UserRole.admin)
    form = {"name": "Кафе", "city": "Уфа", "address": "Ленина 10"}
    created = client.post("/partner", headers=owner["auth"], json=form)
    assert created.status_code == 200, created.text
    partner_id = created.json()["id"]
    version = partner_review_version(client, admin["auth"], partner_id)
    before_write = Barrier(2)
    winner_finished = Event()
    update = coupons._update_partner_revision

    def race(session, partner, review_version, changes):
        actor = "owner" if "address" in changes else "admin"
        before_write.wait(timeout=10)
        if actor != winner:
            assert winner_finished.wait(timeout=10)
        return update(session, partner, review_version, changes)

    monkeypatch.setattr(coupons, "_update_partner_revision", race)
    notices = []
    monkeypatch.setattr(coupons, "push_notification", lambda *args, **kwargs: notices.append(args[3]))

    def submit(actor):
        try:
            if actor == "owner":
                return client.post(f"/partner/{partner_id}", headers=owner["auth"],
                                   json={**form, "address": "Ленина 12"})
            return client.post(f"/admin/partners/{partner_id}/approve", headers=admin["auth"],
                               json={"review_version": version})
        finally:
            if actor == winner:
                winner_finished.set()

    actors = ("owner", "admin")
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = dict(zip(actors, executor.map(submit, actors)))
    assert results[winner].status_code == 200
    assert results["admin" if winner == "owner" else "owner"].status_code == 409
    assert partner_review_version(client, admin["auth"], partner_id) == version + 1
    partner = client.get("/partner/me", headers=owner["auth"]).json()["partner"]
    assert (partner["status"], partner["address"]) == (
        ("pending", "Ленина 12") if winner == "owner" else ("active", "Ленина 10")
    )
    assert notices == (["Бизнес одобрен"] if winner == "admin" else [])
