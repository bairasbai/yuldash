"""Consent on a detour uses the private meeting-point command and the ride's departure lock."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier

import pytest
from pydantic import ValidationError
from sqlmodel import Session

from app import rideshare_detour
from app.config import Settings, settings
from app.db import engine
from app.models import Booking, BookingStatus, Ride, UserRole
from app.ride_stops import stop_point
from app.rideshare_detour import fallback_options
from app.routers import meeting
from app.timeutil import utcnow
from test_flows import _publish


@pytest.fixture
def trip(client, user_factory, monkeypatch):
    monkeypatch.setattr(settings, "rideshare_booking_policy_v52", True)
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", True)
    driver = user_factory("Водитель заезда", role=UserRole.driver)
    passenger = user_factory("Пассажир заезда")
    ride = _publish(client, driver, frm="Сибай", to="Акъяр",
                    waypoints="Ургаза | Бурибай", stop_boarding_minutes=[20, 40])
    created = client.post("/bookings", headers=passenger["auth"], json={
        "ride_id": ride["id"], "pickup_stop": "Ургаза", "dropoff_stop": "Бурибай", "route_detour": True,
    })
    assert created.status_code == 200, created.text
    booking_id = created.json()["id"]
    with Session(engine) as session:
        stop = stop_point(session.get(Ride, ride["id"]), "Ургаза")
        assert stop is not None
    return driver, passenger, ride["id"], booking_id, {"lat": stop.lat, "lng": stop.lng}


def _confirm(client, driver, bid):
    response = client.post(f"/bookings/{bid}/confirm", headers=driver["auth"])
    assert response.status_code == 200, response.text


def _propose(client, passenger, bid, point, *, version=0, proposal_id="detour-1", fallback="Ургаза", kind="pickup"):
    body = {"kind": kind, "point": point, "base_version": version, "proposal_id": proposal_id}
    if fallback is not None:
        body["detour_fallback"] = fallback
    return client.post(f"/bookings/{bid}/meeting-point", headers=passenger["auth"], json=body)


def _agree(client, driver, bid, *, version=1, proposal_id="detour-1", explicit=True):
    body = {"proposal_id": proposal_id, "base_version": version, "accept": True}
    if explicit:
        body["confirm_detour"] = True
    return client.post(f"/bookings/{bid}/meeting-point/answer", headers=driver["auth"], json=body)


def _submission_cutoff(ride_id: int, minutes: int) -> datetime:
    with Session(engine) as session:
        return session.get(Ride, ride_id).depart_at - timedelta(minutes=minutes)


@pytest.mark.parametrize(("kind", "stop_name"), [("pickup", "Ургаза"), ("dropoff", "Бурибай")])
def test_existing_booking_for_another_does_not_allow_a_new_detour_proposal(client, trip, kind, stop_name):
    driver, passenger, ride_id, bid, _ = trip
    _confirm(client, driver, bid)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.traveler_name = "Тестовый пассажир"
        stop = stop_point(session.get(Ride, ride_id), stop_name)
        initial = booking.status, booking.meet_proposal, booking.meet_version, booking.meet_changes
        session.commit()

    result = _propose(client, passenger, bid, {"lat": stop.lat, "lng": stop.lng}, kind=kind, fallback=stop_name)
    assert result.status_code == 409, result.text
    assert result.json()["detail"]["code"] == "booking_traveler_detour_unavailable"
    state = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"])
    assert state.status_code == 200 and state.json()["request_fallbacks"] == {}
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert (booking.status, booking.meet_proposal, booking.meet_version, booking.meet_changes) == initial


@pytest.mark.parametrize(("kind", "stop_name"), [("pickup", "Ургаза"), ("dropoff", "Бурибай")])
def test_pending_detour_for_another_can_be_retried_but_cannot_be_agreed(client, trip, monkeypatch, kind, stop_name):
    driver, passenger, rid, bid, _ = trip
    _confirm(client, driver, bid)
    with Session(engine) as session:
        stop = stop_point(session.get(Ride, rid), stop_name)
        point = {"lat": stop.lat, "lng": stop.lng}
    options = {"kind": kind, "fallback": stop_name}
    assert _propose(client, passenger, bid, point, **options).status_code == 200
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.traveler_name = "Тестовый пассажир"
        original_pending = booking.meet_proposal
        session.commit()

    duplicate = _propose(client, passenger, bid, point, **options)
    assert duplicate.status_code == 200 and duplicate.json()["already"] is True
    replacement = _propose(client, passenger, bid, point, version=1, proposal_id="new-detour", **options)
    assert replacement.status_code == 409
    assert replacement.json()["detail"]["code"] == "booking_traveler_detour_unavailable"

    monkeypatch.setattr(settings, "rideshare_detour_address_measurement_enabled", True)
    monkeypatch.setattr(meeting, "_measure_pending_detour", lambda *_: pytest.fail("Should not measure a forbidden detour"))
    answer = _agree(client, driver, bid)
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "booking_traveler_detour_unavailable"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.meet_proposal == original_pending and booking.meet_version == booking.meet_changes == 1
        assert not booking.detour_agreements_json

    declined = client.post(f"/bookings/{bid}/meeting-point/answer", headers=driver["auth"], json={
        "proposal_id": "detour-1", "base_version": 1, "accept": False,
    })
    assert declined.status_code == 200 and declined.json()["meeting_proposal"] is None


def test_already_agreed_detour_for_another_keeps_the_terms_and_exact_answer(client, trip):
    driver, passenger, _, bid, point = trip
    _confirm(client, driver, bid)
    assert _propose(client, passenger, bid, point).status_code == 200
    assert _agree(client, driver, bid).status_code == 200
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.traveler_name = "Тестовый пассажир"
        original_terms = booking.detour_agreements_json
        session.commit()

    repeated = _agree(client, driver, bid)
    assert repeated.status_code == 200 and repeated.json()["already"] is True
    state = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"])
    assert state.json()["agreements"]["pickup"]["proposal_id"] == "detour-1"
    assert state.json()["request_fallbacks"] == {}
    with Session(engine) as session:
        assert session.get(Booking, bid).detour_agreements_json == original_terms


def test_detour_answer_rechecks_passenger_after_measurement(client, trip, monkeypatch):
    driver, passenger, _, bid, point = trip
    _confirm(client, driver, bid)
    assert _propose(client, passenger, bid, point).status_code == 200
    monkeypatch.setattr(settings, "rideshare_detour_address_measurement_enabled", True)

    def change_booking_while_measuring(session, _ride, booking, _consent):
        booking.traveler_name = "Тестовый пассажир"
        session.commit()

    monkeypatch.setattr(meeting, "_measure_pending_detour", change_booking_while_measuring)
    answer = _agree(client, driver, bid)
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "booking_traveler_detour_unavailable"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.meet_proposal and booking.meet_version == 1 and not booking.detour_agreements_json


@pytest.mark.parametrize("kind,fallback", [("pickup", "Ургаза"), ("dropoff", "Бурибай")])
@pytest.mark.parametrize("offset,expected", [(-1, 200), (0, 200), (1, 409)])
def test_detour_request_deadline_is_inclusive(client, trip, monkeypatch, kind, fallback, offset, expected):
    driver, passenger, rid, bid, _ = trip
    _confirm(client, driver, bid)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 180)
    moment = _submission_cutoff(rid, 180) + timedelta(microseconds=offset)
    monkeypatch.setattr(meeting, "utcnow", lambda: moment)
    with Session(engine) as session:
        stop = stop_point(session.get(Ride, rid), fallback)
        point = {"lat": stop.lat, "lng": stop.lng}

    availability = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"]).json()["request_fallbacks"]
    assert availability.get(kind) == (fallback if expected == 200 else None)
    response = _propose(client, passenger, bid, point, kind=kind, fallback=fallback)

    assert response.status_code == expected, response.text
    if expected == 409:
        detail = response.json()["detail"]
        assert detail["code"] == "detour_request_deadline"
        assert detail.keys() >= {"ru", "ba"}
        with Session(engine) as session:
            booking = session.get(Booking, bid)
            assert not booking.meet_proposal and booking.meet_changes == booking.meet_version == 0
        plain = _propose(client, passenger, bid, point, kind=kind, fallback=None)
        assert plain.status_code == 200, plain.text
        with Session(engine) as session:
            assert "submission_proof" not in json.loads(session.get(Booking, bid).meet_proposal)
    else:
        with Session(engine) as session:
            pending = json.loads(session.get(Booking, bid).meet_proposal)
        assert pending["submission_proof"] == {
            "submitted_at": moment.isoformat(),
            "deadline_at": _submission_cutoff(rid, 180).isoformat(),
        }


def test_late_retry_preserves_the_pending_detour_and_driver_can_answer(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 120)
    clock = _submission_cutoff(rid, 120)
    monkeypatch.setattr(meeting, "utcnow", lambda: clock)
    created = _propose(client, passenger, bid, point)
    assert created.status_code == 200, created.text

    with Session(engine) as session:
        original_pending = session.get(Booking, bid).meet_proposal

    clock += timedelta(seconds=1)
    duplicate = _propose(client, passenger, bid, point)
    assert duplicate.status_code == 200 and duplicate.json()["already"] is True
    modified = _propose(client, passenger, bid, {**point, "note": "У магазина"})
    assert modified.status_code == 409 and modified.json()["detail"]["code"] == "meeting_point_stale"
    replacement = _propose(client, passenger, bid, point, version=1, proposal_id="another")
    assert replacement.status_code == 409 and replacement.json()["detail"]["code"] == "detour_request_deadline"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.meet_changes == booking.meet_version == 1
        assert booking.meet_proposal == original_pending

    accepted = _agree(client, driver, bid)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["pickup_lat"] == point["lat"]


def test_unset_detour_deadline_preserves_the_existing_window(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", None)
    late = _submission_cutoff(rid, 1)
    monkeypatch.setattr(meeting, "utcnow", lambda: late)
    assert _propose(client, passenger, bid, point).status_code == 200
    proof = {"submitted_at": late.isoformat(), "deadline_at": None}
    with Session(engine) as session:
        assert json.loads(session.get(Booking, bid).meet_proposal)["submission_proof"] == proof
    assert _agree(client, driver, bid).status_code == 200
    with Session(engine) as session:
        signed = json.loads(session.get(Booking, bid).detour_agreements_json)
        assert signed["pickup"]["submission_proof"] == proof


def test_request_fallbacks_disappear_when_the_meeting_change_limit_is_reached(client, trip):
    driver, passenger, _, bid, _ = trip
    _confirm(client, driver, bid)
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        booking.meet_changes = settings.meeting_point_max_changes
        session.add(booking)
        session.commit()

    state = client.get(f"/bookings/{bid}/detour", headers=passenger["auth"]).json()
    assert set(state["fallbacks"]) == {"pickup", "dropoff"}
    assert state["request_fallbacks"] == {}


def test_detour_checks_the_deadline_after_reacquiring_the_ride_lock(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 120)
    clock = _submission_cutoff(rid, 120)
    monkeypatch.setattr(meeting, "utcnow", lambda: clock)
    original_relock = meeting._relock

    def relock_after_cutoff(session, booking_id, ride_id):
        nonlocal clock
        locked = original_relock(session, booking_id, ride_id)
        clock += timedelta(microseconds=1)
        return locked

    monkeypatch.setattr(meeting, "_relock", relock_after_cutoff)
    response = _propose(client, passenger, bid, point)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "detour_request_deadline"


@pytest.mark.parametrize("value", [119, 181, 120.5])
def test_detour_request_deadline_rejects_invalid_intervals(value):
    with pytest.raises(ValidationError, match="rideshare_detour_request_deadline_minutes"):
        Settings(_env_file=None, rideshare_detour_request_deadline_minutes=value)


def test_agreement_needs_both_parties_and_explicit_confirmation(client, trip, user_factory, monkeypatch):
    driver, passenger, rid, bid, point = trip
    outsider = user_factory("Посторонний")
    path = f"/bookings/{bid}/detour"
    assert client.get(path, headers=outsider["auth"]).status_code == 403
    assert client.get(path, headers=driver["auth"]).status_code == 404
    assert _propose(client, passenger, bid, point).json()["detail"]["code"] == "detour_booking_unconfirmed"
    _confirm(client, driver, bid)

    wrong_stop = _propose(client, passenger, bid, point, fallback="Бурибай")
    assert wrong_stop.status_code == 409 and wrong_stop.json()["detail"]["code"] == "detour_fallback_changed"
    no_point = _propose(client, passenger, bid, {"note": "У магазина"})
    assert no_point.status_code == 400 and no_point.json()["detail"]["code"] == "detour_point_required"
    original = client.get(path, headers=driver["auth"])
    assert original.headers["cache-control"] == "no-store"
    fallbacks = {"pickup": "Ургаза", "dropoff": "Бурибай"}
    assert original.json() == {"fallbacks": fallbacks, "agreements": {}, "request_fallbacks": {}, "fulfillable": []}
    assert client.get(path, headers=passenger["auth"]).json()["request_fallbacks"] == fallbacks
    proposed = _propose(client, passenger, bid, point)
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["meeting_proposal"]["detour_fallback"] == "Ургаза"
    assert proposed.json()["pickup_lat"] is None
    assert _propose(client, passenger, bid, point).json()["already"] is True
    assert client.get(path, headers=driver["auth"]).json()["agreements"] == {}
    assert _agree(client, passenger, bid).status_code == 403

    legacy = _agree(client, driver, bid, explicit=False)
    assert legacy.status_code == 409 and legacy.json()["detail"]["code"] == "detour_consent_required"
    stale = _agree(client, driver, bid, version=0)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "meeting_point_stale"
    accepted = _agree(client, driver, bid)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["pickup_lat"] == point["lat"]
    assert accepted.json()["meeting_version"] == 2
    state = client.get(path, headers=driver["auth"]).json()
    assert state["agreements"] == client.get(path, headers=passenger["auth"]).json()["agreements"]
    assert state["agreements"]["pickup"]["fallback"] == "Ургаза"
    assert state["agreements"]["pickup"]["proposal_version"] == 1
    assert _agree(client, driver, bid).json()["already"] is True
    assert client.get(path, headers=driver["auth"]).json() == state

    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    assert client.get(path, headers=driver["auth"]).json() == state
    assert client.get(path, headers=passenger["auth"]).json()["request_fallbacks"] == {}
    plain = _propose(client, passenger, bid, {"clear": True}, version=2, fallback=None)
    assert plain.status_code == 409 and plain.json()["detail"]["code"] == "detour_agreed_point"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.meet_lat == point["lat"] and booking.meet_version == 2
        assert booking.price == booking.pay_amount == 300 and not booking.paid


def test_cannot_accept_pending_terms_after_departure(client, trip):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    assert _propose(client, passenger, bid, point).status_code == 200
    departure = client.post(f"/rides/{rid}/depart", headers=driver["auth"])
    assert departure.status_code == 200, departure.text
    answer = _agree(client, driver, bid)
    assert answer.status_code == 409 and answer.json()["detail"]["code"] == "detour_departed"
    replaced = _propose(client, passenger, bid, point, version=1, proposal_id="replacement")
    assert replaced.status_code == 409 and replaced.json()["detail"]["code"] == "detour_departed"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.detour_agreements_json == "" and booking.meet_lat is None


def test_legacy_and_detour_commands_can_alternate_without_overwriting_agreement(client, trip, monkeypatch):
    driver, passenger, rid, bid, pickup = trip
    _confirm(client, driver, bid)
    with Session(engine) as session:
        stop = stop_point(session.get(Ride, rid), "Бурибай")
        assert stop is not None
        dropoff = {"lat": stop.lat, "lng": stop.lng}
    legacy = _propose(client, passenger, bid, dropoff, kind="dropoff", proposal_id="ordinary", fallback=None)
    assert legacy.status_code == 200, legacy.text
    assert _agree(client, driver, bid, explicit=False, proposal_id="ordinary").status_code == 200

    offered = _propose(client, passenger, bid, dropoff, version=2, kind="dropoff", fallback="Бурибай")
    assert offered.status_code == 200, offered.text
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", False)
    blocked = _agree(client, driver, bid, version=3)
    assert blocked.status_code == 404 and blocked.json()["detail"]["code"] == "detour_unavailable"
    disabled = _propose(client, passenger, bid, dropoff, version=3, kind="dropoff", fallback="Бурибай")
    assert disabled.status_code == 404
    monkeypatch.setattr(settings, "rideshare_detour_agreement_enabled", True)
    assert _agree(client, driver, bid, version=3).status_code == 200

    unrelated = _propose(client, passenger, bid, pickup, version=4, proposal_id="pickup", fallback=None)
    assert unrelated.status_code == 200, unrelated.text
    assert _agree(client, driver, bid, version=5, explicit=False, proposal_id="pickup").status_code == 200
    alternate = {**dropoff, "lat": dropoff["lat"] + 0.001}
    revised = _propose(client, passenger, bid, alternate, version=6, proposal_id="new", kind="dropoff",
                       fallback="Бурибай")
    assert revised.status_code == 200, revised.text
    assert revised.json()["dropoff_lat"] == dropoff["lat"]
    updated = _agree(client, driver, bid, version=7, proposal_id="new")
    assert updated.status_code == 200 and updated.json()["dropoff_lat"] == alternate["lat"]
    signed = client.get(f"/bookings/{bid}/detour", headers=driver["auth"]).json()["agreements"]
    assert set(signed) == {"dropoff"} and signed["dropoff"]["proposal_version"] == 7


def test_fallback_route_ends_and_unknown_legacy_stops():
    ride = Ride(from_city="Сибай", to_city="Акъяр", depart_at=utcnow(), driver_id=1)
    booking = Booking(ride_id=1, passenger_id=2)
    assert fallback_options(booking, ride) == {"pickup": "Сибай", "dropoff": "Акъяр"}
    ride.waypoints = "Ургаза"
    assert fallback_options(booking, ride) == {}
    booking.pickup_stop, booking.dropoff_stop = "", "Ургаза"
    assert fallback_options(booking, ride) == {"pickup": "Сибай", "dropoff": "Ургаза"}


def test_agreement_is_private_and_scrubbed_with_the_exact_point(client, trip, monkeypatch):
    from app import cleanup

    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    assert _propose(client, passenger, bid, point).status_code == 200
    assert _agree(client, driver, bid).status_code == 200
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        ride = session.get(Ride, rid)
        booking.status = BookingStatus.done
        ride.depart_at = utcnow() - timedelta(days=settings.meeting_point_keep_days + 1)
        session.add_all((booking, ride))
        session.commit()
    for actor in (driver, passenger):
        assert client.get(f"/bookings/{bid}/detour", headers=actor["auth"]).status_code == 404
    monkeypatch.setattr(cleanup, "DRY", False)
    assert cleanup.scrub_meeting_points() >= 1
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.detour_agreements_json == "" and booking.meet_lat is None


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
def test_parallel_answers_apply_agreement_once(client, trip):
    driver, passenger, _, bid, point = trip
    _confirm(client, driver, bid)
    assert _propose(client, passenger, bid, point).status_code == 200
    barrier = Barrier(2)

    def answer():
        barrier.wait(timeout=10)
        return _agree(client, driver, bid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(answer) for _ in range(2)]
        answers = [request.result(timeout=20) for request in requests]
    assert [reply.status_code for reply in answers] == [200, 200]
    assert sorted(bool(reply.json().get("already")) for reply in answers) == [False, True]
    assert {reply.json()["meeting_version"] for reply in answers} == {2}


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="requires PostgreSQL row locks")
@pytest.mark.parametrize("attempt", range(4))
def test_detour_answer_serializes_with_recording_departure(client, trip, attempt):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    assert _propose(client, passenger, bid, point).status_code == 200
    barrier = Barrier(2)

    def answer():
        barrier.wait(timeout=10)
        return _agree(client, driver, bid)

    def depart():
        barrier.wait(timeout=10)
        return client.post(f"/rides/{rid}/depart", headers=driver["auth"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        answer_request = pool.submit(answer)
        departure_request = pool.submit(depart)
        accepted = answer_request.result(timeout=20)
        departure = departure_request.result(timeout=20)
    assert departure.status_code == 200, departure.text
    if accepted.status_code == 409:
        assert accepted.json()["detail"]["code"] == "detour_departed"
        assert client.get(f"/bookings/{bid}/detour", headers=driver["auth"]).json()["agreements"] == {}
    else:
        assert accepted.status_code == 200, accepted.text
        agreement = client.get(f"/bookings/{bid}/detour", headers=driver["auth"]).json()["agreements"]["pickup"]
        assert datetime.fromisoformat(agreement["confirmed_at"]) <= datetime.fromisoformat(
            departure.json()["actual_departed_at"],
        )


def test_admission_evidence_uses_the_same_setting_as_the_submission_guard(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    cutoff = _submission_cutoff(rid, 120)
    monkeypatch.setattr(meeting, "utcnow", lambda: cutoff)

    class SettingsAtSubmission:
        deadline_reads = 0

        def __getattr__(self, name):
            return getattr(settings, name)

        @property
        def rideshare_detour_request_deadline_minutes(self):
            self.deadline_reads += 1
            return 120 if self.deadline_reads == 1 else 180

    config = SettingsAtSubmission()
    monkeypatch.setattr(rideshare_detour, "settings", config)
    response = _propose(client, passenger, bid, point)

    assert response.status_code == 200, response.text
    assert config.deadline_reads == 1
    with Session(engine) as session:
        proof = json.loads(session.get(Booking, bid).meet_proposal)["submission_proof"]
        assert proof == {"submitted_at": cutoff.isoformat(), "deadline_at": cutoff.isoformat()}


def test_admission_evidence_is_private_in_both_dtos_and_survives_new_ride_settings(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 120)
    cutoff = _submission_cutoff(rid, 120)
    monkeypatch.setattr(meeting, "utcnow", lambda: cutoff)
    submission = _propose(client, passenger, bid, point)
    assert submission.status_code == 200, submission.text
    proof = {"submitted_at": cutoff.isoformat(), "deadline_at": cutoff.isoformat()}
    assert "submission_proof" not in submission.json()["meeting_proposal"]

    for actor in (driver, passenger):
        details = client.get(f"/bookings/{bid}/details", headers=actor["auth"])
        assert details.status_code == 200, details.text
        assert "submission_proof" not in details.text and "deadline_at" not in details.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert json.loads(booking.meet_proposal)["submission_proof"] == proof
        ride = session.get(Ride, rid)
        ride.depart_at -= timedelta(minutes=15)
        session.add(ride)
        session.commit()

    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 180)
    monkeypatch.setattr(meeting, "utcnow", lambda: cutoff + timedelta(seconds=1))
    response = _agree(client, driver, bid)
    assert response.status_code == 200, response.text
    for actor in (driver, passenger):
        state = client.get(f"/bookings/{bid}/detour", headers=actor["auth"])
        assert state.status_code == 200, state.text
        assert "submission_proof" not in state.json()["agreements"]["pickup"]
        assert "deadline_at" not in state.text
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.meet_proposal == ""
        assert json.loads(booking.detour_agreements_json)["pickup"]["submission_proof"] == proof


def test_legacy_pending_can_be_agreed_but_does_not_infer_admission_evidence(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    baseline = _submission_cutoff(rid, 180)
    monkeypatch.setattr(meeting, "utcnow", lambda: baseline)
    assert _propose(client, passenger, bid, point).status_code == 200
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        legacy = json.loads(booking.meet_proposal)
        legacy.pop("submission_proof", None)
        assert legacy["created_at"] == baseline.isoformat()
        booking.meet_proposal = json.dumps(legacy)
        session.add(booking)
        session.commit()

    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 180)
    assert _agree(client, driver, bid).status_code == 200
    with Session(engine) as session:
        assert "submission_proof" not in json.loads(session.get(Booking, bid).detour_agreements_json)["pickup"]


@pytest.mark.parametrize("proof", [
    None,
    [],
    {"submitted_at": "2026-12-09T09:00:00"},
    {"deadline_at": None},
    {"submitted_at": None, "deadline_at": None},
    {"submitted_at": "2026-12-09", "deadline_at": None},
    {"submitted_at": "2026-12-09T09:00:00Z", "deadline_at": None},
    {"submitted_at": "2026-02-31T09:00:00", "deadline_at": None},
    {"submitted_at": "2026-12-09T09:00:00", "deadline_at": 0},
    {"submitted_at": "2026-12-09T09:00:00", "deadline_at": "2026-12-09T09:00:00+05:00"},
    {"submitted_at": "2026-12-09T09:00:00.000001", "deadline_at": "2026-12-09T09:00:00"},
    {"submitted_at": "2026-12-09T09:00:00", "deadline_at": None, "unknown": True},
])
def test_malformed_proposal_proof_is_not_promoted(proof):
    booking = Booking(ride_id=1, passenger_id=2)
    proposal = {"proposal_id": "test", "detour_fallback": "Ургаза",
                "created_at": "2026-12-09T09:00:00", "submission_proof": proof}
    term = json.loads(rideshare_detour.approved_terms(booking, "pickup", proposal, 1))["pickup"]

    assert "submission_proof" not in term
    assert term["proposal_id"] == "test" and term["proposal_version"] == 1


def test_failed_submission_cas_and_closed_route_have_no_evidence_or_notification(client, trip, monkeypatch):
    driver, passenger, rid, bid, point = trip
    _confirm(client, driver, bid)
    push_calls = []
    monkeypatch.setattr(meeting, "_push", lambda *args, **kwargs: push_calls.append(args))
    cutoff = _submission_cutoff(rid, 120)
    monkeypatch.setattr(settings, "rideshare_detour_request_deadline_minutes", 120)
    monkeypatch.setattr(meeting, "utcnow", lambda: cutoff)

    stale = _propose(client, passenger, bid, point, version=1)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "meeting_point_stale"
    with Session(engine) as session:
        booking, ride = session.get(Booking, bid), session.get(Ride, rid)
        assert booking.meet_proposal == "" and booking.meet_changes == booking.meet_version == 0
        ride.detour_requests_closed_at = cutoff
        session.add(ride)
        session.commit()

    closed = _propose(client, passenger, bid, point)
    assert closed.status_code == 409 and closed.json()["detail"]["code"] == "detour_route_locked"
    with Session(engine) as session:
        booking = session.get(Booking, bid)
        assert booking.meet_proposal == "" and booking.detour_agreements_json == ""
        assert booking.meet_changes == booking.meet_version == 0
    assert push_calls == []
