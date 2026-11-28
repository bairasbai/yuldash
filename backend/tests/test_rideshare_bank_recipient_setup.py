from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlmodel import Session

from app.cleanup import _delete_batched, _rules
from app.config import settings
from app.db import engine
from app.models import User, UserRole
from app.owner_switches import PAID_SWITCH
from app.rideshare_bank_booking import BankTestWidget
from app.rideshare_bank_models import RideshareBankCheckout, RideshareBankRecipient, RideshareBankRecipientSetup
from app.rideshare_bank_provider import BankOutcomeUnknown
from app.rideshare_bank_recipient import BankRecipientUnavailable, bank_recipient_token
from app.routers.rideshare_bank import receipt_bank_runtime
from app.security import issue_tokens
from app.timeutil import utcnow
from test_migration_owner_switches import _isolated_database
from test_rideshare_bank_dispatch import bank_checkout as bank_checkout
from test_rideshare_bank_receipt import include_synthetic_receipt as include_synthetic_receipt


PATH = "/api/v1/driver/bank-recipient"


def _new_session_pair(user):
    with Session(engine) as db:
        return issue_tokens(db, user["id"], auth_method="telegram", auth_time=utcnow())


def _new_session(user):
    return {"Authorization": f"Bearer {_new_session_pair(user)['access_token']}"}


def _begin(client, auth, version):
    response = client.post(f"{PATH}/setup", headers=auth, json={"version": version})
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "synthetic" and response.json()["version"] == version
    return f"{PATH}/setup/{response.json()['setup_id']}"


def _confirm(client, path, auth, token, *, consent=True):
    return client.post(f"{path}/confirm", headers=auth, json={"token": token, "consent": consent})


def _token():
    return f"synthetic-{uuid4().hex}"


@pytest.fixture
def setup(bank_checkout, include_synthetic_receipt):
    include_synthetic_receipt(bank_checkout)
    return bank_checkout, _new_session(bank_checkout.driver)


def test_confirmed_attempt_is_private_and_replayable_only_for_the_exact_command(client, setup, user_factory):
    service, auth = setup
    original = client.get(PATH, headers=auth)
    assert original.json()["state"] == "configured" and original.headers["Cache-Control"] == "no-store"
    path = _begin(client, auth, original.json()["version"])
    assert _begin(client, auth, original.json()["version"]) == path
    assert client.get(path, headers=auth).json() is None
    assert client.get(f"{path}/receipt", headers=auth).json() == {"confirmation": None}
    token = _token()
    assert _confirm(client, path, auth, token, consent=False).status_code == 422
    assert _confirm(client, path, _new_session(service.driver), token).status_code == 404
    unrelated = _new_session(user_factory(role=UserRole.driver, taxi_approved=False))
    assert client.get(path, headers=unrelated).status_code == 404
    assert client.get(f"{path}/receipt", headers=unrelated).status_code == 404
    assert _confirm(client, path, unrelated, token).status_code == 404
    assert client.get(PATH, headers=service.passenger["auth"]).status_code == 403

    first = _confirm(client, path, auth, token)
    assert first.status_code == 200 and token not in first.text
    assert set(first.json()) == {"version", "confirmed_at"}
    assert first.json()["version"] != original.json()["version"]
    service.toggle(PAID_SWITCH, False)
    assert client.get(path, headers=auth).json() == first.json()
    assert client.get(f"{path}/receipt", headers=auth).json() == {"confirmation": first.json()}
    assert _confirm(client, path, auth, token).json() == first.json()
    assert _confirm(client, path, auth, _token()).status_code == 409
    assert client.get(PATH, headers=auth).json()["state"] == "disabled"
    with Session(engine) as db:
        attempt = db.get(RideshareBankRecipientSetup, path.rsplit("/", 1)[-1])
        assert attempt.result_version == first.json()["version"]
        assert token not in attempt.command_digest
        assert bank_recipient_token(db, service.driver["id"], attempt.result_version,
                                    cipher=service.runtime.cipher, scope=service.runtime.recipient_scope) == token


def test_scope_or_expiry_change_rejects_pending_setup(client, setup, monkeypatch):
    service, auth = setup
    path = _begin(client, auth, service.version)
    with monkeypatch.context() as patch:
        patch.setitem(client.app.dependency_overrides, receipt_bank_runtime,
                      lambda: replace(service.runtime, provider_account_id="another-shop"))
        state = client.get(PATH, headers=auth).json()
        assert state["state"] == "requires_reconnect" and state["can_revoke"] is True
        assert _confirm(client, path, auth, _token()).status_code == 409
    with Session(engine) as db:
        row = db.get(RideshareBankRecipientSetup, path.rsplit("/", 1)[-1])
        row.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert _confirm(client, path, auth, _token()).status_code == 409
    keeps = _begin(client, auth, service.version)
    assert keeps != path
    service.toggle(PAID_SWITCH, False)
    service.toggle(PAID_SWITCH, True)
    assert _confirm(client, keeps, auth, _token()).status_code == 409


def test_legacy_binding_can_be_revoked_on_pause_and_requires_reconnection(client, setup):
    service, auth = setup
    with Session(engine) as db:
        current = db.get(RideshareBankRecipient, service.driver["id"])
        current.token_ciphertext = service.runtime.cipher.encrypt(b"legacy-synthetic-token")
        db.commit()
    assert client.get(PATH, headers=auth).json()["state"] == "requires_reconnect"
    service.toggle(PAID_SWITCH, False)
    blocked = client.post(f"{PATH}/setup", headers=auth, json={"version": service.version})
    assert blocked.status_code == 409
    revoked = client.post(f"{PATH}/revoke", headers=auth, json={"version": service.version})
    assert revoked.status_code == 200
    assert revoked.json()["state"] == "disabled" and revoked.json()["can_revoke"] is False
    assert revoked.json()["version"] != service.version
    with Session(engine) as db:
        assert db.get(RideshareBankRecipient, service.driver["id"]).token_ciphertext is None


def test_production_and_inactive_login_cannot_start_synthetic_setup(client, setup, monkeypatch):
    service, auth = setup
    missing_session = client.post(f"{PATH}/setup", headers=service.driver["auth"], json={"version": service.version})
    assert missing_session.status_code == 401
    path = _begin(client, auth, service.version)
    monkeypatch.setattr(settings, "env", "production")
    assert client.post(f"{PATH}/setup", headers=auth, json={"version": service.version}).status_code == 409
    assert client.get(path, headers=auth).status_code == 404
    assert _confirm(client, path, auth, _token()).status_code == 404


def test_only_one_of_two_confirmations_for_the_same_version_can_win(client, setup):
    service, auth = setup
    other_auth = _new_session(service.driver)
    first_path = _begin(client, auth, service.version)
    other_path = _begin(client, other_auth, service.version)
    assert first_path != other_path
    barrier = Barrier(2)

    def race(path, headers):
        barrier.wait(timeout=10)
        return _confirm(client, path, headers, _token())

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(race, first_path, auth)
        second = pool.submit(race, other_path, other_auth)
        results = [first.result(timeout=20), second.result(timeout=20)]
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = next(result for result in results if result.status_code == 200)
    assert client.get(PATH, headers=auth).json()["version"] == winner.json()["version"]


def test_revoke_and_replace_race_never_overwrites_the_new_version(client, setup):
    service, auth = setup
    path = _begin(client, auth, service.version)
    barrier = Barrier(2)

    def confirm():
        barrier.wait(timeout=10)
        return _confirm(client, path, auth, _token())

    def revoke():
        barrier.wait(timeout=10)
        return client.post(f"{PATH}/revoke", headers=auth, json={"version": service.version})

    with ThreadPoolExecutor(max_workers=2) as pool:
        confirmed = pool.submit(confirm)
        revoked = pool.submit(revoke)
        confirmation = confirmed.result(timeout=20)
        revocation = revoked.result(timeout=20)
    assert sorted((confirmation.status_code, revocation.status_code)) == [200, 409]
    current = client.get(PATH, headers=auth).json()
    winner = confirmation if confirmation.status_code == 200 else revocation
    assert current["version"] == winner.json()["version"]
    assert current["state"] == ("configured" if confirmation.status_code == 200 else "unconfigured")


def test_ciphertext_cannot_be_used_for_another_driver_or_version(client, setup, user_factory):
    service, _ = setup
    other = user_factory(role=UserRole.driver, taxi_approved=False)
    with Session(engine) as db:
        prior = db.get(RideshareBankRecipient, service.driver["id"])
        db.add(RideshareBankRecipient(user_id=other["id"], version=prior.version,
                                      token_ciphertext=prior.token_ciphertext))
        db.flush()
        with pytest.raises(BankRecipientUnavailable):
            bank_recipient_token(db, other["id"], prior.version, cipher=service.runtime.cipher,
                                 scope=service.runtime.recipient_scope)
        prior.version = uuid4().hex
        db.flush()
        with pytest.raises(BankRecipientUnavailable):
            bank_recipient_token(db, service.driver["id"], prior.version, cipher=service.runtime.cipher,
                                 scope=service.runtime.recipient_scope)


def test_setup_migration_preserves_legacy_recipients_and_cascades_from_driver(tmp_path, monkeypatch):
    db, config = _isolated_database(tmp_path, monkeypatch, "YULDASH_BANK_SETUP_MIGRATION_DB", "bank-setup.sqlite3")
    previous, target = "cy_rideshare_bank_account_binding", "cz_rideshare_recipient_setup"
    try:
        command.upgrade(config, previous)
        with db.begin() as connection:
            if inspect(connection).has_table("ridesharebankrecipientsetup"):
                connection.execute(text("DROP TABLE ridesharebankrecipientsetup"))
        command.upgrade(config, target)
        db.dispose()
        foreign_key, = inspect(db).get_foreign_keys("ridesharebankrecipientsetup")
        assert foreign_key["referred_table"] == "user"
        assert foreign_key["options"]["ondelete"] == "CASCADE"
        assert inspect(db).has_table("ridesharebankrecipient")
        command.downgrade(config, previous)
        assert not inspect(db).has_table("ridesharebankrecipientsetup")
        assert inspect(db).has_table("ridesharebankrecipient")
    finally:
        db.dispose()


def test_cleanup_keeps_recoverable_and_referenced_recipient_receipts(user_factory):
    driver_id = user_factory(role=UserRole.driver, taxi_approved=False)["id"]
    now = utcnow()
    old = now - timedelta(days=2)
    current_version, checkout_version, unused_version, recent_version = (uuid4().hex for _ in range(4))
    ids = {}
    with Session(engine) as db:
        db.add(RideshareBankRecipient(user_id=driver_id, version=current_version))
        db.add(RideshareBankCheckout(test_mode=True, amount_kop=100, payout_kop=100, recipient_version=checkout_version,
                                     closed_at=now))
        for name, version, confirmed_at in (
            ("current", current_version, old), ("checkout", checkout_version, old), ("unused", unused_version, old),
            ("recent", recent_version, now - timedelta(hours=1)), ("expired", None, None),
        ):
            row = RideshareBankRecipientSetup(
                user_id=driver_id, session_fingerprint="a" * 64, test_mode=True, paid_revision=1, card_revision=1,
                expires_at=old, result_version=version, confirmed_at=confirmed_at,
            )
            db.add(row)
            ids[name] = row.id
        db.commit()

    _, table, where, params = next(rule for rule in _rules(now) if rule[1] == "ridesharebankrecipientsetup")
    assert _delete_batched(table, f"({where}) AND user_id = :driver_id", {**params, "driver_id": driver_id}) == 2
    with Session(engine) as db:
        assert {name for name, setup_id in ids.items() if db.get(RideshareBankRecipientSetup, setup_id) is not None} == {
            "current", "checkout", "recent",
        }

def _begin_widget(client, auth, version):
    response = client.post(f"{PATH}/setup/widget", headers=auth, json={"version": version})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["mode"] == "synthetic" and body["version"] == version
    assert body["ticket"] and "access_token" not in body
    return f"{PATH}/setup/{body['setup_id']}", body


def _capture_widget(client, path, ticket, token):
    return client.post(f"{path}/widget-capture", json={"ticket": ticket, "token": token})


def _confirm_widget(client, path, auth, consent=True):
    return client.post(f"{path}/widget-confirm", headers=auth, json={"consent": consent})


def test_widget_capture_needs_server_consent_and_replays_one_receipt(client, setup, user_factory):
    service, auth = setup
    path, widget = _begin_widget(client, auth, service.version)
    same, refreshed = _begin_widget(client, auth, service.version)
    assert same == path
    assert _begin(client, auth, service.version) != path
    assert _confirm_widget(client, path, auth).status_code == 409
    assert _confirm(client, path, auth, _token()).status_code == 404

    ticket, token = widget["ticket"], _token()
    bad = _capture_widget(client, path, "invalid-ticket", token)
    assert bad.status_code == 404 and token not in bad.text
    first = _capture_widget(client, path, ticket, token)
    assert first.status_code == 204 and not first.content
    assert _capture_widget(client, path, refreshed["ticket"], token).status_code == 204
    assert _capture_widget(client, path, ticket, _token()).status_code == 409
    assert client.get(PATH, headers=auth).json()["version"] == service.version
    state = client.get(f"{path}/widget", headers=auth)
    assert state.json() == {"capture_ready": True, "confirmation": None}
    assert ticket not in state.text and token not in state.text
    assert _confirm_widget(client, path, auth, consent=False).status_code == 422
    different_login = _new_session(service.driver)
    assert client.get(f"{path}/widget", headers=different_login).status_code == 404
    assert _confirm_widget(client, path, different_login).status_code == 404
    other_driver = _new_session(user_factory(role=UserRole.driver, taxi_approved=False))
    assert _confirm_widget(client, path, other_driver).status_code == 404

    confirmed = _confirm_widget(client, path, auth)
    assert confirmed.status_code == 200 and token not in confirmed.text
    assert set(confirmed.json()) == {"version", "confirmed_at"}
    assert confirmed.json()["version"] != service.version
    service.toggle(PAID_SWITCH, False)
    assert _confirm_widget(client, path, auth).json() == confirmed.json()
    assert client.get(f"{path}/widget", headers=auth).json() == {
        "capture_ready": False, "confirmation": confirmed.json(),
    }
    with Session(engine) as db:
        row = db.get(RideshareBankRecipientSetup, widget["setup_id"])
        assert row.widget_token_ciphertext is None
        assert bank_recipient_token(db, service.driver["id"], row.result_version,
                                    cipher=service.runtime.cipher, scope=service.runtime.recipient_scope) == token


def test_widget_ticket_cannot_cross_attempts_or_survive_cancellation(client, setup):
    service, auth = setup
    first, widget = _begin_widget(client, auth, service.version)
    different, _ = _begin_widget(client, _new_session(service.driver), service.version)
    old = _begin(client, auth, service.version)
    assert _capture_widget(client, different, widget["ticket"], _token()).status_code == 404
    assert _capture_widget(client, old, widget["ticket"], _token()).status_code == 404
    assert _confirm_widget(client, old, auth).status_code == 404
    assert _capture_widget(client, first, widget["ticket"], _token()).status_code == 204
    assert client.delete(f"{first}/widget", headers=auth).status_code == 204
    assert _capture_widget(client, first, widget["ticket"], _token()).status_code == 404
    assert _confirm_widget(client, first, auth).status_code == 404
    assert client.get(PATH, headers=auth).json()["version"] == service.version


@pytest.mark.parametrize("invalidated", ["pause", "shop", "expired", "version"])
def test_widget_rejects_a_captured_token_after_context_changes(client, setup, monkeypatch, invalidated):
    service, auth = setup
    path, widget = _begin_widget(client, auth, service.version)
    token = _token()
    assert _capture_widget(client, path, widget["ticket"], token).status_code == 204
    if invalidated == "pause":
        service.toggle(PAID_SWITCH, False)
        service.toggle(PAID_SWITCH, True)
    elif invalidated == "shop":
        monkeypatch.setitem(client.app.dependency_overrides, receipt_bank_runtime,
                            lambda: replace(service.runtime, provider_account_id="another-shop"))
    elif invalidated == "expired":
        with Session(engine) as db:
            db.get(RideshareBankRecipientSetup, widget["setup_id"]).expires_at = utcnow() - timedelta(seconds=1)
            db.commit()
    else:
        revoked = client.post(f"{PATH}/revoke", headers=auth, json={"version": service.version})
        assert revoked.status_code == 200
    assert _confirm_widget(client, path, auth).status_code == 409
    assert _capture_widget(client, path, widget["ticket"], token).status_code == 404
    with Session(engine) as db:
        assert db.get(RideshareBankRecipientSetup, widget["setup_id"]) is None


@pytest.mark.parametrize("capture_first", [False, True])
def test_widget_capture_and_consent_are_closed_by_session_logout(client, setup, capture_first):
    service, _ = setup
    pair = _new_session_pair(service.driver)
    auth = {"Authorization": f"Bearer {pair['access_token']}"}
    path, widget = _begin_widget(client, auth, service.version)
    token = _token()
    if capture_first:
        assert _capture_widget(client, path, widget["ticket"], token).status_code == 204
    logged_out = client.post("/api/v1/auth/logout/session", headers={"Authorization": f"Bearer {pair['logout_token']}"})
    assert logged_out.status_code == 200
    assert _confirm_widget(client, path, auth).status_code == 401
    assert _capture_widget(client, path, widget["ticket"], token).status_code == 404
    assert client.get(PATH, headers=_new_session(service.driver)).json()["version"] == service.version
    with Session(engine) as db:
        assert db.get(RideshareBankRecipientSetup, widget["setup_id"]) is None


def test_concurrent_widget_captures_keep_one_token_and_confirmations_keep_one_receipt(client, setup):
    service, auth = setup
    path, widget = _begin_widget(client, auth, service.version)
    tokens = [_token(), _token()]
    capture_barrier = Barrier(2)

    def capture(token):
        capture_barrier.wait(timeout=10)
        return _capture_widget(client, path, widget["ticket"], token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        captures = list(pool.map(capture, tokens))
    assert sorted(response.status_code for response in captures) == [204, 409]
    winner = next(token for token, response in zip(tokens, captures) if response.status_code == 204)
    confirm_barrier = Barrier(2)

    def confirm():
        confirm_barrier.wait(timeout=10)
        return _confirm_widget(client, path, auth)

    with ThreadPoolExecutor(max_workers=2) as pool:
        confirmations = [pool.submit(confirm) for _ in range(2)]
        first, second = [future.result(timeout=20) for future in confirmations]
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    with Session(engine) as db:
        record = db.get(RideshareBankRecipientSetup, widget["setup_id"])
        assert record.widget_token_ciphertext is None
        assert bank_recipient_token(db, service.driver["id"], record.result_version,
                                    cipher=service.runtime.cipher, scope=service.runtime.recipient_scope) == winner


def test_widget_token_and_ticket_do_not_escape_via_http_errors_or_access_log(client, setup, caplog):
    service, auth = setup
    path, widget = _begin_widget(client, auth, service.version)
    ticket, token = widget["ticket"], _token()
    invalid = client.post(f"{path}/widget-capture",
                          json={"ticket": ticket, "token": token, "extra": {"do_not_echo": token}})
    assert invalid.status_code == 422
    assert token not in invalid.text and ticket not in invalid.text
    captured = _capture_widget(client, path, ticket, token)
    assert captured.status_code == 204 and captured.headers["cache-control"] == "no-store"
    assert ticket not in caplog.text and token not in caplog.text


def test_widget_ciphertext_cannot_be_reused_for_a_different_attempt(client, setup):
    service, auth = setup
    first, widget = _begin_widget(client, auth, service.version)
    second_auth = _new_session(service.driver)
    second, other = _begin_widget(client, second_auth, service.version)
    assert _capture_widget(client, first, widget["ticket"], _token()).status_code == 204
    with Session(engine) as db:
        origin = db.get(RideshareBankRecipientSetup, widget["setup_id"])
        destination = db.get(RideshareBankRecipientSetup, other["setup_id"])
        destination.widget_token_ciphertext = origin.widget_token_ciphertext
        db.commit()
    assert _confirm_widget(client, second, second_auth).status_code == 409
    assert client.get(PATH, headers=auth).json()["version"] == service.version
    assert _confirm_widget(client, first, auth).status_code == 200


def test_new_widget_endpoints_stay_closed_in_production(client, setup, monkeypatch):
    service, auth = setup
    path, widget = _begin_widget(client, auth, service.version)
    monkeypatch.setattr(settings, "env", "production")
    assert client.post(f"{PATH}/setup/widget", headers=auth, json={"version": service.version}).status_code == 409
    assert _capture_widget(client, path, widget["ticket"], _token()).status_code == 404
    assert _confirm_widget(client, path, auth).status_code == 404


def test_expired_widget_capture_is_pruned_but_legacy_attempt_keeps_its_window(user_factory):
    driver = user_factory(role=UserRole.driver, taxi_approved=False)["id"]
    now = utcnow()
    with Session(engine) as db:
        common = dict(user_id=driver, session_fingerprint="a" * 64, test_mode=True,
                      paid_revision=1, card_revision=1, expires_at=now - timedelta(seconds=1))
        legacy = RideshareBankRecipientSetup(**common)
        widget = RideshareBankRecipientSetup(**common, via_widget=True, widget_token_ciphertext=b"opaque")
        legacy_id, widget_id = legacy.id, widget.id
        db.add(legacy)
        db.add(widget)
        db.commit()
    _, table, where, params = next(rule for rule in _rules(now) if rule[1] == "ridesharebankrecipientsetup")
    assert _delete_batched(table, f"({where}) AND user_id = :driver_id", {**params, "driver_id": driver}) == 1
    with Session(engine) as db:
        assert db.get(RideshareBankRecipientSetup, legacy_id) is not None
        assert db.get(RideshareBankRecipientSetup, widget_id) is None


def test_widget_migration_keeps_legacy_row_and_protects_widget_attempts(tmp_path, monkeypatch):
    db, config = _isolated_database(tmp_path, monkeypatch, "YULDASH_WIDGET_MIGRATION_DB", "widget-handoff.sqlite3")
    previous, target = "db_chat_message_receipt", "dc_rideshare_widget_handoff"
    table = "ridesharebankrecipientsetup"
    try:
        command.upgrade(config, previous)
        with db.begin() as connection:
            # The baseline imports current ORM metadata. Recreate the previous physical columns for this test.
            for name in ("widget_token_ciphertext", "via_widget"):
                if name in {column["name"] for column in inspect(connection).get_columns(table)}:
                    connection.execute(text(f"ALTER TABLE {table} DROP COLUMN {name}"))
        with Session(db) as session:
            driver = User(phone="tg-widget-migration-test", name="Widget migration", role=UserRole.driver)
            session.add(driver)
            session.flush()
            driver_id = driver.id
            session.execute(text(f"""INSERT INTO {table}
                (id, user_id, session_fingerprint, test_mode, paid_revision, card_revision, expires_at)
                VALUES (:id, :owner, :fingerprint, true, 1, 1, :expiry)"""),
                {"id": "a" * 32, "owner": driver_id, "fingerprint": "b" * 64, "expiry": utcnow()})
            session.commit()

        command.upgrade(config, target)
        with Session(db) as session:
            assert session.get(RideshareBankRecipientSetup, "a" * 32).via_widget is False
            attempt = RideshareBankRecipientSetup(
                user_id=driver_id, session_fingerprint="b" * 64, test_mode=True, paid_revision=1, card_revision=1,
                expires_at=utcnow(), via_widget=True, widget_token_ciphertext=b"opaque",
            )
            widget_id = attempt.id
            session.add(attempt)
            session.commit()
        with pytest.raises(RuntimeError, match="must be preserved"):
            command.downgrade(config, previous)
        with Session(db) as session:
            assert session.get(RideshareBankRecipientSetup, widget_id).widget_token_ciphertext == b"opaque"
            session.delete(session.get(RideshareBankRecipientSetup, widget_id))
            session.commit()

        command.downgrade(config, previous)
        with db.connect() as connection:
            assert connection.execute(text(f"SELECT id FROM {table}")).scalar_one() == "a" * 32
        assert "via_widget" not in {column["name"] for column in inspect(db).get_columns(table)}
    finally:
        db.dispose()


def test_standalone_widget_page_and_assets_are_synthetic_only(client, setup, monkeypatch):
    _, _auth = setup
    paths = (f"{PATH}/widget-page", f"{PATH}/widget-assets/page.js", f"{PATH}/widget-assets/page.css")
    page, script, style = [client.get(path) for path in paths]
    for response in (page, script, style):
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["cross-origin-opener-policy"] == "same-origin"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert "connect-src 'self'" in response.headers["content-security-policy"]
    assert "text/html" in page.headers["content-type"]
    assert "widget-assets/page.js" in page.text
    assert "text/javascript" in script.headers["content-type"]
    assert 'credentials: "omit"' in script.text and 'redirect: "error"' in script.text
    assert "text/css" in style.headers["content-type"]
    with monkeypatch.context() as patch:
        patch.setitem(client.app.dependency_overrides, receipt_bank_runtime, lambda: None)
        assert [client.get(path).status_code for path in paths] == [404, 404, 404]
    monkeypatch.setattr(settings, "env", "production")
    assert [client.get(path).status_code for path in paths] == [404, 404, 404]



@pytest.fixture
def test_shop_widget(setup, monkeypatch, client, user_factory):
    service, _ = setup
    driver = user_factory("Test-shop driver", role=UserRole.driver, taxi_approved=False)
    pair = _new_session_pair(driver)
    calls = []

    def verify():
        calls.append(True)

    runtime = replace(service.runtime, provider_account_id="test-shop-scope",
                      test_widget=BankTestWidget("12345", verify))
    monkeypatch.setitem(client.app.dependency_overrides, receipt_bank_runtime, lambda: runtime)
    return service, driver, pair, calls, runtime


def _begin_test_widget(client, auth):
    response = client.post(f"{PATH}/setup/widget", headers=auth, json={"version": None})
    assert response.status_code == 200
    result = response.json()
    assert result["mode"] == "yookassa_test"
    return f"{PATH}/setup/{result['setup_id']}", result["ticket"]


def test_test_shop_capture_requires_verified_open_and_explicit_consent(client, test_shop_widget):
    _, driver, pair, checks, runtime = test_shop_widget
    auth = {"Authorization": f"Bearer {pair['access_token']}"}
    path, ticket = _begin_test_widget(client, auth)
    token = "Test-Alias.001.synthetic"
    assert client.post(f"{PATH}/setup", headers=auth, json={"version": None}).status_code == 409
    assert _capture_widget(client, path, ticket, token).status_code == 404
    assert _confirm_widget(client, path, auth).status_code == 409
    assert client.post(f"{path}/widget-open", json={"ticket": "invalid"}).status_code == 404
    assert checks == []

    response = client.post(f"{path}/widget-open", json={"ticket": ticket})
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert response.json()["shop_id"] == "12345" and checks == [True]
    capture_ticket = response.json()["capture_ticket"]
    assert capture_ticket and capture_ticket != ticket
    assert _capture_widget(client, path, capture_ticket, _token()).status_code == 422
    assert _capture_widget(client, path, capture_ticket, token).status_code == 204
    assert _capture_widget(client, path, capture_ticket, token).status_code == 204
    assert _capture_widget(client, path, capture_ticket, token + "replacement").status_code == 409
    assert client.get(PATH, headers=auth).json()["version"] is None

    restored = client.post(f"{path}/widget-open", json={"ticket": ticket}).json()
    assert restored == {"capture_ready": True, "capture_ticket": None, "shop_id": None}
    assert checks == [True]
    other_login = _new_session(driver)
    assert _confirm_widget(client, path, other_login).status_code == 404
    result = _confirm_widget(client, path, auth)
    assert result.status_code == 200
    receipt = result.json()
    assert _confirm_widget(client, path, auth).json() == receipt
    assert token not in result.text
    with Session(engine) as db:
        row = db.get(RideshareBankRecipientSetup, path.rsplit("/", 1)[1])
        assert row.widget_token_ciphertext is None
        assert bank_recipient_token(db, driver["id"], receipt["version"],
                                    cipher=runtime.cipher, scope=runtime.recipient_scope) == token


@pytest.mark.parametrize("condition", ["unverified", "paused_during_verification", "cancelled", "expired", "new_login", "different_shop"])
def test_test_shop_open_or_callback_closes_on_invalid_context(client, test_shop_widget, monkeypatch, condition):
    service, driver, pair, _, runtime = test_shop_widget
    auth = {"Authorization": f"Bearer {pair['access_token']}"}
    path, ticket = _begin_test_widget(client, auth)
    if condition in ("unverified", "paused_during_verification"):
        def verify():
            if condition == "unverified":
                raise BankOutcomeUnknown("Synthetic merchant response")
            service.toggle(PAID_SWITCH, False)

        configured = replace(runtime, test_widget=replace(runtime.test_widget, verify_shop=verify))
        monkeypatch.setitem(client.app.dependency_overrides, receipt_bank_runtime, lambda: configured)
        blocked = client.post(f"{path}/widget-open", json={"ticket": ticket})
        assert blocked.status_code == (503 if condition == "unverified" else 409)
        assert "capture_ticket" not in blocked.text
        assert _capture_widget(client, path, ticket, "Test-Alias.001.synthetic").status_code == 404
        return

    capture_ticket = client.post(f"{path}/widget-open", json={"ticket": ticket}).json()["capture_ticket"]
    if condition == "cancelled":
        assert client.delete(f"{path}/widget", headers=auth).status_code == 204
    elif condition == "expired":
        with Session(engine) as db:
            row = db.get(RideshareBankRecipientSetup, path.rsplit("/", 1)[1])
            row.expires_at = utcnow() - timedelta(seconds=1)
            db.commit()
    elif condition == "new_login":
        logout = client.post("/api/v1/auth/logout/session", headers={"Authorization": f"Bearer {pair['logout_token']}"})
        assert logout.status_code == 200
        assert _new_session(driver) != auth
    else:
        different = replace(runtime, provider_account_id="different-test-shop")
        monkeypatch.setitem(client.app.dependency_overrides, receipt_bank_runtime, lambda: different)
    assert _capture_widget(client, path, capture_ticket, "Test-Alias.001.synthetic").status_code in {404, 409}
    with Session(engine) as db:
        assert db.get(RideshareBankRecipient, driver["id"]) is None


def test_test_shop_scope_preserves_an_existing_synthetic_recipient(client, test_shop_widget):
    service, _, _, _, _ = test_shop_widget
    old_login = _new_session(service.driver)
    assert client.get(PATH, headers=old_login).json()["can_revoke"] is False
    assert client.post(f"{PATH}/setup/widget", headers=old_login, json={"version": service.version}).status_code == 409
    assert client.post(f"{PATH}/revoke", headers=old_login, json={"version": service.version}).status_code == 409
    with Session(engine) as db:
        assert bank_recipient_token(db, service.driver["id"], service.version, cipher=service.runtime.cipher,
                                    scope=service.runtime.recipient_scope) == "synthetic-payout-token"


def test_sdk_frame_requires_test_shop_runtime_and_has_separate_policy(client, test_shop_widget, monkeypatch):
    frame = client.get(f"{PATH}/widget-assets/sdk-frame")
    assert frame.status_code == 200
    assert frame.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in frame.headers["Content-Security-Policy"]
    parent = client.get(f"{PATH}/widget-page")
    assert "https://yookassa.ru" not in parent.headers["Content-Security-Policy"]
    assert "frame-src 'self'" in parent.headers["Content-Security-Policy"]
    assert client.get(f"{PATH}/widget-assets/sdk-frame.js").status_code == 200
    service, _, _, _, _ = test_shop_widget
    monkeypatch.setitem(client.app.dependency_overrides, receipt_bank_runtime, lambda: service.runtime)
    assert client.get(f"{PATH}/widget-assets/sdk-frame").status_code == 404
    assert client.get(f"{PATH}/widget-assets/sdk-frame.js").status_code == 404
