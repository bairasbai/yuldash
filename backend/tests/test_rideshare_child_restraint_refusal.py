"""V5.2: a confirmed pickup can end safely while a passenger report awaits moderation."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlmodel import Session, select

from app import incident_escalate, rideshare_child_restraint, rideshare_disruption, safety_logic
from app.cancel_reason_text import CHILD_RESTRAINT_CANCEL_REASON
from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Incident, Notification, Payment, Ride, SafetyProfile, UserRole
from app.timeutil import utcnow
from conftest import upload_evidence
from test_arrival_honesty import BAYMAK, FAR, _trip, at as gps_fixture
from test_rideshare_detour_emergency import _depart, agreed_trip as agreed_detour_fixture, trip as detour_fixture


at = gps_fixture
agreed_trip = agreed_detour_fixture
trip = detour_fixture


def _state(bid):
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, booking.ride_id)
        cases = session.exec(select(Incident).where(Incident.booking_id == bid)).all()
        notifications = session.exec(select(Notification).where(
            Notification.ref_kind == "incident", Notification.ref_id.in_([case.id for case in cases]),
        )).all()
        payments = session.exec(select(Payment).where(Payment.booking_id == bid)).all()
        return booking, ride, cases, notifications, payments


def _refuse(client, actor, bid, version, *, key=None, legacy=False):
    url_part = "/cancel" if legacy else "/commands/v1/cancel"
    headers = {**actor["auth"], "Idempotency-Key": key or "cmd1_" + uuid4().hex}
    return client.post(f"/bookings/{bid}{url_part}", headers=headers, json={
        "reason": CHILD_RESTRAINT_CANCEL_REASON, "expected_meet_version": version,
    })


def _arrive(client, driver, bid):
    response = client.post(f"/bookings/{bid}/driver-status", headers=driver["auth"],
                           json={"status": "arriving"})
    assert response.status_code == 200, response.text


@pytest.fixture
def pickup(client, user_factory, monkeypatch, at):
    driver, passenger, _, booking = _trip(client, user_factory)
    bid = booking["id"]
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "rideshare_child_restraint_refusal_enabled", True)
    monkeypatch.setattr(settings, "rideshare_disruption_enabled", True)
    at(BAYMAK, bid)
    _arrive(client, driver, bid)
    booked, _, _, _, _ = _state(bid)
    assert booked.arrival_verified
    return driver, passenger, bid, booked.meet_version


def test_refusal_capability_is_driver_only_and_preview_rechecks_the_pickup(
    client, pickup, at, monkeypatch,
):
    driver, passenger, bid, version = pickup
    role_url = f"/bookings/{bid}/role"
    preview_url = f"/bookings/{bid}/cancel-preview"
    field = "child_restraint_refusal_available"
    driver_role = client.get(role_url, headers=driver["auth"])
    driver_preview = client.get(preview_url, headers=driver["auth"])
    driver_rows = client.get("/driver/bookings", headers=driver["auth"])
    assert driver_role.status_code == driver_preview.status_code == driver_rows.status_code == 200
    row = next(row for row in driver_rows.json() if row["booking_id"] == bid)
    for payload in (driver_role.json(), driver_preview.json(), row):
        assert payload[field] is True and payload["meeting_version"] == version
    assert driver_preview.headers["Cache-Control"] == "no-store"
    for path in (role_url, preview_url):
        passenger_view = client.get(path, headers=passenger["auth"])
        assert passenger_view.status_code == 200 and field not in passenger_view.json()

    at(FAR, bid)
    assert field not in client.get(preview_url, headers=driver["auth"]).json()
    monkeypatch.setattr(settings, "rideshare_child_restraint_refusal_enabled", False)
    assert field not in client.get(role_url, headers=driver["auth"]).json()
    assert field not in client.get(preview_url, headers=driver["auth"]).json()
    row = next(row for row in client.get("/driver/bookings", headers=driver["auth"]).json() if row["booking_id"] == bid)
    assert field not in row


def test_expected_driver_restraint_never_opens_a_passenger_case(client, pickup):
    driver, _, bid, version = pickup
    before, ride_before, _, _, _ = _state(bid)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.child_restraint_mode = "driver"
        session.add(booking)
        session.commit()

    preview = client.get(f"/bookings/{bid}/cancel-preview", headers=driver["auth"])
    assert preview.status_code == 200
    assert "child_restraint_refusal_available" not in preview.json()
    refused = _refuse(client, driver, bid, version)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "child_restraint_refusal_unavailable"
    booking, ride, cases, notifications, payments = _state(bid)
    assert booking.status == before.status == BookingStatus.confirmed
    assert ride.seats_left == ride_before.seats_left
    assert cases == notifications == payments == []


@pytest.mark.parametrize("declared", [{"child_restraint_mode": "own"}, {"minor_passenger": True}])
def test_driver_cannot_treat_a_declared_child_as_undeclared(client, pickup, declared):
    driver, _, bid, version = pickup
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        for field, value in declared.items():
            setattr(booking, field, value)
        session.add(booking)
        session.commit()

    preview = client.get(f"/bookings/{bid}/cancel-preview", headers=driver["auth"])
    assert preview.status_code == 200, preview.text
    assert "child_restraint_refusal_available" not in preview.json()
    refused = _refuse(client, driver, bid, version)
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "child_restraint_refusal_unavailable"
    booking, _, cases, _, payments = _state(bid)
    assert booking.status == BookingStatus.confirmed and not cases and not payments


def test_refusal_releases_one_seat_and_opens_only_one_unresolved_report(client, pickup):
    driver, passenger, bid, version = pickup
    before, ride_before, _, _, _ = _state(bid)
    key = "cmd1_" + uuid4().hex
    first = _refuse(client, driver, bid, version, key=key)
    assert first.status_code == 200, first.text
    assert _refuse(client, driver, bid, version, key=key).status_code == 200
    assert _refuse(client, driver, bid, version).status_code == 200
    after, ride_after, cases, notices, payments = _state(bid)
    assert after.status == BookingStatus.cancelled
    assert after.cancel_reason == CHILD_RESTRAINT_CANCEL_REASON
    assert after.cancelled_by == driver["id"] and not after.no_show
    assert (after.price, after.pay_amount) == (before.price, before.pay_amount)
    assert ride_after.seats_left == ride_before.seats_left + 1
    assert len(cases) == 1
    report = cases[0]
    assert report.type == rideshare_child_restraint.INCIDENT_TYPE
    assert report.type != rideshare_disruption.INCIDENT_TYPE
    assert report.reporter_id == driver["id"] and report.respondent_id == passenger["id"]
    assert report.status == "awaiting_response" and report.fault == ""
    assert not report.applied_warning and not report.applied_strike
    assert [notice.user_id for notice in notices] == [passenger["id"]]
    assert "не указано детское устройство" in report.description
    assert not after.replacement_snapshot_json and not payments
    assert not safety_logic.is_late_cancel(after, ride_after)


@pytest.mark.parametrize("condition", ["off", "passenger", "legacy", "version", "gps_missing", "gps_far"])
def test_refusal_preconditions_leave_the_original_booking(client, pickup, monkeypatch, at, condition):
    driver, passenger, bid, version = pickup
    if condition == "off":
        monkeypatch.setattr(settings, "rideshare_child_restraint_refusal_enabled", False)
    if condition in ("gps_missing", "gps_far"):
        at(None if condition == "gps_missing" else FAR, bid)
    before, ride_before, _, _, _ = _state(bid)
    response = _refuse(client, passenger if condition == "passenger" else driver,
                        bid, version + int(condition == "version"), legacy=condition == "legacy")
    codes = {
        "off": "child_restraint_refusal_unavailable",
        "passenger": "child_restraint_refusal_unavailable",
        "legacy": "child_restraint_wire_required",
        "version": "child_restraint_meeting_changed",
        "gps_missing": "child_restraint_arrival_required",
        "gps_far": "child_restraint_arrival_required",
    }
    assert response.status_code == (403 if condition == "passenger" else 409), response.text
    assert response.json()["detail"]["code"] == codes[condition]
    after, ride_after, cases, notices, payments = _state(bid)
    assert after.status == before.status and ride_after.leg_free == ride_before.leg_free
    assert not cases and not notices and not payments


def test_report_cannot_be_opened_separately_from_a_verified_refusal(client, pickup):
    driver, passenger, bid, _ = pickup
    response = client.post("/incidents", headers=driver["auth"], json={
        "type": rideshare_child_restraint.INCIDENT_TYPE,
        "booking_id": bid,
        "respondent_id": passenger["id"],
        "description": "Синтетическое обращение.",
    })
    assert response.status_code == 400, response.text
    assert not _state(bid)[2]


def test_failed_notification_rolls_back_booking_and_report(client, pickup, monkeypatch):
    driver, _, bid, version = pickup
    before, original_ride, _, _, _ = _state(bid)

    def fail_staging(*args, **kwargs):
        raise RuntimeError("synthetic child-restraint notice unavailable")

    monkeypatch.setattr(rideshare_child_restraint, "stage_notification", fail_staging)
    with pytest.raises(RuntimeError, match="synthetic child-restraint notice unavailable"):
        _refuse(client, driver, bid, version)
    after, ride, cases, notices, payments = _state(bid)
    assert after.status == before.status and ride.leg_free == original_ride.leg_free
    assert not cases and not notices and not payments


def test_reported_agreement_keeps_the_refusal_for_moderation(client, pickup):
    driver, _, bid, version = pickup
    assert _refuse(client, driver, bid, version).status_code == 200
    case = _state(bid)[2][0]
    for _ in range(2):
        response = client.post(f"/incidents/{case.id}/withdraw", headers=driver["auth"])
        assert response.status_code == 200 and response.json()["status"] == "under_review", response.text
        assert response.json()["child_restraint_revision"] == 1
    saved = _state(bid)[2][0]
    assert saved.status == "under_review" and not saved.applied_warning and not saved.applied_strike
    assert len(saved.resolution_note.splitlines()) == 1


def test_moderator_records_and_can_reverse_one_warning(client, user_factory, pickup):
    driver, passenger, bid, version = pickup
    admin = user_factory("Synthetic moderator", role=UserRole.admin)
    assert _refuse(client, driver, bid, version).status_code == 200
    _, _, cases, _, _ = _state(bid)
    case = cases[0].id
    response = client.post(f"/incidents/{case}/respond", headers=passenger["auth"],
                           json={"statement": "Прошу проверить обстоятельства."})
    assert response.status_code == 200, response.text
    assert response.json()["child_restraint_revision"] == 1
    assert "не указано детское устройство" in response.json()["description"]
    url = f"/admin/incidents/{case}/resolve"
    ruling = {"resolution": "warning", "fault": "respondent", "note": "Стороны выслушаны."}
    for missing_or_stale in ({}, {"expected_child_restraint_revision": 0}):
        response = client.post(url, headers=admin["auth"], json={**ruling, **missing_or_stale})
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "child_restraint_review_changed"
        assert response.json()["detail"]["current_revision"] == 1
    ruling["expected_child_restraint_revision"] = 1
    for disallowed in ({"compensation_kop": 1}, {"suspend_days": 1}, {"fault": "reporter"}):
        response = client.post(url, headers=admin["auth"], json={**ruling, **disallowed})
        assert response.status_code == 422, response.text
    assert not _state(bid)[2][0].applied_warning
    response = client.post(url, headers=admin["auth"], json=ruling)
    assert response.status_code == 200, response.text
    assert response.json()["child_restraint_revision"] == 2
    assert _state(bid)[2][0].applied_warning
    notices_before_retry = _state(bid)[3]
    repeated = client.post(url, headers=admin["auth"], json=ruling)
    assert repeated.status_code == 200 and repeated.json() == response.json(), repeated.text
    assert len(_state(bid)[3]) == len(notices_before_retry)
    changed = client.post(url, headers=admin["auth"], json={**ruling, "note": "Изменённая формулировка"})
    assert changed.status_code == 409, changed.text
    response = client.post(f"/incidents/{case}/appeal", headers=passenger["auth"],
                           json={"text": "Прошу пересмотреть решение."})
    assert response.status_code == 200, response.text
    assert response.json()["child_restraint_revision"] == 3
    assert client.post(url, headers=admin["auth"], json=ruling).status_code == 409
    response = client.post(url, headers=admin["auth"],
                           json={"resolution": "dismissed", "fault": "none", "note": "Уточнены обстоятельства.",
                                 "expected_child_restraint_revision": 3})
    assert response.status_code == 200, response.text
    assert response.json()["child_restraint_revision"] == 4
    assert _refuse(client, driver, bid, version).status_code == 200
    _, _, cases, _, payments = _state(bid)
    assert len(cases) == 1 and not cases[0].applied_warning and not payments


def test_child_restraint_response_conflict_preserves_current_statement_and_evidence(client, pickup):
    driver, passenger, bid, version = pickup
    assert _refuse(client, driver, bid, version).status_code == 200
    case_id = _state(bid)[2][0].id
    url = f"/incidents/{case_id}/respond"
    first_photo, new_photo, competing_photo = [upload_evidence(client, passenger["auth"]) for _ in range(3)]
    initial = {"statement": "Первое объяснение.", "evidence_urls": [first_photo],
               "expected_child_restraint_revision": 0}
    response = client.post(url, headers=passenger["auth"], json=initial)
    assert response.status_code == 200 and response.json()["child_restraint_revision"] == 1

    accepted = {"statement": "Уточнённое объяснение.", "evidence_urls": [first_photo, new_photo],
                "expected_child_restraint_revision": 1}
    response = client.post(url, headers=passenger["auth"], json=accepted)
    assert response.status_code == 200 and response.json()["child_restraint_revision"] == 2
    retry = client.post(url, headers=passenger["auth"], json=accepted)
    assert retry.status_code == 200 and retry.json() == response.json()

    stale = {"statement": "Черновик со второго устройства.", "evidence_urls": [first_photo, competing_photo],
             "expected_child_restraint_revision": 1}
    rejected = client.post(url, headers=passenger["auth"], json=stale)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "child_restraint_review_changed"
    assert rejected.json()["detail"]["current_revision"] == 2
    assert client.post(url, headers=driver["auth"], json=stale).status_code == 403
    for participant in (driver, passenger):
        detail = client.get(f"/incidents/{case_id}", headers=participant["auth"])
        assert detail.status_code == 200 and detail.json()["respondent_statement"] == accepted["statement"]
        assert detail.json()["respondent_evidence_urls"] == [first_photo, new_photo]

    foreign_photo = upload_evidence(client, driver["auth"])
    forbidden = client.post(url, headers=passenger["auth"], json={
        "statement": "Добавляю чужое фото.", "evidence_urls": [foreign_photo],
        "expected_child_restraint_revision": 2,
    })
    assert forbidden.status_code == 403
    updated = client.post(url, headers=passenger["auth"], json={
        "statement": "Обновление текста без фото.", "expected_child_restraint_revision": 2,
    })
    assert updated.status_code == 200 and updated.json()["child_restraint_revision"] == 3
    assert updated.json()["respondent_evidence_urls"] == [first_photo, new_photo]


def test_ruling_and_first_safety_profile_roll_back_together(client, user_factory, pickup, monkeypatch):
    driver, passenger, bid, version = pickup
    admin = user_factory("Модератор незавершённого решения", role=UserRole.admin)
    assert _refuse(client, driver, bid, version).status_code == 200
    case = _state(bid)[2][0]
    with Session(engine) as session:
        passenger_profile = session.exec(select(SafetyProfile).where(SafetyProfile.user_id == passenger["id"])).first()
        if passenger_profile is not None:
            session.delete(passenger_profile)
            session.commit()

    def fail_verdict(*args, **kwargs):
        raise RuntimeError("synthetic verdict failure")

    monkeypatch.setattr(safety_logic, "recompute_standing", fail_verdict)
    with pytest.raises(RuntimeError, match="synthetic verdict failure"):
        client.post(f"/admin/incidents/{case.id}/resolve", headers=admin["auth"], json={
            "expected_child_restraint_revision": 0, "resolution": "warning", "fault": "respondent",
            "note": "Стороны выслушаны.",
        })
    saved = _state(bid)[2][0]
    assert saved.child_restraint_revision == 0 and saved.status == "awaiting_response" and not saved.applied_warning
    with Session(engine) as session:
        assert session.exec(select(SafetyProfile).where(SafetyProfile.user_id == passenger["id"])).first() is None


def test_protected_detour_after_departure_can_end_before_boarding(client, agreed_trip, monkeypatch):
    driver, passenger, rid, bid = agreed_trip
    monkeypatch.setattr(settings, "rideshare_child_restraint_refusal_enabled", True)
    monkeypatch.setattr(settings, "rideshare_disruption_enabled", True)
    _depart(client, driver, rid)
    # Reuse the normal GPS check at the agreed detour point with a synthetic nearby measurement.
    monkeypatch.setattr("app.routers.bookings._verify_arrival", lambda *args, **kwargs: 0.0)
    _arrive(client, driver, bid)
    before, _, _, _, _ = _state(bid)
    response = _refuse(client, driver, bid, before.meet_version)
    assert response.status_code == 200, response.text
    booking, ride, cases, _, payments = _state(bid)
    assert ride.actual_departed_at is not None
    assert (booking.price, booking.pay_amount) == (before.price, before.pay_amount)
    assert booking.status == BookingStatus.cancelled and booking.cancel_reason == CHILD_RESTRAINT_CANCEL_REASON
    assert len(cases) == 1 and cases[0].respondent_id == passenger["id"]
    assert not payments


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="PostgreSQL ride and booking row locks")
def test_refusal_and_boarding_race_has_one_terminal_effect(client, pickup):
    driver, _, bid, version = pickup
    barrier = Barrier(2, timeout=10)

    def refuse():
        barrier.wait()
        return _refuse(client, driver, bid, version)

    def board():
        barrier.wait()
        return client.post(f"/bookings/{bid}/commands/v1/driver-status",
                           headers={**driver["auth"], "Idempotency-Key": "cmd1_" + uuid4().hex},
                           json={"status": "boarded"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        refusal, boarding = pool.submit(refuse), pool.submit(board)
        refusal_status, boarding_status = refusal.result(timeout=20).status_code, boarding.result(timeout=20).status_code
    assert sorted((refusal_status, boarding_status)) == [200, 409]
    booking, _, cases, _, payments = _state(bid)
    assert (booking.status == BookingStatus.cancelled and len(cases) == 1
            or booking.status == BookingStatus.onboard and not cases)
    assert not payments


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="Interleaving independent PostgreSQL sessions")
@pytest.mark.parametrize("action", ["respond", "withdraw", "escalate"])
def test_prior_moderator_ruling_survives_a_stale_pending_read(
    client, user_factory, pickup, monkeypatch, action,
):
    driver, passenger, bid, version = pickup
    admin = user_factory("Synthetic moderator", role=UserRole.admin)
    assert _refuse(client, driver, bid, version).status_code == 200
    case = _state(bid)[2][0]
    with Session(engine) as session:
        report = session.get(Incident, case.id)
        report.created_at = utcnow() - timedelta(days=incident_escalate.RESPONSE_DAYS + 1)
        session.add(report)
        session.commit()

    stale_read = Event()
    moderator_done = Event()
    original_get = Session.get
    original_exec = Session.exec

    def pause_after_first_read():
        stale_read.set()
        assert moderator_done.wait(10), "Moderator did not finish the synthetic ordering"

    def get_with_pause(session, entity, ident, *args, **kwargs):
        row = original_get(session, entity, ident, *args, **kwargs)
        if entity is Incident and ident == case.id and not stale_read.is_set() and not kwargs.get("with_for_update"):
            assert row.status == "awaiting_response"
            pause_after_first_read()
        return row

    def exec_with_pause(session, statement, *args, **kwargs):
        result = original_exec(session, statement, *args, **kwargs)
        if str(statement).startswith(("SELECT incident.id", "SELECT incident.booking_id")) and not stale_read.is_set():
            pause_after_first_read()
        return result

    if action == "escalate":
        monkeypatch.setattr(Session, "exec", exec_with_pause)
    else:
        monkeypatch.setattr(Session, "get", get_with_pause)

    def operate():
        if action == "escalate":
            with Session(engine) as session:
                return incident_escalate.escalate_silent_incidents(session)
        actor = passenger if action == "respond" else driver
        return client.post(f"/incidents/{case.id}/{action}", headers=actor["auth"],
                           json={"statement": "Синтетическое объяснение."})

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(operate)
        try:
            assert stale_read.wait(10)
            result = client.post(f"/admin/incidents/{case.id}/resolve", headers=admin["auth"],
                                 json={"resolution": "warning", "fault": "respondent",
                                       "note": "Проверены обстоятельства.", "expected_child_restraint_revision": 0})
            assert result.status_code == 200, result.text
        finally:
            moderator_done.set()
        stale_result = pending.result(timeout=12)

    if action == "escalate":
        assert case.id not in stale_result
    else:
        assert stale_result.status_code == 409, stale_result.text
    resolved = _state(bid)[2][0]
    assert resolved.status == "resolved" and resolved.applied_warning
