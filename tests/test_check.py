"""`analyze --check` comparisons: the owner's tolerances at their edges, and what isn't comparable."""

from dataclasses import replace

import pytest

from garminagent.analytics.check import Pair, compare

# An hour at 200 W with Garmin's IF 0.8, so its FTP is 250 W: load 64.
PAIR = Pair(
    moving_s=3600,
    weighted_power_w=200.0,
    zones=(600, 1200, 1200, 600, 0),
    zones_dated=True,
    garmin_duration_s=3600.0,
    garmin_np_w=200.0,
    garmin_if=0.8,
    garmin_tss=64.0,
    garmin_zones=(600.0, 1200.0, 1200.0, 600.0, 0.0),
)


def test_equal_values_are_within_everywhere() -> None:
    assert set(compare(PAIR).values()) == {"within"}


@pytest.mark.parametrize(
    ("check", "at_edge", "past_edge"),
    [
        ("moving_time", replace(PAIR, moving_s=3780), replace(PAIR, moving_s=3781)),
        ("moving_time", replace(PAIR, moving_s=3420), replace(PAIR, moving_s=3419)),
        ("weighted_power", replace(PAIR, weighted_power_w=210.0), replace(PAIR, weighted_power_w=210.1)),
        ("power_load", replace(PAIR, garmin_tss=64 / 1.1), replace(PAIR, garmin_tss=64 / 1.101)),
        # Zone 1's share moves from 600/3600 by exactly 5 points (780/3600), then just past it.
        (
            "hr_zones",
            replace(PAIR, zones=(780, 1020, 1200, 600, 0)),
            replace(PAIR, zones=(781, 1019, 1200, 600, 0)),
        ),
    ],
)
def test_tolerances_at_their_edges(check: str, at_edge: Pair, past_edge: Pair) -> None:
    assert compare(at_edge)[check] == "within"
    assert compare(past_edge)[check] == "outside"


@pytest.mark.parametrize(
    ("check", "pair"),
    [
        ("moving_time", replace(PAIR, moving_s=None)),
        ("moving_time", replace(PAIR, garmin_duration_s=0.0)),
        ("weighted_power", replace(PAIR, garmin_np_w=None)),
        ("power_load", replace(PAIR, garmin_if=0.0)),
        ("power_load", replace(PAIR, garmin_tss=None)),
        ("hr_zones", replace(PAIR, zones_dated=False)),
        ("hr_zones", replace(PAIR, garmin_zones=(None,) * 5)),
        ("hr_zones", replace(PAIR, zones=(0,) * 5)),
    ],
)
def test_missing_values_are_not_comparable(check: str, pair: Pair) -> None:
    assert compare(pair)[check] == "not_comparable"
