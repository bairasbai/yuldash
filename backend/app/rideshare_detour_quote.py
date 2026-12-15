"""A whole-ruble preview using verified excess distance and an explicit rate."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from .rideshare_detour_osrm import DetourMeasurement
from .rideshare_detour_shares import DetourShareRequest, split_detour_contribution


@dataclass(frozen=True)
class DetourContributionQuote:
    total_rubles: int
    shares_rubles: dict[int, int] | None


def detour_contribution_rubles(measurement: DetourMeasurement, *, rubles_per_km: int) -> int:
    """Calculate the total for one verified physical detour before any split."""
    if type(rubles_per_km) is not int or rubles_per_km <= 0:
        raise ValueError("Expected a positive whole-ruble rate per kilometer")
    for metric in (measurement.extra_meters, measurement.extra_seconds):
        if not isinstance(metric, Decimal) or not metric.is_finite() or metric < 0:
            raise ValueError("Expected a finite nonnegative road measurement")

    total_rubles = 0
    if not measurement.on_route:
        numerator, denominator = measurement.extra_meters.as_integer_ratio()
        # Floor the total once, using integers to avoid Decimal context rounding.
        total_rubles = (numerator * rubles_per_km) // (denominator * 1000)
    return total_rubles


def quote_detour_contribution(
    measurement: DetourMeasurement, *,
    rubles_per_km: int, requests: Sequence[DetourShareRequest],
) -> DetourContributionQuote:
    total_rubles = detour_contribution_rubles(measurement, rubles_per_km=rubles_per_km)
    return DetourContributionQuote(total_rubles, split_detour_contribution(total_rubles, requests))
