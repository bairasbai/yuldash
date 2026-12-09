import logging
from decimal import Decimal

import httpx
import pytest

from app.config import Settings
from app.rideshare_detour_osrm import (
    DetourMeasurementUnavailable,
    configured_osrm_router,
)


ORIGIN = "http://127.0.0.1:5000"
START = (50.1, 51.1)
STOP = (50.2, 51.2)
PIN = (50.3, 51.3)
END = (50.4, 51.4)


def _settings(**overrides):
    return Settings(_env_file=None, **({
        "rideshare_detour_osrm_enabled": True,
        "rideshare_detour_osrm_url": ORIGIN,
        "rideshare_detour_osrm_max_snap_meters": 30,
    } | overrides))


def _step(points, distance=1, duration=1):
    return {
        "distance": distance,
        "duration": duration,
        "geometry": {"type": "LineString", "coordinates": [[lng, lat] for lat, lng in points]},
    }


def _reply(points, meters, seconds, *, version="synthetic-graph"):
    legs = [
        {"distance": length, "duration": duration, "steps": [_step((start, end), length, duration)]}
        for start, end, length, duration in zip(points[:-1], points[1:], meters, seconds, strict=True)
    ]
    return {
        "code": "Ok",
        "data_version": version,
        "routes": [{"distance": sum(meters), "duration": sum(seconds), "legs": legs}],
        "waypoints": [{"location": [lng, lat], "distance": 0} for lat, lng in points],
    }


def _router(*replies):
    requests = []
    responses = iter(replies)

    def send(request):
        requests.append(request)
        response = next(responses)
        if isinstance(response, httpx.RequestError):
            raise response
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    return configured_osrm_router(_settings(), transport=httpx.MockTransport(send)), requests


@pytest.mark.parametrize(("distance", "on_route"), [
    (999.999, True),
    (1000, True),
    (1000.001, False),
])
def test_address_threshold_uses_only_the_extra_distance(distance, on_route):
    router, wire = _router(
        _reply((START, STOP, END), (900, 100), (40, 25)),
        _reply((START, STOP, PIN, END), (900, 100, distance), (40, 25, 50)),
    )
    result = router.measure_address((START, STOP), PIN, (END,))

    assert result.extra_meters == Decimal(str(distance))
    assert result.extra_seconds == 50
    assert result.on_route is on_route
    assert [request.url.path for request in wire] == [
        "/route/v1/driving/51.1,50.1;51.2,50.2;51.4,50.4",
        "/route/v1/driving/51.1,50.1;51.2,50.2;51.3,50.3;51.4,50.4",
    ]
    for request in wire:
        assert request.url.params["continue_straight"] == "true"
        assert request.url.params["radiuses"].split(";") == ["30"] * (request.url.path.count(";") + 1)
        assert request.url.params["overview"] == "false"
        assert request.url.params["steps"] == "true"
        assert request.url.params["geometries"] == "geojson"


def test_explicit_reverse_order_is_preserved_with_both_sides_of_pin():
    router, wire = _router(
        _reply((END, STOP, START), (10, 20), (2, 3)),
        _reply((END, PIN, STOP, START), (6, 8, 20), (1, 2, 3)),
    )

    measured = router.measure_address((END,), PIN, (STOP, START))
    assert measured.extra_meters == 4
    assert measured.extra_seconds == 1
    assert wire[1].url.path.endswith("51.4,50.4;51.3,50.3;51.2,50.2;51.1,50.1")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("leg_index", [0, -1])
@pytest.mark.parametrize("change", ["geometry", "distance", "duration"])
def test_address_rejects_a_changed_common_leg(reverse, leg_index, change, caplog):
    points = (START, STOP, END, (50.5, 51.5))
    if reverse:
        points = points[::-1]
    baseline = _reply(points, (100, 400, 200), (10, 40, 20))
    via = _reply((*points[:2], PIN, *points[2:]), (100, 300, 400, 200), (10, 30, 40, 20))
    route = via["routes"][0]
    leg = route["legs"][leg_index]
    if change == "geometry":
        leg["steps"][0]["geometry"]["coordinates"].insert(1, [51.12345, 50.12345])
    else:
        leg[change] += 1
        route[change] += 1
        leg["steps"][0][change] += 1
    router, _ = _router(baseline, via)

    with caplog.at_level(logging.INFO, logger="httpx"):
        with pytest.raises(DetourMeasurementUnavailable, match="^osrm_common_legs_changed$"):
            router.measure_address(points[:2], PIN, points[2:])
    assert "51.3,50.3" not in caplog.text
    assert "51.12345" not in caplog.text


@pytest.mark.parametrize("arrival_repeats", [1, 2])
def test_address_compares_geometry_independently_of_step_boundaries(arrival_repeats):
    middle = (50.15, 51.15)
    baseline = _reply((START, STOP, END), (100, 200), (10, 20))
    baseline["routes"][0]["legs"][0]["steps"] = [_step((START, middle, STOP), 100, 10)]
    via = _reply((START, STOP, PIN, END), (100, 150, 250), (10, 15, 25))
    via["routes"][0]["legs"][0]["steps"] = [
        _step((START, middle), 40, 4),
        _step((middle, STOP), 60, 6),
        _step((STOP,) * arrival_repeats, 0, 0),
    ]
    router, _ = _router(baseline, via)

    measured = router.measure_address((START, STOP), PIN, (END,))

    assert measured.extra_meters == 200
    assert measured.extra_seconds == 20


@pytest.mark.parametrize("damage", [
    "missing_steps", "empty_steps", "wrong_geometry", "no_coordinates", "invalid_pair",
    "nonnumeric", "out_of_range", "wrong_anchor", "discontinuous", "nonfinal_single_point",
    "nonzero_arrival", "moving_zero_arrival",
])
def test_address_rejects_invalid_step_geometry(damage):
    baseline = _reply((START, STOP, END), (100, 200), (10, 20))
    via = _reply((START, STOP, PIN, END), (100, 150, 250), (10, 15, 25))
    leg = via["routes"][0]["legs"][0]
    geometry = leg["steps"][0]["geometry"]
    if damage == "missing_steps":
        del leg["steps"]
    elif damage == "empty_steps":
        leg["steps"] = []
    elif damage == "wrong_geometry":
        geometry["type"] = "MultiLineString"
    elif damage == "no_coordinates":
        geometry["coordinates"] = []
    elif damage == "invalid_pair":
        geometry["coordinates"][0].append(1)
    elif damage == "nonnumeric":
        geometry["coordinates"][0][0] = "NaN"
    elif damage == "out_of_range":
        geometry["coordinates"][0][1] = 91
    elif damage == "wrong_anchor":
        geometry["coordinates"][0][0] = 51.1001
    elif damage == "discontinuous":
        leg["steps"] = [_step((START, (50.15, 51.15))), _step(((50.16, 51.16), STOP))]
    elif damage == "nonfinal_single_point":
        leg["steps"].insert(0, _step((START,), 0, 0))
    elif damage == "nonzero_arrival":
        leg["steps"].append(_step((STOP, STOP), 1, 0))
    else:
        leg["steps"].append(_step((STOP, (50.21, 51.21), STOP), 0, 0))
    router, _ = _router(baseline, via)

    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_invalid_response$"):
        router.measure_address((START, STOP), PIN, (END,))


def test_address_can_compare_routes_without_common_legs():
    router, _ = _router(
        _reply((START, END), (100,), (50,)),
        _reply((START, PIN, END), (60, 65), (24, 30)),
    )

    measured = router.measure_address((START,), PIN, (END,))

    assert measured.extra_meters == 25
    assert measured.extra_seconds == 4


def test_branch_uses_both_directional_road_legs():
    payload = _reply((STOP, PIN, STOP), (610, 410), (57, 39))
    for leg in payload["routes"][0]["legs"]:
        del leg["steps"]
    router, wire = _router(payload)

    result = router.measure_branch(STOP, PIN)

    assert result.extra_meters == 610 + 410
    assert result.extra_seconds == 57 + 39
    assert not result.on_route
    [request] = wire
    assert request.url.path.endswith("51.2,50.2;51.3,50.3;51.2,50.2")
    assert request.url.params["continue_straight"] == "false"
    assert request.url.params["steps"] == "false"
    assert "geometries" not in request.url.params


def test_leg_sum_allows_only_float_representation_error():
    payload = _reply((STOP, PIN, STOP), (100.1, 200.3), (40.2, 50.1))
    payload["routes"][0]["distance"] = 300.4
    payload["routes"][0]["duration"] = 90.3
    router, _ = _router(payload)

    result = router.measure_branch(STOP, PIN)

    assert (result.extra_meters, result.extra_seconds) == (Decimal("300.4"), Decimal("90.3"))


@pytest.mark.parametrize(("distance", "seconds"), [(99, 50), (100, 49)])
def test_incomparable_route_does_not_report_a_free_detour(distance, seconds):
    router, _ = _router(
        _reply((START, END), (100,), (50,)),
        _reply((START, PIN, END), (1, distance - 1), (1, seconds - 1)),
    )
    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_routes_not_comparable$"):
        router.measure_address((START,), PIN, (END,))


@pytest.mark.parametrize("changed", ["version", "snap"])
def test_address_requires_same_graph_version_and_anchors(changed):
    first = (50.1001, 51.1001) if changed == "snap" else START
    version = "new-graph" if changed == "version" else "synthetic-graph"
    via = _reply((first, PIN, END), (51, 51), (26, 26), version=version)
    router, _ = _router(_reply((START, END), (100,), (50,)), via)

    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_anchors_changed$"):
        router.measure_address((START,), PIN, (END,))


@pytest.mark.parametrize("missing_version", [None, "", " "])
def test_address_rejects_unversioned_graph_even_if_the_anchors_match(missing_version):
    router, _ = _router(
        _reply((START, END), (100,), (50,), version=missing_version),
        _reply((START, PIN, END), (51, 51), (26, 26), version=missing_version),
    )

    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_anchors_changed$"):
        router.measure_address((START,), PIN, (END,))


@pytest.mark.parametrize("changed_index", [0, 1, 2])
def test_snap_radius_must_hold_even_for_trusted_anchors(changed_index):
    payload = _reply((STOP, PIN, STOP), (610, 410), (57, 39))
    payload["waypoints"][changed_index]["distance"] = 30.001
    router, _ = _router(payload)

    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_snap_out_of_range$"):
        router.measure_branch(STOP, PIN)


@pytest.mark.parametrize("options", [
    {"rideshare_detour_osrm_enabled": False},
    {"rideshare_detour_osrm_url": ""},
    {"rideshare_detour_osrm_max_snap_meters": None},
    {"rideshare_detour_osrm_url": "https://router.project-osrm.org"},
    {"rideshare_detour_osrm_url": "http://localhost:5000"},
    {"rideshare_detour_osrm_url": "http://169.254.169.254"},
    {"rideshare_detour_osrm_url": "http://127.0.0.1:65536"},
    {"rideshare_detour_osrm_url": "http://127.0.0.1/other"},
    {"rideshare_detour_osrm_url": "http://127.0.0.1?target=public"},
    {"rideshare_detour_osrm_url": "http://guest:password@127.0.0.1"},
    {"rideshare_detour_osrm_url": "http://[::ffff:127.0.0.1]:5000"},
])
def test_disabled_or_misconfigured_adapter_refuses_network(options):
    def unexpected(request):
        pytest.fail("OSRM network call with an unavailable adapter")

    assert configured_osrm_router(_settings(**options), transport=httpx.MockTransport(unexpected)) is None


def test_invalid_pin_and_missing_anchors_never_reach_osrm():
    router, wire = _router()
    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_invalid_points$"):
        router.measure_branch(STOP, (float("nan"), 10))
    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_missing_anchors$"):
        router.measure_address((), PIN, (END,))
    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_invalid_points$"):
        router.measure_address((START,), (0, float("inf")), (END,))
    assert wire == []


@pytest.mark.parametrize(("response", "reason"), [
    (httpx.ReadTimeout("URL should stay private"), "osrm_http_unavailable"),
    (httpx.Response(302, headers={"location": "https://outside.example/"}), "osrm_http_unavailable"),
    (httpx.Response(503), "osrm_http_unavailable"),
    (httpx.Response(400, json={"code": "NoSegment"}), "osrm_no_route"),
    (httpx.Response(200, json={"code": "NoRoute"}), "osrm_no_route"),
    (httpx.Response(200, text="bad JSON"), "osrm_invalid_response"),
])
def test_provider_failure_has_safe_reason_and_never_retries(response, reason, caplog):
    router, wire = _router(response)
    with caplog.at_level(logging.INFO, logger="httpx"):
        with pytest.raises(DetourMeasurementUnavailable, match=f"^{reason}$"):
            router.measure_branch(STOP, PIN)

    assert len(wire) == 1
    assert "51.3,50.3" not in caplog.text
    assert "outside.example" not in caplog.text


@pytest.mark.parametrize("distance", [True, "1020", 0, -1, 1000, None])
def test_ambiguous_or_inconsistent_provider_distance_is_rejected(distance):
    body = _reply((STOP, PIN, STOP), (610, 410), (57, 39))
    body["routes"][0]["distance"] = distance
    router, _ = _router(body)

    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_invalid_response$"):
        router.measure_branch(STOP, PIN)


@pytest.mark.parametrize("exceptional_number", ["NaN", "Infinity", "-Infinity"])
def test_python_json_special_numbers_are_rejected(exceptional_number):
    body = (
        '{"code":"Ok","routes":[{"legs":[{"distance":600,"duration":50},'
        '{"distance":420,"duration":40}],"distance":'
        + exceptional_number
        + ',"duration":90}],"waypoints":[{"location":[51.2,50.2],"distance":0},'
        '{"location":[51.3,50.3],"distance":0},{"location":[51.2,50.2],"distance":0}]}'
    )
    router, _ = _router(httpx.Response(200, text=body))

    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_invalid_response$"):
        router.measure_branch(STOP, PIN)


@pytest.mark.parametrize("shape", ["legs", "routes", "waypoints", "location", "missing"])
def test_provider_response_must_match_the_ordered_request_shape(shape):
    body = _reply((STOP, PIN, STOP), (610, 410), (57, 39))
    if shape == "legs":
        body["routes"][0]["legs"].pop()
    elif shape == "routes":
        body["routes"].append(body["routes"][0])
    elif shape == "location":
        body["waypoints"][0]["location"] = [1000, 1000]
    elif shape == "missing":
        del body["routes"][0]["duration"]
    else:
        body["waypoints"].pop()
    router, _ = _router(body)

    with pytest.raises(DetourMeasurementUnavailable, match="^osrm_invalid_response$"):
        router.measure_branch(STOP, PIN)

EXTRA_PIN = (50.33, 51.33)
AFTER = (50.5, 51.5)


def _shared_replies(*, pins=(PIN, EXTRA_PIN), reverse=False, extra_seconds=30, version="synthetic-graph"):
    anchors = (START, STOP, END, AFTER)
    if reverse:
        anchors = anchors[::-1]
    baseline = _reply(anchors, (200, 1000, 300), (20, 50, 30), version=version)
    via = _reply((*anchors[:2], *pins, *anchors[2:]),
                 (200, 600.1, 350.2, 1400.3, 300), (20, 10, 20, 20 + extra_seconds, 30), version=version)
    return anchors[:2], anchors[2:], baseline, via


@pytest.mark.parametrize("reverse", [False, True])
def test_shared_address_measures_exactly_one_path_in_the_supplied_order(reverse):
    pins = (EXTRA_PIN, PIN) if reverse else (PIN, EXTRA_PIN)
    before, after, baseline, via = _shared_replies(pins=pins, reverse=reverse)
    router, requests = _router(baseline, via)

    proof = router.measure_shared_address(before, pins, after, max_extra_seconds=30)

    assert proof.measurement.extra_meters == Decimal("1350.6")
    assert proof.measurement.extra_seconds == 30
    assert not proof.measurement.on_route
    assert (proof.baseline_meters, proof.baseline_seconds) == (1500, 100)
    assert (proof.shared_meters, proof.shared_seconds) == (Decimal("2850.6"), 130)
    assert proof.data_version == "synthetic-graph"
    assert proof.routing_profile == "driving"
    assert len(proof.route_fingerprint) == 64
    assert "51.33" not in repr(proof)
    assert len(requests) == 2
    for request, points in zip(requests, ((*before, *after), (*before, *pins, *after)), strict=True):
        assert request.url.path == "/route/v1/driving/" + ";".join(f"{lng},{lat}" for lat, lng in points)


def test_shared_evidence_fingerprint_tracks_graph_order_and_actual_replacement_geometry():
    def measured(*, pins=(PIN, EXTRA_PIN), version="synthetic-graph", adjusted=False):
        before, after, baseline, via = _shared_replies(pins=pins, version=version)
        if adjusted:
            via["routes"][0]["legs"][2]["steps"][0]["geometry"]["coordinates"].insert(1, [51.312, 50.312])
        router, _ = _router(baseline, via)
        return router.measure_shared_address(before, pins, after, max_extra_seconds=60)

    first = measured()
    assert measured() == first
    variants = [measured(pins=(EXTRA_PIN, PIN)), measured(version="new-graph"), measured(adjusted=True)]
    assert all(proof.measurement == first.measurement for proof in variants)
    assert len({proof.route_fingerprint for proof in (first, *variants)}) == 4


@pytest.mark.parametrize("damage,reason", [
    ("version", "osrm_anchors_changed"),
    ("missing_graph", "osrm_anchors_changed"),
    ("different_snap", "osrm_anchors_changed"),
    ("same_pin_snap", "osrm_anchors_changed"),
    ("snap_on_anchor", "osrm_anchors_changed"),
    ("before_leg", "osrm_common_legs_changed"),
    ("after_leg", "osrm_common_legs_changed"),
    ("time_limit", "osrm_detour_limit"),
])
def test_shared_address_refuses_unproven_or_overlong_route(damage, reason, caplog):
    before, after, baseline, via = _shared_replies(extra_seconds=31 if damage == "time_limit" else 30)
    legs = via["routes"][0]["legs"]

    def change_snap(index, point):
        location = [point[1], point[0]]
        via["waypoints"][index]["location"] = location
        legs[index - 1]["steps"][0]["geometry"]["coordinates"][-1] = location
        legs[index]["steps"][0]["geometry"]["coordinates"][0] = location
        # Keep a valid road leg even when two pins collapse to the same snapped point.
        legs[index]["steps"][0]["geometry"]["coordinates"].insert(1, [51.32, 50.32])

    if damage == "version":
        via["data_version"] = "rotated"
    elif damage == "missing_graph":
        del via["data_version"]
        del baseline["data_version"]
    elif damage == "different_snap":
        change_snap(1, (50.20001, 51.20001))
    elif damage == "same_pin_snap":
        change_snap(2, EXTRA_PIN)
    elif damage == "snap_on_anchor":
        change_snap(2, END)
    elif damage in ("before_leg", "after_leg"):
        leg = legs[0 if damage == "before_leg" else -1]
        leg["steps"][0]["geometry"]["coordinates"].insert(1, [51.77, 50.77])

    router, _ = _router(baseline, via)
    with caplog.at_level(logging.INFO, logger="httpx"):
        with pytest.raises(DetourMeasurementUnavailable, match=f"^{reason}$"):
            router.measure_shared_address(before, (PIN, EXTRA_PIN), after, max_extra_seconds=30)
    assert "51.33,50.33" not in caplog.text and "51.77" not in caplog.text


@pytest.mark.parametrize(("pins", "limit", "reason"), [
    ((), 30, "osrm_invalid_points"),
    ((PIN, PIN), 30, "osrm_invalid_points"),
    ((PIN, STOP), 30, "osrm_invalid_points"),
    (((float("inf"), 51.33),), 30, "osrm_invalid_points"),
    ((PIN,), 0, "osrm_invalid_detour_limit"),
    ((PIN,), True, "osrm_invalid_detour_limit"),
])
def test_shared_address_refuses_invalid_input_before_routing(pins, limit, reason):
    router, requests = _router()
    with pytest.raises(DetourMeasurementUnavailable, match=f"^{reason}$"):
        router.measure_shared_address((START, STOP), pins, (END, AFTER), max_extra_seconds=limit)
    assert not requests
