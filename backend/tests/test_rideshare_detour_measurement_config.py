import json
from dataclasses import FrozenInstanceError

import pytest

from app.config import Settings
from app.rideshare_detour_measurement import read_address_measurement_policy
from app.rideshare_detour_osrm import DetourMeasurementUnavailable
from app.rideshare_detour_route import AddressArea, AddressAxis, AddressSlot, RoadAnchor, SharedAddressBranch


ORIGIN = "http://127.0.0.1:54861"


@pytest.fixture
def axes():
    return [{
        "anchors": [
            {"place": "Альфа", "point": [54.101, 56.104]},
            {"place": "Бета", "point": [54.201, 56.204]},
            {"place": "Гамма", "point": [54.301, 56.304]},
        ],
        "slots": [{
            "stop": "Бета",
            "kind": "pickup",
            "edge": ["Бета", "Гамма"],
            "area": {"latitude": [54.199, 54.210], "longitude": [56.200, 56.211]},
        }],
    }]


def _config(axes, **overrides):
    return Settings(_env_file=None, **({
        "rideshare_detour_address_measurement_enabled": True,
        "rideshare_detour_agreement_enabled": True,
        "rideshare_booking_policy_v52": True,
        "rideshare_detour_osrm_enabled": True,
        "rideshare_detour_osrm_url": ORIGIN,
        "rideshare_detour_osrm_max_snap_meters": 30,
        "rideshare_detour_address_limit_seconds": 1800,
        "rideshare_detour_address_axes": json.dumps(axes, ensure_ascii=False),
    } | overrides))


def _assert_unavailable(config):
    with pytest.raises(DetourMeasurementUnavailable, match="^detour_route_unavailable$") as error:
        read_address_measurement_policy(config)
    assert error.value.__cause__ is None
    assert "54.101" not in repr(error.value)


@pytest.mark.parametrize("limit", [1800, 2400])
def test_valid_policy_is_immutable_and_hides_the_configuration(axes, limit):
    config = _config(axes, rideshare_detour_address_limit_seconds=limit)
    policy = read_address_measurement_policy(config)

    assert policy.axes == (AddressAxis(
        (RoadAnchor("Альфа", (54.101, 56.104)), RoadAnchor("Бета", (54.201, 56.204)),
         RoadAnchor("Гамма", (54.301, 56.304))),
        (AddressSlot("Бета", "pickup", ("Бета", "Гамма"), AddressArea((54.199, 54.210), (56.200, 56.211))),),
    ),)
    assert policy.max_extra_seconds == limit
    assert policy.osrm_url == ORIGIN
    assert policy.osrm_max_snap_meters == 30
    assert read_address_measurement_policy(config) == policy
    with pytest.raises(FrozenInstanceError):
        policy.max_extra_seconds = 2000
    for private in ("54.101", "Бета", ORIGIN):
        assert private not in repr(policy)
    assert "54.101" not in repr(config)


def test_plain_environment_values_work_without_mutating_global_settings(axes, monkeypatch):
    monkeypatch.setenv("RIDESHARE_DETOUR_ADDRESS_LIMIT_SECONDS", "2200")
    monkeypatch.setenv("RIDESHARE_DETOUR_ADDRESS_AXES", json.dumps(axes, ensure_ascii=False))
    config = Settings(
        _env_file=None,
        rideshare_detour_address_measurement_enabled=True, rideshare_detour_agreement_enabled=True,
        rideshare_booking_policy_v52=True, rideshare_detour_osrm_enabled=True,
        rideshare_detour_osrm_url=ORIGIN, rideshare_detour_osrm_max_snap_meters=30,
    )

    assert read_address_measurement_policy(config).max_extra_seconds == 2200


def test_shared_branch_configuration_preserves_explicit_membership(axes):
    axes[0]["slots"][0]["shared_branches"] = [
        {"id": "west", "landmark_ids": [21]},
        {"id": "east", "landmark_ids": [12, 11]},
    ]

    slot = read_address_measurement_policy(_config(axes)).axes[0].slots[0]

    assert slot.shared_branches == (SharedAddressBranch("east", (11, 12)), SharedAddressBranch("west", (21,)))


@pytest.mark.parametrize("branches", [
    None, {}, [{"id": "west", "landmark_ids": [True]}], [{"id": "west", "landmark_ids": [1, 1]}],
    [{"id": "west", "landmark_ids": [2_147_483_648]}], [{"id": "west", "landmark_ids": []}],
    [{"id": "same", "landmark_ids": [1]}, {"id": "same", "landmark_ids": [2]}],
    [{"id": "1.24,6.35", "landmark_ids": [1]}], [{"id": "west", "landmark_ids": ["1"]}],
])
def test_shared_branch_configuration_refuses_malformed_records(axes, branches):
    axes[0]["slots"][0]["shared_branches"] = branches

    _assert_unavailable(_config(axes))


def test_default_configuration_is_closed():
    config = Settings(_env_file=None)

    assert config.rideshare_detour_address_measurement_enabled is False
    assert config.rideshare_detour_address_axes == ""
    assert config.rideshare_detour_address_limit_seconds is None
    _assert_unavailable(config)


@pytest.mark.parametrize("flag", [
    "rideshare_detour_address_measurement_enabled", "rideshare_detour_agreement_enabled",
    "rideshare_booking_policy_v52", "rideshare_detour_osrm_enabled",
])
def test_every_required_flag_must_be_enabled(axes, flag):
    _assert_unavailable(_config(axes, **{flag: False}))


@pytest.mark.parametrize("limit", [None, 1799, 2401, "NaN", "1800.0", " 1800", "١٨٠٠", True, 1800.0])
def test_limit_must_be_a_whole_number_in_the_approved_range(axes, limit):
    config = _config(axes).model_copy(update={"rideshare_detour_address_limit_seconds": limit})

    _assert_unavailable(config)


@pytest.mark.parametrize("bad_url", [
    "", "https://router.project-osrm.org", "http://169.254.169.254",
    "http://localhost:5000", "http://127.0.0.1:5000/route", "http://user:pass@127.0.0.1",
])
def test_policy_uses_the_existing_private_origin_validation(axes, bad_url):
    _assert_unavailable(_config(axes, rideshare_detour_osrm_url=bad_url))


@pytest.mark.parametrize("snap_meters", [None, 0, -1, True, "30"])
def test_policy_refuses_bad_snap_limit(axes, snap_meters):
    config = _config(axes).model_copy(update={"rideshare_detour_osrm_max_snap_meters": snap_meters})

    _assert_unavailable(config)


@pytest.mark.parametrize("raw", ["", "not-json-54.101", "null", "[]", "{}", "[null]", "[1]", "[NaN]", "42"])
def test_malformed_raw_axes_fail_closed(axes, raw):
    _assert_unavailable(_config(axes, rideshare_detour_address_axes=raw))


@pytest.mark.parametrize(("field", "value"), [
    ("anchors", []), ("anchors", None), ("anchors", {}), ("slots", []), ("slots", None),
    ("unknown", 1),
])
def test_axis_requires_an_ordered_nonempty_shape(axes, field, value):
    axes[0][field] = value
    _assert_unavailable(_config(axes))


@pytest.mark.parametrize("anchor", [
    {"place": " ", "point": [54.101, 56.104]},
    {"place": 1, "point": [54.101, 56.104]},
    {"place": "Альфа", "point": [54.101]},
    {"place": "Альфа", "point": [54.101, 56.104, 1]},
    {"place": "Альфа", "point": [True, 56.104]},
    {"place": "Альфа", "point": ["54.101", 56.104]},
    {"place": "Альфа", "point": [float("inf"), 56.104]},
    {"place": "Альфа", "point": [91, 56.104]},
    {"place": "Альфа", "point": [54.101, 181]},
    {"place": "Альфа", "point": [54.101, 56.104], "note": "лишнее"},
])
def test_anchor_shape_and_numeric_coordinates_are_strict(axes, anchor):
    axes[0]["anchors"][0] = anchor
    _assert_unavailable(_config(axes))


@pytest.mark.parametrize(("field", "value"), [
    ("stop", None), ("stop", ""), ("kind", "other"), ("edge", ["Бета"]), ("edge", ["Бета", 1]),
    ("area", None), ("area", {"latitude": [54.2, 54.2], "longitude": [56.2, 56.3]}),
    ("area", {"latitude": [54.1, 54.2], "longitude": [False, 56.3]}),
    ("area", {"latitude": [54.1, 54.2], "longitude": [56.3, 56.2]}),
    ("area", {"latitude": [54.1, 54.2], "longitude": [56.2, 56.3], "unknown": 1}),
])
def test_slot_requires_strict_shape_and_a_valid_area(axes, field, value):
    axes[0]["slots"][0][field] = value
    _assert_unavailable(_config(axes))


@pytest.mark.parametrize(("unique_fragment", "repeated_fragment"), [
    ('"anchors": [', '"anchors": [], "anchors": ['),
    ('"point": [54.101', '"point": [], "point": [54.101'),
    ('"kind": "pickup"', '"kind": "dropoff", "kind": "pickup"'),
    ('"latitude": [54.199', '"latitude": [], "latitude": [54.199'),
])
def test_duplicate_json_keys_at_any_depth_are_rejected(axes, unique_fragment, repeated_fragment):
    raw = json.dumps(axes, ensure_ascii=False).replace(unique_fragment, repeated_fragment, 1)

    assert repeated_fragment in raw
    _assert_unavailable(_config(axes, rideshare_detour_address_axes=raw))
