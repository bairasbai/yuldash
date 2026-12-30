"""Регрессия BE06: неизвестный исход создания платежа в ЮKassa."""

import pytest

from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Payment, UserRole

from test_flows import _publish


def test_yookassa_timeout_keeps_payment_and_retries_same_idempotence_key(
    client, user_factory, monkeypatch,
):
    """Обрыв ответа не теряет счёт и не превращает карточный платёж в ручной СБП."""
    driver = user_factory("Be06Driver", role=UserRole.driver)
    admin = user_factory("Be06Admin", role=UserRole.admin)
    ride = _publish(client, driver, frm="Be06From", to="Be06To")
    old = (settings.payments_provider, settings.yookassa_shop_id, settings.yookassa_secret_key)
    settings.payments_provider = "yookassa"
    settings.yookassa_shop_id = "shop"
    settings.yookassa_secret_key = "secret"

    calls: list[str] = []
    accepted: dict[str, str] = {}

    def provider_accepts_but_first_response_times_out(
        amount_kop, description, metadata, customer_phone="", idempotence_key="",
    ):
        calls.append(idempotence_key)
        provider_id = accepted.setdefault(idempotence_key, "yk_be06_accepted")
        if len(calls) == 1:
            raise TimeoutError("provider accepted, response was lost")
        return {
            "provider_id": provider_id,
            "confirmation_url": "https://pay.example/be06",
            "status": "pending",
            "mock": False,
        }

    monkeypatch.setattr(
        "app.routers.payments.create_payment",
        provider_accepts_but_first_response_times_out,
    )
    try:
        first = client.post(
            "/boost/create",
            headers=driver["auth"],
            json={"ride_id": ride["id"], "tier": "quick"},
        )
        assert first.status_code == 503

        with Session(engine) as session:
            payment = session.exec(
                select(Payment).where(
                    Payment.user_id == driver["id"],
                    Payment.purpose == "boost",
                    Payment.ride_id == ride["id"],
                )
            ).one()
            payment_id = payment.id
            assert payment.status == "pending"
            assert payment.method == "yookassa"
            assert payment.provider_id == ""

        manual_queue = client.get("/admin/payments/pending", headers=admin["auth"])
        assert manual_queue.status_code == 200
        assert payment_id not in {row["payment_id"] for row in manual_queue.json()}
        assert client.post(
            f"/admin/payments/{payment_id}/confirm", headers=admin["auth"],
        ).status_code == 409

        second = client.post(
            "/boost/create",
            headers=driver["auth"],
            json={"ride_id": ride["id"], "tier": "quick"},
        )
        assert second.status_code == 200
        assert second.json()["payment_id"] == payment_id
        assert second.json()["confirmation_url"] == "https://pay.example/be06"
        assert calls == [
            f"yuldash-payment-{payment_id}",
            f"yuldash-payment-{payment_id}",
        ]

        with Session(engine) as session:
            rows = session.exec(
                select(Payment).where(
                    Payment.user_id == driver["id"],
                    Payment.purpose == "boost",
                    Payment.ride_id == ride["id"],
                )
            ).all()
            assert len(rows) == 1
            assert rows[0].provider_id == "yk_be06_accepted"
    finally:
        settings.payments_provider, settings.yookassa_shop_id, settings.yookassa_secret_key = old


@pytest.mark.parametrize(
    ("path", "body", "purpose", "name"),
    [
        ("/donate", {"amount": 50}, "donate", "Be06Donate"),
        ("/support/donate", {"amount_kop": 5000}, "support", "Be06Support"),
    ],
)
def test_yookassa_timeout_reuses_same_donate_or_support_payment(
    client, user_factory, monkeypatch, path, body, purpose, name,
):
    """Оба общих платёжных маршрута после таймаута повторяют ту же локальную строку."""
    user = user_factory(name)
    old = (settings.payments_provider, settings.yookassa_shop_id, settings.yookassa_secret_key)
    settings.payments_provider = "yookassa"
    settings.yookassa_shop_id = "shop"
    settings.yookassa_secret_key = "secret"
    calls: list[str] = []

    def timeout_then_success(
        amount_kop, description, metadata, customer_phone="", idempotence_key="",
    ):
        calls.append(idempotence_key)
        if len(calls) == 1:
            raise TimeoutError("provider accepted, response was lost")
        return {
            "provider_id": f"yk_be06_{purpose}",
            "confirmation_url": f"https://pay.example/be06/{purpose}",
            "status": "pending",
            "mock": False,
        }

    monkeypatch.setattr("app.routers.payments.create_payment", timeout_then_success)
    try:
        assert client.post(path, headers=user["auth"], json=body).status_code == 503
        with Session(engine) as session:
            payment = session.exec(
                select(Payment).where(
                    Payment.user_id == user["id"], Payment.purpose == purpose,
                )
            ).one()
            payment_id = payment.id
            assert payment.method == "yookassa"

        second = client.post(path, headers=user["auth"], json=body)
        assert second.status_code == 200
        assert second.json()["payment_id"] == payment_id
        assert calls == [
            f"yuldash-payment-{payment_id}",
            f"yuldash-payment-{payment_id}",
        ]
        with Session(engine) as session:
            rows = session.exec(
                select(Payment).where(
                    Payment.user_id == user["id"], Payment.purpose == purpose,
                )
            ).all()
            assert len(rows) == 1
    finally:
        settings.payments_provider, settings.yookassa_shop_id, settings.yookassa_secret_key = old


@pytest.mark.parametrize(
    ("path", "purpose", "input_body", "amount_kop"),
    [
        ("/boost/create", "boost", {"tier": "quick"}, 2000),
        ("/donate", "donate", {"amount": 50}, 5000),
        ("/support/donate", "support", {"amount_kop": 5000}, 5000),
    ],
)
@pytest.mark.parametrize(("provider", "method"), [("yookassa", "yookassa"), ("sbp_manual", "sbp_manual")])
def test_invoice_method_is_committed_before_payment_handoff(
    client, user_factory, monkeypatch, path, purpose, input_body, amount_kop, provider, method,
):
    payer = user_factory("Be06FirstWrite", role=UserRole.driver)
    admin = user_factory("Be06FirstWriteAdmin", role=UserRole.admin)
    body = {**input_body}
    if purpose == "boost":
        ride = _publish(client, payer, frm="Be06FirstWriteFrom", to="Be06FirstWriteTo")
        body["ride_id"] = ride["id"]

    monkeypatch.setattr(settings, "payments_provider", provider)
    observed = []

    def read_first_commit(payment):
        with Session(engine) as observer:
            saved = observer.get(Payment, payment.id)
            assert saved is not None
            observed.append((saved.id, saved.method, saved.status, saved.provider_id, saved.amount_kop))

    def send_to_yookassa(_session, payment, _description, _phone):
        read_first_commit(payment)
        return {
            "provider_id": "yk_first_write_fixture",
            "status": "pending",
            "confirmation_url": "https://pay.example/first-write",
        }

    def notify_sbp(_session, payment):
        read_first_commit(payment)

    monkeypatch.setattr("app.routers.payments._start_yookassa", send_to_yookassa)
    monkeypatch.setattr("app.routers.payments._notify_new_payment", notify_sbp)
    response = client.post(path, headers=payer["auth"], json=body)
    assert response.status_code == 200
    payment_id = response.json()["payment_id"]
    assert response.json()["method"] == method
    assert observed == [(payment_id, method, "pending", "", amount_kop)]

    if method == "sbp_manual":
        again = client.post(path, headers=payer["auth"], json=body)
        assert again.json()["payment_id"] == payment_id
        assert len(observed) == 1
        queue = client.get("/admin/payments/pending", headers=admin["auth"])
        assert queue.status_code == 200
        assert payment_id in {row["payment_id"] for row in queue.json()}
