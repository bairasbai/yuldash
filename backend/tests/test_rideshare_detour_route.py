import json
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from math import inf, nextafter

import httpx
import pytest

from app.config import Settings
from app.geo import SettlementRow, fold
from app.models import Booking, BookingStatus, PickupPoint, Ride, RideCategory, RideStatus
from app.rideshare_detour_measurement import read_address_measurement_policy
from app.rideshare_detour_osrm import DetourMeasurementUnavailable, configured_osrm_router
from app.rideshare_detour_route import (
    AddressArea,
    AddressAxis,
    AddressDetourAnswer,
    AddressSlot,
    RoadAnchor,
    SharedAddressBranch,
    SharedAddressVisitOrder,
    current_shared_branch_passage,
    prepare_address_detour_snapshot,
    recheck_address_detour_snapshot,
    resolve_address_slot,
    resolve_shared_visit_order, resolve_shared_visit_plan,
)


A = (54.1, 56.1)
B = (54.2, 56.2)
C = (54.3, 56.3)
D = (54.4, 56.4)
PIN = (54.25, 56.25)
B_IN_DISTRICT = "Бета (Первый)"
SLOT_AREA = AddressArea(latitude=(54.24, 54.26), longitude=(56.24, 56.26))


@pytest.fixture
def catalog():
    rows = [
        SettlementRow(i, ru, ba, "Синтетика", "village", district, 60.0, 61.0, fold(ru), fold(ba), ())
        for i, (ru, ba, district) in enumerate((
            ("Альфа", "Альфа", "Первый"),
            ("Бета", "Битә", "Первый"),
            ("Бета", "Бета", "Второй"),
            ("Гамма", "Ғамма", "Первый"),
            ("Дельта", "Дельта", "Первый"),
        ), start=1)
    ]
    exact = {}
    namesakes = {}
    with_district = {}
    for row in rows:
        for name in {row.key_ru, row.key_ba}:
            exact.setdefault(name, row)
            namesakes.setdefault(name, []).append(row)
            with_district[(name, fold(row.district))] = row
    return {"rows": rows, "exact": exact, "with_district": with_district, "namesakes": namesakes}


@pytest.fixture
def axis():
    return AddressAxis(
        anchors=(
            RoadAnchor("Альфа", A),
            RoadAnchor(B_IN_DISTRICT, B),
            RoadAnchor("Ғамма", C),
            RoadAnchor("Дельта", D),
        ),
        slots=(
            AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT, "Гамма"), SLOT_AREA),
            AddressSlot(B_IN_DISTRICT, "dropoff", (B_IN_DISTRICT, "Гамма"), SLOT_AREA),
        ),
    )


def _ride(**values):
    return Ride(**({
        "id": 17, "from_city": "Альфа", "waypoints": "Битә | Гамма", "to_city": "Дельта",
        "from_lat": 60.0, "from_lng": 61.0, "to_lat": 62.0, "to_lng": 63.0,
        "pickup_lat": 64.0, "pickup_lng": 65.0,
    } | values))


def _booking(**values):
    return Booking(**({
        "ride_id": 17, "passenger_id": 25, "pickup_stop": "Битә", "dropoff_stop": "",
        "meet_lat": 66.0, "meet_lng": 67.0,
    } | values))


def _adapter(reply):
    config = Settings(
        _env_file=None,
        rideshare_detour_osrm_enabled=True,
        rideshare_detour_osrm_url="http://127.0.0.1:5000",
        rideshare_detour_osrm_max_snap_meters=30,
    )
    return configured_osrm_router(config, transport=httpx.MockTransport(reply))


@pytest.mark.parametrize(("reverse", "extra", "on_route"), [
    (False, 1000, True),
    (True, 1000.001, False),
])
def test_only_server_anchors_reach_the_existing_adapter(catalog, axis, reverse, extra, on_route):
    if reverse:
        ride = _ride(from_city="Дельта", waypoints="Гамма | Битә", to_city="Альфа")
        booking = _booking(pickup_stop="", dropoff_stop="Битә")
        kind = "dropoff"
        before, after = (D, C), (B, A)
    else:
        ride, booking, kind = _ride(), _booking(), "pickup"
        before, after = (A, B), (C, D)
    expected = [(*before, *after), (*before, PIN, *after)]
    wire = []

    def reply(request):
        points = expected[len(wire)]
        wire.append(request.url.path)
        coordinates = ";".join(f"{lng},{lat}" for lat, lng in points)
        assert request.url.path == f"/route/v1/driving/{coordinates}"
        lengths = [100, 200, 300] if len(points) == 4 else [100, 100, 100 + extra, 300]
        return httpx.Response(200, json={
            "code": "Ok",
            "data_version": "synthetic-graph",
            "routes": [{
                "distance": sum(lengths),
                "duration": len(lengths) * 10,
                "legs": [
                    {
                        "distance": length, "duration": 10,
                        "steps": [{
                            "distance": length, "duration": 10,
                            "geometry": {"type": "LineString", "coordinates": [[lng, lat] for lat, lng in (start, end)]},
                        }],
                    }
                    for start, end, length in zip(points[:-1], points[1:], lengths, strict=True)
                ],
            }],
            "waypoints": [{"location": [lng, lat], "distance": 0} for lat, lng in points],
        })

    context = resolve_address_slot(ride, booking, kind, catalog, axis)
    assert (context.before, context.after) == (before, after)
    assert vars(context).keys() == {"before", "after", "area", "shared_branch"}
    assert context.shared_branch is None
    assert "shared_branch" not in repr(context)
    assert all(str(point) not in repr(context) for point in (*before, *after))
    measurement = _adapter(reply).measure_address(context.before, PIN, context.after)
    assert len(wire) == 2
    assert measurement.extra_meters == Decimal(str(extra))
    assert measurement.on_route is on_route


@pytest.mark.parametrize(("ride_data", "booking_data", "kind"), [
    ({"id": None}, {}, "pickup"),
    ({}, {"ride_id": 18}, "pickup"),
    ({"waypoints": "Незнакомое | Битә | Гамма"}, {}, "pickup"),
    ({"waypoints": "Бета | Гамма"}, {}, "pickup"),
    ({"waypoints": "Битә | Гамма | 2?"}, {}, "pickup"),
    ({"waypoints": "Битә | Бета (Первый) | Гамма"}, {}, "pickup"),
    ({"waypoints": "Альфа | Битә | Гамма"}, {}, "pickup"),
    ({"waypoints": "Гамма | Битә"}, {}, "pickup"),
    ({"waypoints": "Битә"}, {}, "pickup"),
    ({}, {"dropoff_stop": None}, "pickup"),
    ({}, {"pickup_stop": None}, "pickup"),
    ({}, {"dropoff_stop": "Незнакомое"}, "pickup"),
    ({}, {"dropoff_stop": "Бета"}, "pickup"),
    ({}, {"dropoff_stop": "Альфа"}, "pickup"),
    ({}, {"dropoff_stop": "Битә"}, "pickup"),
    ({}, {"pickup_stop": "Гамма", "dropoff_stop": "Битә"}, "dropoff"),
    ({}, {"pickup_stop": ""}, "pickup"),
    ({}, {}, "dropoff"),
    ({}, {}, "other"),
])
def test_unknown_or_inconsistent_ride_or_booking_never_reaches_osrm(
    catalog, axis, ride_data, booking_data, kind,
):
    _assert_no_route(_ride(**ride_data), _booking(**booking_data), kind, catalog, axis)


@pytest.mark.parametrize("invalid_point", [
    (54.2, None), (True, 56.2), ("54.2", 56.2), (float("nan"), 56.2),
    (54.2, float("inf")), (91.0, 56.2), (54.2, -181.0), (54.2,), A,
])
def test_invalid_or_duplicate_axis_coordinates_never_reach_osrm(catalog, axis, invalid_point):
    axis = replace(axis, anchors=(axis.anchors[0], RoadAnchor(B_IN_DISTRICT, invalid_point), *axis.anchors[2:]))
    _assert_no_route(_ride(), _booking(), "pickup", catalog, axis)


@pytest.mark.parametrize("slots", [
    (),
    (AddressSlot("Бета", "pickup", (B_IN_DISTRICT, "Гамма")),),
    (AddressSlot(B_IN_DISTRICT, "pickup", ("Альфа", "Гамма")),),
    (AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT, "Дельта")),),
    (AddressSlot(B_IN_DISTRICT, "pickup", ("Гамма", "Дельта")),),
    (AddressSlot(B_IN_DISTRICT, "pickup", ("Гамма", "Незнакомое")),),
    (AddressSlot(B_IN_DISTRICT, "other", (B_IN_DISTRICT, "Гамма")),),
    (AddressSlot("Альфа", "pickup", ("Альфа", B_IN_DISTRICT)),),
    (
        AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT, "Гамма")),
        AddressSlot("Битә", "pickup", ("Ғамма", "Битә")),
    ),
])
def test_unknown_conflicting_or_invalid_slot_never_reaches_osrm(catalog, axis, slots):
    _assert_no_route(_ride(), _booking(), "pickup", catalog, replace(axis, slots=slots))


@pytest.mark.parametrize("anchors", [
    (),
    (RoadAnchor("Альфа", A), RoadAnchor("Бета", B), RoadAnchor("Гамма", C), RoadAnchor("Дельта", D)),
    (RoadAnchor("Альфа", A), RoadAnchor(B_IN_DISTRICT, B), RoadAnchor("Битә", C), RoadAnchor("Дельта", D)),
])
def test_missing_or_ambiguous_axis_never_reaches_osrm(catalog, axis, anchors):
    _assert_no_route(_ride(), _booking(), "pickup", catalog, replace(axis, anchors=anchors))


def test_omitted_axis_never_uses_catalog_centers_or_ride_coordinates(catalog):
    _assert_no_route(_ride(), _booking(), "pickup", catalog, None)


def test_axis_representations_omit_coordinates(axis):
    assert str(A) not in repr(axis)
    assert str(A) not in repr(axis.anchors[0])


@pytest.mark.parametrize("invalid_axis", [
    123,
    AddressAxis(None, ()),
    AddressAxis(123, ()),
    AddressAxis((None,), ()),
])
def test_malformed_axis_never_reaches_osrm(catalog, invalid_axis):
    _assert_no_route(_ride(), _booking(), "pickup", catalog, invalid_axis)


@pytest.mark.parametrize("invalid_anchor", [None, 123, RoadAnchor(None, B), RoadAnchor(123, B)])
def test_malformed_anchor_never_reaches_osrm(catalog, axis, invalid_anchor):
    axis = replace(axis, anchors=(axis.anchors[0], invalid_anchor, *axis.anchors[2:]))
    _assert_no_route(_ride(), _booking(), "pickup", catalog, axis)


@pytest.mark.parametrize("invalid_slots", [
    None,
    123,
    [AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT, "Гамма"))],
    (None,),
    (123,),
    (AddressSlot(B_IN_DISTRICT, "pickup", None),),
    (AddressSlot(B_IN_DISTRICT, "pickup", 123),),
    (AddressSlot(B_IN_DISTRICT, "pickup", [B_IN_DISTRICT, "Гамма"]),),
    (AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT,)),),
    (AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT, "Гамма", "Дельта")),),
    (AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT, 123)),),
    (AddressSlot(123, "pickup", (B_IN_DISTRICT, "Гамма")),),
])
def test_malformed_slots_never_reach_osrm(catalog, axis, invalid_slots):
    axis = replace(axis, slots=invalid_slots)
    _assert_no_route(_ride(), _booking(), "pickup", catalog, axis)


@pytest.mark.parametrize(("field", "value"), [
    ("waypoints", 123), ("waypoints", []), ("from_city", None), ("to_city", 123),
])
def test_malformed_ride_fields_never_reach_osrm(catalog, axis, field, value):
    _assert_no_route(_ride(**{field: value}), _booking(), "pickup", catalog, axis)


@pytest.mark.parametrize("invalid_catalog", [None, 123, []])
def test_malformed_catalog_never_reaches_osrm(axis, invalid_catalog):
    _assert_no_route(_ride(), _booking(), "pickup", invalid_catalog, axis)


def _assert_no_route(ride, booking, kind, catalog, axis):
    def unexpected_request(request):
        pytest.fail("Ineligible routes must stop before OSRM")

    router = _adapter(unexpected_request)
    with pytest.raises(DetourMeasurementUnavailable, match="^detour_route_unavailable$") as error:
        if axis is None:
            context = resolve_address_slot(ride, booking, kind, catalog)
        else:
            context = resolve_address_slot(ride, booking, kind, catalog, axis)
        router.measure_address(context.before, PIN, context.after)
    assert all(str(value) not in str(error.value) for point in (A, B, C, D, PIN) for value in point)


PROPOSAL_ID = "synthetic-proposal"
PROPOSAL_NOTE = "Синтетическая личная заметка"
NOW = datetime(2026, 12, 9, 9)
ANSWER = AddressDetourAnswer(driver_id=11, proposal_id=PROPOSAL_ID, base_version=9, accept=True, confirm_detour=True)


def _saved_proposal(**values):
    return json.dumps({
        "proposal_id": PROPOSAL_ID,
        "kind": "pickup",
        "author_id": 25,
        "detour_fallback": "Битә",
        "point": {"lat": PIN[0], "lng": PIN[1], "note": PROPOSAL_NOTE, "clear": False},
        **values,
    }, ensure_ascii=False)


@pytest.fixture
def snapshot_inputs(catalog, axis):
    return {
        "ride": _ride(driver_id=11, terms_version=6, depart_at=NOW),
        "booking": _booking(id=21, status=BookingStatus.confirmed, route_detour=True, meet_version=9,
                            meet_proposal=_saved_proposal(), confirmed_at=NOW),
        "answer": ANSWER,
        "catalog": catalog,
        "axis": axis,
        "agreement_enabled": True,
        "v52_policy_enabled": True,
    }


def _recheck(snapshot, inputs):
    return recheck_address_detour_snapshot(snapshot, **{name: value for name, value in inputs.items() if name != "answer"})


def test_snapshot_uses_only_the_current_saved_passenger_pin_and_trusted_axis(snapshot_inputs):
    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)

    assert snapshot.pin == PIN
    assert snapshot.context.before == (A, B)
    assert snapshot.context.after == (C, D)
    assert snapshot.raw_proposal == snapshot_inputs["booking"].meet_proposal
    assert _recheck(snapshot, snapshot_inputs) is None
    for private in (PROPOSAL_NOTE, snapshot.raw_proposal, *(str(value) for point in (A, B, C, D, PIN) for value in point)):
        assert private not in repr(snapshot)


def test_passage_fingerprint_keeps_directions_and_configured_revisions_separate(snapshot_inputs):
    booking, ride, axis = (snapshot_inputs[name] for name in ("booking", "ride", "axis"))
    booking.meet_proposal = _saved_proposal(
        point={"lat": PIN[0], "lng": PIN[1], "clear": False, "landmark_id": 11},
    )

    def certified_axis(members, anchors=axis.anchors):
        pickup = replace(axis.slots[0], shared_branches=(SharedAddressBranch("east", members),))
        return replace(axis, anchors=anchors, slots=(pickup, *axis.slots[1:]))

    def proof(selected_axis):
        return prepare_address_detour_snapshot(**{**snapshot_inputs, "axis": selected_axis}).shared_branch_passage()

    current = certified_axis((11, 12))
    baseline = proof(current)
    assert baseline["branch_id"] == "east" and baseline["passage"] == 2
    assert proof(certified_axis((11, 12), axis.anchors[::-1])) == baseline
    assert proof(certified_axis((11, 13)))["route_fingerprint"] != baseline["route_fingerprint"]
    changed_anchor = replace(axis.anchors[0], point=(54.101, A[1]))
    assert proof(certified_axis((11, 12), (changed_anchor, *axis.anchors[1:])))["route_fingerprint"] != baseline[
        "route_fingerprint"
    ]

    ride.from_city, ride.to_city = ride.to_city, ride.from_city
    ride.waypoints = "Гамма | Битә"
    reverse = proof(current)
    assert reverse["branch_id"] == "east" and reverse["passage"] == 2
    assert reverse["route_fingerprint"] != baseline["route_fingerprint"]


@pytest.mark.parametrize("kind", ["pickup", "dropoff"])
def test_current_shared_passage_requires_exact_curated_point_and_same_slot(snapshot_inputs, kind):
    booking, ride, axis = (snapshot_inputs[name] for name in ("booking", "ride", "axis"))
    slots = tuple(replace(slot, shared_branches=(SharedAddressBranch("east", (11, 12)),)) for slot in axis.slots)
    verified_axis = replace(axis, slots=slots)
    booking.meet_proposal = _saved_proposal(
        kind=kind, point={"lat": PIN[0], "lng": PIN[1], "clear": False, "landmark_id": 11},
    )
    if kind == "pickup":
        booking.meet_landmark_id = 11
        booking.meet_lat, booking.meet_lng = PIN
    else:
        booking.pickup_stop, booking.dropoff_stop = "", "Битә"
        booking.alight_landmark_id = 11
        booking.alight_lat, booking.alight_lng = PIN

    original = prepare_address_detour_snapshot(**{**snapshot_inputs, "axis": verified_axis}).shared_branch_passage()
    assert original is not None
    landmark = PickupPoint(id=11, city="Битә", lat=PIN[0], lng=PIN[1], is_seed=True)

    def current(point=landmark, selected_axis=verified_axis):
        return current_shared_branch_passage(
            ride, booking, kind, catalog=snapshot_inputs["catalog"], axis=selected_axis, landmark=point,
        )

    assert current() == original
    assert current(None) is None
    assert current(landmark.model_copy(update={"id": 12})) is None
    assert current(landmark.model_copy(update={"is_seed": False})) is None
    assert current(landmark.model_copy(update={"lat": PIN[0] + 0.001})) is None
    assert current(selected_axis=axis) is None

    removed_membership = replace(verified_axis, slots=tuple(
        replace(slot, shared_branches=(SharedAddressBranch("east", (11, 13)),)) for slot in slots
    ))
    assert current(selected_axis=removed_membership)["route_fingerprint"] != original["route_fingerprint"]
    shifted_area = AddressArea((PIN[0] + 0.001, PIN[0] + 0.002), SLOT_AREA.longitude)
    changed_slot = replace(verified_axis, slots=tuple(replace(slot, area=shifted_area) for slot in slots))
    assert current(selected_axis=changed_slot) is None

    ride.from_city, ride.to_city, ride.waypoints = "Дельта", "Альфа", "Гамма | Битә"
    assert current()["route_fingerprint"] != original["route_fingerprint"]


def test_snapshot_allows_dropoff_before_boarding_with_a_booked_internal_stop(snapshot_inputs):
    booking = snapshot_inputs["booking"]
    booking.pickup_stop = ""
    booking.dropoff_stop = "Битә"
    booking.meet_proposal = _saved_proposal(kind="dropoff")

    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)

    assert snapshot.pin == PIN
    assert snapshot.context.after == (C, D)


@pytest.mark.parametrize("answer_changes", [
    {"driver_id": 25}, {"driver_id": 99}, {"proposal_id": "older"}, {"proposal_id": ""},
    {"base_version": 8}, {"base_version": 10}, {"accept": False}, {"confirm_detour": False},
])
def test_snapshot_refuses_wrong_actor_version_or_consent(snapshot_inputs, answer_changes):
    snapshot_inputs["answer"] = replace(ANSWER, **answer_changes)
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


@pytest.mark.parametrize("proposal_changes", [
    {"author_id": 11}, {"author_id": True}, {"author_id": 25.0}, {"kind": "other"},
    {"detour_fallback": None}, {"detour_fallback": "Гамма"}, {"detour_fallback": "Бета (Первый)"},
    {"point": None}, {"point": {"lat": 54.25, "lng": 56.25, "clear": True}},
    {"point": {"lat": 54.25, "lng": 56.25}}, {"point": {"lat": 54.25, "clear": False}},
    {"point": {"lat": True, "lng": 56.25, "clear": False}},
    {"point": {"lat": "54.25", "lng": 56.25, "clear": False}},
    {"point": {"lat": 91, "lng": 56.25, "clear": False}},
    {"point": {"lat": float("nan"), "lng": 56.25, "clear": False}},
    {"point": {"lat": 0, "lng": 0, "clear": False}},
])
def test_snapshot_refuses_invalid_stored_proposal(snapshot_inputs, proposal_changes):
    snapshot_inputs["booking"].meet_proposal = _saved_proposal(**proposal_changes)
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


@pytest.mark.parametrize("raw", ["", "not-json", "null", "[]", "123"])
def test_snapshot_refuses_missing_or_malformed_proposal(snapshot_inputs, raw):
    snapshot_inputs["booking"].meet_proposal = raw
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


@pytest.mark.parametrize(("model", "field", "value"), [
    ("booking", "id", None), ("booking", "ride_id", 80), ("booking", "route_detour", False),
    ("booking", "status", BookingStatus.pending), ("booking", "status", BookingStatus.onboard),
    ("booking", "status", BookingStatus.cancelled), ("booking", "onboard_at", NOW),
    ("booking", "pickup_stop", ""), ("ride", "actual_departed_at", NOW),
    ("ride", "status", RideStatus.cancelled), ("ride", "category", RideCategory.parcel),
    ("ride", "category", RideCategory.cargo), ("ride", "waypoints", "Гамма | Битә"),
])
def test_snapshot_refuses_outside_confirmed_pre_boarding_phase(snapshot_inputs, model, field, value):
    setattr(snapshot_inputs[model], field, value)
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


@pytest.mark.parametrize(("key", "value"), [("agreement_enabled", False), ("v52_policy_enabled", False), ("axis", None)])
def test_snapshot_needs_explicit_policy_and_verified_axis(snapshot_inputs, key, value):
    snapshot_inputs[key] = value
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


@pytest.mark.parametrize(("model", "field", "value"), [
    ("booking", "id", 22), ("booking", "passenger_id", 26), ("booking", "ride_id", 18),
    ("booking", "meet_version", 10), ("booking", "meet_proposal", ""), ("booking", "onboard_at", NOW),
    ("booking", "driver_phase", "arriving"), ("booking", "confirmed_at", None),
    ("booking", "dropoff_stop", "Гамма"), ("booking", "route_detour", False),
    ("ride", "driver_id", 12), ("ride", "terms_version", 7), ("ride", "actual_departed_at", NOW),
    ("ride", "category", RideCategory.urgent), ("ride", "status", RideStatus.done),
])
def test_recheck_rejects_changed_booking_or_ride_even_without_shared_version_bump(snapshot_inputs, model, field, value):
    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)
    setattr(snapshot_inputs[model], field, value)
    _assert_snapshot_refused(_recheck, snapshot, snapshot_inputs)


@pytest.mark.parametrize("stored", [
    _saved_proposal() + " ",
    _saved_proposal(point={"lat": 54.251, "lng": 56.251, "clear": False}),
    _saved_proposal(point={"lat": PIN[0], "lng": PIN[1], "note": "Другая заметка", "clear": False}),
])
def test_recheck_compares_the_exact_saved_json(snapshot_inputs, stored):
    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)
    snapshot_inputs["booking"].meet_proposal = stored
    _assert_snapshot_refused(_recheck, snapshot, snapshot_inputs)


def test_recheck_compares_every_anchor_and_slot_by_value(snapshot_inputs):
    axis = snapshot_inputs["axis"]
    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)
    snapshot_inputs["axis"] = AddressAxis(
        tuple(replace(anchor) for anchor in axis.anchors), tuple(replace(slot) for slot in axis.slots),
    )
    assert _recheck(snapshot, snapshot_inputs) is None

    # This dropoff slot is not used by the current pickup proposal.
    snapshot_inputs["axis"] = replace(axis, slots=(axis.slots[0], replace(axis.slots[1], edge=("Альфа", B_IN_DISTRICT))))
    assert prepare_address_detour_snapshot(**snapshot_inputs).context == snapshot.context
    _assert_snapshot_refused(_recheck, snapshot, snapshot_inputs)

    snapshot_inputs["axis"] = replace(axis, anchors=(replace(axis.anchors[0], point=(54.1001, 56.1)), *axis.anchors[1:]))
    _assert_snapshot_refused(_recheck, snapshot, snapshot_inputs)


def _assert_snapshot_refused(operation, *args, **kwargs):
    with pytest.raises(DetourMeasurementUnavailable, match="^detour_route_unavailable$") as error:
        operation(*args, **kwargs)
    assert PROPOSAL_NOTE not in repr(error.value)
    assert str(PIN[0]) not in repr(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize("pin", [
    PIN,
    (54.24, 56.25), (54.26, 56.25), (54.25, 56.24), (54.25, 56.26),
    (54.24, 56.24), (54.24, 56.26), (54.26, 56.24), (54.26, 56.26),
])
def test_snapshot_accepts_center_edges_and_corners_of_its_area(snapshot_inputs, pin):
    snapshot_inputs["booking"].meet_proposal = _saved_proposal(
        point={"lat": pin[0], "lng": pin[1], "clear": False},
    )

    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)

    assert snapshot.pin == pin
    assert snapshot.context.area == SLOT_AREA
    assert snapshot.axis.slots[0].area == SLOT_AREA


@pytest.mark.parametrize("pin", [
    (nextafter(54.24, -inf), 56.25), (nextafter(54.26, inf), 56.25),
    (54.25, nextafter(56.24, -inf)), (54.25, nextafter(56.26, inf)),
])
def test_snapshot_rejects_nearest_point_outside_any_area_edge(snapshot_inputs, pin):
    snapshot_inputs["booking"].meet_proposal = _saved_proposal(
        point={"lat": pin[0], "lng": pin[1], "clear": False},
    )
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


def test_snapshot_rejects_pin_covered_only_by_a_neighboring_slot(snapshot_inputs):
    axis = snapshot_inputs["axis"]
    neighboring = AddressArea(latitude=(54.23, 54.24), longitude=(56.24, 56.26))
    other_pickup = AddressSlot("Гамма", "pickup", ("Битә", "Гамма"), neighboring)
    other_dropoff = replace(axis.slots[1], area=neighboring)
    snapshot_inputs["axis"] = replace(axis, slots=(axis.slots[0], other_dropoff, other_pickup))
    snapshot_inputs["booking"].meet_proposal = _saved_proposal(
        point={"lat": 54.235, "lng": 56.25, "clear": False},
    )
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


def test_snapshot_uses_the_same_area_when_ride_axis_is_reversed(snapshot_inputs):
    ride = snapshot_inputs["ride"]
    ride.from_city, ride.to_city = ride.to_city, ride.from_city
    ride.waypoints = "Гамма | Битә"

    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)

    assert (snapshot.context.before, snapshot.context.after) == ((D, C), (B, A))
    assert snapshot.context.area == SLOT_AREA


@pytest.mark.parametrize("area", [
    (),
    {},
    AddressArea(latitude=None, longitude=(56.24, 56.26)),
    AddressArea(latitude=[54.24, 54.26], longitude=(56.24, 56.26)),
    AddressArea(latitude=(54.24,), longitude=(56.24, 56.26)),
    AddressArea(latitude=(54.24, 54.26), longitude=(56.24, 56.25, 56.26)),
    AddressArea(latitude=(True, 54.26), longitude=(56.24, 56.26)),
    AddressArea(latitude=(54.24, 54.26), longitude=("56.24", 56.26)),
    AddressArea(latitude=(float("nan"), 54.26), longitude=(56.24, 56.26)),
    AddressArea(latitude=(54.24, 54.26), longitude=(56.24, inf)),
    AddressArea(latitude=(-91.0, 54.26), longitude=(56.24, 56.26)),
    AddressArea(latitude=(54.24, 54.26), longitude=(56.24, 181)),
    AddressArea(latitude=(54.24, 54.24), longitude=(56.24, 56.26)),
    AddressArea(latitude=(54.26, 54.24), longitude=(56.24, 56.26)),
    AddressArea(latitude=(54.24, 54.26), longitude=(56.26, 56.26)),
    AddressArea(latitude=(54.24, 54.26), longitude=(56.26, 56.24)),
])
def test_snapshot_rejects_malformed_or_empty_area(snapshot_inputs, area):
    axis = snapshot_inputs["axis"]
    snapshot_inputs["axis"] = replace(axis, slots=(replace(axis.slots[0], area=area), axis.slots[1]))
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


def test_math_resolver_allows_missing_area_but_snapshot_rejects_it(snapshot_inputs):
    ride, booking, axis = (snapshot_inputs[name] for name in ("ride", "booking", "axis"))
    snapshot_inputs["axis"] = replace(axis, slots=(replace(axis.slots[0], area=None), axis.slots[1]))

    context = resolve_address_slot(ride, booking, "pickup", snapshot_inputs["catalog"], snapshot_inputs["axis"])

    assert (context.before, context.after) == ((A, B), (C, D))
    assert context.area is None
    _assert_snapshot_refused(prepare_address_detour_snapshot, **snapshot_inputs)


@pytest.mark.parametrize("changed_slot", [0, 1])
def test_recheck_rejects_area_boundary_change_even_when_pin_is_still_inside(snapshot_inputs, changed_slot):
    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)
    axis = snapshot_inputs["axis"]
    slots = list(axis.slots)
    slots[changed_slot] = replace(slots[changed_slot], area=replace(SLOT_AREA, latitude=(54.23, 54.26)))
    snapshot_inputs["axis"] = replace(axis, slots=tuple(slots))

    current = prepare_address_detour_snapshot(**snapshot_inputs)
    assert current.pin == snapshot.pin
    assert (current.context.area == snapshot.context.area) is (changed_slot == 1)
    _assert_snapshot_refused(_recheck, snapshot, snapshot_inputs)


def test_area_bounds_are_hidden_in_representations_and_refusal(snapshot_inputs):
    snapshot = prepare_address_detour_snapshot(**snapshot_inputs)
    snapshot_inputs["booking"].meet_proposal = _saved_proposal(
        point={"lat": 54.23, "lng": 56.25, "clear": False},
    )

    with pytest.raises(DetourMeasurementUnavailable) as error:
        prepare_address_detour_snapshot(**snapshot_inputs)

    protected = (snapshot.context, snapshot.axis, snapshot.axis.slots[0], snapshot.context.area, snapshot, error.value)
    assert all(str(value) not in repr(item) for item in protected for value in (54.24, 54.26, 56.24, 56.26))

VISIT_ORDER = SharedAddressVisitOrder((B_IN_DISTRICT, "Гамма"), "east", (13, 11, 12), (12, 13, 11))


def _ordered_axis(axis, *orders):
    slots = (
        replace(axis.slots[0], shared_branches=(SharedAddressBranch("east", (11, 12)),)),
        replace(axis.slots[1], shared_branches=(SharedAddressBranch("east", (13,)),)),
    )
    return replace(axis, slots=slots, shared_visit_orders=orders)


def _current_passage(ride, booking, kind, catalog, axis, landmark_id):
    landmark = PickupPoint(id=landmark_id, city="Битә", lat=PIN[0], lng=PIN[1], is_seed=True)
    proof = current_shared_branch_passage(ride, booking, kind, catalog=catalog, axis=axis, landmark=landmark)
    assert proof is not None
    return proof["branch_id"], proof["route_fingerprint"], proof["passage"]


@pytest.mark.parametrize("reverse", [False, True])
def test_shared_visit_order_uses_explicit_direction_and_merged_edge_roster(catalog, axis, reverse):
    if reverse:
        ride = _ride(from_city="Дельта", waypoints="Гамма | Битә", to_city="Альфа")
        booking = _booking(pickup_stop="", dropoff_stop="Битә", alight_landmark_id=13,
                           alight_lat=PIN[0], alight_lng=PIN[1])
        kind, landmark_id, expected = "dropoff", 13, VISIT_ORDER.reverse
    else:
        ride = _ride()
        booking = _booking(meet_landmark_id=11, meet_lat=PIN[0], meet_lng=PIN[1])
        kind, landmark_id, expected = "pickup", 11, VISIT_ORDER.forward
    legacy = _ordered_axis(axis)
    configured = _ordered_axis(axis, VISIT_ORDER)
    passage = _current_passage(ride, booking, kind, catalog, configured, landmark_id)

    assert passage == _current_passage(ride, booking, kind, catalog, legacy, landmark_id)
    assert resolve_shared_visit_order(ride, catalog, configured, passage) == expected
    initial = resolve_shared_visit_plan(ride, catalog, configured, passage)
    assert initial.minimum_travelers is None and initial.junction_candidate is None
    with_minimum = _ordered_axis(axis, replace(VISIT_ORDER, minimum_travelers=2))
    verified = resolve_shared_visit_plan(ride, catalog, with_minimum, passage)
    assert verified.landmark_ids == expected and verified.minimum_travelers == 2
    for stop, name, point in (("Битә (Первый)", "Бета", B), ("Ғамма", "Гамма", C)):
        with_junction = _ordered_axis(axis, replace(VISIT_ORDER, minimum_travelers=2, junction_stop=stop))
        verified_junction = resolve_shared_visit_plan(ride, catalog, with_junction, passage)
        assert verified_junction.landmark_ids == expected and verified_junction.minimum_travelers == 2
        candidate = verified_junction.junction_candidate
        assert (candidate.place, candidate.district, candidate.point) == (fold(name), fold("Первый"), point)
        assert str(point[0]) not in repr(verified_junction)
    with pytest.raises(DetourMeasurementUnavailable, match="^detour_route_unavailable$"):
        resolve_shared_visit_order(ride, catalog, legacy, passage)


@pytest.mark.parametrize("damage", [
    "other_branch", "other_edge", "edge_backwards", "omitted_landmark", "duplicate_landmark",
    "unknown_landmark", "ambiguous_edge_name", "matching_slot_ambiguous",
    "junction_elsewhere", "junction_other_district", "junction_ambiguous",
])
def test_shared_visit_order_rejects_untrusted_authority(catalog, axis, damage):
    ride = _ride()
    booking = _booking(meet_landmark_id=11, meet_lat=PIN[0], meet_lng=PIN[1])
    good = _ordered_axis(axis, VISIT_ORDER)
    passage = _current_passage(ride, booking, "pickup", catalog, good, 11)
    order = VISIT_ORDER
    if damage == "other_branch":
        order = replace(order, branch_id="west")
    elif damage == "other_edge":
        order = replace(order, edge=("Гамма", "Дельта"))
    elif damage == "edge_backwards":
        order = replace(order, edge=order.edge[::-1])
    elif damage == "omitted_landmark":
        order = replace(order, forward=(11, 12))
    elif damage == "duplicate_landmark":
        order = replace(order, reverse=(11, 12, 12, 13))
    elif damage == "unknown_landmark":
        order = replace(order, reverse=(11, 12, 17))
    elif damage == "junction_elsewhere":
        order = replace(order, junction_stop="Альфа")
    elif damage == "junction_other_district":
        order = replace(order, junction_stop="Бета (Второй)")
    elif damage == "junction_ambiguous":
        order = replace(order, junction_stop="Бета")
    elif damage == "ambiguous_edge_name":
        extra = replace(order, edge=("Битә", "Ғамма"))
        good = replace(good, shared_visit_orders=(order, extra))
    elif damage == "matching_slot_ambiguous":
        conflicted = replace(good.slots[1], shared_branches=(
            *good.slots[1].shared_branches, SharedAddressBranch("west", (11,)),
        ))
        good = replace(good, slots=(good.slots[0], conflicted))

    if damage not in ("ambiguous_edge_name", "matching_slot_ambiguous"):
        good = replace(good, shared_visit_orders=(order,))
    with pytest.raises(DetourMeasurementUnavailable, match="^detour_route_unavailable$"):
        resolve_shared_visit_order(ride, catalog, good, passage)


def test_shared_visit_order_requires_current_fingerprint_and_directed_passage(catalog, axis):
    ride = _ride()
    booking = _booking(meet_landmark_id=11, meet_lat=PIN[0], meet_lng=PIN[1])
    axis = _ordered_axis(axis, VISIT_ORDER)
    expected = _current_passage(ride, booking, "pickup", catalog, axis, 11)
    branch, fingerprint, passage = expected
    altered_anchor = replace(axis.anchors[0], point=(A[0] + 0.001, A[1]))
    changed = replace(axis, anchors=(altered_anchor, *axis.anchors[1:]))

    for candidate, invalid in (
        (changed, expected), (axis, (branch, fingerprint, passage + 1)), (axis, (branch, "0" * 64, passage)),
        (axis, (branch, fingerprint, True)),
    ):
        with pytest.raises(DetourMeasurementUnavailable, match="^detour_route_unavailable$"):
            resolve_shared_visit_order(ride, catalog, candidate, invalid)


def _axis_config(axis):
    return {
        "anchors": [{"place": anchor.place, "point": list(anchor.point)} for anchor in axis.anchors],
        "slots": [{
            "stop": slot.stop, "kind": slot.kind, "edge": list(slot.edge),
            "area": {"latitude": list(slot.area.latitude), "longitude": list(slot.area.longitude)},
            "shared_branches": [{"id": branch.branch_id, "landmark_ids": list(branch.landmark_ids)}
                                for branch in slot.shared_branches],
        } for slot in axis.slots],
    }


def _order_policy(raw):
    return read_address_measurement_policy(Settings(
        _env_file=None, rideshare_detour_address_measurement_enabled=True, rideshare_detour_agreement_enabled=True,
        rideshare_booking_policy_v52=True, rideshare_detour_osrm_enabled=True,
        rideshare_detour_osrm_url="http://127.0.0.1:5000", rideshare_detour_osrm_max_snap_meters=30,
        rideshare_detour_address_limit_seconds=2400,
        rideshare_detour_address_axes=json.dumps([raw], ensure_ascii=False),
    ))


@pytest.mark.parametrize("damage", ["old_config", "valid", "different_sets", "boolean", "missing", "duplicate", "bad_id"])
def test_shared_visit_order_configuration_is_optional_and_strict(axis, damage):
    raw = _axis_config(_ordered_axis(axis))
    order = {
        "edge": list(VISIT_ORDER.edge), "branch_id": VISIT_ORDER.branch_id,
        "forward_landmark_ids": list(VISIT_ORDER.forward), "reverse_landmark_ids": list(VISIT_ORDER.reverse),
    }
    if damage == "different_sets":
        order["reverse_landmark_ids"][-1] = 17
    elif damage == "boolean":
        order["reverse_landmark_ids"][-1] = True
    elif damage == "missing":
        del order["reverse_landmark_ids"]
    elif damage == "bad_id":
        order["branch_id"] = "East"
    if damage != "old_config":
        raw["shared_visit_orders"] = [order, order] if damage == "duplicate" else [order]
    if damage in ("old_config", "valid"):
        assert _order_policy(raw).axes[0].shared_visit_orders == ((VISIT_ORDER,) if damage == "valid" else ())
    else:
        with pytest.raises(DetourMeasurementUnavailable):
            _order_policy(raw)


@pytest.mark.parametrize("minimum", [True, "2", 2.5, 0, -2, 2_147_483_648])
def test_shared_visit_order_rejects_invalid_minimum(axis, minimum):
    raw = _axis_config(_ordered_axis(axis))
    raw["shared_visit_orders"] = [{
        "edge": list(VISIT_ORDER.edge), "branch_id": VISIT_ORDER.branch_id,
        "forward_landmark_ids": list(VISIT_ORDER.forward), "reverse_landmark_ids": list(VISIT_ORDER.reverse),
        "minimum_travelers": minimum,
    }]
    with pytest.raises(DetourMeasurementUnavailable):
        _order_policy(raw)


@pytest.mark.parametrize("minimum", [None, 2])
def test_shared_visit_order_accepts_serialized_minimum(axis, minimum):
    raw = _axis_config(_ordered_axis(axis))
    raw["shared_visit_orders"] = [{
        "edge": list(VISIT_ORDER.edge), "branch_id": VISIT_ORDER.branch_id,
        "forward_landmark_ids": list(VISIT_ORDER.forward), "reverse_landmark_ids": list(VISIT_ORDER.reverse),
        "minimum_travelers": minimum,
    }]
    order, = _order_policy(raw).axes[0].shared_visit_orders
    assert order == replace(VISIT_ORDER, minimum_travelers=minimum)


@pytest.mark.parametrize("junction", [False, 12, [], {}, "", "  ", None, "Ғамма"])
def test_junction_setting_is_optional_and_must_be_a_name(axis, junction):
    raw = _axis_config(_ordered_axis(axis))
    raw["shared_visit_orders"] = [{
        "edge": list(VISIT_ORDER.edge), "branch_id": VISIT_ORDER.branch_id,
        "forward_landmark_ids": list(VISIT_ORDER.forward),
        "reverse_landmark_ids": list(VISIT_ORDER.reverse),
        "junction_stop": junction,
    }]
    if junction is not None and junction != "Ғамма":
        with pytest.raises(DetourMeasurementUnavailable):
            _order_policy(raw)
    else:
        order, = _order_policy(raw).axes[0].shared_visit_orders
        assert order == replace(VISIT_ORDER, junction_stop=junction)
