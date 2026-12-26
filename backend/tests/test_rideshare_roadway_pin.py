from dataclasses import replace
from decimal import Decimal, localcontext

import pytest

from app.rideshare_roadway_pin import (
    RideRoadwayAxis,
    RoadwayAnchor,
    RoadwayMeasurement,
    RoadwayPinError,
    RoadwayStop,
)


VERSION = "synthetic-forward-1"
BOTH = frozenset({"pickup", "dropoff"})
ANCHORS = (
    RoadwayAnchor("alpha", 200, 0),
    RoadwayAnchor("beta", 2300, 100),
    RoadwayAnchor("gamma", 4300, 300),
    RoadwayAnchor("omega", 6300, 650),
)


def stop(
    stop_id, mark_m, *, roles=BOTH, longitude=58.0, minutes=4,
):
    return RoadwayStop(
        stop_id, "Карман", "Туҡталыш", 52.0, longitude, mark_m, roles, minutes,
    )


STOPS = (
    stop("early", 1499, longitude=58.25),
    stop("half", 1500, roles=frozenset({"pickup"}), minutes=5),
    stop("same-km", 1660, longitude=58.25, minutes=7),
    stop("after-beta", 2301, longitude=58.5, minutes=12),
    stop("late", 5200, roles=frozenset({"dropoff"}), longitude=58.75, minutes=23),
)


def measurement(pickup_id, dropoff_id, extra_m="0"):
    return RoadwayMeasurement(pickup_id, dropoff_id, Decimal(extra_m))


def axis(*measurements):
    return RideRoadwayAxis(VERSION, ANCHORS, STOPS, measurements)


@pytest.mark.parametrize(
    ("pickup_id", "dropoff_id", "price_rub", "capacity_from", "capacity_to"),
    [
        ("early", "beta", 62, "alpha", "beta"),
        ("half", "beta", 14, "alpha", "beta"),
        ("alpha", "same-km", 86, "alpha", "beta"),
        ("half", "same-km", 0, "alpha", "beta"),
        ("half", "late", 337, "alpha", "omega"),
        ("gamma", "late", 123, "gamma", "omega"),
        ("beta", "after-beta", 0, "beta", "gamma"),
        ("after-beta", "gamma", 200, "beta", "gamma"),
    ],
)
def test_quote_uses_nearest_km_and_exact_named_anchors(
    pickup_id, dropoff_id, price_rub, capacity_from, capacity_to,
):
    route = axis(measurement(pickup_id, dropoff_id))
    quote = route.quote(pickup_id, dropoff_id, expected_version=VERSION)
    assert quote.price_rub == price_rub
    assert quote.surcharge_rub == 0
    assert (quote.capacity_from_anchor_id, quote.capacity_to_anchor_id) == (
        capacity_from, capacity_to,
    )


def test_rounding_up_does_not_price_into_the_next_named_section():
    route = RideRoadwayAxis(
        VERSION,
        (
            RoadwayAnchor("start", 0, 0),
            RoadwayAnchor("middle", 3700, 100),
            RoadwayAnchor("end", 5500, 250),
        ),
        (stop("before-middle", 3690),),
        (measurement("before-middle", "middle"),),
    )
    quote = route.quote("before-middle", "middle", expected_version=VERSION)
    assert quote.price_rub == 0
    assert (quote.capacity_from_anchor_id, quote.capacity_to_anchor_id) == ("start", "middle")
    assert quote.pickup.mark_m == 3690


def test_fractional_sections_are_summed_before_the_final_ruble_rounding():
    route = RideRoadwayAxis(
        VERSION,
        (
            RoadwayAnchor("start", 0, 0),
            RoadwayAnchor("middle", 1490, 1),
            RoadwayAnchor("end", 3000, 2),
        ),
        (stop("first", 1100), stop("second", 1900)),
        (measurement("first", "second"),),
    )
    # Rounded positions cross 490/1490 and 510/1510 of two one-ruble sections.
    assert route.quote("first", "second", expected_version=VERSION).price_rub == 1


def test_reverse_direction_uses_its_own_marks_roles_and_road_measurement():
    reverse_anchors = tuple(
        RoadwayAnchor(anchor.id, 6300 - anchor.mark_m, 650 - anchor.cumulative_rub)
        for anchor in reversed(ANCHORS)
    )
    route = RideRoadwayAxis(
        "synthetic-reverse-1",
        reverse_anchors,
        (
            replace(STOPS[-1], mark_m=1100, allowed_roles=frozenset({"pickup"})),
            replace(STOPS[1], mark_m=4800, allowed_roles=frozenset({"dropoff"})),
        ),
        (measurement("late", "half", "850"),),
    )
    quote = route.quote("late", "half", expected_version="synthetic-reverse-1")
    assert quote.price_rub == 423
    assert quote.extra_m == Decimal("850")
    assert (quote.capacity_from_anchor_id, quote.capacity_to_anchor_id) == ("omega", "alpha")
    assert (quote.pickup.mark_m, quote.dropoff.mark_m) == (1100, 4800)


@pytest.mark.parametrize("extra_m", ["0", "999.999", "1000"])
def test_verified_extra_distance_through_1000_m_has_no_surcharge(extra_m):
    route = axis(measurement("half", "late", extra_m))
    with localcontext() as context:
        context.prec = 3
        quote = route.quote("half", "late", expected_version=VERSION)

    assert quote.extra_m == Decimal(extra_m)
    assert quote.surcharge_rub == 0
    assert quote.price_rub == 337
    assert quote.axis_version == VERSION
    assert quote.pickup == STOPS[1]
    assert quote.dropoff == STOPS[-1]
    assert (quote.pickup.mark_m, quote.dropoff.mark_m) == (1500, 5200)
    assert (quote.pickup.minutes_from_departure, quote.dropoff.minutes_from_departure) == (5, 23)


def test_extra_distance_above_1000_m_cannot_be_rounded_into_eligibility():
    route = axis(measurement("half", "late", "1000.001"))
    with pytest.raises(RoadwayPinError, match="^extra_distance_limit$") as failure:
        route.quote("half", "late", expected_version=VERSION)
    assert failure.value.code == "extra_distance_limit"


@pytest.mark.parametrize(
    ("pickup_id", "dropoff_id", "version", "code"),
    [
        ("half", "late", "synthetic-forward-2", "axis_version_mismatch"),
        ("half", "late", "synthetic-reverse-1", "axis_version_mismatch"),
        ("unknown", "late", VERSION, "unknown_point"),
        ("half", "unknown", VERSION, "unknown_point"),
        ("same-km", "half", VERSION, "invalid_point_order"),
        ("same-km", "same-km", VERSION, "invalid_point_order"),
        ("late", "omega", VERSION, "invalid_point_role"),
        ("alpha", "half", VERSION, "invalid_point_role"),
        ("alpha", "omega", VERSION, "roadway_stop_required"),
        ("half", "late", VERSION, "measurement_missing"),
        ("alpha", "late", VERSION, "measurement_missing"),
    ],
)
def test_invalid_or_unmeasured_selection_is_rejected(pickup_id, dropoff_id, version, code):
    route = axis(measurement("half", "omega"), measurement("beta", "late"))
    with pytest.raises(RoadwayPinError, match=f"^{code}$"):
        route.quote(pickup_id, dropoff_id, expected_version=version)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"version": ""}, "invalid_axis_version"),
        ({"anchors": ()}, "invalid_anchors"),
        ({"anchors": ANCHORS[::-1]}, "invalid_anchor_order"),
        ({"anchors": (ANCHORS[0], replace(ANCHORS[1], mark_m=200))}, "invalid_anchor_order"),
        ({"anchors": (ANCHORS[0], replace(ANCHORS[1], mark_m=True))}, "invalid_anchor"),
        ({"anchors": (ANCHORS[1], replace(ANCHORS[2], cumulative_rub=99))}, "invalid_contribution"),
        ({"stops": (replace(STOPS[0], id="beta"),)}, "duplicate_point_id"),
        ({"stops": (STOPS[0], STOPS[0])}, "duplicate_point_id"),
        ({"stops": (STOPS[0], replace(STOPS[1], mark_m=1499))}, "ambiguous_mark"),
        ({"stops": (replace(STOPS[0], mark_m=2300),)}, "ambiguous_mark"),
        ({"stops": (replace(STOPS[0], mark_m=6301),)}, "stop_outside_axis"),
        ({"stops": (replace(STOPS[0], name_ba=""),)}, "invalid_stop"),
        ({"stops": (replace(STOPS[0], latitude=float("nan")),)}, "invalid_stop"),
        ({"stops": (replace(STOPS[0], minutes_from_departure=-1),)}, "invalid_stop"),
        ({"stops": (replace(STOPS[0], allowed_roles=frozenset()),)}, "invalid_stop_role"),
        ({"stops": (replace(STOPS[0], allowed_roles=frozenset({"other"})),)}, "invalid_stop_role"),
        ({"measurements": (measurement("half", "late"),) * 2}, "duplicate_measurement"),
        ({"measurements": (measurement("half", "late", "-0.1"),)}, "invalid_measurement"),
        ({"measurements": (measurement("half", "late", "NaN"),)}, "invalid_measurement"),
        ({"measurements": (measurement("half", "late", "Infinity"),)}, "invalid_measurement"),
        ({"measurements": (RoadwayMeasurement("half", "late", 1000.0),)}, "invalid_measurement"),
        ({"measurements": (measurement("unknown", "late"),)}, "unknown_point"),
        ({"measurements": (measurement("same-km", "early"),)}, "invalid_point_order"),
    ],
)
def test_invalid_axis_configuration_fails_closed(changes, code):
    with pytest.raises(RoadwayPinError, match=f"^{code}$"):
        replace(axis(), **changes)


def test_nearby_ranks_known_role_compatible_stops_without_approving_a_quote():
    route = axis()
    candidates = route.nearby(52.0, 58.25, role="pickup")
    assert tuple(candidate.id for candidate in candidates) == (
        "early", "same-km", "after-beta", "half",
    )
    with pytest.raises(RoadwayPinError, match="^measurement_missing$"):
        route.quote(candidates[0].id, "late", expected_version=VERSION)


@pytest.mark.parametrize(
    ("latitude", "longitude", "role", "code"),
    [
        (True, 58.0, "pickup", "invalid_draft_point"),
        (52.0, 181.0, "pickup", "invalid_draft_point"),
        (52.0, 58.0, "other", "invalid_draft_role"),
    ],
)
def test_nearby_rejects_invalid_draft_input(latitude, longitude, role, code):
    with pytest.raises(RoadwayPinError, match=f"^{code}$"):
        axis().nearby(latitude, longitude, role=role)
