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


def _reply(points, meters, seconds, *, version="synthetic-graph"):
    legs = [{"distance": length, "duration": duration}
            for length, duration in zip(meters, seconds, strict=True)]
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


def test_explicit_reverse_order_is_preserved_with_both_sides_of_pin():
    router, wire = _router(
        _reply((END, STOP, START), (10, 20), (2, 3)),
        _reply((END, PIN, STOP, START), (6, 8, 20), (1, 2, 3)),
    )

    measured = router.measure_address((END,), PIN, (STOP, START))
    assert measured.extra_meters == 4
    assert measured.extra_seconds == 1
    assert wire[1].url.path.endswith("51.4,50.4;51.3,50.3;51.2,50.2;51.1,50.1")


def test_branch_uses_both_directional_road_legs():
    router, wire = _router(_reply((STOP, PIN, STOP), (610, 410), (57, 39)))

    result = router.measure_branch(STOP, PIN)

    assert result.extra_meters == 610 + 410
    assert result.extra_seconds == 57 + 39
    assert not result.on_route
    [request] = wire
    assert request.url.path.endswith("51.2,50.2;51.3,50.3;51.2,50.2")
    assert request.url.params["continue_straight"] == "false"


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
    via = _reply((START, PIN, END), (51, 51), (26, 26))
    if changed == "version":
        via["data_version"] = "new-graph"
    else:
        via["waypoints"][0]["location"] = [51.1001, 50.1001]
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
