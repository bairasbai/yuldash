"""Keep the approved sides and traveler composition bound to one private road request."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app import rideshare_detour
from app.models import BookingStatus, PickupPoint, RideStatus
from app.rideshare_detour_route import (
    SharedAddressBranch, SharedAddressVisitOrder, current_shared_branch_passage,
)
from app.rideshare_detour_shared_request import prepare_shared_detour_request
from test_rideshare_detour_route import (
    A, B, B_IN_DISTRICT, C, D, PIN, _booking, _ride, axis, catalog,  # noqa: F401
)


CUTOFF = datetime(2026, 12, 9, 9)
OBSERVED = CUTOFF - timedelta(minutes=20)


@pytest.fixture
def approved_request(request, monkeypatch):
    selected_axis = request.getfixturevalue("axis")
    places = request.getfixturevalue("catalog")
    reverse = getattr(request, "param", False)
    ride = _ride(depart_at=CUTOFF + timedelta(hours=2), terms_version=7)
    pickup_stop, dropoff_stop = "Битә", "Гамма"
    first, last = 11, 13
    if reverse:
        ride.from_city, ride.to_city, ride.waypoints = "Дельта", "Альфа", "Гамма | Битә"
        pickup_stop, dropoff_stop = dropoff_stop, pickup_stop
        first, last = last, first

    landmarks = {
        landmark_id: PickupPoint(id=landmark_id, city="Битә", lat=PIN[0] + index * 0.001,
                                 lng=PIN[1], is_seed=True)
        for index, landmark_id in enumerate((11, 12, 13, 14))
    }
    allowed = SharedAddressBranch("east", tuple(landmarks))
    slots = tuple(replace(slot, stop=stop, shared_branches=(allowed,))
                  for slot in selected_axis.slots for stop in (B_IN_DISTRICT, "Гамма"))
    visit_order = SharedAddressVisitOrder(
        (B_IN_DISTRICT, "Гамма"), "east", (11, 12, 13, 14), (14, 13, 12, 11),
    )
    selected_axis = replace(selected_axis, slots=slots, shared_visit_orders=(visit_order,))
    agreed_pickup, agreed_dropoff = landmarks[first], landmarks[last]
    monkeypatch.setattr(rideshare_detour, "utcnow", lambda: OBSERVED - timedelta(minutes=1))
    submitted = OBSERVED - timedelta(hours=2)

    def agreed(booking_id, travelers, kinds, pickup, dropoff):
        booking = _booking(
            id=booking_id, passenger_id=100 + booking_id, pickup_stop=pickup_stop, dropoff_stop=dropoff_stop,
            route_detour=True, status=BookingStatus.confirmed, seats=3, traveler_count=travelers, meet_version=3,
            meet_landmark_id=pickup.id, meet_lat=pickup.lat, meet_lng=pickup.lng,
            alight_landmark_id=dropoff.id, alight_lat=dropoff.lat, alight_lng=dropoff.lng,
        )
        for kind in kinds:
            point = pickup if kind == "pickup" else dropoff
            shared = current_shared_branch_passage(
                ride, booking, kind, catalog=places, axis=selected_axis, landmark=point,
            )
            assert shared is not None
            booking.detour_agreements_json = rideshare_detour.approved_terms(
                booking, kind,
                {"proposal_id": f"agreement-{kind}", "detour_fallback": getattr(booking, f"{kind}_stop"),
                 "submission_proof": {"submitted_at": submitted.isoformat(), "deadline_at": submitted.isoformat()}},
                1, shared_branch=shared,
            )
        return booking

    first_booking = agreed(1, 2, ("pickup", "dropoff"), agreed_pickup, agreed_dropoff)
    legacy = agreed(2, None, ("pickup",), agreed_pickup, agreed_dropoff)
    ignored = agreed(3, 3, ("pickup",), landmarks[12], agreed_dropoff)
    ignored.status = BookingStatus.cancelled
    proof = rideshare_detour.agreements(first_booking)["pickup"]["shared_branch"]
    return {
        "ride": ride, "bookings": [ignored, legacy, first_booking], "axis": selected_axis, "landmarks": landmarks,
        "observed_at": OBSERVED, "catalog": places, "passage": (proof["branch_id"], proof["route_fingerprint"], proof["passage"]),
    }


@pytest.mark.parametrize("approved_request", [False, True], indirect=True)
def test_shared_request_has_both_agreed_sides_and_counts_each_booking_once(approved_request, request):
    plan = prepare_shared_detour_request(**approved_request)
    reverse = request.node.callspec.params["approved_request"]
    assert plan.ride_terms_version == 7 and plan.cutoff_at == CUTOFF
    assert (plan.before, plan.after) == (((D, C), (B, A)) if reverse else ((A, B), (C, D)))
    assert plan.landmark_ids == ((13, 11) if reverse else (11, 13))
    assert plan.pins == tuple((approved_request["landmarks"][uid].lat, approved_request["landmarks"][uid].lng)
                              for uid in plan.landmark_ids)
    assert [(member.booking_id, member.traveler_count) for member in plan.members] == [(1, 2), (2, 1)]
    assert [(agreement.booking_id, agreement.kind) for agreement, _ in plan.agreements] == [
        (1, "pickup"), (1, "dropoff"), (2, "pickup"),
    ]
    assert str(PIN[0]) not in repr(plan)
    assert plan == prepare_shared_detour_request(**{
        **approved_request, "bookings": approved_request["bookings"][::-1],
    })


@pytest.mark.parametrize("case", [
    "no_order", "pickup_after_dropoff", "same_landmark", "same_coordinates", "moved_seed", "unseeded",
    "stale_claim", "stale_booking_version", "missing_landmark", "invalid_agreement_time",
    "cutoff", "after_cutoff", "aware_time", "actual_departure", "terminal", "empty_passage", "duplicate_booking",
])
def test_shared_request_refuses_uncertain_or_impossible_route(approved_request, case):
    inputs = approved_request
    first = inputs["bookings"][-1]
    ride = inputs["ride"]
    selected_axis = inputs["axis"]
    if case == "no_order":
        inputs["axis"] = replace(selected_axis, shared_visit_orders=())
    elif case == "pickup_after_dropoff":
        order, = selected_axis.shared_visit_orders
        inputs["axis"] = replace(selected_axis, shared_visit_orders=(replace(order, forward=order.forward[::-1]),))
    elif case == "same_landmark":
        first.alight_landmark_id = first.meet_landmark_id
        first.alight_lat, first.alight_lng = first.meet_lat, first.meet_lng
    elif case == "same_coordinates":
        point = inputs["landmarks"][first.alight_landmark_id]
        point.lat, point.lng = first.meet_lat, first.meet_lng
        first.alight_lat, first.alight_lng = point.lat, point.lng
    elif case == "moved_seed":
        inputs["landmarks"][first.meet_landmark_id].lat += 0.001
    elif case == "unseeded":
        inputs["landmarks"][first.meet_landmark_id].is_seed = False
    elif case == "stale_claim":
        terms = rideshare_detour.agreements(first)
        terms["dropoff"]["shared_branch"]["route_fingerprint"] = "f" * 64
        first.detour_agreements_json = json.dumps(terms)
    elif case == "stale_booking_version":
        first.meet_version = 1
    elif case == "missing_landmark":
        del inputs["landmarks"][first.alight_landmark_id]
    elif case == "invalid_agreement_time":
        terms = rideshare_detour.agreements(first)
        terms["dropoff"]["confirmed_at"] = OBSERVED.isoformat()
        first.detour_agreements_json = json.dumps(terms)
    elif case == "cutoff":
        inputs["observed_at"] = CUTOFF
    elif case == "after_cutoff":
        inputs["observed_at"] = CUTOFF + timedelta(microseconds=1)
    elif case == "aware_time":
        inputs["observed_at"] = OBSERVED.replace(tzinfo=timezone.utc)
    elif case == "actual_departure":
        ride.actual_departed_at = OBSERVED
    elif case == "terminal":
        ride.status = RideStatus.cancelled
    elif case == "empty_passage":
        inputs["bookings"] = [inputs["bookings"][0]]
    elif case == "duplicate_booking":
        inputs["bookings"] += [first]
    assert prepare_shared_detour_request(**inputs) is None
