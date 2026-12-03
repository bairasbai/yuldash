"""A reviewed detour dispute is tied to the agreed version of one booking."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.incident_escalate import escalate_silent_incidents
from app.models import Booking, BookingStatus, Incident, Notification, SafetyProfile, UserRole
from app.rideshare_detour_cases import CONFIRMED, INCIDENT_TYPE
from app.timeutil import utcnow
from test_cancel_in_transit_honest import _board
from test_rideshare_detour_agreement import trip as trip
from test_rideshare_detour_completion import two_detours as two_detours
from test_rideshare_detour_emergency import _depart, _keyed


def _form(client, driver, passenger, bid, kind="pickup"):
    agreement = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"]).json()["agreements"][kind]
    return {
        "type": INCIDENT_TYPE, "booking_id": bid, "respondent_id": driver["id"],
        "description": "Высадили у поворота.",
        "detour": {
            "kind": kind, "proposal_id": agreement["proposal_id"],
            "proposal_version": agreement["proposal_version"],
        },
    }


def _file(client, actor, form):
    return client.post("/incidents", headers=actor["auth"], json=form)


def _decision(client, actor, iid, revision, confirmed=True, **extra):
    payload = {
        "expected_detour_revision": revision, "resolution": CONFIRMED if confirmed else "dismissed",
        "fault": "respondent" if confirmed else "none", "note": "Проверили обе версии.", **extra,
    }
    return client.post(f"/admin/incidents/{iid}/resolve", headers=actor["auth"], json=payload)


def _change(client, actor, iid, action, **payload):
    return client.post(f"/incidents/{iid}/{action}", headers=actor["auth"], json=payload)


def _notice_count(iid):
    with Session(engine) as session:
        return len(session.exec(select(Notification.id).where(
            Notification.ref_kind == "incident", Notification.ref_id == iid,
        )).all())


def test_access_exact_agreement_and_replay_after_emergency(client, two_detours, user_factory, monkeypatch):
    driver, passenger, rid, bid = two_detours
    stranger = user_factory("Посторонний")
    pickup = _form(client, driver, passenger, bid)
    dropoff = _form(client, driver, passenger, bid, "dropoff")
    assert _file(client, passenger, pickup).json()["detail"]["code"] == "detour_case_not_started"
    _depart(client, driver, rid)
    assert _file(client, passenger, dropoff).json()["detail"]["code"] == "detour_case_not_started"
    assert _file(client, stranger, pickup).status_code == 403
    assert _file(client, driver, pickup).status_code == 403
    assert _file(client, passenger, dict(pickup, respondent_id=stranger["id"])).status_code == 403

    response = _file(client, passenger, pickup)
    assert response.status_code == 200, response.text
    case = response.json()
    iid = case["id"]
    assert case["detour_revision"] == 0 and case["severe"] is False
    assert case["status"] == "under_review"
    assert case["detour_context"]["departed_at"]
    assert case["detour_context"]["kind"] == "pickup"
    assert set(case["detour_context"]) == {
        "kind", "proposal_version", "agreed_at", "departed_at", "boarded_at", "cancelled_at",
        "completed_at", "passenger_confirmed_at", "driver_reported_emergency",
    }
    assert client.get(f"/incidents/{iid}", headers=stranger["auth"]).status_code == 403
    assert _notice_count(iid) == 1
    assert _file(client, passenger, dict(pickup, detour=dict(
        pickup["detour"], proposal_id="wrong-id",
    ))).json()["detail"]["code"] == "detour_case_terms_changed"

    _board(client, driver, bid)
    cancel = client.post(f"/rides/{rid}/commands/v1/emergency-cancel",
                         headers=_keyed(driver), json={"cause": "impassable_road"})
    assert cancel.status_code == 200, cancel.text
    distinct = _file(client, passenger, dropoff)
    assert distinct.status_code == 200, distinct.text
    assert distinct.json()["id"] != iid
    assert distinct.json()["detour_context"]["driver_reported_emergency"] == "detour_emergency_impassable_road"
    assert distinct.json()["severe"] is False

    monkeypatch.setattr(settings, "safety_incidents_per_hour", 0)
    assert _file(client, passenger, pickup).json() == case
    assert _notice_count(iid) == 1
    ordinary = dict(pickup, type="route_detour")
    ordinary.pop("detour")
    monkeypatch.setattr(settings, "safety_incidents_per_hour", 20)
    legacy = _file(client, passenger, ordinary)
    assert legacy.status_code == 200, legacy.text
    assert "detour_context" not in legacy.json() and "detour_revision" not in legacy.json()


def test_expired_or_changed_agreement_does_not_create_case(client, two_detours, monkeypatch):
    driver, passenger, rid, bid = two_detours
    form = _form(client, driver, passenger, bid)
    _depart(client, driver, rid)
    wrong = dict(form, detour=dict(form["detour"], proposal_version=90))
    assert _file(client, passenger, wrong).json()["detail"]["code"] == "detour_case_terms_changed"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.status = BookingStatus.done
        booking.done_at = utcnow()
        session.add(booking)
        session.commit()
    future = utcnow() + timedelta(hours=7)
    monkeypatch.setattr("app.routers.incidents.utcnow", lambda: future)
    assert _file(client, passenger, form).json()["detail"]["code"] == "detour_case_window_closed"


@pytest.mark.parametrize("first_confirmed", [False, True])
def test_review_and_appeal_can_change_either_verdict(client, two_detours, user_factory, first_confirmed):
    driver, passenger, rid, bid = two_detours
    moderator = user_factory("Модератор", role=UserRole.admin)
    _depart(client, driver, rid)
    form = _form(client, driver, passenger, bid)
    case = _file(client, passenger, form).json()
    iid = case["id"]

    def read_admin():
        queue = client.get("/admin/incidents", headers=moderator["auth"])
        assert queue.status_code == 200, queue.text
        return next(row for row in queue.json() if row["id"] == iid)

    assert read_admin()["detour_context"] == case["detour_context"]
    assert _change(client, passenger, iid, "withdraw").json()["detail"]["code"] == "detour_case_needs_review"
    assert _change(client, passenger, iid, "respond", statement="ответ", expected_detour_revision=0).status_code == 403
    reply = _change(client, driver, iid, "respond", statement="Дорога была закрыта", expected_detour_revision=0)
    assert reply.status_code == 200 and reply.json()["detour_revision"] == 1
    assert _change(client, driver, iid, "respond", statement="другой ответ",
                   expected_detour_revision=0).status_code == 409
    assert _decision(client, driver, iid, 1).status_code == 403
    assert _decision(client, moderator, iid, 0).json()["detail"]["code"] == "detour_case_revision_changed"
    for extra in (
        {"compensation_kop": 1}, {"strike": True}, {"suspend_days": 1},
        {"exclude_rating": True}, {"shield": True}, {"note": " "}, {"fault": "both"},
    ):
        assert _decision(client, moderator, iid, 1, **extra).status_code == 422
    resolved = _decision(client, moderator, iid, 1, confirmed=first_confirmed)
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["severe"] is first_confirmed
    assert _decision(client, moderator, iid, 1).status_code == 409
    assert _file(client, passenger, form).json()["id"] == iid
    assert _notice_count(iid) == 3

    appellant = driver if first_confirmed else passenger
    assert _change(client, appellant, iid, "appeal", text="Сверьте факты.",
                   expected_detour_revision=1).status_code == 409
    appeal = _change(client, appellant, iid, "appeal", text="Сверьте факты.", expected_detour_revision=2)
    assert appeal.status_code == 200 and appeal.json()["detour_revision"] == 3
    assert appeal.json()["severe"] is first_confirmed
    assert read_admin()["status"] == "appealed"
    reviewed = _decision(client, moderator, iid, 3, confirmed=not first_confirmed)
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["appeal_status"] == "overturned"
    assert read_admin()["severe"] is (not first_confirmed)
    assert _change(client, appellant, iid, "appeal", text="Ещё раз.", expected_detour_revision=4).status_code == 409
    assert _notice_count(iid) == 5
    with Session(engine) as session:
        assert session.get(SafetyProfile, driver["id"]) is None
        assert session.get(Incident, iid).compensation_kop == 0


def test_detour_enters_review_directly_and_is_outside_silence_escalation(client, two_detours, user_factory):
    driver, passenger, rid, bid = two_detours
    moderator = user_factory("Модератор", role=UserRole.admin)
    _depart(client, driver, rid)
    iid = _file(client, passenger, _form(client, driver, passenger, bid)).json()["id"]
    with Session(engine) as session:
        inc = session.get(Incident, iid)
        inc.created_at = utcnow() - timedelta(days=7)
        session.add(inc)
        session.commit()
        assert iid not in escalate_silent_incidents(session, dry_run=True)
    assert _decision(client, moderator, iid, 0).status_code == 200
    with Session(engine) as session:
        assert iid not in escalate_silent_incidents(session, dry_run=True)
    assert _notice_count(iid) == 3


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_concurrent_intake_and_decision_create_one_case_and_one_verdict(client, two_detours, user_factory):
    driver, passenger, rid, bid = two_detours
    moderator = user_factory("Модератор", role=UserRole.admin)
    _depart(client, driver, rid)
    form = _form(client, driver, passenger, bid)

    def race(call):
        gate = Barrier(2)

        def submit():
            gate.wait(timeout=10)
            return call()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit)
            second = pool.submit(submit)
            return first.result(timeout=20), second.result(timeout=20)

    filed = race(lambda: _file(client, passenger, form))
    assert [response.status_code for response in filed] == [200, 200]
    iid = filed[0].json()["id"]
    assert filed[1].json()["id"] == iid
    assert _notice_count(iid) == 1
    verdicts = race(lambda: _decision(client, moderator, iid, 0))
    assert sorted(response.status_code for response in verdicts) == [200, 409]
    assert _notice_count(iid) == 3
    with Session(engine) as session:
        assert len(session.exec(select(Incident.id).where(
            Incident.booking_id == bid, Incident.type == INCIDENT_TYPE,
        )).all()) == 1
        assert session.get(Incident, iid).detour_revision == 1
