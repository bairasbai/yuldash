"""Integer-ruble allocation for travelers who requested the same Poputka detour."""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class DetourShareRequest:
    """The recorded request order, traveler count, and cap for the whole request."""

    request_id: int
    travelers: int
    maximum_rubles: int


def split_detour_contribution(
    total_rubles: int, requests: Sequence[DetourShareRequest],
) -> dict[int, int] | None:
    """Compute a full split without exceeding any earlier promise.

    Each traveler contributes the base share or one ruble more. Remainders go
    in stable request order, skipping places that would exceed a request cap.
    None means there are no travelers or no complete split under those caps.
    """
    if type(total_rubles) is not int or total_rubles < 0:
        raise ValueError("Expected a nonnegative whole-ruble detour contribution")
    if not requests:
        return None

    ids = set()
    for request in requests:
        if (type(request.request_id) is not int or request.request_id <= 0
                or type(request.travelers) is not int or request.travelers <= 0
                or type(request.maximum_rubles) is not int or request.maximum_rubles < 0):
            raise ValueError("Invalid detour share request")
        if request.request_id in ids:
            raise ValueError("Duplicate detour share request")
        ids.add(request.request_id)

    base, remainder = divmod(total_rubles, sum(request.travelers for request in requests))
    shares = {}
    for request in sorted(requests, key=lambda item: item.request_id):
        amount = base * request.travelers
        if amount > request.maximum_rubles:
            return None
        extra = min(remainder, request.travelers, request.maximum_rubles - amount)
        shares[request.request_id] = amount + extra
        remainder -= extra
    return shares if remainder == 0 else None
