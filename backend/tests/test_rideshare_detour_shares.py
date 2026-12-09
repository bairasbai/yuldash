from itertools import product

import pytest

from app.rideshare_detour_shares import DetourShareRequest, split_detour_contribution


def _requests(party_sizes, caps):
    return tuple(DetourShareRequest(index + 1, travelers, cap)
                 for index, (travelers, cap) in enumerate(zip(party_sizes, caps, strict=True)))


@pytest.mark.parametrize(("total", "by_traveler_count"), [
    (60, ((60,), (30, 30), (20, 20, 20))),
    (100, ((100,), (50, 50), (34, 33, 33))),
    (140, ((140,), (70, 70), (47, 47, 46))),
    (200, ((200,), (100, 100), (67, 67, 66))),
])
def test_v52_examples(total, by_traveler_count):
    for traveler_count, expected in enumerate(by_traveler_count, start=1):
        requests = _requests((1,) * traveler_count, (total,) * traveler_count)

        shares = split_detour_contribution(total, requests)

        assert tuple(shares.values()) == expected
        assert sum(shares.values()) == total


@pytest.mark.parametrize(("total", "expected"), [(100, {1: 67, 2: 33}), (140, {1: 94, 2: 46})])
def test_party_shares_count_every_traveler_and_keep_stable_request_order(total, expected):
    requests = _requests((2, 1), (total, total))
    swapped = requests[::-1]

    first = split_detour_contribution(total, swapped)
    second = split_detour_contribution(total, requests)

    assert first == second == expected
    assert tuple(first) == tuple(second) == (1, 2)
    assert requests == _requests((2, 1), (total, total))


def test_remainder_skips_a_party_at_its_original_maximum():
    assert split_detour_contribution(100, _requests((1, 1, 1), (33, 34, 33))) == {1: 33, 2: 34, 3: 33}
    assert split_detour_contribution(140, _requests((2, 1), (93, 47))) == {1: 93, 2: 47}


def test_leaving_a_group_never_raises_a_share_above_the_original_maximum():
    requests = _requests((1, 1, 1), (40, 60, 40))
    original = split_detour_contribution(100, requests)

    assert original == {1: 34, 2: 33, 3: 33}
    assert split_detour_contribution(100, requests[:-1]) is None
    assert original == split_detour_contribution(100, requests)


@pytest.mark.parametrize("caps", [(33, 33, 33), (32, 100, 100)])
def test_a_shortfall_does_not_return_a_partial_or_unequal_split(caps):
    assert split_detour_contribution(100, _requests((1, 1, 1), caps)) is None


def test_no_compensation_or_fewer_rubles_than_travelers():
    assert split_detour_contribution(0, _requests((2, 1), (0, 0))) == {1: 0, 2: 0}
    assert split_detour_contribution(1, _requests((1, 2), (0, 1))) == {1: 0, 2: 1}
    assert split_detour_contribution(1, ()) is None


@pytest.mark.parametrize("total", [True, -1, 10.5, "10"])
def test_invalid_total_is_rejected(total):
    with pytest.raises(ValueError, match="whole-ruble"):
        split_detour_contribution(total, _requests((1,), (100,)))


@pytest.mark.parametrize("share_request", [
    DetourShareRequest(0, 1, 10),
    DetourShareRequest(True, 1, 10),
    DetourShareRequest(1, 0, 10),
    DetourShareRequest(1, -1, 10),
    DetourShareRequest(1, True, 10),
    DetourShareRequest(1, 1.5, 10),
    DetourShareRequest(1, 1, -1),
    DetourShareRequest(1, 1, 10.5),
    DetourShareRequest(1, 1, False),
])
def test_invalid_requests_are_rejected(share_request):
    with pytest.raises(ValueError, match="Invalid detour share request"):
        split_detour_contribution(10, (share_request,))


def test_duplicate_request_is_rejected_before_assigning_any_money():
    requests = _requests((1,), (90,))
    with pytest.raises(ValueError, match="Duplicate detour share request"):
        split_detour_contribution(60, requests + requests)


def test_all_small_feasible_caps_conserve_the_total_and_split_evenly():
    for total, first_cap, second_cap in product(range(10), repeat=3):
        allowable = [
            {1: first, 2: second + third}
            for first, second, third in product(range(5), repeat=3)
            if first + second + third == total
            and max(first, second, third) - min(first, second, third) <= 1
            and first <= first_cap and second + third <= second_cap
        ]
        actual = split_detour_contribution(total, _requests((1, 2), (first_cap, second_cap)))

        if allowable:
            assert actual in allowable
            assert sum(actual.values()) == total
        else:
            assert actual is None
