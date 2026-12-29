"""Кабинет партнёра (реклама, План B): тарифы /ad-packages, приватность /ads/mine.

Ключевое — IDOR: партнёр А не видит объявления партнёра Б.
"""
from datetime import timedelta

import pytest
from sqlmodel import Session, select

from app.db import engine
from app.models import Ad, Payment, UserRole


def _make_ad(owner_id, title="Моя реклама", status="draft", package="city"):
    with Session(engine) as s:
        ad = Ad(owner_id=owner_id, title=title, text="текст", status=status, package=package)
        s.add(ad)
        s.commit()
        s.refresh(ad)
        return ad.id


def test_ad_packages_public(client):
    r = client.get("/ad-packages")
    assert r.status_code == 200
    data = r.json()
    codes = {p["code"] for p in data}
    assert {"city", "route", "main"} <= codes
    city = next(p for p in data if p["code"] == "city")
    assert city["amount_kop"] > 0 and city["period_days"] > 0


def test_ads_mine_requires_auth(client):
    assert client.get("/ads/mine").status_code == 401


def test_ads_mine_empty_for_new_user(client, user_factory):
    u = user_factory(name="Партнёр")
    r = client.get("/ads/mine", headers=u["auth"])
    assert r.status_code == 200
    assert r.json() == []


def test_ads_mine_owner_scoped_idor(client, user_factory):
    a = user_factory(name="Партнёр А")
    b = user_factory(name="Партнёр Б")
    ad_id = _make_ad(a["id"], title="Реклама А")
    # А видит своё
    ra = client.get("/ads/mine", headers=a["auth"])
    assert ra.status_code == 200
    mine = ra.json()
    assert [x["id"] for x in mine] == [str(ad_id)]
    assert mine[0]["title"] == "Реклама А"
    assert mine[0]["status"] == "draft"
    assert mine[0]["paid"] is False
    # Б НЕ видит чужое (IDOR закрыт)
    rb = client.get("/ads/mine", headers=b["auth"])
    assert rb.status_code == 200
    assert all(x["id"] != str(ad_id) for x in rb.json())


# ---------- Ф2: создать / править / сабмит ----------

def test_ad_create_makes_draft_and_advertiser(client, user_factory):
    u = user_factory(name="Новый партнёр")
    r = client.post("/ads", headers=u["auth"], json={"title": "Кафе у дороги", "package": "city"})
    assert r.status_code == 200
    ad = r.json()
    assert ad["status"] == "draft"
    assert ad["package"] == "city" and ad["budget_kop"] > 0
    # появилось в моих
    mine = client.get("/ads/mine", headers=u["auth"]).json()
    assert any(x["id"] == ad["id"] for x in mine)


def test_ad_create_empty_title_422(client, user_factory):
    u = user_factory()
    assert client.post("/ads", headers=u["auth"], json={"title": "  "}).status_code == 422


def test_ad_update_own_only(client, user_factory):
    a = user_factory(name="Владелец")
    b = user_factory(name="Чужой")
    ad = client.post("/ads", headers=a["auth"], json={"title": "Черновик", "package": "city"}).json()
    # владелец правит
    r = client.post(f"/ads/{ad['id']}", headers=a["auth"], json={"title": "Обновлён", "package": "route"})
    assert r.status_code == 200 and r.json()["title"] == "Обновлён" and r.json()["package"] == "route"
    # чужой не может — 404 (не раскрываем существование)
    assert client.post(f"/ads/{ad['id']}", headers=b["auth"], json={"title": "Взлом"}).status_code == 404


def test_ad_submit_flow(client, user_factory):
    u = user_factory(name="Партнёр")
    ad = client.post("/ads", headers=u["auth"], json={"title": "На модерацию", "package": "city"}).json()
    r = client.post(f"/ads/{ad['id']}/submit", headers=u["auth"])
    assert r.status_code == 200 and r.json()["status"] == "pending_review"
    # повторный сабмит уже на модерации → 409 (не редактируемо)
    assert client.post(f"/ads/{ad['id']}/submit", headers=u["auth"]).status_code == 409
    # редактировать на модерации нельзя
    assert client.post(f"/ads/{ad['id']}", headers=u["auth"], json={"title": "x"}).status_code == 409


def test_ad_submit_requires_package(client, user_factory):
    u = user_factory()
    ad = client.post("/ads", headers=u["auth"], json={"title": "Без тарифа"}).json()
    assert client.post(f"/ads/{ad['id']}/submit", headers=u["auth"]).status_code == 422


# ---------- Ф3: модерация (админ) ----------

def _pending_ad(client, owner_auth):
    ad = client.post("/ads", headers=owner_auth, json={"title": "Кафе", "package": "city"}).json()
    client.post(f"/ads/{ad['id']}/submit", headers=owner_auth)
    return ad["id"]


def test_admin_approve(client, user_factory):
    owner = user_factory(name="Партнёр")
    admin = user_factory(name="Админ", role=UserRole.admin)
    ad_id = _pending_ad(client, owner["auth"])
    r = client.post(f"/admin/ads/{ad_id}/approve", headers=admin["auth"], json={"erid": "2Ru-TEST"})
    assert r.status_code == 200 and r.json()["status"] == "active"
    # владелец видит active
    mine = client.get("/ads/mine", headers=owner["auth"]).json()
    assert next(x for x in mine if x["id"] == str(ad_id))["status"] == "active"


def test_admin_reject_with_reason(client, user_factory):
    owner = user_factory(name="Партнёр")
    admin = user_factory(name="Админ", role=UserRole.admin)
    ad_id = _pending_ad(client, owner["auth"])
    r = client.post(f"/admin/ads/{ad_id}/reject", headers=admin["auth"], json={"reason": "Нет маркировки erid"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    # владелец видит причину и снова может редактировать
    mine = client.get("/ads/mine", headers=owner["auth"]).json()
    row = next(x for x in mine if x["id"] == str(ad_id))
    assert row["status"] == "rejected" and row["reject_reason"] == "Нет маркировки erid"
    assert client.post(f"/ads/{ad_id}", headers=owner["auth"], json={"title": "Исправлено", "package": "city"}).status_code == 200


def test_moderation_admin_only(client, user_factory):
    owner = user_factory(name="Партнёр")
    ad_id = _pending_ad(client, owner["auth"])
    # обычный юзер не модерирует
    assert client.post(f"/admin/ads/{ad_id}/approve", headers=owner["auth"], json={}).status_code == 403
    assert client.post(f"/admin/ads/{ad_id}/reject", headers=owner["auth"], json={"reason": "x"}).status_code == 403


# ---------- Ф4: оплата своего размещения ----------

def test_ad_pay_gates_visibility(client, user_factory):
    owner = user_factory(name="Партнёр")
    admin = user_factory(name="Админ", role=UserRole.admin)
    ad = client.post("/ads", headers=owner["auth"], json={"title": "Кафе Плюс", "package": "city"}).json()
    client.post(f"/ads/{ad['id']}/submit", headers=owner["auth"])
    client.post(f"/admin/ads/{ad['id']}/approve", headers=admin["auth"], json={"erid": "2RuXm7T1z5k"})
    # одобрено, но НЕ оплачено → в публичной выдаче /ads НЕТ
    assert all(x["id"] != ad["id"] for x in client.get("/ads").json())
    assert next(x for x in client.get("/ads/mine", headers=owner["auth"]).json() if x["id"] == ad["id"])["paid"] is False
    # партнёр создаёт заявку на оплату
    pay = client.post(f"/ads/{ad['id']}/pay", headers=owner["auth"])
    assert pay.status_code == 200 and pay.json()["amount_kop"] > 0
    pid = pay.json()["payment_id"]
    # пока не подтверждено — всё ещё не видно
    assert all(x["id"] != ad["id"] for x in client.get("/ads").json())
    # админ подтверждает оплату → объявление в эфире
    assert client.post(f"/admin/payments/{pid}/confirm", headers=admin["auth"]).status_code == 200
    assert any(x["id"] == ad["id"] for x in client.get("/ads").json())
    assert next(x for x in client.get("/ads/mine", headers=owner["auth"]).json() if x["id"] == ad["id"])["paid"] is True


def test_ad_pay_reanchors_window_from_payment(client, user_factory):
    """Срок показа — от ОПЛАТЫ, не от одобрения: даже если окно от одобрения истекло
    до оплаты, подтверждение оплаты даёт свежий период и объявление выходит в эфир."""
    from datetime import timedelta
    from app.timeutil import utcnow
    owner = user_factory(name="Партнёр")
    admin = user_factory(name="Админ", role=UserRole.admin)
    ad = client.post("/ads", headers=owner["auth"], json={"title": "Кафе Срок", "package": "city"}).json()
    client.post(f"/ads/{ad['id']}/submit", headers=owner["auth"])
    client.post(f"/admin/ads/{ad['id']}/approve", headers=admin["auth"], json={"erid": "2RuTm7T1z5k"})
    # «Партнёр оплатил поздно»: окно от одобрения уже в прошлом.
    with Session(engine) as s:
        row = s.get(Ad, int(ad["id"]))
        row.starts_at = utcnow() - timedelta(days=40)
        row.ends_at = utcnow() - timedelta(days=10)
        s.add(row); s.commit()
    pid = client.post(f"/ads/{ad['id']}/pay", headers=owner["auth"]).json()["payment_id"]
    assert client.post(f"/admin/payments/{pid}/confirm", headers=admin["auth"]).status_code == 200
    # В эфире: оплата переставила окно на «сейчас + период» (без фикса окно осталось бы в прошлом → не видно).
    assert any(x["id"] == ad["id"] for x in client.get("/ads").json())
    with Session(engine) as s:
        assert s.get(Ad, int(ad["id"])).ends_at > utcnow()


def test_ad_pay_before_approval_409(client, user_factory):
    owner = user_factory()
    ad = client.post("/ads", headers=owner["auth"], json={"title": "Рано", "package": "city"}).json()
    assert client.post(f"/ads/{ad['id']}/pay", headers=owner["auth"]).status_code == 409  # ещё draft


def test_ad_pay_others_404(client, user_factory):
    a = user_factory()
    b = user_factory()
    ad = client.post("/ads", headers=a["auth"], json={"title": "Чужое", "package": "city"}).json()
    assert client.post(f"/ads/{ad['id']}/pay", headers=b["auth"]).status_code == 404



def _approved_placement(client, owner, admin, cities="Уфа"):
    created = client.post("/ads", headers=owner["auth"], json={
        "title": "Синтетическое объявление", "package": "city", "cities": cities,
    })
    assert created.status_code == 200, created.text
    ad_id = int(created.json()["id"])
    assert client.post(f"/ads/{ad_id}/submit", headers=owner["auth"]).status_code == 200
    approve = client.post(f"/admin/ads/{ad_id}/approve", headers=admin["auth"], json={"erid": "2RuXm7T1z5k"})
    assert approve.status_code == 200, approve.text
    return ad_id


def _request_placement_invoice(client, owner, admin, ad_id, renewal):
    if renewal:
        first = client.post(f"/ads/{ad_id}/pay", headers=owner["auth"])
        assert first.status_code == 200, first.text
        paid = client.post(f"/admin/payments/{first.json()['payment_id']}/confirm", headers=admin["auth"])
        assert paid.status_code == 200, paid.text
    action = "renew" if renewal else "pay"
    response = client.post(f"/ads/{ad_id}/{action}", headers=owner["auth"])
    assert response.status_code == 200, response.text
    return action, response.json()


@pytest.mark.parametrize("renewal", [False, True])
def test_issued_ad_invoice_holds_quote_until_manual_rejection(client, user_factory, monkeypatch, renewal):
    from app.routers import ads

    notices = []
    monkeypatch.setattr(ads, "notify_admin_telegram", lambda text, **kwargs: notices.append(text))
    AD_PACKAGES = ads.AD_PACKAGES
    monkeypatch.setitem(AD_PACKAGES, "city", dict(AD_PACKAGES["city"], amount_kop=18150))
    owner, admin = user_factory(), user_factory(role=UserRole.admin)
    ad_id = _approved_placement(client, owner, admin, "Уфа,Казань")
    assert any("· 181,50 ₽\n" in text for text in notices)
    action, invoice = _request_placement_invoice(client, owner, admin, ad_id, renewal)
    assert invoice["amount_kop"] == 18150
    assert "Сумма: 181,50 ₽\n" in notices[-1]
    assert client.post(f"/ads/{ad_id}/{action}", headers=owner["auth"]).json() == invoice
    assert client.post(f"/admin/ads/{ad_id}/reject", headers=admin["auth"], json={"reason": "Текст"}).status_code == 200

    different_package = client.post(f"/ads/{ad_id}", headers=owner["auth"], json={
        "title": "Другой", "package": "route", "cities": "Уфа",
    })
    assert different_package.status_code == 409
    assert different_package.json()["detail"]["code"] == "ad_invoice_pending"
    new_catalog = dict(AD_PACKAGES["city"], period_days=90, placements="tripDetails", amount_kop=700)
    monkeypatch.setitem(AD_PACKAGES, "city", new_catalog)
    same_package = client.post(f"/ads/{ad_id}", headers=owner["auth"], json={
        "title": "Текст уточнён", "package": "city", "cities": "Уфа, Казань",
    })
    assert same_package.status_code == 200, same_package.text
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        assert (ad.title, ad.budget_kop, ad.period_days, ad.placements) == (
            "Текст уточнён", invoice["amount_kop"], 30, "nearby,profile",
        )
        assert ad.cities == "Уфа,Казань"
        assert session.get(Payment, invoice["payment_id"]).status == "pending"

    cancelled = client.post(f"/admin/payments/{invoice['payment_id']}/reject", headers=admin["auth"])
    assert cancelled.json()["status"] == "canceled"
    updated = client.post(f"/ads/{ad_id}", headers=owner["auth"], json={"package": "route"})
    assert updated.status_code == 200, updated.text
    assert client.post(f"/ads/{ad_id}/submit", headers=owner["auth"]).status_code == 200
    assert client.post(f"/admin/ads/{ad_id}/approve", headers=admin["auth"], json={}).status_code == 200
    next_invoice = client.post(f"/ads/{ad_id}/{action}", headers=owner["auth"])
    assert next_invoice.status_code == 200, next_invoice.text
    assert next_invoice.json()["payment_id"] != invoice["payment_id"]
    assert next_invoice.json()["amount_kop"] == AD_PACKAGES["route"]["amount_kop"]


@pytest.mark.parametrize("renewal", [False, True])
@pytest.mark.parametrize("legacy_conflict", ["amount_changed", "extra_pending"])
def test_legacy_ad_invoice_conflict_stays_pending_for_reconciliation(
        client, user_factory, renewal, legacy_conflict):
    owner, admin = user_factory(), user_factory(role=UserRole.admin)
    ad_id = _approved_placement(client, owner, admin)
    action, invoice = _request_placement_invoice(client, owner, admin, ad_id, renewal)
    payment_id = invoice["payment_id"]
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        before = (ad.starts_at, ad.ends_at)
        if legacy_conflict == "amount_changed":
            ad.budget_kop += 1
        else:
            old_tier = "renew" if renewal else ""
            session.add(Payment(ad_id=ad_id, user_id=owner["id"], purpose="ad", tier=old_tier,
                                amount_kop=invoice["amount_kop"]))
        session.commit()

    repeat = client.post(f"/ads/{ad_id}/{action}", headers=owner["auth"])
    assert repeat.status_code == 409
    assert repeat.json()["detail"]["code"] == "ad_invoice_pending"
    confirm = client.post(f"/admin/payments/{payment_id}/confirm", headers=admin["auth"])
    assert confirm.status_code == 409
    assert confirm.json()["detail"]["code"] == "ad_invoice_conflict"
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        assert (ad.starts_at, ad.ends_at) == before
        pending = session.exec(select(Payment).where(
            Payment.ad_id == ad_id, Payment.purpose == "ad", Payment.status == "pending",
        )).all()
        assert len(pending) == (2 if legacy_conflict == "extra_pending" else 1)
        assert any(payment.id == payment_id and payment.settled_at is None for payment in pending)


def test_admin_ad_content_edit_without_terms_preserves_renewal(client, user_factory):
    owner, admin = user_factory(), user_factory(role=UserRole.admin)
    ad_id = _approved_placement(client, owner, admin, "Уфа, Казань")
    _, invoice = _request_placement_invoice(client, owner, admin, ad_id, renewal=True)
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        before = (ad.starts_at, ad.ends_at, ad.period_days, ad.placements, ad.cities)
    change = client.post(f"/admin/ads/{ad_id}", headers=admin["auth"], json={"placements": "tripDetails"})
    assert change.status_code == 409
    for fields in ({}, {"cities": "Уфа,Казань", "placements": "nearby, profile"}):
        content = client.post(f"/admin/ads/{ad_id}", headers=admin["auth"], json={
            "title": "Уточнённое название", "erid": "2RuXm7T1z5k", **fields,
        })
        assert content.status_code == 200, content.text
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        assert (ad.starts_at, ad.ends_at, ad.period_days, ad.placements, ad.cities) == before
        assert session.get(Payment, invoice["payment_id"]).status == "pending"


@pytest.mark.parametrize("approval_channel", ["http", "telegram"])
def test_readvertisement_approval_never_consumes_paid_remaining_days(
        client, user_factory, monkeypatch, approval_channel):
    owner, admin = user_factory(), user_factory(role=UserRole.admin)
    ad_id = _approved_placement(client, owner, admin)
    _, invoice = _request_placement_invoice(client, owner, admin, ad_id, renewal=True)
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        before = (ad.starts_at, ad.ends_at, ad.period_days)

    def approve():
        if approval_channel == "telegram":
            from test_tg_admin_payment_buttons_tell_the_truth import _нажать

            assert any("Одобрена реклама" in t for t in _нажать(monkeypatch, "ad:ok", ad_id))
        else:
            response = client.post(f"/admin/ads/{ad_id}/approve", headers=admin["auth"], json={})
            assert response.status_code == 200, response.text

    approve()
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        assert (ad.starts_at, ad.ends_at) == before[:2]
    payment = client.post(f"/admin/payments/{invoice['payment_id']}/confirm", headers=admin["auth"])
    assert payment.status_code == 200, payment.text
    approve()
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        assert (ad.starts_at, ad.ends_at) == (before[0], before[1] + timedelta(days=before[2]))


def test_confirmation_does_not_publish_ad_awaiting_new_moderation(client, user_factory):
    owner, admin = user_factory(), user_factory(role=UserRole.admin)
    ad_id = _approved_placement(client, owner, admin)
    _, invoice = _request_placement_invoice(client, owner, admin, ad_id, renewal=False)
    assert client.post(f"/admin/ads/{ad_id}/reject", headers=admin["auth"], json={"reason": "Текст"}).status_code == 200
    assert client.post(f"/ads/{ad_id}", headers=owner["auth"], json={"title": "Текст уточнён", "package": "city"}).status_code == 200
    assert client.post(f"/ads/{ad_id}/submit", headers=owner["auth"]).status_code == 200

    confirm = client.post(f"/admin/payments/{invoice['payment_id']}/confirm", headers=admin["auth"])
    assert confirm.status_code == 200, confirm.text
    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        assert ad.status == "pending_review"
        paid_until = ad.ends_at
        assert session.get(Payment, invoice["payment_id"]).status == "succeeded"
    assert client.post(f"/admin/ads/{ad_id}/approve", headers=admin["auth"], json={}).status_code == 200
    with Session(engine) as session:
        assert session.get(Ad, ad_id).ends_at == paid_until



@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("case", ["issue_before_edit", "confirm_before_approval", "approval_before_confirm"])
def test_ad_quote_and_paid_period_are_serialized(client, user_factory, monkeypatch, case):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from time import monotonic, sleep

    from fastapi import HTTPException
    from sqlalchemy import text

    from app.models import User
    from app.routers import ads, payments

    monkeypatch.setattr(ads, "notify_admin_telegram", lambda *a, **kw: None)
    monkeypatch.setattr(ads, "notify_ad_decision", lambda *a, **kw: None)
    monkeypatch.setattr(payments, "_tell_about_payment", lambda *a, **kw: None)
    owner, admin = user_factory(), user_factory(role=UserRole.admin)
    ad_id = _approved_placement(client, owner, admin)
    if case == "issue_before_edit":
        def issue(session):
            return ads.ad_pay(ad_id, session.get(User, owner["id"]), session)["payment_id"]

        def edit(session):
            with pytest.raises(HTTPException) as conflict:
                ads.admin_update_ad(ad_id, ads.AdIn(placements="tripDetails"), session.get(User, admin["id"]), session)
            return conflict.value.detail["code"]

        first_action, second_action = issue, edit
    else:
        _, invoice = _request_placement_invoice(client, owner, admin, ad_id, renewal=True)

        def confirm(session):
            return payments.confirm_manual_payment(session, invoice["payment_id"])[0]

        def approve(session):
            return ads.admin_approve_ad(ad_id, ads.AdApproveIn(), session.get(User, admin["id"]), session).status

        first_action, second_action = ((confirm, approve) if case == "confirm_before_approval"
                                       else (approve, confirm))
    started = Queue(maxsize=1)

    def second_request():
        with Session(engine) as session:
            session.execute(text("SET LOCAL lock_timeout = '8s'"))
            started.put(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            return second_action(session)

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as first, Session(engine) as observer:
        ad = first.get(Ad, ad_id, with_for_update=True, populate_existing=True)
        starts_at, ends_at, days = ad.starts_at, ad.ends_at, ad.period_days
        first_pid = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
        second = pool.submit(second_request)
        try:
            second_pid = started.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                blockers = observer.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": second_pid}).scalar_one()
                if first_pid in blockers:
                    break
                assert not second.done()
                sleep(0.02)
            else:
                pytest.fail("The second action did not wait for the held ad row")
            first_result = first_action(first)
            second_result = second.result(timeout=10)
        finally:
            first.rollback()

    with Session(engine) as session:
        ad = session.get(Ad, ad_id)
        assert ad.placements == "nearby,profile"
        assert ad.starts_at == starts_at
        if case == "issue_before_edit":
            assert second_result == "ad_invoice_pending"
            assert session.get(Payment, first_result).status == "pending"
            assert ad.ends_at == ends_at
        else:
            assert {first_result, second_result} == {"active", "confirmed"}
            assert session.get(Payment, invoice["payment_id"]).status == "succeeded"
            assert ad.ends_at == ends_at + timedelta(days=days)
