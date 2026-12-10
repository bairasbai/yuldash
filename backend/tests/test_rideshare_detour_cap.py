"""Check whole-request price offers and exact two-party confirmations on synthetic routes."""

from dataclasses import replace
from datetime import timedelta, timezone

import pytest

from app.models import BookingStatus
from app.rideshare_detour_cap import (
    DetourCapConfirmation, DetourRate, confirm_detour_cap, make_detour_cap_offer,
)
from app.rideshare_detour_route import prepare_address_detour_snapshot
from test_rideshare_detour_osrm import _reply, _router
from test_rideshare_detour_route import (
    A, B, C, D, NOW, PIN, _saved_proposal, axis, catalog, snapshot_inputs,  # noqa: F401
)


SHOWN_AT = NOW - timedelta(hours=3)
EXPIRES = SHOWN_AT + timedelta(minutes=10)
RATE = DetourRate(4, 10)


def _road(pin=PIN, *, distance=1099, graph="synthetic-graph"):
    router, _ = _router(
        _reply((A, B, C, D), (200, 100, 300), (20, 25, 30), version=graph),
        _reply((A, B, pin, C, D), (200, 100, distance, 300), (20, 25, 50, 30), version=graph),
    )
    return router.measure_shared_address((A, B), (pin,), (C, D), max_extra_seconds=60)


@pytest.fixture
def offer_inputs(request):
    values = request.getfixturevalue("snapshot_inputs")
    booking = values["booking"]
    booking.confirmed_at = SHOWN_AT - timedelta(hours=1)
    booking.seats = 3
    booking.traveler_count = 2
    return values


def _offered(values, *, road=None, rate=RATE, shown_at=SHOWN_AT, expires_at=EXPIRES):
    snapshot = prepare_address_detour_snapshot(**values)
    return make_detour_cap_offer(
        snapshot, values["booking"], _road() if road is None else road,
        rate=rate, shown_at=shown_at, expires_at=expires_at,
    )


def _confirmation_inputs(offer, booking):
    passenger = DetourCapConfirmation(offer.offer_id, offer.snapshot.passenger_id,
                                      offer.maximum_rubles, SHOWN_AT + timedelta(minutes=1))
    driver = DetourCapConfirmation(offer.offer_id, offer.snapshot.answer.driver_id,
                                   offer.maximum_rubles, SHOWN_AT + timedelta(minutes=2))
    return dict(offer=offer, snapshot=offer.snapshot, booking=booking, road=offer.road,
                rate=offer.rate, passenger=passenger, driver=driver, now=SHOWN_AT + timedelta(minutes=2))


@pytest.mark.parametrize("traveler_count,expected", [(2, 2), (None, 1)])
def test_whole_request_offer_floors_once_and_ignores_baggage_and_old_payment(offer_inputs, traveler_count, expected):
    booking = offer_inputs["booking"]
    booking.traveler_count = traveler_count
    booking.price, booking.pay_amount = 700, 650
    offer = _offered(offer_inputs)
    assert offer.seats == 3 and offer.travelers == expected
    assert offer.maximum_rubles == 10  # Floor(1099 m × 10 ₽/km), once for all travelers.
    inputs = _confirmation_inputs(offer, booking)
    proof = confirm_detour_cap(**inputs)
    assert proof.maximum_rubles == 10 and proof.travelers == expected
    assert proof.ride_terms_version == offer_inputs["ride"].terms_version
    assert proof.offer_id == offer.offer_id and proof.road_fingerprint == offer.road.route_fingerprint
    assert proof == confirm_detour_cap(**inputs)
    assert booking.price == 700 and booking.pay_amount == 650
    assert str(PIN[0]) not in repr(offer) + repr(proof)


def test_zero_requires_an_explicit_two_party_confirmation(offer_inputs):
    offer = _offered(offer_inputs, road=_road(distance=1000))
    assert offer.maximum_rubles == 0
    inputs = _confirmation_inputs(offer, offer_inputs["booking"])
    assert confirm_detour_cap(**inputs).maximum_rubles == 0
    assert confirm_detour_cap(**{**inputs, "offer": None}) is None
    assert confirm_detour_cap(**{**inputs, "driver": None}) is None
    assert confirm_detour_cap(**{**inputs, "passenger": None}) is None


def test_cap_outside_the_common_client_integer_range_is_not_offered(offer_inputs):
    limit, distance = 2_147_483_647, 1001
    boundary_rate = (limit * 1000 + distance - 1) // distance
    road = _road(distance=distance)
    at_limit = _offered(offer_inputs, road=road, rate=DetourRate(4, boundary_rate))
    assert at_limit.maximum_rubles == limit
    assert _offered(offer_inputs, road=road, rate=DetourRate(4, boundary_rate + 1)) is None


@pytest.mark.parametrize("bad", [
    "wrong_pin_road", "closed", "negative_rate", "float_rate", "bool_generation",
    "expired_range", "crosses_cutoff", "aware", "too_many_travelers", "missing_proposal",
])
def test_offer_refuses_unproven_source_or_invalid_terms(offer_inputs, bad):
    booking = offer_inputs["booking"]
    snapshot = prepare_address_detour_snapshot(**offer_inputs)
    road, rate, shown_at, expires = _road(), RATE, SHOWN_AT, EXPIRES
    if bad == "wrong_pin_road":
        road = _road(pin=(PIN[0] + 0.001, PIN[1]))
    elif bad == "closed":
        booking.status = BookingStatus.cancelled
    elif bad == "negative_rate":
        rate = DetourRate(4, -10)
    elif bad == "float_rate":
        rate = DetourRate(4, 10.0)
    elif bad == "bool_generation":
        rate = DetourRate(True, 10)
    elif bad == "expired_range":
        expires = shown_at
    elif bad == "crosses_cutoff":
        expires = NOW - timedelta(hours=2) + timedelta(microseconds=1)
    elif bad == "aware":
        shown_at = SHOWN_AT.replace(tzinfo=timezone.utc)
    elif bad == "too_many_travelers":
        booking.traveler_count = 4
    elif bad == "missing_proposal":
        snapshot = replace(snapshot, raw_proposal="{bad")
        booking.meet_proposal = snapshot.raw_proposal
    assert make_detour_cap_offer(
        snapshot, booking, road, rate=rate, shown_at=shown_at, expires_at=expires,
    ) is None


@pytest.mark.parametrize("change", [
    "offer", "passenger", "driver", "rate", "rate_generation", "road_graph", "point", "terms_version",
    "booking", "booking_version", "traveler_count", "closed", "max_bool", "max_float", "max_string",
    "max_amount", "too_early", "driver_before_passenger", "exact_expiry", "server_after_expiry", "future_driver",
])
def test_confirmation_refuses_each_changed_input_or_stale_consent(offer_inputs, change):
    booking = offer_inputs["booking"]
    offer = _offered(offer_inputs)
    inputs = _confirmation_inputs(offer, booking)
    if change == "offer":
        inputs["driver"] = replace(inputs["driver"], offer_id="previous-offer")
    elif change == "passenger":
        inputs["passenger"] = replace(inputs["passenger"], user_id=offer.snapshot.passenger_id + 1)
    elif change == "driver":
        inputs["driver"] = replace(inputs["driver"], user_id=offer.snapshot.passenger_id)
    elif change == "rate":
        inputs["rate"] = DetourRate(4, 12)
    elif change == "rate_generation":
        inputs["rate"] = DetourRate(5, 10)
    elif change == "road_graph":
        inputs["road"] = _road(graph="new-graph")
    elif change == "point":
        inputs["snapshot"] = replace(offer.snapshot, pin=(PIN[0] + 0.001, PIN[1]))
    elif change == "terms_version":
        inputs["snapshot"] = replace(offer.snapshot, terms_version=offer.snapshot.terms_version + 1)
    elif change == "booking":
        booking.id += 1
    elif change == "booking_version":
        booking.meet_version += 1
    elif change == "traveler_count":
        booking.traveler_count = 3
    elif change == "closed":
        booking.status = BookingStatus.cancelled
    elif change in ("max_bool", "max_float", "max_string", "max_amount"):
        maximum = {"max_bool": True, "max_float": 10.0, "max_string": "10", "max_amount": 11}[change]
        inputs["driver"] = replace(inputs["driver"], maximum_rubles=maximum)
    elif change == "too_early":
        inputs["passenger"] = replace(inputs["passenger"], confirmed_at=SHOWN_AT - timedelta(seconds=1))
    elif change == "driver_before_passenger":
        inputs["driver"] = replace(inputs["driver"], confirmed_at=SHOWN_AT)
    elif change == "exact_expiry":
        inputs["driver"] = replace(inputs["driver"], confirmed_at=EXPIRES)
        inputs["now"] = EXPIRES
    elif change == "server_after_expiry":
        inputs["now"] = EXPIRES + timedelta(seconds=1)
    elif change == "future_driver":
        inputs["driver"] = replace(inputs["driver"], confirmed_at=inputs["now"] + timedelta(seconds=1))
    assert confirm_detour_cap(**inputs) is None


def test_pickup_consent_cannot_pay_for_a_separate_dropoff_offer(offer_inputs):
    booking = offer_inputs["booking"]
    pickup = _offered(offer_inputs)
    passenger = _confirmation_inputs(pickup, booking)["passenger"]
    booking.pickup_stop, booking.dropoff_stop = "", "Битә"
    booking.meet_proposal = _saved_proposal(kind="dropoff", proposal_id="different-dropoff")
    booking.meet_version += 1
    answer = offer_inputs["answer"]
    offer_inputs["answer"] = replace(answer, base_version=booking.meet_version, proposal_id="different-dropoff")
    dropoff = _offered(offer_inputs, road=_road(distance=1500))
    assert pickup.maximum_rubles == 10 and dropoff.maximum_rubles == 15
    inputs = _confirmation_inputs(dropoff, booking)
    assert confirm_detour_cap(**{**inputs, "passenger": passenger}) is None
    assert confirm_detour_cap(**inputs).kind == "dropoff"


def test_same_via_order_with_a_different_baseline_cannot_make_an_offer(offer_inputs):
    router, _ = _router(
        _reply((A, C, D), (300, 300), (45, 30)),
        _reply((A, B, PIN, C, D), (200, 100, 1099, 300), (20, 25, 50, 30)),
    )
    road = router.measure_shared_address((A,), (B, PIN), (C, D), max_extra_seconds=60)
    assert road.measurement == _road().measurement
    assert road.waypoints_fingerprint != _road().waypoints_fingerprint
    assert _offered(offer_inputs, road=road) is None
