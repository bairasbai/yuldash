"""A reviewed detour dispute is tied to the agreed version of one booking."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from threading import Barrier
from types import SimpleNamespace

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.incident_escalate import escalate_silent_incidents
from app.models import Booking, BookingStatus, Incident, Notification, Ride, RideStatus, SafetyProfile, User, UserRole
from app.rideshare_detour_cases import (
    AUTOMATIC_REPORTER_ROLE, CONFIRMED, INCIDENT_TYPE, DetourReference, case_key, snapshot,
)
from app.timeutil import utcnow
from app.visibility import PROBLEM_REPORT_WINDOW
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


@pytest.fixture
def automatic_case(client, two_detours):
    driver, owner, rid, bid = two_detours
    form = _form(client, driver, owner, bid, "dropoff")
    _board(client, driver, bid)
    _depart(client, driver, rid)
    with Session(engine) as session:
        now = utcnow()
        booking = session.get(Booking, bid)
        booking.traveler_name = "Близкий пассажир"
        booking.status = BookingStatus.done
        booking.done_at = now
        ride = session.get(Ride, rid)
        ref = DetourReference.model_validate(form["detour"])
        context = json.loads(snapshot(booking, ride, ref, now))
        context["opened_by"] = "trip_completion"
        incident = Incident(
            booking_id=bid, reporter_id=owner["id"], respondent_id=driver["id"], type=INCIDENT_TYPE,
            reporter_role=AUTOMATIC_REPORTER_ROLE, status="under_review", detour_key=case_key(booking, ref),
            detour_context_json=json.dumps(context, ensure_ascii=False, sort_keys=True),
        )
        session.add(incident)
        session.commit()
        return driver, owner, form, incident.id


_EVIDENCE_JPEG = b"\xff\xd8\xffsynthetic-detour-evidence"


def _remote_evidence(keys: set[str]) -> SimpleNamespace:
    def open_evidence(key: str) -> BytesIO:
        if key not in keys:
            raise FileNotFoundError(key)
        return BytesIO(_EVIDENCE_JPEG)

    return SimpleNamespace(
        exists=keys.__contains__,
        is_remote=True,
        open=open_evidence,
        delete=keys.discard,
        iter_owned=lambda *_: iter(()),
    )


def test_automatic_case_owner_sees_case_and_can_attach_one_statement(client, automatic_case, user_factory, monkeypatch):
    driver, owner, form, iid = automatic_case
    stranger = user_factory("Посторонний")
    moderator = user_factory("Модератор", role=UserRole.admin)
    link = f"/incidents/{iid}"
    case = client.get(link, headers=owner["auth"]).json()
    assert case["id"] == iid and case["my_role"] == "reporter"
    assert case["reporter_role"] == AUTOMATIC_REPORTER_ROLE and case["description"] == ""
    assert case["detour_revision"] == 0
    assert client.get(link, headers=driver["auth"]).json()["my_role"] == "respondent"
    assert client.get(link, headers=moderator["auth"]).json()["my_role"] == "admin"
    assert client.get(link, headers=stranger["auth"]).status_code == 403
    for actor in (owner, driver):
        assert iid in [item["id"] for item in client.get("/incidents/mine", headers=actor["auth"]).json()]
    assert iid not in [item["id"] for item in client.get("/incidents/mine", headers=stranger["auth"]).json()]
    assert _file(client, stranger, form).status_code == 403
    assert _file(client, driver, form).status_code == 403

    owner_photo = f"/secure/evidence/{owner['id']}_owner.jpg"
    driver_photo = f"/secure/evidence/{driver['id']}_driver.jpg"
    files = {photo.removeprefix("/secure/") for photo in (owner_photo, driver_photo)}
    storage = _remote_evidence(files)
    monkeypatch.setattr("app.routers.incidents.get_storage", lambda: storage)
    assert _file(client, owner, dict(form, evidence_urls=[driver_photo])).status_code == 403
    assert client.get(link, headers=owner["auth"]).json() == case
    supplied = dict(form, evidence_urls=[owner_photo])
    response = _file(client, owner, supplied)
    assert response.status_code == 200, response.text
    updated = response.json()
    assert (updated["id"], updated["detour_revision"], updated["description"]) == (iid, 1, form["description"])
    assert updated["detour_context"] == case["detour_context"]
    assert updated["reporter_role"] == AUTOMATIC_REPORTER_ROLE and updated["evidence_urls"] == [owner_photo]
    assert _file(client, owner, supplied).json() == updated
    changed = _file(client, owner, dict(form, description="Другой текст."))
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "detour_case_owner_statement_saved"
    assert client.get(link, headers=owner["auth"]).json() == updated
    queue = client.get("/admin/incidents", headers=moderator["auth"])
    assert queue.status_code == 200, queue.text
    admin_case = next(row for row in queue.json() if row["id"] == iid)
    assert (admin_case["reporter_role"], admin_case["reporter_id"], admin_case["reporter_name"],
            admin_case["reporter_phone"]) == (AUTOMATIC_REPORTER_ROLE, None, "", "")
    assert admin_case["description"] == form["description"]

    reply = _change(client, driver, iid, "respond", statement="Дорога была закрыта",
                    expected_detour_revision=1, evidence_urls=[driver_photo])
    assert reply.status_code == 200 and reply.json()["detour_revision"] == 2
    for actor in (owner, driver, moderator):
        for photo in (owner_photo, driver_photo):
            response = client.get(photo, headers=actor["auth"], follow_redirects=False)
            assert response.status_code == 200
            assert response.content == _EVIDENCE_JPEG
            assert response.headers["content-type"] == "image/jpeg"
            assert response.headers["cache-control"] == "private, no-store"
    assert client.get(driver_photo, headers=stranger["auth"], follow_redirects=False).status_code == 403

    deliveries = []
    monkeypatch.setattr("app.routers.incidents.send_recorded_notification",
                        lambda _, notice: deliveries.append(notice.user_id))
    monkeypatch.setattr("app.routers.incidents.notify_admin_telegram", lambda _: None)
    resolution = _decision(client, moderator, iid, 2, confirmed=False)
    assert resolution.status_code == 200 and resolution.json()["detour_revision"] == 3
    assert deliveries == [owner["id"], driver["id"]]
    assert _file(client, owner, supplied).json()["detour_revision"] == 3
    assert _file(client, owner, dict(form, description="Позднее пояснение.")).status_code == 409
    appeal = _change(client, owner, iid, "appeal", text="Сверьте факты.", expected_detour_revision=3)
    assert appeal.status_code == 200 and appeal.json()["detour_revision"] == 4
    assert _change(client, stranger, iid, "appeal", text="Сверьте факты.", expected_detour_revision=4).status_code == 403
    with Session(engine) as session:
        cases = session.exec(select(Incident).where(Incident.booking_id == form["booking_id"])).all()
        assert len(cases) == 1 and cases[0].reporter_id == owner["id"] and cases[0].compensation_kop == 0
        assert set(session.exec(select(Notification.user_id).where(
            Notification.ref_kind == "incident", Notification.ref_id == iid,
        ))) == {owner["id"], driver["id"]}


@pytest.mark.parametrize("deleted_side", ["driver", "owner"])
def test_automatic_case_survives_delete_and_erases_only_the_deleted_partys_data(
    client, automatic_case, user_factory, monkeypatch, deleted_side,
):
    driver, owner, form, iid = automatic_case
    moderator = user_factory("Модератор", role=UserRole.admin)
    owner_photo = f"/secure/evidence/{owner['id']}_owner.jpg"
    driver_photo = f"/secure/evidence/{driver['id']}_driver.jpg"
    files = {photo.removeprefix("/secure/") for photo in (owner_photo, driver_photo)}
    storage = _remote_evidence(files)
    monkeypatch.setattr("app.account.get_storage", lambda: storage)
    monkeypatch.setattr("app.routers.incidents.get_storage", lambda: storage)

    supplied = _file(client, owner, dict(form, evidence_urls=[owner_photo]))
    assert supplied.status_code == 200, supplied.text
    driver_statement = "Дорога была закрыта"
    reply = _change(client, driver, iid, "respond", statement=driver_statement,
                    expected_detour_revision=1, evidence_urls=[driver_photo])
    assert reply.status_code == 200, reply.text
    with Session(engine) as session:
        booking = session.get(Booking, form["booking_id"])
        ride = session.get(Ride, booking.ride_id)
        ride.status = RideStatus.done
        session.commit()

    deleted, remaining = (driver, owner) if deleted_side == "driver" else (owner, driver)
    response = client.post("/me/delete", headers=deleted["auth"])
    assert response.status_code == 200, response.text
    url = f"/incidents/{iid}"
    assert client.get(url, headers=deleted["auth"]).status_code == 401
    assert client.get("/incidents/mine", headers=deleted["auth"]).status_code == 401
    kept = client.get(url, headers=remaining["auth"])
    assert kept.status_code == 200, kept.text
    kept = kept.json()
    assert (kept["id"], kept["status"], kept["reporter_role"], kept["booking_id"]) == (
        iid, "under_review", AUTOMATIC_REPORTER_ROLE, None,
    )
    assert kept["detour_revision"] == reply.json()["detour_revision"]
    assert kept["detour_context"] == reply.json()["detour_context"]
    assert iid in [item["id"] for item in client.get("/incidents/mine", headers=remaining["auth"]).json()]
    if deleted_side == "driver":
        assert (kept["my_role"], kept["description"], kept["evidence_urls"]) == (
            "reporter", form["description"], [owner_photo],
        )
        assert (kept["respondent_statement"], kept["respondent_evidence_urls"]) == ("", [])
        kept_photo, erased_photo = owner_photo, driver_photo
        parties = owner["id"], None
    else:
        assert (kept["my_role"], kept["description"], kept["evidence_urls"]) == ("respondent", "", [])
        assert (kept["respondent_statement"], kept["respondent_evidence_urls"]) == (driver_statement, [driver_photo])
        kept_photo, erased_photo = driver_photo, owner_photo
        parties = None, driver["id"]

    assert files == {kept_photo.removeprefix("/secure/")}
    response = client.get(kept_photo, headers=remaining["auth"], follow_redirects=False)
    assert response.status_code == 200
    assert response.content == _EVIDENCE_JPEG
    assert client.get(erased_photo, headers=remaining["auth"], follow_redirects=False).status_code == 403
    queue = client.get("/admin/incidents", headers=moderator["auth"])
    assert queue.status_code == 200, queue.text
    admin_case = next(row for row in queue.json() if row["id"] == iid)
    assert (admin_case["reporter_role"], admin_case["reporter_id"], admin_case["reporter_name"],
            admin_case["reporter_phone"]) == (AUTOMATIC_REPORTER_ROLE, None, "", "")
    with Session(engine) as session:
        assert session.get(User, deleted["id"]) is None
        assert session.get(Booking, form["booking_id"]) is None
        incident = session.get(Incident, iid)
        assert (incident.reporter_id, incident.respondent_id) == parties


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
    assert _file(client, passenger, dict(pickup, description="Новый текст.")).json() == case
    assert _notice_count(iid) == 1
    ordinary = dict(pickup, type="route_detour")
    ordinary.pop("detour")
    monkeypatch.setattr(settings, "safety_incidents_per_hour", 20)
    legacy = _file(client, passenger, ordinary)
    assert legacy.status_code == 200, legacy.text
    assert "detour_context" not in legacy.json() and "detour_revision" not in legacy.json()


def test_manual_detour_intake_replays_a_case_with_the_legacy_key(client, two_detours):
    driver, passenger, rid, bid = two_detours
    form = _form(client, driver, passenger, bid)
    _depart(client, driver, rid)
    created = _file(client, passenger, form)
    assert created.status_code == 200, created.text
    case = created.json()
    iid = case["id"]
    kind, version = form["detour"]["kind"], form["detour"]["proposal_version"]
    legacy_key = sha256(f"{bid}:{kind}:{version}".encode("utf-8")).hexdigest()
    with Session(engine) as session:
        incident = session.get(Incident, iid)
        assert incident.detour_key != legacy_key
        incident.detour_key = legacy_key
        session.commit()

    replayed = _file(client, passenger, form)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == case
    assert _notice_count(iid) == 1
    with Session(engine) as session:
        saved = session.exec(select(Incident).where(Incident.booking_id == bid)).one()
        assert (saved.id, saved.detour_key) == (iid, legacy_key)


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

def _report_options(client, actor, bid):
    return client.get(f"/bookings/{bid}/role", headers=actor["auth"])


def test_booking_role_exposes_only_reportable_agreements_to_its_passenger(client, two_detours, user_factory, monkeypatch):
    driver, passenger, rid, bid = two_detours
    neighbor = user_factory("Пассажир соседней брони")
    another = client.post("/bookings", headers=neighbor["auth"], json={
        "ride_id": rid, "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай",
    })
    assert another.status_code == 200, another.text
    neighbor_bid = another.json()["id"]

    pickup = _form(client, driver, passenger, bid)
    dropoff = _form(client, driver, passenger, bid, "dropoff")
    assert "detour_report_options" not in _report_options(client, passenger, bid).json()
    assert _file(client, passenger, pickup).status_code == 409
    _depart(client, driver, rid)
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    assert _report_options(client, passenger, bid).json()["detour_report_options"] == [pickup["detour"]]
    assert _file(client, passenger, dropoff).status_code == 409
    assert "detour_report_options" not in _report_options(client, driver, bid).json()
    assert "detour_report_options" not in _report_options(client, neighbor, neighbor_bid).json()
    assert _report_options(client, neighbor, bid).status_code == 403
    assert _file(client, neighbor, pickup).status_code == 403
    assert _file(client, driver, pickup).status_code == 403

    _board(client, driver, bid)
    response = _report_options(client, passenger, bid)
    assert response.status_code == 200, response.text
    assert response.json()["detour_report_options"] == [pickup["detour"], dropoff["detour"]]
    assert response.json()["peer_id"] == driver["id"]
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("terminal", [BookingStatus.done, BookingStatus.cancelled])
def test_lost_intake_reply_replays_at_expiry_without_advertising_new_option(client, two_detours, monkeypatch, terminal):
    driver, passenger, rid, bid = two_detours
    pickup = _form(client, driver, passenger, bid)
    dropoff = _form(client, driver, passenger, bid, "dropoff")
    _depart(client, driver, rid)
    _board(client, driver, bid)
    ended_at = utcnow()
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.status = terminal
        if terminal == BookingStatus.done:
            booking.done_at = ended_at
        else:
            booking.cancelled_at = ended_at
        session.add(booking)
        session.commit()

    edge = ended_at + PROBLEM_REPORT_WINDOW
    point = edge - timedelta(microseconds=1)
    monkeypatch.setattr("app.routers.incidents.utcnow", lambda: point)
    monkeypatch.setattr("app.routers.bookings.utcnow", lambda: point)
    assert _report_options(client, passenger, bid).json()["detour_report_options"] == [pickup["detour"], dropoff["detour"]]
    first = _file(client, passenger, pickup)
    assert first.status_code == 200, first.text

    point = edge
    assert "detour_report_options" not in _report_options(client, passenger, bid).json()
    assert _file(client, passenger, dropoff).json()["detail"]["code"] == "detour_case_window_closed"
    repeated = _file(client, passenger, pickup)
    assert repeated.status_code == 200 and repeated.json()["id"] == first.json()["id"]
    assert _notice_count(first.json()["id"]) == 1


@pytest.mark.parametrize("after_departure", [False, True])
def test_cancellation_before_boarding_uses_the_actual_departure_boundary(client, two_detours, after_departure):
    driver, passenger, rid, bid = two_detours
    pickup = _form(client, driver, passenger, bid)
    now = utcnow()
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.status = BookingStatus.cancelled
        booking.cancelled_at = now - timedelta(minutes=1 if after_departure else 3)
        ride = session.get(Ride, rid)
        ride.actual_departed_at = now - timedelta(minutes=2)
        session.add(booking)
        session.add(ride)
        session.commit()
    role = _report_options(client, passenger, bid).json()
    assert role["cancelled_in_transit"] is False
    passenger_details = client.get(f"/bookings/{bid}/details", headers=passenger["auth"])
    driver_details = client.get(f"/bookings/{bid}/details", headers=driver["auth"])
    assert passenger_details.status_code == driver_details.status_code == 200
    assert passenger_details.json()["detour_report_available"] is after_departure
    assert driver_details.json()["detour_report_available"] is False
    result = _file(client, passenger, pickup)
    if after_departure:
        assert role["detour_report_options"] == [pickup["detour"]]
        assert result.status_code == 200
    else:
        assert "detour_report_options" not in role
        assert result.json()["detail"]["code"] == "detour_case_window_closed"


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
