"""Exercise the dev-shop admission path without network access or provider credentials."""

import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import delete, func
from sqlmodel import Session, select

from app import rideshare_bank_dispatch, rideshare_bank_queue, rideshare_bank_runtime
from app import rideshare_bank_worker as worker
from app.card_payments import CARD_PAYMENTS_SWITCH
from app.config import Settings, settings
from app.db import engine
from app.models import AppSetting, AppSettingChange, UserRole
from app.owner_switches import PAID_PAUSED, PAID_SWITCH
from app.rideshare_bank_models import RideshareBankRecipient
from app.timeutil import utcnow
from bank_synthetic_provider import SyntheticBank
from test_rideshare_bank_command import card_path, confirm_path, queued, terms
from test_rideshare_bank_dispatch import bank_checkout as bank_checkout
from test_rideshare_bank_recipient_setup import _capture_widget, _confirm_widget, _new_session


_MARKER = "synthetic-cycle-marker"
_SHOP = "12345"
_ORIGIN = "https://rideshare.example:443"
_PAY_SETTINGS = "/driver/pay-settings"


@pytest.fixture
def shop_settings():
    return {
        "env": "dev",
        "rideshare_bank_test_widget_enabled": True,
        "rideshare_bank_test_widget_fernet_key": SecretStr(Fernet.generate_key().decode("ascii")),
        "rideshare_bank_test_shop_id": _SHOP,
        "rideshare_bank_test_shop_secret": SecretStr("synthetic-cycle-secret"),
        "rideshare_bank_test_shop_payment_id": _MARKER,
        "rideshare_bank_test_return_origin": _ORIGIN,
        "rideshare_bank_test_payments_enabled": True,
    }


@pytest.mark.parametrize("overrides", [
    {"env": "prod"},
    {"env": "staging"},
    {"rideshare_bank_test_payments_enabled": False},
    {"rideshare_bank_test_widget_enabled": False},
    {"rideshare_bank_test_widget_fernet_key": "invalid"},
    {"rideshare_bank_test_shop_id": "345", "rideshare_bank_shop_id": "345"},
    *({"rideshare_bank_test_return_origin": origin} for origin in (
        "", "http://rideshare.example", "https://APP.YULBASH.RU:8443",
        "https://app.yulbash.ru.", "https://yulbash.ru", "https://app.yuldash.ru",
        "https://app.yulbash.ru@rideshare.example", "https://rideshare.example/path",
        "https://rideshare.example?", "https://rideshare.example#",
        "https://rideshare.example:8443", "https://rideshare.example:65536", "https://rideshare.example:0",
        "https://rideshare.example\\path", "https://rideshare.example\n",
    )),
])
def test_invalid_test_settings_block_manual_queue_before_transport(shop_settings, monkeypatch, overrides):
    config = Settings(_env_file=None, **{**shop_settings, **overrides})
    monkeypatch.setattr(worker, "settings", config)
    monkeypatch.setattr(worker, "httpx", SimpleNamespace(Client=lambda **_: pytest.fail("Transport opened")))
    assert rideshare_bank_runtime.configure_rideshare_test_checkout(config) is None
    assert worker.main(["--run-test-shop"]) == 2


def test_wrong_marker_closes_manual_queue_before_database(shop_settings, monkeypatch):
    config = Settings(_env_file=None, **shop_settings)
    monkeypatch.setattr(worker, "settings", config)
    calls = []

    def send(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"id": _MARKER, "test": True, "recipient": {"account_id": "88888"}})

    monkeypatch.setattr(worker, "httpx", SimpleNamespace(
        Client=lambda **kwargs: httpx.Client(transport=httpx.MockTransport(send), **kwargs),
    ))
    monkeypatch.setattr(rideshare_bank_queue, "run_bank_queue", lambda *_, **__: pytest.fail("Queue opened"))
    assert worker.main(["--run-test-shop"]) == 1
    assert calls == [("GET", f"/v3/payments/{_MARKER}")]


@pytest.fixture
def owner_settings(client):
    keys = (PAID_SWITCH, CARD_PAYMENTS_SWITCH)
    with Session(engine) as db:
        before = {}
        for key in keys:
            row = db.get_one(AppSetting, key)
            before[key] = (row.value, row.updated_by, row.updated_at)
            row.value, row.updated_by, row.updated_at = None, None, None
        old_revision = db.exec(select(func.coalesce(func.max(AppSettingChange.id), 0))).one()
        db.commit()
    yield
    with Session(engine) as db:
        for key, previous in before.items():
            row = db.get_one(AppSetting, key)
            row.value, row.updated_by, row.updated_at = previous
        db.execute(delete(AppSettingChange).where(AppSettingChange.key.in_(keys), AppSettingChange.id > old_revision))
        db.commit()


def test_verified_shop_from_widget_consent_through_payment_and_receipt(
        client, bank_checkout, owner_settings, set_paid_owner, user_factory, shop_settings, monkeypatch):
    service = bank_checkout
    owner = user_factory("Synthetic test shop owner", role=UserRole.admin)
    other = user_factory("Synthetic separate admin", role=UserRole.admin)
    set_paid_owner(owner)
    fake = SyntheticBank(engine)
    traffic = []
    now = [utcnow() + timedelta(seconds=1)]
    monkeypatch.setattr(rideshare_bank_queue, "utcnow", lambda: now[0])
    monkeypatch.setattr(rideshare_bank_dispatch, "utcnow", lambda: now[0])
    for key, value in shop_settings.items():
        monkeypatch.setattr(settings, key, value)

    def transport(request):
        assert request.url.host == "api.yookassa.ru"
        traffic.append((request.method, request.url.path))
        if request.url.path == f"/v3/payments/{_MARKER}":
            assert request.method == "GET"
            return httpx.Response(200, json={"id": _MARKER, "test": True, "recipient": {"account_id": _SHOP}})
        return fake.handle(request)

    def mock_client(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(transport), **kwargs)

    monkeypatch.setattr(worker, "httpx", SimpleNamespace(Client=mock_client))
    monkeypatch.setattr(rideshare_bank_runtime, "httpx", SimpleNamespace(Client=mock_client))

    def switches():
        result = client.get("/admin/switches", headers=owner["auth"])
        assert result.status_code == 200
        return result.json()["switches"]

    def change(key, value):
        path = f"/admin/switches/{key}"
        request = {"value": value, "expected_revision": switches()[key]["revision"]}
        result = client.post(path, headers=owner["auth"], json=request)
        assert result.status_code == 200, result.text
        return result.json()

    default = switches()[CARD_PAYMENTS_SWITCH]
    assert default["stored"] is None and not default["effective"] and default["blockers"] == [PAID_PAUSED]
    unauthorized = client.post(f"/admin/switches/{CARD_PAYMENTS_SWITCH}", headers=other["auth"],
                               json={"value": True, "expected_revision": default["revision"]})
    assert unauthorized.status_code == 403
    card = change(CARD_PAYMENTS_SWITCH, True)
    assert card["stored"] is True and not card["effective"]
    assert terms(client, service) is None and traffic == []
    assert change(PAID_SWITCH, True)["effective"] is True
    assert switches()[CARD_PAYMENTS_SWITCH]["effective"] is True
    stale_pause = client.post(f"/admin/switches/{CARD_PAYMENTS_SWITCH}", headers=owner["auth"],
                              json={"value": False, "expected_revision": default["revision"]})
    assert stale_pause.status_code == 409 and stale_pause.json()["detail"]["code"] == "switch_revision_conflict"

    driver = _new_session(service.driver)
    current = client.get(_PAY_SETTINGS, headers=driver).json()
    assert not current["accepts_card"] and current["card_switch_on"]
    consent = {"methods": current["methods"], "expected_updated_at": current["updated_at"], "accepts_card": True}
    rejected = client.put(_PAY_SETTINGS, headers=driver, json=consent)
    assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "bank_recipient_changed"
    with Session(engine) as db:
        db.delete(db.get_one(RideshareBankRecipient, service.driver["id"]))
        db.commit()

    def confirm_recipient(auth, version, token):
        start = client.post("/api/v1/driver/bank-recipient/setup/widget", headers=auth, json={"version": version})
        assert start.status_code == 200 and start.json()["mode"] == "yookassa_test"
        widget = start.json()
        widget_path = f"/api/v1/driver/bank-recipient/setup/{widget['setup_id']}"
        opened = client.post(f"{widget_path}/widget-open", json={"ticket": widget["ticket"]})
        assert opened.status_code == 200 and opened.json()["shop_id"] == _SHOP
        capture = opened.json()["capture_ticket"]
        assert _capture_widget(client, widget_path, capture, token).status_code == 204
        saved = _confirm_widget(client, widget_path, auth)
        assert saved.status_code == 200
        return saved.json()["version"]

    first_version = confirm_recipient(driver, None, "Test-Alias.001.synthetic")
    before_rotation = client.get(_PAY_SETTINGS, headers=driver).json()
    assert terms(client, service) is None
    assert not before_rotation["accepts_card"]
    old_consent = {**consent, "expected_recipient_version": first_version}
    new_session = _new_session(service.driver)
    new_version = confirm_recipient(new_session, first_version, "Test-Alias.002.synthetic")
    delayed = client.put(_PAY_SETTINGS, headers=driver, json=old_consent)
    assert delayed.status_code == 409 and delayed.json()["detail"]["code"] == "bank_recipient_changed"
    missing = client.put(_PAY_SETTINGS, headers=driver, json=consent)
    assert missing.status_code == 409 and missing.json()["detail"]["code"] == "bank_recipient_changed"
    assert terms(client, service) is None
    fresh = client.get(_PAY_SETTINGS, headers=driver).json()
    assert before_rotation["card_recipient_version"] == first_version
    assert fresh["card_recipient_version"] == new_version and fresh["card_test_mode"] is True
    assert card["card_test_mode"] is True
    consent["expected_recipient_version"] = new_version

    result = client.put(_PAY_SETTINGS, headers=driver, json=consent)
    assert result.status_code == 200 and result.json()["accepts_card"] is True
    assert client.put(_PAY_SETTINGS, headers=driver, json=consent).json() == result.json()
    offer = terms(client, service)
    assert offer["amount_kop"] == 45_000
    passenger = {**service.passenger["auth"], "Idempotency-Key": "cmd1_" + "7" * 32}
    first = client.post(confirm_path(service), headers=passenger, json=offer)
    assert first.status_code == 200
    assert client.post(confirm_path(service), headers=passenger, json=offer).json() == first.json()
    assert len(queued(service)) == 1 and fake.requests == []
    assert worker.main([]) == 0 and fake.requests == []

    assert worker.main(["--run-test-shop"]) == 0
    now[0] += timedelta(minutes=1)
    assert worker.main(["--run-test-shop"]) == 0
    assert [entry[:2] for entry in fake.requests] == [("POST", "deals"), ("POST", "payments")]
    payment_body = json.loads(fake.requests[-1][3])
    assert payment_body["confirmation"]["return_url"] == f"{_ORIGIN}/receipt/{service.booking_id}"
    for index, (method, _) in enumerate(traffic):
        if method == "POST":
            assert traffic[index - 1] == ("GET", f"/v3/payments/{_MARKER}")

    fake.finish_payment()
    assert change(PAID_SWITCH, False)["effective"] is False
    assert switches()[CARD_PAYMENTS_SWITCH]["effective"] is False
    suspended = client.put(_PAY_SETTINGS, headers=driver, json=consent)
    assert suspended.status_code == 409 and suspended.json()["detail"]["code"] == "bank_paused"
    now[0] += timedelta(minutes=1)
    assert worker.main(["--run-test-shop"]) == 0
    assert [entry[:2] for entry in fake.requests] == [("POST", "deals"), ("POST", "payments"), ("GET", "payments")]
    for actor in (service.passenger, service.driver):
        receipt = client.get(card_path(service), headers=actor["auth"]).json()
        assert (receipt["payment_status"], receipt["paid_kop"]) == ("succeeded", 45_000)
    revoke = {"methods": current["methods"], "expected_updated_at": result.json()["updated_at"], "accepts_card": False}
    response = client.put(_PAY_SETTINGS, headers=driver, json=revoke)
    assert response.status_code == 200 and response.json()["accepts_card"] is False
