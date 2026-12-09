import json
from datetime import datetime, timedelta, timezone

import pytest

from app import rideshare_detour
from app.models import Booking, BookingStatus, Ride, RideStatus
from app.rideshare_detour_group import iter_open_detour_members, open_detour_group


FREEZE = datetime(2026, 12, 9, 12)
DEADLINE = FREEZE - timedelta(hours=1)
CONFIRMED = FREEZE - timedelta(microseconds=1)
PASSAGE = {"branch_id": "turn-a", "route_fingerprint": "a" * 64, "passage": 2}


@pytest.fixture
def scene(monkeypatch):
    ride = Ride(id=30, seats_total=4, depart_at=FREEZE + timedelta(hours=2))
    monkeypatch.setattr(rideshare_detour, "utcnow", lambda: CONFIRMED)

    def book(booking_id=10, *, traveler_count=1, seats=1, kind="pickup"):
        booking = Booking(
            id=booking_id, ride_id=ride.id, status=BookingStatus.confirmed, route_detour=True,
            meet_version=3, seats=seats, traveler_count=traveler_count,
            **{f"{kind}_stop": "остановка"},
        )
        booking.detour_agreements_json = rideshare_detour.approved_terms(
            booking, kind,
            {"proposal_id": f"detour-{booking_id}-{kind}", "detour_fallback": "остановка",
             "submission_proof": {"submitted_at": DEADLINE.isoformat(), "deadline_at": DEADLINE.isoformat()}},
            1, shared_branch=PASSAGE,
        )
        return booking

    def count(*bookings, current_passage=lambda booking, kind, term: PASSAGE, passage=PASSAGE, freeze=FREEZE):
        return open_detour_group(ride, bookings, passage=passage, freeze_at=freeze,
                                 current_passage=current_passage)

    return ride, book, count


def _edit_term(booking, **changes):
    terms = rideshare_detour.agreements(booking)
    terms["pickup"].update(changes)
    booking.detour_agreements_json = json.dumps(terms)


def test_counts_people_once_per_booking_on_the_same_passage(scene):
    _, book, count = scene
    luggage = book(seats=3, traveler_count=2)
    legacy = book(20, seats=3, traveler_count=None, kind="dropoff")
    terms = rideshare_detour.agreements(luggage)
    terms.update(rideshare_detour.agreements(book(kind="dropoff")))
    luggage.dropoff_stop = "остановка"
    luggage.detour_agreements_json = json.dumps(terms)
    seen = []

    def verify(booking, kind, term):
        seen.append((booking.id, kind, term["proposal_id"]))
        return PASSAGE

    result = count(luggage, legacy, luggage, current_passage=verify)
    assert result == {10: 2, 20: 1}
    assert sum(result.values()) == 3
    assert seen == [(10, "pickup", "detour-10-pickup"), (20, "dropoff", "detour-20-dropoff")]
    assert rideshare_detour.agreements(luggage) == terms


def test_two_people_can_be_confirmed_on_one_booking(scene):
    _, book, count = scene
    assert count(book(seats=3, traveler_count=2)) == {10: 2}
    assert count(book(seats=3, traveler_count=1)) == {10: 1}


def test_timely_submission_and_late_agreement_count_only_before_freeze(scene):
    _, book, count = scene
    booking = book()
    assert count(booking) == {10: 1}
    assert count(booking, freeze=CONFIRMED) == {}
    for confirmed_at in (FREEZE, FREEZE + timedelta(microseconds=1)):
        _edit_term(booking, confirmed_at=confirmed_at.isoformat())
        assert count(booking) == {}


def test_submission_with_explicitly_disabled_deadline(scene):
    _, book, count = scene
    booking = book()
    _edit_term(booking, submission_proof={"submitted_at": (CONFIRMED - timedelta(seconds=1)).isoformat(),
                                          "deadline_at": None})
    assert count(booking) == {10: 1}


@pytest.mark.parametrize("proof", [
    None,
    {"submitted_at": DEADLINE.isoformat()},
    {"submitted_at": DEADLINE.isoformat(), "deadline_at": "invalid"},
    {"submitted_at": DEADLINE.isoformat(), "deadline_at": (DEADLINE - timedelta(microseconds=1)).isoformat()},
    {"submitted_at": "2026-12-09", "deadline_at": None},
    {"submitted_at": DEADLINE.replace(tzinfo=timezone.utc).isoformat(), "deadline_at": None},
    {"submitted_at": FREEZE.isoformat(), "deadline_at": None},
])
def test_missing_invalid_or_post_confirmation_proof_is_excluded(scene, proof):
    _, book, count = scene
    booking = book()
    _edit_term(booking, submission_proof=proof)
    assert count(booking) == {}


@pytest.mark.parametrize("changes", [
    {"proposal_id": ""},
    {"proposal_version": True},
    {"proposal_version": 0},
    {"proposal_version": 3},
    {"fallback": ""},
    {"fallback": "другая остановка"},
    {"confirmed_at": None},
    {"confirmed_at": "2026-12-09"},
    {"confirmed_at": CONFIRMED.replace(tzinfo=timezone.utc).isoformat()},
])
def test_excludes_damaged_agreement(scene, changes):
    _, book, count = scene
    booking = book()
    _edit_term(booking, **changes)
    assert count(booking) == {}


@pytest.mark.parametrize("raw", ["", "invalid-json", "[]", '{"pickup": null}', '{"pickup": true}'])
def test_excludes_missing_or_malformed_agreements(scene, raw):
    _, book, count = scene
    booking = book()
    booking.detour_agreements_json = raw
    assert count(booking) == {}


@pytest.mark.parametrize("changes", [
    {"branch_id": "neighboring"},
    {"route_fingerprint": "b" * 64},
    {"passage": 3},
    {"passage": 2.0},
    {"landmark_id": 1},
])
def test_excludes_nonmatching_saved_or_fresh_passage(scene, changes):
    _, book, count = scene
    other_passage = PASSAGE | changes
    booking = book()
    assert count(booking, current_passage=lambda booking, kind, term: other_passage) == {}
    _edit_term(booking, shared_branch=other_passage)
    assert count(booking) == {}


def test_fresh_check_must_confirm_a_passage_even_with_valid_saved_passage(scene):
    _, book, count = scene
    assert count(book(), current_passage=lambda booking, kind, term: None) == {}


def test_either_side_can_qualify_for_this_passage(scene):
    _, book, count = scene
    booking = book()
    terms = rideshare_detour.agreements(booking)
    terms.update(rideshare_detour.agreements(book(kind="dropoff")))
    booking.dropoff_stop = "остановка"
    booking.detour_agreements_json = json.dumps(terms)
    assert count(booking, current_passage=lambda booking, kind, term: PASSAGE if kind == "dropoff" else None) == {10: 1}


def test_one_booking_can_belong_to_two_different_passages(scene):
    ride, book, _ = scene
    booking = book(seats=3, traveler_count=2)
    terms = rideshare_detour.agreements(booking)
    dropoff_term = rideshare_detour.agreements(book(kind="dropoff"))["dropoff"]
    dropoff_term.update(proposal_version=2, shared_branch=PASSAGE | {"passage": 3})
    terms["dropoff"] = dropoff_term
    booking.dropoff_stop = "остановка"
    booking.detour_agreements_json = json.dumps(terms)
    members = list(iter_open_detour_members(
        ride, [booking], freeze_at=FREEZE,
        current_passage=lambda booking, kind, term: term["shared_branch"],
    ))
    assert [(member.passage[2], member.traveler_count, member.kind, member.proposal_version)
            for member in members] == [(2, 2, "pickup", 1), (3, 2, "dropoff", 2)]


def test_removing_consent_or_cancelling_removes_passenger_from_open_group(scene):
    _, book, count = scene
    withdrawn = book(seats=2, traveler_count=2)
    cancelled = book(20)
    remaining = book(30)
    assert count(withdrawn, cancelled, remaining) == {10: 2, 20: 1, 30: 1}
    withdrawn.detour_agreements_json = "{}"
    cancelled.status = BookingStatus.cancelled
    assert count(withdrawn, cancelled, remaining) == {30: 1}


@pytest.mark.parametrize("status", [BookingStatus.pending, BookingStatus.onboard, BookingStatus.done,
                                    BookingStatus.cancelled])
def test_only_confirmed_bookings_count(scene, status):
    _, book, count = scene
    booking = book()
    booking.status = status
    assert count(booking) == {}


@pytest.mark.parametrize("changes", [
    {"ride_id": 99}, {"ride_id": float(30)}, {"id": None}, {"id": True},
    {"route_detour": False}, {"onboard_at": CONFIRMED},
    {"traveler_count": 0}, {"traveler_count": -1}, {"traveler_count": True}, {"traveler_count": 1.0},
    {"traveler_count": "1"}, {"traveler_count": 2}, {"seats": True}, {"seats": 0}, {"seats": 5},
])
def test_excludes_other_rides_and_damaged_booking_fields(scene, changes):
    _, book, count = scene
    booking = book()
    for field, value in changes.items():
        setattr(booking, field, value)
    assert count(booking) == {}


def test_inactive_or_departed_ride_has_no_open_group(scene):
    ride, book, count = scene
    booking = book()
    ride.status = RideStatus.cancelled
    assert count(booking) == {}
    ride.status = RideStatus.active
    ride.actual_departed_at = CONFIRMED
    assert count(booking) == {}


def test_invalid_inputs_do_not_select_a_passage(scene):
    _, book, count = scene
    booking = book()
    assert count(booking, passage=PASSAGE | {"passage": 2.0}) == {}
    assert count(booking, freeze=FREEZE.replace(tzinfo=timezone.utc)) == {}
