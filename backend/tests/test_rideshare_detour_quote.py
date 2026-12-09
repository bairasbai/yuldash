from decimal import Decimal, localcontext

import pytest

from app.rideshare_detour_osrm import DetourMeasurement
from app.rideshare_detour_quote import quote_detour_contribution
from app.rideshare_detour_shares import DetourShareRequest
from test_rideshare_detour_osrm import END, PIN, START, _reply, _router


def _measurement(meters, seconds="60"):
    return DetourMeasurement(Decimal(meters), Decimal(seconds))


def _requests(*maxima):
    return tuple(DetourShareRequest(i, 1, maximum) for i, maximum in enumerate(maxima, start=1))


@pytest.mark.parametrize(("meters", "expected"), [
    ("999.999", 0),
    ("1000", 0),
    ("1000.001", 10),
    ("1099", 10),
    ("1099.999999999999999999999999999999", 10),
    ("1100", 11),
])
def test_distance_threshold_and_one_final_floor_survive_low_decimal_precision(meters, expected):
    with localcontext() as context:
        context.prec = 3
        quote = quote_detour_contribution(_measurement(meters), rubles_per_km=10, requests=_requests(50))

    assert quote.total_rubles == expected
    assert quote.shares_rubles == {1: expected}


def test_verified_osrm_distance_flows_through_exact_quote_and_three_shares():
    router, _ = _router(
        _reply((START, END), (1000,), (60,)),
        _reply((START, PIN, END), (1000, 1099), (60, 120)),
    )
    road = router.measure_address((START,), PIN, (END,))

    quote = quote_detour_contribution(road, rubles_per_km=10, requests=_requests(10, 10, 10))

    assert quote.total_rubles == 10
    assert quote.shares_rubles == {1: 4, 2: 3, 3: 3}


def test_no_minutes_charge_and_existing_split_conserves_140_rubles():
    requests = _requests(140, 140, 140)
    short = quote_detour_contribution(_measurement("14000", "0"), rubles_per_km=10, requests=requests)
    long = quote_detour_contribution(_measurement("14000", "3599"), rubles_per_km=10, requests=requests)

    assert short == long
    assert long.total_rubles == 140
    assert long.shares_rubles == {1: 47, 2: 47, 3: 46}


def test_total_remains_visible_but_no_split_is_offered_under_insufficient_caps():
    quote = quote_detour_contribution(_measurement("1099"), rubles_per_km=10, requests=_requests(3, 3, 3))

    assert quote.total_rubles == 10
    assert quote.shares_rubles is None


@pytest.mark.parametrize("rate", [True, False, 0, -10, 10.5, "10"])
def test_rate_must_be_positive_and_integral_even_for_a_free_point(rate):
    with pytest.raises(ValueError, match="rate per kilometer"):
        quote_detour_contribution(_measurement("100"), rubles_per_km=rate, requests=_requests(50))


@pytest.mark.parametrize("measurement", [
    DetourMeasurement(True, Decimal(60)),
    DetourMeasurement(100, Decimal(60)),
    _measurement("NaN"),
    _measurement("Infinity"),
    _measurement("-0.1"),
    _measurement("100", "NaN"),
    _measurement("100", "Infinity"),
    _measurement("100", "-1"),
])
def test_invalid_measurement_is_unavailable_before_the_free_threshold(measurement):
    with pytest.raises(ValueError, match="road measurement"):
        quote_detour_contribution(measurement, rubles_per_km=10, requests=_requests(50))
