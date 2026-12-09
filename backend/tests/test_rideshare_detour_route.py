from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from app.config import Settings
from app.geo import SettlementRow, fold
from app.models import Booking, Ride
from app.rideshare_detour_osrm import DetourMeasurementUnavailable, configured_osrm_router
from app.rideshare_detour_route import AddressAxis, AddressSlot, RoadAnchor, resolve_address_slot


A = (54.1, 56.1)
B = (54.2, 56.2)
C = (54.3, 56.3)
D = (54.4, 56.4)
PIN = (54.25, 56.25)
B_IN_DISTRICT = "Бета (Первый)"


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
    namesakes = {}
    with_district = {}
    for row in rows:
        for name in {row.key_ru, row.key_ba}:
            namesakes.setdefault(name, []).append(row)
            with_district[(name, fold(row.district))] = row
    return {"namesakes": namesakes, "with_district": with_district}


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
            AddressSlot(B_IN_DISTRICT, "pickup", (B_IN_DISTRICT, "Гамма")),
            AddressSlot(B_IN_DISTRICT, "dropoff", (B_IN_DISTRICT, "Гамма")),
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
    assert {name for name in vars(context)} == {"before", "after"}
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
