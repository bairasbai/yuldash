"""Owner answers do not change the result of a legacy detour review."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import Booking, BookingStatus, Incident, LedgerEntry, Notification, Payment, UserRole
from app.rideshare_detour import agreements
from app.rideshare_detour_owner_models import DetourOwnerResponse
from test_cancel_in_transit_honest import _board
from test_rideshare_detour_cases import _decision
from test_rideshare_detour_completion import _correct_boarding, _evidence, _fulfill
from test_rideshare_detour_completion import trip as trip, two_detours as two_detours
from test_rideshare_detour_emergency import _depart, _keyed


def _legacy(client, driver, ride_id, booking_id, *, depart=True):
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        booking.traveler_name = "Близкий пассажир"
        session.add(booking)
        session.commit()
    _board(client, driver, booking_id)
    if depart:
        _depart(client, driver, ride_id)


def _target(client, owner, booking_id, kind):
    path = f"/bookings/{booking_id}/detour"
    state = client.get(path, headers=owner["auth"])
    assert state.status_code == 200
    return state.json()["owner_answers"][kind]


def _body(target, outcome, *, contact=False):
    return {**{key: value for key, value in target.items() if key != "booking_id"},
            "outcome": outcome, "contacted_traveler": contact}


def _answer(client, booking_id, headers, body):
    return client.post(f"/bookings/{booking_id}/detour/owner-response/commands/v1", headers=headers, json=body)


@pytest.mark.parametrize("clarification", ("not_fulfilled", "fulfilled"))
def test_clarification_keeps_one_case_and_the_original_receipt(client, two_detours, user_factory, monkeypatch, clarification):
    driver, owner, ride_id, booking_id = two_detours
    stranger = user_factory("Посторонний")
    _legacy(client, driver, ride_id, booking_id)
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    pickup = _evidence(client, owner, booking_id, "pickup")
    assert _fulfill(client, owner, booking_id, {**pickup, "contacted_traveler": True}).status_code == 200
    target = _target(client, owner, booking_id, "dropoff")
    uncertain = _body(target, "cannot_verify")
    for other in (driver, stranger):
        assert _answer(client, booking_id, _keyed(other), uncertain).status_code in (403, 404)
    first_key = _keyed(owner)
    first = _answer(client, booking_id, first_key, uncertain)
    assert first.status_code == 200, first.text
    saved = first.json()
    assert (saved["outcome"], saved["effect"], saved["version"]) == ("cannot_verify", "under_review", 1)
    case_id = saved["incident_id"]
    case_path = f"/incidents/{case_id}"
    read = client.get(case_path, headers=owner["auth"]).json()
    assert read["status"] == "under_review"
    assert read["detour_owner_answer"]["outcome"] == "cannot_verify"
    assert "detour_owner_answer_target" not in client.get(case_path, headers=driver["auth"]).json()
    initial_context = read["detour_context"]

    direct = _fulfill(client, owner, booking_id, {
        **_evidence(client, owner, booking_id, "dropoff"), "contacted_traveler": True,
    })
    assert direct.status_code == 409 and direct.json()["detail"]["code"] == "detour_owner_response_requires_command"
    conflicting = _answer(client, booking_id, first_key, _body(target, clarification, contact=True))
    assert conflicting.status_code == 409
    assert _answer(client, booking_id, _keyed(owner), uncertain).status_code == 409
    assert client.post(f"/rides/{ride_id}/complete", headers=driver["auth"]).status_code == 200

    pending = client.get(case_path, headers=owner["auth"]).json()["detour_owner_answer_target"]
    assert pending == read["detour_owner_answer_target"]
    missing_contact = _answer(client, booking_id, _keyed(owner), _body(pending, clarification))
    assert missing_contact.status_code == 409 and missing_contact.json()["detail"]["code"] == "contact_confirmation_required"
    clarified = _answer(client, booking_id, _keyed(owner), _body(pending, clarification, contact=True))
    assert clarified.status_code == 200, clarified.text
    assert clarified.json()["incident_id"] == case_id and clarified.json()["version"] == 2
    assert clarified.json()["effect"] == "under_review"
    current = client.get(case_path, headers=owner["auth"]).json()
    assert current["detour_context"] == initial_context and current["status"] == "under_review"
    assert current["detour_owner_answer"]["outcome"] == clarification
    assert "detour_owner_answer_target" not in current
    assert _answer(client, booking_id, first_key, uncertain).json() == saved
    intent = client.get(f"/command-intents/{first_key['Idempotency-Key']}", headers=owner["auth"]).json()
    assert intent["state"] == "applied" and intent["current"] == saved
    assert client.get(case_path, headers=stranger["auth"]).status_code in (403, 404)
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert "fulfilled_at" not in agreements(booking)["dropoff"]
        assert session.exec(select(Incident.id).where(Incident.booking_id == booking_id)).one() == case_id
        assert len(session.exec(select(DetourOwnerResponse).where(DetourOwnerResponse.incident_id == case_id)).all()) == 2
        assert not session.exec(select(Payment).where(Payment.booking_id == booking_id)).first()
        assert not session.exec(select(LedgerEntry).where(LedgerEntry.booking_id == booking_id)).first()


def test_pickup_report_before_departure_replays_after_it_reaches_one_case(client, two_detours):
    driver, owner, ride_id, booking_id = two_detours
    _legacy(client, driver, ride_id, booking_id, depart=False)
    target = _target(client, owner, booking_id, "pickup")
    body = _body(target, "not_fulfilled", contact=True)
    headers = _keyed(owner)
    first = _answer(client, booking_id, headers, body)
    assert first.status_code == 200 and first.json()["effect"] == "recorded"
    direct = _fulfill(client, owner, booking_id, {
        **_evidence(client, owner, booking_id, "pickup"), "contacted_traveler": True,
    })
    assert direct.status_code == 409 and direct.json()["detail"]["code"] == "detour_owner_response_requires_command"
    with Session(engine) as session:
        assert not session.exec(select(Incident).where(Incident.booking_id == booking_id)).first()
    _depart(client, driver, ride_id)
    for _ in range(2):
        assert client.post(f"/rides/{ride_id}/complete", headers=driver["auth"]).status_code == 200
    assert _answer(client, booking_id, headers, body).json() == first.json()
    with Session(engine) as session:
        reply = session.exec(select(DetourOwnerResponse).where(DetourOwnerResponse.booking_id == booking_id)).one()
        case_id = reply.incident_id
        assert len(session.exec(select(Notification).where(
            Notification.ref_kind == "incident", Notification.ref_id == case_id,
        )).all()) == 2
    case = client.get(f"/incidents/{case_id}", headers=owner["auth"]).json()
    assert case["status"] == "under_review" and case["detour_context"]["kind"] == "pickup"
    assert case["detour_owner_answer"]["outcome"] == "not_fulfilled"


def test_answer_from_before_corrected_boarding_is_not_applied(client, two_detours):
    driver, owner, ride_id, booking_id = two_detours
    _legacy(client, driver, ride_id, booking_id)
    prior = _target(client, owner, booking_id, "dropoff")
    _correct_boarding(client, driver, owner, booking_id)
    stale_key = _keyed(owner)
    stale_body = _body(prior, "fulfilled", contact=True)
    changed = _answer(client, booking_id, stale_key, stale_body)
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "detour_owner_response_changed"
    current = _target(client, owner, booking_id, "dropoff")
    assert current["boarding_at"] != prior["boarding_at"] and current["proposal_id"] == prior["proposal_id"]
    answer = _answer(client, booking_id, _keyed(owner), _body(current, "fulfilled", contact=True))
    assert answer.status_code == 200 and answer.json()["effect"] == "fulfilled"
    replay = _answer(client, booking_id, stale_key, stale_body)
    assert replay.status_code == 409 and replay.json() == changed.json()
    with Session(engine) as session:
        booking = session.get(Booking, booking_id)
        assert agreements(booking)["dropoff"]["fulfilled_at"]
        assert not session.exec(select(Incident).where(Incident.booking_id == booking_id)).first()


@pytest.mark.parametrize("deleted_side", ("driver", "owner"))
def test_erasure_preserves_only_the_remaining_partys_detour_answer(client, two_detours, deleted_side):
    driver, owner, ride_id, booking_id = two_detours
    _legacy(client, driver, ride_id, booking_id)
    pickup = _target(client, owner, booking_id, "pickup")
    positive = _answer(client, booking_id, _keyed(owner), _body(pickup, "fulfilled", contact=True))
    assert positive.status_code == 200
    dropoff = _target(client, owner, booking_id, "dropoff")
    negative = _answer(client, booking_id, _keyed(owner), _body(dropoff, "not_fulfilled", contact=True))
    assert negative.status_code == 200
    case_id = negative.json()["incident_id"]
    assert client.post(f"/rides/{ride_id}/complete", headers=driver["auth"]).status_code == 200
    deleted, remaining = (driver, owner) if deleted_side == "driver" else (owner, driver)
    erasure = client.post("/me/delete", headers=deleted["auth"])
    assert erasure.status_code == 200, erasure.text
    case = client.get(f"/incidents/{case_id}", headers=remaining["auth"])
    assert case.status_code == 200 and case.json()["booking_id"] is None
    assert ("detour_owner_answer" in case.json()) is (deleted_side == "driver")
    with Session(engine) as session:
        assert session.get(Booking, booking_id) is None
        replies = session.exec(select(DetourOwnerResponse).where(DetourOwnerResponse.owner_id == owner["id"])).all()
        assert [(row.incident_id, row.outcome, row.booking_id) for row in replies] == (
            [(case_id, "not_fulfilled", None)] if deleted_side == "driver" else []
        )


def _race(left, right):
    gate = Barrier(2)

    def start(call):
        gate.wait(timeout=10)
        return call()

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = (pool.submit(start, left), pool.submit(start, right))
        return tuple(request.result(timeout=20) for request in pending)


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_concurrent_close_and_owner_answer_leave_one_case(client, two_detours):
    driver, owner, ride_id, booking_id = two_detours
    _legacy(client, driver, ride_id, booking_id)
    pickup = _evidence(client, owner, booking_id, "pickup")
    assert _fulfill(client, owner, booking_id, {**pickup, "contacted_traveler": True}).status_code == 200
    dropoff = _target(client, owner, booking_id, "dropoff")
    body = _body(dropoff, "not_fulfilled", contact=True)
    answer, finish = _race(
        lambda: _answer(client, booking_id, _keyed(owner), body),
        lambda: client.post(f"/rides/{ride_id}/commands/v1/complete", headers=_keyed(driver)),
    )
    assert finish.status_code == 200 and answer.status_code in (200, 409)
    with Session(engine) as session:
        case_id = session.exec(select(Incident.id).where(Incident.booking_id == booking_id)).one()
        assert session.get(Booking, booking_id).status == BookingStatus.done
    if answer.status_code == 409:
        assert answer.json()["detail"]["code"] == "detour_owner_response_changed"
        current = client.get(f"/incidents/{case_id}", headers=owner["auth"]).json()["detour_owner_answer_target"]
        answer = _answer(client, booking_id, _keyed(owner), _body(current, "not_fulfilled", contact=True))
    assert answer.status_code == 200 and answer.json()["incident_id"] == case_id
    with Session(engine) as session:
        assert "fulfilled_at" not in agreements(session.get(Booking, booking_id))["dropoff"]
        assert session.exec(select(Incident.id).where(Incident.booking_id == booking_id)).one() == case_id


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_concurrent_mod_decision_and_owner_answer_use_the_same_revision(client, two_detours, user_factory):
    driver, owner, ride_id, booking_id = two_detours
    moderator = user_factory("Модератор", role=UserRole.admin)
    _legacy(client, driver, ride_id, booking_id)
    target = _target(client, owner, booking_id, "dropoff")
    first = _answer(client, booking_id, _keyed(owner), _body(target, "cannot_verify"))
    assert first.status_code == 200
    case_id = first.json()["incident_id"]
    current = client.get(f"/incidents/{case_id}", headers=owner["auth"]).json()["detour_owner_answer_target"]
    revision = current["expected_detour_revision"]
    answer, decision = _race(
        lambda: _answer(client, booking_id, _keyed(owner), _body(current, "fulfilled", contact=True)),
        lambda: _decision(client, moderator, case_id, revision, confirmed=False),
    )
    assert sorted((answer.status_code, decision.status_code)) == [200, 409]
    with Session(engine) as session:
        case = session.get(Incident, case_id)
        assert case.detour_revision == revision + 1
        assert case.status == ("resolved" if decision.status_code == 200 else "under_review")
        assert "fulfilled_at" not in agreements(session.get(Booking, booking_id))["dropoff"]
