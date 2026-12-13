"""Detour reviews keep their status and evidence during a confirmed duty transfer."""

from datetime import datetime, timedelta, timezone
from threading import Event

import pytest
from sqlmodel import Session

from app import rideshare_detour_duty as duty
from app.db import engine
from app.models import Booking, Incident, User, UserRole
from app.rideshare_detour_duty_models import DetourReviewFollowup
from app.routers import auth, incidents
from app.routers.auth import _complete_login
from test_rideshare_detour_agreement import trip as trip
from test_rideshare_detour_cases import _change, _decision, _notice_count
from test_rideshare_detour_cases import automatic_case as automatic_case
from test_rideshare_detour_completion import two_detours as two_detours
from test_rideshare_detour_owner_response import _race


def _followup(client, actor, case_id, revision, action, **fields):
    return client.post(f"/admin/incidents/{case_id}/detour-followup", headers=actor["auth"],
                       json={"action": action, "expected_detour_revision": revision, **fields})


def _case(client, actor, case_id):
    result = client.get(f"/incidents/{case_id}", headers=actor["auth"])
    assert result.status_code == 200, result.text
    return result.json()


def _in_queue(client, actor, queue, case_id):
    result = client.get("/admin/incidents", params={"detour_queue": queue}, headers=actor["auth"])
    assert result.status_code == 200, result.text
    return any(entry["id"] == case_id for entry in result.json())


def _admin(user_factory, name="Азат Дежурный"):
    return user_factory(name, role=UserRole.admin)


def _review_time():
    return (datetime.now(timezone(timedelta(hours=5))) + timedelta(hours=3)).replace(microsecond=0)


def test_confirmed_handoff_preserves_case_and_reports_delay_to_both_sides(
    client, automatic_case, user_factory, monkeypatch,
):
    driver, owner, form, case_id = automatic_case
    duty_admin, reserve, third_admin = (_admin(user_factory, name) for name in ("Азат Дежурный", "Алия Резерв", "Марат"))
    stranger = user_factory("Посторонний")
    original = _case(client, owner, case_id)
    booking_path = form["booking_id"]
    with Session(engine) as session:
        fare_before = session.get(Booking, booking_path).price
    notice_count = _notice_count(case_id)
    audit = []
    monkeypatch.setattr(incidents, "admin_action", lambda uid, action, **details: audit.append((uid, action, details)))

    assert original["detour_followup"] == {"assigned": False, "responsible_name": "", "delay_reason": "", "next_review_at": None}
    assert _in_queue(client, duty_admin, "unassigned", case_id)
    assert _followup(client, owner, case_id, 0, "claim").status_code == 403
    assert client.get(f"/incidents/{case_id}", headers=stranger["auth"]).status_code == 403
    picked = _followup(client, duty_admin, case_id, 0, "claim")
    assert picked.status_code == 200, picked.text
    assert picked.json()["detour_followup"]["assigned"] is True
    assert picked.json()["detour_followup_admin"]["responsible_id"] == duty_admin["id"]
    assert not _in_queue(client, duty_admin, "unassigned", case_id)
    assert _followup(client, reserve, case_id, 1, "claim").status_code == 409
    assert _followup(client, reserve, case_id, 1, "accept_handoff").status_code == 409
    assert _followup(client, reserve, case_id, 1, "schedule",
                     delay_reason="Жду ответ", next_review_at=_review_time().isoformat()).status_code == 403

    reserve_path = f"/admin/incidents/{case_id}/detour-reserves"
    assert client.get(reserve_path, headers=reserve["auth"]).status_code == 403
    reserves = client.get(reserve_path, headers=duty_admin["auth"])
    assert reserves.status_code == 200, reserves.text
    entries = {row["id"]: row for row in reserves.json()}
    assert entries[reserve["id"]] == {"id": reserve["id"], "name": "Алия Резерв"}
    assert not {duty_admin["id"], owner["id"], driver["id"]} & entries.keys()
    for ineligible in (duty_admin, owner, stranger):
        assert _followup(client, duty_admin, case_id, 1, "offer_handoff", reserve_id=ineligible["id"]).status_code == 422

    next_review = _review_time()
    reason = "Сверяем объяснения"
    delay = {"delay_reason": reason, "next_review_at": next_review.isoformat()}
    scheduled = _followup(client, duty_admin, case_id, 1, "schedule", **delay)
    assert scheduled.status_code == 200, scheduled.text
    for actor in (driver, owner):
        case = _case(client, actor, case_id)
        assert case["detour_followup"]["responsible_name"] == "Азат"
        assert case["detour_followup"]["delay_reason"] == reason
        assert datetime.fromisoformat(case["detour_followup"]["next_review_at"]) == next_review
        assert "detour_followup_admin" not in case
        assert case["detour_context"] == original["detour_context"]
    assert _notice_count(case_id) == notice_count + 2
    assert not _in_queue(client, duty_admin, "due", case_id)
    assert _followup(client, duty_admin, case_id, 1, "schedule", **delay).status_code == 409
    assert _followup(client, duty_admin, case_id, 2, "schedule", **delay).json()["detour_revision"] == 2
    assert _notice_count(case_id) == notice_count + 2

    offered = _followup(client, duty_admin, case_id, 2, "offer_handoff", reserve_id=reserve["id"])
    assert offered.status_code == 200, offered.text
    assert offered.json()["detour_followup_admin"]["responsible_id"] == duty_admin["id"]
    assert _in_queue(client, reserve, "handoff_to_me", case_id)
    assert not _in_queue(client, third_admin, "handoff_to_me", case_id)
    assert _followup(client, third_admin, case_id, 3, "accept_handoff").status_code == 409
    accepted = _followup(client, reserve, case_id, 3, "accept_handoff")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["detour_followup_admin"]["responsible_id"] == reserve["id"]
    assert not _in_queue(client, reserve, "handoff_to_me", case_id)
    direct = f"/admin/incidents/{case_id}/detour-followup"
    assert client.get(direct, headers=owner["auth"]).status_code == 403
    exact = client.get(direct, headers=reserve["auth"])
    assert exact.status_code == 200 and exact.json() == accepted.json()
    assert _followup(client, duty_admin, case_id, 4, "schedule", **delay).status_code == 403
    assert _followup(client, reserve, case_id, 3, "accept_handoff").status_code == 409
    monkeypatch.setattr(duty, "utcnow", lambda: next_review.astimezone(timezone.utc).replace(tzinfo=None))
    assert _in_queue(client, reserve, "due", case_id)
    after = _case(client, driver, case_id)
    assert after["detour_followup"]["responsible_name"] == "Алия"
    assert after["detour_followup"]["delay_reason"] == reason
    assert after["status"] == original["status"] == "under_review"
    assert (after["fault"], after["resolution"], after["compensation_kop"]) == (
        original["fault"], original["resolution"], original["compensation_kop"],
    )
    assert _notice_count(case_id) == notice_count + 2
    with Session(engine) as session:
        assert session.get(Booking, booking_path).price == fare_before
    assert [(uid, action) for uid, action, _ in audit] == [
        (duty_admin["id"], "incident.detour_followup.claim"),
        (duty_admin["id"], "incident.detour_followup.schedule"),
        (duty_admin["id"], "incident.detour_followup.offer_handoff"),
        (reserve["id"], "incident.detour_followup.accept_handoff"),
    ]
    assert all(details == {"incident_id": case_id} for _, _, details in audit)


@pytest.mark.parametrize("bad", [
    {"next_review_at": "2030-02-16T15:10:00"},
    {"next_review_at": 1900000000},
    {"next_review_at": "2000-02-16T15:10:00Z"},
    {"delay_reason": "   "},
    {"delay_reason": "Связь по +7 900 100 00 01"},
    {"delay_reason": "Причина на https://example.test"},
    {"expected_detour_revision": True},
])
def test_invalid_schedule_keeps_revision_and_no_notice(client, automatic_case, user_factory, bad):
    _, owner, _, case_id = automatic_case
    admin = _admin(user_factory)
    assert _followup(client, admin, case_id, 0, "claim").status_code == 200
    start = _notice_count(case_id)
    payload = {"action": "schedule", "expected_detour_revision": 1,
               "delay_reason": "Ждём сверку", "next_review_at": _review_time().isoformat(), **bad}
    response = client.post(f"/admin/incidents/{case_id}/detour-followup", headers=admin["auth"], json=payload)
    assert response.status_code == 422, response.text
    assert _notice_count(case_id) == start
    assert _case(client, owner, case_id)["detour_revision"] == 1


def test_resolution_ends_pending_offer_and_appeal_opens_fresh_assignment(client, automatic_case, user_factory):
    _, owner, _, case_id = automatic_case
    admin, reserve = _admin(user_factory), _admin(user_factory, "Резерв")
    assert _followup(client, admin, case_id, 0, "claim").status_code == 200
    assert _followup(client, admin, case_id, 1, "offer_handoff", reserve_id=reserve["id"]).status_code == 200
    assert _decision(client, admin, case_id, 2).status_code == 200
    assert _followup(client, reserve, case_id, 3, "accept_handoff").status_code == 409
    assert not _in_queue(client, reserve, "handoff_to_me", case_id)
    appealed = _change(client, owner, case_id, "appeal", expected_detour_revision=3, text="Есть уточнение")
    assert appealed.status_code == 200, appealed.text
    assert appealed.json()["detour_followup"]["assigned"] is False
    assert _in_queue(client, reserve, "unassigned", case_id)
    assert _followup(client, reserve, case_id, 4, "claim").status_code == 200


@pytest.mark.parametrize("erased", ["responsible", "reserve"])
def test_admin_erasure_keeps_case_and_invalidates_handoff(client, automatic_case, user_factory, erased):
    _, owner, _, case_id = automatic_case
    admin, reserve = _admin(user_factory), _admin(user_factory, "Резерв")
    assert _followup(client, admin, case_id, 0, "claim").status_code == 200
    assert _followup(client, admin, case_id, 1, "schedule", delay_reason="Ждём сверку",
                     next_review_at=_review_time().isoformat()).status_code == 200
    assert _followup(client, admin, case_id, 2, "offer_handoff", reserve_id=reserve["id"]).status_code == 200
    deleted = admin if erased == "responsible" else reserve
    response = client.post("/me/delete", headers=deleted["auth"])
    assert response.status_code == 200, response.text
    case = _case(client, owner, case_id)
    assert case["status"] == "under_review"
    assert case["detour_revision"] == 4
    assert case["detour_followup"]["delay_reason"] == "Ждём сверку"
    assert case["detour_followup"]["assigned"] == (erased == "reserve")
    with Session(engine) as session:
        row = session.get(DetourReviewFollowup, case_id)
        assert row.handoff_to_id is None and row.handoff_offered_at is None
        assert row.responsible_id == (admin["id"] if erased == "reserve" else None)
        assert session.get(User, deleted["id"]) is None


def test_telegram_role_revocation_reopens_duty_without_restoring_the_old_offer(
    client, automatic_case, user_factory, monkeypatch,
):
    _, owner, _, case_id = automatic_case
    admin, reserve = _admin(user_factory), _admin(user_factory, "Резерв")
    assert _followup(client, admin, case_id, 0, "claim").status_code == 200
    assert _followup(client, admin, case_id, 1, "offer_handoff", reserve_id=reserve["id"]).status_code == 200
    monkeypatch.setattr("app.routers.auth.settings.admin_phones", "")
    monkeypatch.setattr("app.routers.auth.settings.admin_telegram_chat_id", "")
    with Session(engine) as session:
        actor = session.get(User, admin["id"])
        _complete_login(session, actor, "", auth_method="telegram", telegram_proof=(actor.telegram_id, None))
        assert actor.role == UserRole.passenger
    assert _followup(client, admin, case_id, 3, "claim").status_code in (401, 403)
    assert _in_queue(client, reserve, "unassigned", case_id)
    assert not _in_queue(client, reserve, "handoff_to_me", case_id)
    assert _case(client, owner, case_id)["detour_revision"] == 3
    assert _followup(client, reserve, case_id, 3, "accept_handoff").status_code == 409
    assert _followup(client, reserve, case_id, 3, "claim").status_code == 200


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_claims_and_resolution_use_one_case_revision(client, automatic_case, user_factory):
    _, owner, _, case_id = automatic_case
    first, second = _admin(user_factory), _admin(user_factory, "Резерв")
    result = _race(lambda: _followup(client, first, case_id, 0, "claim"),
                   lambda: _followup(client, second, case_id, 0, "claim"))
    assert sorted(reply.status_code for reply in result) == [200, 409]
    admin, reserve = (first, second) if result[0].status_code == 200 else (second, first)
    assert _followup(client, admin, case_id, 1, "offer_handoff", reserve_id=reserve["id"]).status_code == 200
    before = _notice_count(case_id)
    handoff, resolution = _race(lambda: _followup(client, reserve, case_id, 2, "accept_handoff"),
                                lambda: _decision(client, admin, case_id, 2))
    assert sorted((handoff.status_code, resolution.status_code)) == [200, 409]
    case = _case(client, owner, case_id)
    assert case["detour_revision"] == 3
    assert _notice_count(case_id) == before + (2 if resolution.status_code == 200 else 0)
    with Session(engine) as session:
        assert session.get(DetourReviewFollowup, case_id).handoff_to_id is None
        assert session.get(Incident, case_id).status == ("resolved" if resolution.status_code == 200 else "under_review")


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_erasure_and_handoff_cannot_leave_the_erased_reserve_assigned(client, automatic_case, user_factory):
    _, owner, _, case_id = automatic_case
    admin, reserve = _admin(user_factory), _admin(user_factory, "Резерв")
    assert _followup(client, admin, case_id, 0, "claim").status_code == 200
    assert _followup(client, admin, case_id, 1, "offer_handoff", reserve_id=reserve["id"]).status_code == 200
    handoff, erasure = _race(lambda: _followup(client, reserve, case_id, 2, "accept_handoff"),
                            lambda: client.post("/me/delete", headers=reserve["auth"]))
    assert handoff.status_code in (200, 401, 403, 409), handoff.text
    assert erasure.status_code == 200, erasure.text
    case = _case(client, owner, case_id)
    assert case["status"] == "under_review"
    assert case["detour_followup"]["assigned"] == (handoff.status_code != 200)
    with Session(engine) as session:
        followup = session.get(DetourReviewFollowup, case_id)
        assert followup.responsible_id == (None if handoff.status_code == 200 else admin["id"])
        assert followup.handoff_to_id is None


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_role_revocation_and_resolution_lock_the_duty_user_before_the_case(
    client, automatic_case, user_factory, monkeypatch,
):
    _, owner, _, case_id = automatic_case
    admin = _admin(user_factory)
    assert _followup(client, admin, case_id, 0, "claim").status_code == 200
    monkeypatch.setattr(auth.settings, "admin_phones", "")
    monkeypatch.setattr(auth.settings, "admin_telegram_chat_id", "")
    resolving = Event()
    role_locked = Event()
    original_resolve = incidents._resolve_detour_case
    original_clear = auth.clear_assignment_for_user

    def pause_resolve(*args, **kwargs):
        resolving.set()
        assert role_locked.wait(timeout=10)
        return original_resolve(*args, **kwargs)

    def mark_role_lock(*args, **kwargs):
        role_locked.set()
        return original_clear(*args, **kwargs)

    def revoke():
        assert resolving.wait(timeout=10)
        with Session(engine) as session:
            actor = session.get(User, admin["id"])
            _complete_login(session, actor, "", auth_method="telegram", telegram_proof=(actor.telegram_id, None))
            return actor.role

    monkeypatch.setattr(incidents, "_resolve_detour_case", pause_resolve)
    monkeypatch.setattr(auth, "clear_assignment_for_user", mark_role_lock)
    resolved, role = _race(lambda: _decision(client, admin, case_id, 1), revoke)
    assert resolved.status_code == 403, resolved.text
    assert role == UserRole.passenger
    case = _case(client, owner, case_id)
    assert case["status"] == "under_review"
    assert case["detour_revision"] == 2
    assert case["detour_followup"]["assigned"] is False
