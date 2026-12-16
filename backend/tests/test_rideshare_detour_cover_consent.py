"""Exercise the private shortfall-cover command against genuine sealed evidence."""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from queue import Queue

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import text
from sqlmodel import Session, select

from app import idempotency
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, BookingStatus, CommandReceipt, LedgerEntry, Payment, Ride, User
from app.rideshare_detour_cover_models import DetourShortfallCoverConsent
from app.routers.meeting_shortfall_cover import CoverConsentIn, accept_shortfall_cover
from test_rideshare_detour_contribution_measurement import _sealed_for_reader, contribution_case  # noqa: F401
from test_rideshare_detour_joint_authority import current_joint, postgres  # noqa: F401
from test_rideshare_detour_joint_cap import joint_case  # noqa: F401
from test_rideshare_detour_joint_driver import joint_offer  # noqa: F401
from test_rideshare_detour_joint_passenger import _contend, _wait_on_holder
from test_rideshare_detour_route import axis, catalog  # noqa: F401
from test_rideshare_detour_shared_request import approved_request  # noqa: F401
from test_rideshare_detour_shortfall_cover import _enable, _preview, _saved_state
from test_rideshare_detour_shortfall_junction import _prepare as prepare_one_side


_WRITE = "rideshare_detour_shortfall_cover_consent_enabled"
_SCOPE = idempotency.Scope.BOOKING_DETOUR_SHORTFALL_COVER.value
_KEY = "cmd1_cover_shortfall_synthetic"


def _submit(client, case, body, key=_KEY, role="passenger"):
    return client.post(
        f"/bookings/{case.booking_id}/commands/v1/accept-detour-shortfall-cover", json=body,
        headers={**case.actors[role]["auth"], "Idempotency-Key": key},
    )


def _receipt(client, case, terms_key, role="passenger"):
    headers = case.actors[role]["auth"] if role else {}
    return client.get(f"/bookings/{case.booking_id}/detour/shortfall/cover-receipt",
                      params={"terms_key": terms_key}, headers=headers)


def _body(client, case):
    preview = _preview(client, case)
    assert preview.status_code == 200, preview.text
    terms = preview.json()
    assert terms["sides"] == ["pickup", "dropoff"]
    assert re.fullmatch(r"[0-9a-f]{64}", terms["terms_key"])
    return {field: terms[field] for field in ("terms_key", "total_rubles")}


def _consents(case):
    with Session(engine) as session:
        return session.exec(select(DetourShortfallCoverConsent).where(
            DetourShortfallCoverConsent.booking_id == case.booking_id,
        )).all()


def _money(case):
    with Session(engine) as session:
        return (
            session.exec(select(Payment).where(Payment.booking_id == case.booking_id)).all(),
            session.exec(select(LedgerEntry).where(LedgerEntry.booking_id == case.booking_id)).all(),
        )


def _state(client, case, role="passenger"):
    result = client.get(f"/bookings/{case.booking_id}/detour", headers=case.actors[role]["auth"])
    assert result.status_code == 200, result.text
    return result.json()


def _direct(session, case, body, key=_KEY):
    account = case.actors["passenger"]
    user = session.get(User, account["id"])
    scheme, token = account["auth"]["Authorization"].split()
    return accept_shortfall_cover(
        case.booking_id, CoverConsentIn.model_validate(body), idempotency.CommandInput(key, body),
        user, HTTPAuthorizationCredentials(scheme=scheme, credentials=token), session,
    )


def test_shortfall_cover_consent_defaults_off(client, user_factory):
    assert Settings.model_fields[_WRITE].default is False
    person = user_factory("CoverConsentOff")
    response = client.post(
        "/bookings/1/commands/v1/accept-detour-shortfall-cover",
        json={"terms_key": "a" * 64, "total_rubles": 0}, headers={**person["auth"], "Idempotency-Key": _KEY},
    )
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["detail"]["code"] == "detour_shortfall_cover_consent_off"


@postgres
def test_exact_cover_receipt_survives_off_and_unchanged_booking_money(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    identifier = _sealed_for_reader(case, monkeypatch, 3)
    _enable(monkeypatch)
    assert "terms_key" not in _preview(client, case).json()
    assert "shortfall_cover_consent_enabled" not in _state(client, case)
    monkeypatch.setattr(settings, _WRITE, True)
    assert _state(client, case)["shortfall_cover_consent_enabled"] is True
    assert "shortfall_cover_consent_enabled" not in _state(client, case, "driver")
    body = _body(client, case)
    assert body == _body(client, case)
    before = _saved_state(case, identifier)
    assert _money(case) == ([], [])
    for role in ("driver", "other"):
        assert _submit(client, case, body, role=role).status_code == 403
    accepted = _submit(client, case, body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.headers["cache-control"] == "no-store"
    receipt = accepted.json()
    assert receipt == {
        **body, "sides": ["pickup", "dropoff"], "maximum_rubles": 10, "accepted_at": receipt["accepted_at"],
    }
    assert receipt["total_rubles"] == 10 and receipt["accepted_at"].endswith("Z")
    assert _submit(client, case, body, key=_KEY + "_other_key").json() == receipt
    assert len(_consents(case)) == 1
    conflict = _submit(client, case, {**body, "total_rubles": 9})
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "idempotency_key_reused"

    monkeypatch.setattr(settings, _WRITE, False)
    assert "terms_key" not in _preview(client, case).json()
    assert "shortfall_cover_consent_enabled" not in _state(client, case)
    assert _submit(client, case, body, _KEY + "_off").status_code == 404
    assert _submit(client, case, body).json() == receipt
    stored = _receipt(client, case, body["terms_key"])
    assert stored.json() == receipt and stored.headers["cache-control"] == "no-store"
    for role, status in (("driver", 403), ("other", 403), (None, 401)):
        refused = _receipt(client, case, body["terms_key"], role)
        assert refused.status_code == status and refused.headers["cache-control"] == "no-store"

    reconciled = client.get(f"/command-intents/{_KEY}", headers=case.actors["passenger"]["auth"]).json()
    assert reconciled["current"] == {"accepted": True, "terms_key": receipt["terms_key"]}
    assert (reconciled["scope"], reconciled["state"], reconciled["ref_id"]) == (_SCOPE, "applied", case.booking_id)
    assert reconciled["target_id"] == case.booking_id
    assert reconciled["payload_hash"] == idempotency.wire_fingerprint(_SCOPE, case.booking_id, body)
    after = _saved_state(case, identifier)
    assert after[:4] == before[:4] and _money(case) == ([], [])
    assert len(after[-1]) == len(before[-1])

    monkeypatch.setattr(settings, "rideshare_detour_shortfall_cover_preview_enabled", False)
    with Session(engine) as session, session.begin():
        session.get(Booking, case.booking_id).status = BookingStatus.cancelled
    assert _receipt(client, case, body["terms_key"]).json() == receipt
    with Session(engine) as session, session.begin():
        session.get(User, case.actors["passenger"]["id"]).auth_epoch += 1
    assert _receipt(client, case, body["terms_key"]).status_code == 401
    assert _submit(client, case, body).status_code == 401


@postgres
@pytest.mark.parametrize("side", ["pickup", "dropoff"])
def test_cover_write_uses_current_single_side_driver_receipt(client, request, joint_case, monkeypatch, side):  # noqa: F811
    receipt_name = f"{side}_receipt"
    joint_case[receipt_name] = replace(joint_case[receipt_name], maximum_rubles=20)
    case = request.getfixturevalue("contribution_case")
    identifier = prepare_one_side(case, monkeypatch, side)
    _enable(monkeypatch)
    monkeypatch.setattr(settings, _WRITE, True)
    preview = _preview(client, case)
    assert preview.status_code == 200, preview.text
    terms = preview.json()
    assert terms["sides"] == [side] and terms["maximum_rubles"] == 20
    assert 0 < terms["total_rubles"] <= 20 and re.fullmatch(r"[0-9a-f]{64}", terms["terms_key"])
    body = {key: terms[key] for key in ("terms_key", "total_rubles")}
    before = _saved_state(case, identifier)
    response = _submit(client, case, body)
    assert response.status_code == 200, response.text
    assert response.json() == {**terms, "accepted_at": response.json()["accepted_at"]}
    assert len(_consents(case)) == 1
    assert _saved_state(case, identifier)[:4] == before[:4] and _money(case) == ([], [])


@postgres
@pytest.mark.parametrize("change", ["amount", "driver", "meeting_version", "reschedule", "cancelled"])
def test_cover_write_refuses_changed_terms(client, contribution_case, monkeypatch, change):  # noqa: F811
    case = contribution_case
    identifier = _sealed_for_reader(case, monkeypatch, 3)
    _enable(monkeypatch)
    monkeypatch.setattr(settings, _WRITE, True)
    body = _body(client, case)
    with Session(engine) as session, session.begin():
        booking = session.get(Booking, case.booking_id)
        if change == "driver":
            session.get(Ride, case.ride_id).driver_id = case.actors["other"]["id"]
        elif change == "meeting_version":
            booking.meet_version += 1
        elif change == "reschedule":
            booking.schedule_offer_state = "pending"
        elif change == "cancelled":
            booking.status = BookingStatus.cancelled
        else:
            body["total_rubles"] -= 1

    before = _saved_state(case, identifier)
    response = _submit(client, case, body)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "detour_shortfall_cover_changed"
    assert _consents(case) == []
    assert _saved_state(case, identifier)[:4] == before[:4] and _money(case) == ([], [])


@postgres
@pytest.mark.parametrize("second_key", [_KEY, _KEY + "_competing"])
def test_two_cover_attempts_write_one_subject_receipt(client, contribution_case, monkeypatch, second_key):  # noqa: F811
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 3)
    _enable(monkeypatch)
    monkeypatch.setattr(settings, _WRITE, True)
    body = _body(client, case)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(_submit, client, case, body, _KEY)
        second = executor.submit(_submit, client, case, body, second_key)
        one, two = first.result(timeout=10), second.result(timeout=10)
    assert one.status_code == 200, one.text
    assert two.status_code == 200, two.text
    assert one.json() == two.json()
    assert len(_consents(case)) == 1


@postgres
def test_closing_a_cover_key_before_delivery_preserves_the_next_explicit_choice(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 3)
    _enable(monkeypatch)
    monkeypatch.setattr(settings, _WRITE, True)
    body = _body(client, case)
    close = {
        "scope": _SCOPE, "target_id": case.booking_id,
        "payload_hash": idempotency.wire_fingerprint(_SCOPE, case.booking_id, body),
    }
    auth = case.actors["passenger"]["auth"]
    first = client.post(f"/command-intents/{_KEY}/close", json=close, headers=auth)
    assert first.status_code == 200 and first.json()["state"] == "closed_no_effect"
    assert _submit(client, case, body).status_code == 409
    assert _consents(case) == []

    accepted_key = _KEY + "_accepted"
    accepted = _submit(client, case, body, accepted_key)
    assert accepted.status_code == 200
    second = client.post(f"/command-intents/{accepted_key}/close", json=close, headers=auth)
    assert second.status_code == 200 and second.json()["state"] == "applied"
    assert _receipt(client, case, body["terms_key"]).json() == accepted.json()


@postgres
@pytest.mark.parametrize(("winner", "status"), [("departure", 409), ("off", 404), ("logout", 401)])
def test_cover_rechecks_after_waiting_on_a_prior_write(client, contribution_case, monkeypatch, winner, status):  # noqa: F811
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 3)
    _enable(monkeypatch)
    monkeypatch.setattr(settings, _WRITE, True)
    body = _body(client, case)
    waiting = Queue()

    def action(session):
        with pytest.raises(HTTPException) as refused:
            _direct(session, case, body)
        return refused.value.status_code

    with ThreadPoolExecutor(max_workers=1) as executor, Session(engine) as holder:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if winner == "logout":
            account = holder.get(User, case.actors["passenger"]["id"], with_for_update=True)
        else:
            ride = holder.get(Ride, case.ride_id, with_for_update=True)
        pending = executor.submit(_contend, waiting, action)
        try:
            _wait_on_holder(holder, pid, waiting, pending)
            if winner == "logout":
                account.auth_epoch += 1
            elif winner == "departure":
                ride.actual_departed_at = case.clock[0]
            else:
                monkeypatch.setattr(settings, _WRITE, False)
            holder.commit()
        finally:
            holder.rollback()
        assert pending.result(timeout=5) == status
    assert _consents(case) == []


@postgres
def test_cover_subject_and_command_roll_back_together(client, contribution_case, monkeypatch):  # noqa: F811
    case = contribution_case
    _sealed_for_reader(case, monkeypatch, 3)
    _enable(monkeypatch)
    monkeypatch.setattr(settings, _WRITE, True)
    body = _body(client, case)

    def fail_save(session, *_args, **_kwargs):
        session.flush()
        raise RuntimeError("synthetic rollback between the receipt writes")

    with monkeypatch.context() as patch:
        patch.setattr(idempotency, "_save", fail_save)
        with Session(engine) as session, pytest.raises(RuntimeError, match="synthetic rollback"):
            _direct(session, case, body)
    assert _consents(case) == []
    with Session(engine) as session:
        assert session.exec(select(CommandReceipt).where(
            CommandReceipt.target_id == case.booking_id, CommandReceipt.scope == _SCOPE,
        )).all() == []
    assert _submit(client, case, body).status_code == 200
