"""Регрессия BE06: неизвестный исход создания платежа в ЮKassa."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

import httpx
import pytest

from sqlalchemy import event
from sqlmodel import Session, select

from app import payments as payment_adapter
from app.config import settings
from app.db import engine
from app.models import Payment, Ride, RideStatus, UserRole
from app.routers import payments as payment_routes
from app.timeutil import utcnow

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


@pytest.mark.parametrize(("path", "purpose", "body"), [
    ("/boost/create", "boost", {"tier": "quick"}),
    ("/donate", "donate", {"amount": 50}),
    ("/support/donate", "support", {"amount_kop": 5000}),
])
@pytest.mark.parametrize(("old_method", "new_method", "minutes_old", "missing_provider_id"), [
    ("sbp_manual", "yookassa", 3, False),
    ("yookassa", "sbp_manual", 3, False),
    ("sbp_manual", "yookassa", 31, False),
    ("yookassa", "sbp_manual", 31, False),
    ("sbp_manual", "sbp_manual", 31, False),
    ("yookassa", "yookassa", 31, False),
    ("yookassa", "yookassa", 31, True),
])
def test_existing_invoice_keeps_its_method_and_is_not_duplicated(
    client, user_factory, monkeypatch, path, purpose, body, old_method, new_method, minutes_old, missing_provider_id,
):
    payer = user_factory("ProviderSwitch", role=UserRole.driver)
    body = dict(body)
    if purpose == "boost":
        body["ride_id"] = _publish(client, payer, frm="ProviderSwitchFrom", to="ProviderSwitchTo")["id"]

    handoffs = []

    def fake_gateway(_amount, _text, metadata, **_kwargs):
        handoffs.append(("online", int(metadata["payment_id"])))
        return {
            "provider_id": "provider-switch-fixture",
            "status": "pending",
            "confirmation_url": "https://pay.example/provider-switch",
        }

    def fake_notify(_session, payment):
        handoffs.append(("manual", payment.id))

    monkeypatch.setattr("app.routers.payments.create_payment", fake_gateway)
    monkeypatch.setattr("app.routers.payments._notify_new_payment", fake_notify)
    monkeypatch.setattr(settings, "payments_provider", old_method)
    initial = client.post(path, headers=payer["auth"], json=body)
    assert initial.status_code == 200, initial.json()
    payment_id = initial.json()["payment_id"]
    with Session(engine) as session:
        row = session.get(Payment, payment_id)
        row.created_at = utcnow() - timedelta(minutes=minutes_old)
        if missing_provider_id:
            row.provider_id = ""  # An online payment could have been created before the response was lost.
        session.add(row)
        session.commit()
        initial_identity = (row.id, row.method, row.provider_id, row.status)
        payer_id = row.user_id

    monkeypatch.setattr(settings, "payments_provider", new_method)
    response = client.post(path, headers=payer["auth"], json=body)
    with Session(engine) as session:
        rows = session.exec(select(Payment).where(Payment.user_id == payer_id, Payment.purpose == purpose)).all()
        identities = [(row.id, row.method, row.provider_id, row.status) for row in rows]
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "prior_invoice_pending"
    assert f"№{payment_id}" in response.json()["detail"]["ru"]
    assert identities == [initial_identity]
    assert len(handoffs) == 1

    with Session(engine) as session:
        row = session.get(Payment, payment_id)
        row.status = "canceled"
        session.add(row)
        session.commit()

    after_close = client.post(path, headers=payer["auth"], json=body)
    assert after_close.status_code == 200
    assert after_close.json()["method"] == new_method
    assert after_close.json()["payment_id"] != payment_id
    assert len(handoffs) == 2

@pytest.mark.parametrize(("method", "provider_id"), [
    ("", ""),
    ("yookassa", ""),
    ("sbp_manual", "online-fixture"),
    ("sbp_manual", ""),
])
def test_older_unresolved_invoice_blocks_even_with_a_newer_matching_invoice(
    client, user_factory, monkeypatch, method, provider_id,
):
    payer = user_factory("MixedInvoiceMethods")
    other = user_factory("OtherMixedInvoiceMethods")
    monkeypatch.setattr(settings, "payments_provider", "sbp_manual")

    def unexpected_handoff(*_args, **_kwargs):
        pytest.fail("Existing invoice should not be handed off again")

    monkeypatch.setattr("app.routers.payments._notify_new_payment", unexpected_handoff)
    monkeypatch.setattr("app.routers.payments.create_payment", unexpected_handoff)
    with Session(engine) as session:
        conflicting = Payment(user_id=payer["id"], purpose="support", amount_kop=5000,
                              method=method, provider_id=provider_id, created_at=utcnow() - timedelta(hours=2))
        matching = Payment(user_id=payer["id"], purpose="support", amount_kop=5000, method="sbp_manual")
        unrelated = Payment(user_id=other["id"], purpose="support", amount_kop=5000, method="yookassa")
        another_amount = Payment(user_id=payer["id"], purpose="support", amount_kop=6000, method="yookassa")
        session.add_all([conflicting, matching, unrelated, another_amount])
        session.commit()
        conflicting_id, matching_id = conflicting.id, matching.id

    blocked = client.post("/support/donate", headers=payer["auth"], json={"amount_kop": 5000})
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "prior_invoice_pending"
    assert f"№{conflicting_id}" in blocked.json()["detail"]["ru"]

    with Session(engine) as session:
        row = session.get(Payment, conflicting_id)
        assert (row.method, row.provider_id, row.status) == (method, provider_id, "pending")
        row.status = "canceled"
        session.add(row)
        session.commit()

    allowed = client.post("/support/donate", headers=payer["auth"], json={"amount_kop": 5000})
    assert allowed.status_code == 200
    assert allowed.json()["payment_id"] == matching_id


@pytest.mark.parametrize(("path", "purpose", "body"), [
    ("/boost/create", "boost", {"tier": "quick"}),
    ("/donate", "donate", {"amount": 50}),
    ("/support/donate", "support", {"amount_kop": 5000}),
])
@pytest.mark.parametrize("method", ["sbp_manual", "yookassa"])
def test_concurrent_first_service_invoice_uses_one_payment(
    client, user_factory, monkeypatch, path, purpose, body, method,
):
    payer = user_factory("ConcurrentInvoice", role=UserRole.driver)
    body = dict(body)
    if purpose == "boost":
        body["ride_id"] = _publish(client, payer, frm="InvoiceRaceFrom", to="InvoiceRaceTo")["id"]

    first_looked_up = Event()
    second_reached_reservation = Event()
    second_looked_up = Event()
    release_first = Event()
    handoffs = []
    reuse = payment_routes._reuse_fresh_pending

    def pause_first_search(*args):
        existing = reuse(*args)
        if not first_looked_up.is_set():
            assert existing is None
            first_looked_up.set()
            assert release_first.wait(timeout=10)
        else:
            second_reached_reservation.set()
            second_looked_up.set()
        return existing

    def notice_reservation_attempt(_connection, _cursor, statement, _params, _context, _many):
        if first_looked_up.is_set() and (
            "PG_ADVISORY_XACT_LOCK" in statement.upper() or statement.strip().upper() == "BEGIN IMMEDIATE"
        ):
            second_reached_reservation.set()

    def fake_notify(_session, payment):
        assert second_looked_up.wait(timeout=10)
        handoffs.append(payment.id)

    def fake_gateway(amount, _description, metadata, *, idempotence_key, **_kwargs):
        assert second_looked_up.wait(timeout=10)
        handoffs.append((idempotence_key, amount))
        return provider_reply(metadata["payment_id"])

    def provider_reply(payment_id):
        return {
            "status": "pending",
            "provider_id": f"concurrent-invoice-{payment_id}",
            "confirmation_url": f"https://pay.example/concurrent/{payment_id}",
        }

    monkeypatch.setattr(settings, "payments_provider", method)
    monkeypatch.setattr(payment_routes, "_reuse_fresh_pending", pause_first_search)
    monkeypatch.setattr(payment_routes, "_notify_new_payment", fake_notify)
    monkeypatch.setattr(payment_routes, "create_payment", fake_gateway)
    monkeypatch.setattr(payment_routes, "fetch_payment",
                        lambda provider_id: provider_reply(provider_id.rsplit("-", 1)[-1]))
    event.listen(engine, "before_cursor_execute", notice_reservation_attempt)
    try:
        with ThreadPoolExecutor(max_workers=2) as requests:
            first = requests.submit(client.post, path, headers=payer["auth"], json=body)
            try:
                assert first_looked_up.wait(timeout=10)
                second = requests.submit(client.post, path, headers=payer["auth"], json=body)
                assert second_reached_reservation.wait(timeout=10)
            finally:
                release_first.set()
            results = [first.result(timeout=15), second.result(timeout=15)]
    finally:
        event.remove(engine, "before_cursor_execute", notice_reservation_attempt)

    assert [r.status_code for r in results] == [200, 200]
    ids = {r.json()["payment_id"] for r in results}
    assert len(ids) == 1
    confirmed_id = ids.pop()
    with Session(engine) as observer:
        rows = observer.exec(select(Payment).where(
            Payment.user_id == payer["id"], Payment.purpose == purpose
        )).all()
        assert [(row.id, row.status, row.method) for row in rows] == [(confirmed_id, "pending", method)]
        amount_kop = rows[0].amount_kop

    if method == "sbp_manual":
        assert handoffs == [confirmed_id]
    else:
        assert set(handoffs) == {(f"yuldash-payment-{confirmed_id}", amount_kop)}


@pytest.mark.parametrize("method", ["sbp_manual", "yookassa"])
def test_boost_price_change_keeps_existing_invoice_amount(client, user_factory, monkeypatch, method):
    payer = user_factory("ChangedBoostPrice", role=UserRole.driver)
    ride = _publish(client, payer, frm="OldBoostPrice", to="NewBoostPrice")
    handoffs = []

    def fake_notify(_session, payment):
        handoffs.append(payment.amount_kop)

    def fake_gateway(amount, _description, metadata, **_kwargs):
        handoffs.append(amount)
        return {"status": "pending", "provider_id": f"mock-price-{metadata['payment_id']}",
                "confirmation_url": "https://pay.example/price"}

    monkeypatch.setattr(settings, "payments_provider", method)
    monkeypatch.setattr(payment_routes, "_notify_new_payment", fake_notify)
    monkeypatch.setattr(payment_routes, "create_payment", fake_gateway)
    monkeypatch.setattr(payment_routes, "fetch_payment",
                        lambda *_args: pytest.fail("Old conflicting invoice must be reviewed locally"))
    body = {"ride_id": ride["id"], "tier": "quick"}
    first = client.post("/boost/create", headers=payer["auth"], json=body)
    assert first.status_code == 200, first.json()
    original_id = first.json()["payment_id"]

    title, amount_kop, hours = payment_routes.BOOST_PLANS["quick"]
    monkeypatch.setitem(payment_routes.BOOST_PLANS, "quick", (title, amount_kop + 100, hours))
    blocked = client.post("/boost/create", headers=payer["auth"], json=body)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "prior_invoice_pending"
    assert handoffs == [amount_kop]

    with Session(engine) as observer:
        rows = observer.exec(select(Payment).where(
            Payment.user_id == payer["id"], Payment.purpose == "boost",
        )).all()
        assert [(row.id, row.amount_kop, row.status) for row in rows] == [(original_id, amount_kop, "pending")]


@pytest.fixture
def recovery(client, user_factory, monkeypatch):
    payer = user_factory("RecoveryPayer", role=UserRole.driver)
    admin = user_factory("RecoveryAdmin", role=UserRole.admin)
    monkeypatch.setattr(settings, "payments_provider", "yookassa")
    monkeypatch.setattr(payment_adapter, "_yookassa_credentials_present", lambda: True)
    requests = []
    provider = {
        "id": str(uuid4()),
        "status": "succeeded",
        "paid": True,
        "amount": {"currency": "RUB", "value": "50.00"},
        "test": False,
    }

    def provider_get(url, **_kwargs):
        requests.append(url)
        return httpx.Response(200, json=provider, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", provider_get)
    return payer, admin, provider, requests


def _aged_invoice(payer, purpose="support", **fields):
    with Session(engine) as session:
        payment = Payment(
            user_id=payer["id"], purpose=purpose, method="yookassa", amount_kop=5000,
            created_at=utcnow() - timedelta(minutes=31), **fields,
        )
        session.add(payment)
        session.commit()
        return payment.id


def _reconcile(client, user, payment_id, provider_id):
    return client.post(
        f"/admin/payments/{payment_id}/reconcile-yookassa",
        headers=user["auth"], json={"provider_id": provider_id},
    )


@pytest.mark.parametrize("purpose,status,active_provider", [
    ("donate", "succeeded", "yookassa"), ("support", "canceled", "yookassa"),
    ("support", "canceled", "sbp_manual"),
])
def test_admin_reconciles_the_original_terminal_service_invoice(client, recovery, monkeypatch, purpose, status, active_provider):
    payer, admin, provider, requests = recovery
    monkeypatch.setattr(settings, "payments_provider", active_provider)
    payment_id = _aged_invoice(payer, purpose)
    provider["metadata"] = {"payment_id": str(payment_id)}
    provider["status"] = status
    provider["paid"] = status == "succeeded"

    expected = {"payment_id": payment_id, "status": status}
    assert _reconcile(client, admin, payment_id, provider["id"]).json() == expected
    assert _reconcile(client, admin, payment_id, provider["id"]).json() == expected
    assert requests == [f"{payment_adapter.YOOKASSA_API}/{provider['id']}"]
    with Session(engine) as observer:
        payment = observer.get(Payment, payment_id)
        assert (payment.provider_id, payment.status, payment.amount_kop) == (provider["id"], status, 5000)


@pytest.mark.parametrize("mode,keys_available", [("mock", True), ("sbp_manual", False)])
def test_recovery_does_not_use_simulated_or_unconfigured_provider(client, recovery, monkeypatch, mode, keys_available):
    payer, admin, provider, requests = recovery
    payment_id = _aged_invoice(payer)
    provider["metadata"] = {"payment_id": str(payment_id)}
    monkeypatch.setattr(settings, "payments_provider", mode)
    monkeypatch.setattr(payment_adapter, "_yookassa_credentials_present", lambda: keys_available)

    assert _reconcile(client, admin, payment_id, provider["id"]).status_code == 503
    assert requests == []
    with Session(engine) as observer:
        payment = observer.get(Payment, payment_id)
        assert (payment.provider_id, payment.status) == ("", "pending")


@pytest.mark.parametrize("change", [
    {"status": "pending"}, {"metadata": {}}, {"amount": {"currency": "RUB", "value": "50.01"}},
    {"amount": {"currency": "USD", "value": "50.00"}}, {"test": True}, {"test": None},
    {"id": "other"}, {"paid": False},
    {"status": "canceled", "paid": True}, {"status": "canceled", "paid": None},
])
def test_admin_leaves_invoice_pending_without_matching_terminal_evidence(client, recovery, change):
    payer, admin, provider, _requests = recovery
    payment_id = _aged_invoice(payer)
    provider["metadata"] = {"payment_id": str(payment_id)}
    provider_id = provider["id"]
    provider.update(change)

    assert _reconcile(client, admin, payment_id, provider_id).status_code == 409
    with Session(engine) as observer:
        payment = observer.get(Payment, payment_id)
        assert (payment.provider_id, payment.status) == ("", "pending")


def test_invoice_recovery_checks_admin_age_and_existing_provider_link(client, recovery):
    payer, admin, provider, requests = recovery
    payment_id = _aged_invoice(payer)
    provider["metadata"] = {"payment_id": str(payment_id)}
    assert _reconcile(client, payer, payment_id, provider["id"]).status_code == 403
    with Session(engine) as session:
        payment = session.get(Payment, payment_id)
        payment.created_at = utcnow()
        session.commit()
    assert _reconcile(client, admin, payment_id, provider["id"]).status_code == 409
    assert requests == []

    _aged_invoice(admin, provider_id=provider["id"])
    with Session(engine) as session:
        payment = session.get(Payment, payment_id)
        payment.created_at = utcnow() - timedelta(minutes=31)
        session.commit()
    assert _reconcile(client, admin, payment_id, provider["id"]).status_code == 409
    with Session(engine) as observer:
        payment = observer.get(Payment, payment_id)
        assert (payment.provider_id, payment.status) == ("", "pending")


@pytest.mark.parametrize("reason", ["missing", "done", "unknown_tier", "active"])
def test_recovered_boost_only_applies_to_an_eligible_ride(client, recovery, reason):
    payer, admin, provider, requests = recovery
    ride_id = None
    if reason != "missing":
        ride_id = _publish(client, payer, frm="RecoveryFrom", to="RecoveryTo")["id"]
    if reason == "done":
        with Session(engine) as session:
            ride = session.get(Ride, ride_id)
            ride.status = RideStatus.done
            session.commit()

    payment_id = _aged_invoice(payer, "boost", ride_id=ride_id, tier="removed" if reason == "unknown_tier" else "day")
    provider["metadata"] = {"payment_id": str(payment_id)}
    expected_status = "succeeded" if reason == "active" else payment_routes.REFUND_DUE
    assert _reconcile(client, admin, payment_id, provider["id"]).json()["status"] == expected_status
    with Session(engine) as observer:
        first_until = observer.get(Ride, ride_id).boosted_until if ride_id else None
        assert (first_until is not None) == (reason == "active")
    assert _reconcile(client, admin, payment_id, provider["id"]).json()["status"] == expected_status
    assert len(requests) == 1
    with Session(engine) as observer:
        assert observer.get(Payment, payment_id).provider_id == provider["id"]
        if ride_id:
            assert observer.get(Ride, ride_id).boosted_until == first_until


@pytest.mark.parametrize("same_id,expected_code", [(True, 200), (False, 409)])
def test_late_provider_create_does_not_overwrite_admin_recovery(
    client, recovery, monkeypatch, same_id, expected_code,
):
    payer, admin, provider, _requests = recovery
    create_started = Event()
    release_create = Event()
    observed_id = []

    def delayed_create(_amount, _description, metadata, **_kwargs):
        observed_id.append(int(metadata["payment_id"]))
        create_started.set()
        assert release_create.wait(timeout=10)
        return {"provider_id": provider["id"] if same_id else str(uuid4()), "status": "pending", "confirmation_url": "https://pay.example/delayed"}

    monkeypatch.setattr(payment_routes, "create_payment", delayed_create)
    with ThreadPoolExecutor(max_workers=1) as executor:
        worker = executor.submit(client.post, "/donate", headers=payer["auth"], json={"amount": 50})
        try:
            assert create_started.wait(timeout=10)
            payment_id = observed_id[0]
            provider["metadata"] = {"payment_id": str(payment_id)}
            with Session(engine) as session:
                payment = session.get(Payment, payment_id)
                payment.created_at = utcnow() - timedelta(minutes=31)
                session.commit()
            assert _reconcile(client, admin, payment_id, provider["id"]).json()["status"] == "succeeded"
        finally:
            release_create.set()
        assert worker.result(timeout=15).status_code == expected_code

    with Session(engine) as observer:
        payment = observer.get(Payment, payment_id)
        assert (payment.provider_id, payment.status) == (provider["id"], "succeeded")


@pytest.mark.parametrize("source", ["owner", "webhook", "admin"])
def test_linked_service_invoice_is_reconciled_after_sbp_switch(client, recovery, monkeypatch, source):
    payer, admin, provider, requests = recovery
    payment_id = _aged_invoice(payer, provider_id=provider["id"])
    provider["metadata"] = {"payment_id": str(payment_id)}
    monkeypatch.setattr(settings, "payments_provider", "sbp_manual")

    if source == "owner":
        response = client.get(f"/payments/{payment_id}/status", headers=payer["auth"])
        assert response.json()["status"] == "succeeded"
    elif source == "webhook":
        response = client.post("/payments/yookassa/webhook", json={"object": {"id": provider["id"]}})
        assert response.json() == {"ok": True}
    else:
        response = _reconcile(client, admin, payment_id, provider["id"])
        assert response.json()["status"] == "succeeded"

    assert response.status_code == 200
    assert requests == [f"{payment_adapter.YOOKASSA_API}/{provider['id']}"]
    with Session(engine) as observer:
        payment = observer.get(Payment, payment_id)
        assert (payment.provider_id, payment.status) == (provider["id"], "succeeded")


def test_switched_sbp_does_not_reconcile_unrelated_invoice(client, recovery, monkeypatch):
    payer, admin, provider, requests = recovery
    payment_id = _aged_invoice(payer, purpose="ad", provider_id=provider["id"], status="succeeded")
    monkeypatch.setattr(settings, "payments_provider", "sbp_manual")

    assert _reconcile(client, admin, payment_id, provider["id"]).status_code == 409
    response = client.post("/payments/yookassa/webhook", json={"object": {"id": provider["id"]}})
    assert response.json() == {"ok": True}
    assert requests == []


def test_canceled_support_create_returns_bilingual_conflict(client, recovery, monkeypatch):
    payer, _admin, provider, _requests = recovery
    monkeypatch.setattr(payment_routes, "create_payment", lambda *args, **kwargs: {
        "provider_id": provider["id"], "status": "canceled", "confirmation_url": "",
    })

    response = client.post("/support/donate", headers=payer["auth"], json={"amount_kop": 5000})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "provider_invoice_canceled"
    with Session(engine) as observer:
        payment = observer.exec(select(Payment).where(Payment.provider_id == provider["id"])).one()
        assert payment.status == "canceled"


def test_paid_boost_create_checks_ride_before_applying_service(client, recovery, monkeypatch):
    payer, _admin, provider, _requests = recovery
    ride_id = _publish(client, payer, frm="BoostLateFrom", to="BoostLateTo")["id"]

    def payment_after_ride_finishes(*_args, **_kwargs):
        with Session(engine) as session:
            ride = session.get(Ride, ride_id)
            ride.status = RideStatus.done
            session.commit()
        return {"provider_id": provider["id"], "status": "succeeded", "confirmation_url": ""}

    monkeypatch.setattr(payment_routes, "create_payment", payment_after_ride_finishes)
    response = client.post("/boost/create", headers=payer["auth"], json={"ride_id": ride_id, "tier": "day"})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "provider_refund_due"
    with Session(engine) as observer:
        payment = observer.exec(select(Payment).where(Payment.provider_id == provider["id"])).one()
        assert payment.status == payment_routes.REFUND_DUE
        assert observer.get(Ride, ride_id).boosted_until is None


@pytest.mark.parametrize("purpose,status,expected_code", [
    ("boost", "succeeded", 200), ("donate", "canceled", 409), ("support", "pending", 409),
])
def test_existing_service_invoice_is_read_before_replying(client, recovery, monkeypatch, purpose, status, expected_code):
    payer, _admin, provider, requests = recovery
    data = {"amount": 50} if purpose == "donate" else {"amount_kop": 5000}
    endpoint = "/donate" if purpose == "donate" else "/support/donate"
    kwargs = {}
    if purpose == "boost":
        ride_id = _publish(client, payer, frm="ResumeBoostFrom", to="ResumeBoostTo")["id"]
        data = kwargs = {"ride_id": ride_id, "tier": "day"}
        endpoint = "/boost/create"
    payment_id = _aged_invoice(payer, purpose, provider_id=provider["id"], **kwargs)
    with Session(engine) as session:
        payment = session.get(Payment, payment_id)
        payment.created_at = utcnow()
        session.commit()
    provider["metadata"] = {"payment_id": str(payment_id)}
    provider["status"] = status
    provider["paid"] = status == "succeeded"
    create_calls = []

    def unexpected_create(*args, **kwargs):
        create_calls.append(args)
        raise AssertionError("An existing invoice may only be fetched")

    monkeypatch.setattr(payment_routes, "create_payment", unexpected_create)
    response = client.post(endpoint, headers=payer["auth"], json=data)
    assert response.status_code == expected_code, response.text
    assert create_calls == []
    assert requests == [f"{payment_adapter.YOOKASSA_API}/{provider['id']}"]
    if status == "succeeded":
        assert response.json()["boosted_until"] is not None
    else:
        reason = "provider_invoice_canceled" if status == "canceled" else "prior_invoice_pending"
        assert response.json()["detail"]["code"] == reason
    with Session(engine) as observer:
        assert observer.get(Payment, payment_id).status == status


@pytest.mark.parametrize("change", [
    {"status": "canceled", "paid": True},
    {"status": "succeeded", "paid": None},
    {"status": "pending", "paid": True}, {"status": "waiting_for_capture"},
    {"amount": {"value": "1.00", "currency": "RUB"}},
    {"metadata": {"payment_id": "99"}},
    {"test": True},
])
def test_live_create_rejects_inconsistent_provider_response(monkeypatch, change):
    monkeypatch.setattr(settings, "env", "prod")
    monkeypatch.setattr(settings, "payments_provider", "yookassa")
    monkeypatch.setattr(payment_adapter, "_yookassa_credentials_present", lambda: True)
    response = {
        "id": str(uuid4()), "status": "succeeded", "paid": True, "test": False,
        "amount": {"value": "50.00", "currency": "RUB"}, "metadata": {"payment_id": "42"},
    }
    response.update(change)

    def post(url, **_kwargs):
        return httpx.Response(200, json=response, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(payment_adapter.PaymentsUnavailable):
        payment_adapter.create_payment(5000, "synthetic invoice", {"payment_id": "42"})


@pytest.mark.parametrize("change,expected_code", [
    ({}, 200),
    ({"amount": {"value": "50.01", "currency": "RUB"}}, 409),
    ({"amount": {"value": "50.00", "currency": "USD"}}, 409),
    ({"metadata": {"payment_id": "another"}}, 409),
    ({"test": True}, 409),
    ({"paid": True}, 409),
    ({"status": "waiting_for_capture"}, 409),
    ({"status": None}, 409),
    ({"confirmation": {"confirmation_url": {"url": "https://pay.example"}}}, 409),
    ({"confirmation": {"confirmation_url": " "}}, 409),
    ({"confirmation": {"confirmation_url": "http://pay.example"}}, 409),
])
def test_production_reuse_only_returns_a_link_for_a_matching_unpaid_invoice(
    client, recovery, monkeypatch, change, expected_code,
):
    payer, _admin, provider, requests = recovery
    payment_id = _aged_invoice(payer, provider_id=provider["id"])
    with Session(engine) as session:
        invoice = session.get(Payment, payment_id)
        invoice.created_at = utcnow()
        session.commit()
    confirmation = "https://pay.example/pending-original"
    provider.update(
        status="pending", paid=False, metadata={"payment_id": str(payment_id)},
        confirmation={"confirmation_url": confirmation},
    )
    provider.update(change)
    if provider.get("status") is None:
        provider.pop("status")
    monkeypatch.setattr(settings, "env", "prod")
    creations = []

    def unexpected_create(*args, **kwargs):
        creations.append(args)
        raise AssertionError("The known invoice may only be fetched")

    monkeypatch.setattr(payment_routes, "create_payment", unexpected_create)
    response = client.post("/support/donate", headers=payer["auth"], json={"amount_kop": 5000})

    assert response.status_code == expected_code, response.text
    assert not creations
    assert requests == [f"{payment_adapter.YOOKASSA_API}/{provider['id']}"]
    if expected_code == 200:
        assert response.json()["confirmation_url"] == confirmation
    else:
        assert confirmation not in response.text
    with Session(engine) as observer:
        invoice = observer.get(Payment, payment_id)
        assert (invoice.provider_id, invoice.status) == (provider["id"], "pending")


def test_reuse_does_not_return_link_after_other_request_closes_invoice(client, recovery, monkeypatch):
    payer, _admin, provider, _requests = recovery
    payment_id = _aged_invoice(payer, provider_id=provider["id"])
    with Session(engine) as session:
        invoice = session.get(Payment, payment_id)
        invoice.created_at = utcnow()
        session.commit()
    confirmation = "https://pay.example/stale-pending"
    provider.update(
        status="pending", paid=False, metadata={"payment_id": str(payment_id)},
        confirmation={"confirmation_url": confirmation},
    )
    monkeypatch.setattr(settings, "env", "prod")

    def get_after_cancellation(url, **_kwargs):
        with Session(engine) as other:
            invoice = other.get(Payment, payment_id)
            invoice.status = "canceled"
            other.commit()
        return httpx.Response(200, json=provider, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get_after_cancellation)
    response = client.post("/support/donate", headers=payer["auth"], json={"amount_kop": 5000})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "provider_invoice_canceled"
    assert confirmation not in response.text
