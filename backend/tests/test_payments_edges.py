"""Regression tests for payment edge cases and admin payment actions."""

from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Ad, LedgerEntry, Payment, Ride, UserRole

from test_flows import _publish


def test_donate_bounds_mock_success_and_admin_summary(client, user_factory):
    user = user_factory("DonateUser")

    assert client.post("/donate", headers=user["auth"], json={"amount": 9}).status_code == 400
    assert client.post("/donate", headers=user["auth"], json={"amount": 100001}).status_code == 400

    ok = client.post("/donate", headers=user["auth"], json={"amount": 123})
    assert ok.status_code == 200
    assert ok.json()["status"] == "succeeded"

    assert client.get("/admin/payments/summary", headers=user["auth"]).status_code == 403
    admin = user_factory("DonateAdmin", role=UserRole.admin)
    summary = client.get("/admin/payments/summary", headers=admin["auth"])
    assert summary.status_code == 200
    assert summary.json()["donate"]["count"] >= 1
    assert summary.json()["donate"]["sum_rub"] >= 123


def test_sbp_donate_can_be_rejected_by_admin(client, user_factory):
    user = user_factory("SbpDonateUser")
    admin = user_factory("SbpDonateAdmin", role=UserRole.admin)
    old_provider, old_phone, old_bank, old_name = (
        settings.payments_provider,
        settings.sbp_phone,
        settings.sbp_bank,
        settings.sbp_name,
    )
    settings.payments_provider = "sbp_manual"
    settings.sbp_phone = "+79990000001"
    settings.sbp_bank = "TestBank"
    settings.sbp_name = "Test Receiver"
    try:
        created = client.post("/donate", headers=user["auth"], json={"amount": 77})
        assert created.status_code == 200
        body = created.json()
        assert body["status"] == "pending"
        assert body["method"] == "sbp_manual"
        payment_id = body["payment_id"]

        pending = client.get("/admin/payments/pending", headers=admin["auth"])
        assert pending.status_code == 200
        assert any(row["payment_id"] == payment_id and row["purpose"] == "donate" for row in pending.json())

        assert client.post(f"/admin/payments/{payment_id}/reject", headers=user["auth"]).status_code == 403
        rejected = client.post(f"/admin/payments/{payment_id}/reject", headers=admin["auth"])
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "canceled"

        with Session(engine) as session:
            assert session.get(Payment, payment_id).status == "canceled"
    finally:
        settings.payments_provider = old_provider
        settings.sbp_phone = old_phone
        settings.sbp_bank = old_bank
        settings.sbp_name = old_name


def test_admin_confirm_ad_payment_publishes_ad(client, user_factory):
    owner = user_factory("AdPaymentOwner")
    admin = user_factory("AdPaymentAdmin", role=UserRole.admin)
    driver = user_factory("AdPaymentDriver", role=UserRole.driver)
    with Session(engine) as session:
        ad = Ad(
            partner_name="Local Partner",
            title="Airport transfer",
            text="Safe ride",
            erid="test-erid",
            status="draft",
            created_by=owner["id"],
        )
        session.add(ad)
        session.commit()
        session.refresh(ad)
        payment = Payment(user_id=owner["id"], purpose="ad", ad_id=ad.id, amount_kop=9900)
        session.add(payment)
        session.commit()
        session.refresh(payment)
        payment_id = payment.id
        ad_id = ad.id

    confirm_url = f"/admin/payments/{payment_id}/confirm"
    for non_admin in (owner, driver):
        denied = client.post(confirm_url, headers=non_admin["auth"])
        assert denied.status_code == 403, denied.text
        with Session(engine) as session:
            assert session.get(Payment, payment_id).status == "pending"
            assert session.get(Ad, ad_id).status == "draft"

    confirm = client.post(confirm_url, headers=admin["auth"])
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["status"] == "succeeded"
    assert client.post("/admin/payments/99999999/confirm", headers=admin["auth"]).status_code == 404

    with Session(engine) as session:
        payment = session.get(Payment, payment_id)
        assert payment is not None
        assert (payment.status, payment.purpose, payment.ad_id) == ("succeeded", "ad", ad_id)
        assert (payment.user_id, payment.amount_kop) == (owner["id"], 9900)
        ad = session.get(Ad, ad_id)
        assert ad is not None
        assert (ad.status, ad.created_by) == ("active", owner["id"])


def test_rejected_sbp_boost_does_not_boost_ride(client, user_factory):
    driver = user_factory("RejectBoostDriver", role=UserRole.driver)
    admin = user_factory("RejectBoostAdmin", role=UserRole.admin)
    ride = _publish(client, driver, frm="RejectCity", to="Ufa")
    old_provider, old_phone = settings.payments_provider, settings.sbp_phone
    settings.payments_provider = "sbp_manual"
    settings.sbp_phone = "+79990000002"
    try:
        created = client.post("/boost/create", headers=driver["auth"], json={"ride_id": ride["id"], "tier": "quick"})
        assert created.status_code == 200
        payment_id = created.json()["payment_id"]

        rejected = client.post(f"/admin/payments/{payment_id}/reject", headers=admin["auth"])
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "canceled"

        with Session(engine) as session:
            assert session.get(Payment, payment_id).status == "canceled"
            assert session.get(Ride, ride["id"]).boosted_until is None
    finally:
        settings.payments_provider = old_provider
        settings.sbp_phone = old_phone


def test_yookassa_webhook_bad_json_and_fetch_failure_are_noop(client, user_factory, monkeypatch):
    driver = user_factory("WebhookFailureDriver", role=UserRole.driver)
    ride = _publish(client, driver, frm="WebhookCity", to="Ufa")
    with Session(engine) as session:
        payment = Payment(
            user_id=driver["id"],
            purpose="boost",
            ride_id=ride["id"],
            tier="day",
            amount_kop=5000,
            provider_id="pid_fetch_failure",
            status="pending",
        )
        session.add(payment)
        session.commit()
        session.refresh(payment)
        payment_id = payment.id

    assert client.post(
        "/payments/yookassa/webhook",
        content=b"{bad-json",
        headers={"content-type": "application/json"},
    ).status_code == 200

    def fail_fetch(_provider_id):
        raise RuntimeError("network down")

    monkeypatch.setattr("app.routers.payments.fetch_payment", fail_fetch)
    assert client.post(
        "/payments/yookassa/webhook",
        json={"object": {"id": "pid_fetch_failure"}},
    ).status_code == 200

    with Session(engine) as session:
        assert session.get(Payment, payment_id).status == "pending"
        assert session.get(Ride, ride["id"]).boosted_until is None


# ============================ «Поддержать Юлдаш» (добровольная поддержка) ============================
def test_support_donate_bounds(client, user_factory):
    """Границы суммы поддержки валидирует сервер: 10 ₽ (1000 коп) ≤ amount_kop ≤ 5000 ₽ (500000 коп)."""
    user = user_factory("SupBounds")
    assert client.post("/support/donate", headers=user["auth"], json={"amount_kop": 999}).status_code == 400
    assert client.post("/support/donate", headers=user["auth"], json={"amount_kop": 500001}).status_code == 400
    assert client.post("/support/donate", headers=user["auth"], json={"amount_kop": 1000}).status_code == 200
    assert client.post("/support/donate", headers=user["auth"], json={"amount_kop": 500000}).status_code == 200


def test_support_donate_mock_succeeds_and_no_driver_ledger(client, user_factory):
    """Поддержка (mock) → succeeded, purpose=support, и НИКОМУ в ledger не начисляем (доход платформы)."""
    user = user_factory("SupPay")
    with Session(engine) as s:
        ledger_before = len(s.exec(select(LedgerEntry)).all())

    r = client.post("/support/donate", headers=user["auth"], json={"amount_kop": 5000})   # 50 ₽
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"
    payment_id = r.json()["payment_id"]

    with Session(engine) as s:
        p = s.get(Payment, payment_id)
        assert p.purpose == "support" and p.status == "succeeded" and p.amount_kop == 5000
        # ledger не вырос — поддержка водителю не начисляется
        assert len(s.exec(select(LedgerEntry)).all()) == ledger_before


def test_support_donate_in_admin_summary(client, user_factory):
    """Подтверждённая поддержка попадает в админ-сводку (счётчик дохода платформы)."""
    user = user_factory("SupSummary")
    admin = user_factory("SupSummaryAdmin", role=UserRole.admin)
    before = client.get("/admin/payments/summary", headers=admin["auth"])
    assert before.status_code == 200, before.text
    support_before = before.json()["support"]

    donation = client.post("/support/donate", headers=user["auth"], json={"amount_kop": 10000})
    assert donation.status_code == 200, donation.text
    assert donation.json()["status"] == "succeeded"

    after = client.get("/admin/payments/summary", headers=admin["auth"])
    assert after.status_code == 200, after.text
    assert after.json()["support"] == {
        "count": support_before["count"] + 1,
        "sum_rub": support_before["sum_rub"] + 100,
    }


def test_support_donate_webhook_idempotent(client, user_factory, monkeypatch):
    """Повторный webhook по тому же provider_id → платёж активируется РОВНО один раз (идемпотентно)."""
    old_provider = settings.payments_provider
    settings.payments_provider = "yookassa"
    try:
        user = user_factory("SupHook")
        with Session(engine) as s:
            p = Payment(user_id=user["id"], purpose="support", amount_kop=20000,
                        provider_id="pid_support_idem", status="pending")
            s.add(p)
            s.commit()
            s.refresh(p)
            pid = p.id
            ledger_before = len(s.exec(select(LedgerEntry)).all())

        monkeypatch.setattr("app.routers.payments.fetch_payment",
                            lambda _pid: {"status": "succeeded", "metadata": {}})
        for _ in range(2):
            assert client.post("/payments/yookassa/webhook",
                               json={"object": {"id": "pid_support_idem"}}).status_code == 200

        with Session(engine) as s:
            assert s.get(Payment, pid).status == "succeeded"
            # ledger не тронут ни разу — поддержка не начисляется водителю даже через webhook
            assert len(s.exec(select(LedgerEntry)).all()) == ledger_before
    finally:
        settings.payments_provider = old_provider
