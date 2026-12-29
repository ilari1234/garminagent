"""`garminagent analyze --check`: our per-activity numbers against Garmin's own, as counts.

The comparisons and tolerances are the owner's decisions (ADR 0013, *Owner's decisions on M6f*).
The tolerances are judgement, not a published standard, and an activity outside one is
something to look into, not an error: Garmin may treat pauses and gaps differently.

- **Moving time** against Garmin's timer duration, within 5 %.
- **Weighted power** against Garmin's normalized power, within 5 %.
- **Power load** against Garmin's stress score, within 10 % (power is squared in it). Ours is
  recomputed with the FTP Garmin's own numbers imply (normalized power / intensity), so the
  formula is tested even when no FTP is set for the sport and no power load is stored.
- **HR zones**: each zone's share of the time in zones 1-5, within 5 percentage points in every
  zone. Only where the zone floors were known on the day: Garmin used that day's, and ours may
  be carried back. Time below zone 1 is left out, because Garmin doesn't report it.

HR load, which nearly every load rests on, has no counterpart here: Garmin's training load is on
another scale. It relies on the hand-computed tests.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from garminagent.analytics.metrics import power_load
from garminagent.storage.models import Activity, ActivityMetrics

type Outcome = Literal["within", "outside", "not_comparable"]

MOVING_TIME_TOLERANCE: Final = 0.05
WEIGHTED_POWER_TOLERANCE: Final = 0.05
POWER_LOAD_TOLERANCE: Final = 0.10
ZONE_SHARE_TOLERANCE: Final = 0.05  # percentage points, as a fraction
EPSILON: Final = 1e-9  # a difference of exactly the tolerance is within, whatever the rounding


@dataclass(frozen=True)
class Pair:
    """One activity's values, ours and Garmin's; None where missing."""

    moving_s: int | None
    weighted_power_w: float | None
    zones: Sequence[float | None]  # ours, zones 1-5
    zones_dated: bool  # the floors were known on the activity's day
    garmin_duration_s: float | None
    garmin_np_w: float | None
    garmin_if: float | None
    garmin_tss: float | None
    garmin_zones: Sequence[float | None]


def compare(pair: Pair) -> dict[str, Outcome]:
    return {
        "moving_time": _relative(pair.moving_s, pair.garmin_duration_s, MOVING_TIME_TOLERANCE),
        "weighted_power": _relative(pair.weighted_power_w, pair.garmin_np_w, WEIGHTED_POWER_TOLERANCE),
        "power_load": _relative(_load_at_garmins_ftp(pair), pair.garmin_tss, POWER_LOAD_TOLERANCE),
        "hr_zones": _zone_shares(pair),
    }


def check_against_garmin(session: Session, athlete_id: int) -> dict[str, dict[str, int]]:
    """Counts of outcomes per comparison, over every activity with a metrics row."""
    counts: dict[str, dict[str, int]] = {}
    a, m = Activity, ActivityMetrics
    rows = session.execute(
        select(a, m)
        .join(m, (m.athlete_id == a.athlete_id) & (m.activity_id == a.activity_id))
        .where(a.athlete_id == athlete_id)
    )
    for activity, metrics in rows:
        pair = Pair(
            moving_s=metrics.moving_s,
            weighted_power_w=metrics.weighted_power_w,
            zones=(
                metrics.hr_zone_1_s,
                metrics.hr_zone_2_s,
                metrics.hr_zone_3_s,
                metrics.hr_zone_4_s,
                metrics.hr_zone_5_s,
            ),
            zones_dated=metrics.hr_zones_valid_from is not None
            and metrics.hr_zones_valid_from <= metrics.activity_date,
            garmin_duration_s=activity.duration_s,
            garmin_np_w=activity.normalized_power_w,
            garmin_if=activity.garmin_if,
            garmin_tss=activity.garmin_tss,
            garmin_zones=(
                activity.hr_zone_1_s,
                activity.hr_zone_2_s,
                activity.hr_zone_3_s,
                activity.hr_zone_4_s,
                activity.hr_zone_5_s,
            ),
        )
        for name, outcome in compare(pair).items():
            per_check = counts.setdefault(name, {"within": 0, "outside": 0, "not_comparable": 0})
            per_check[outcome] += 1
    return counts


def _relative(ours: float | None, garmins: float | None, tolerance: float) -> Outcome:
    if ours is None or garmins is None or garmins <= 0:
        return "not_comparable"
    return "within" if abs(ours - garmins) <= tolerance * garmins + EPSILON else "outside"


def _load_at_garmins_ftp(pair: Pair) -> float | None:
    if pair.moving_s is None or pair.weighted_power_w is None or not pair.garmin_np_w or not pair.garmin_if:
        return None
    return power_load(pair.moving_s, pair.weighted_power_w, pair.garmin_np_w / pair.garmin_if)


def _zone_shares(pair: Pair) -> Outcome:
    ours, garmins = _shares(pair.zones), _shares(pair.garmin_zones)
    if not pair.zones_dated or ours is None or garmins is None:
        return "not_comparable"
    worst = max(abs(x - y) for x, y in zip(ours, garmins, strict=True))
    return "within" if worst <= ZONE_SHARE_TOLERANCE + EPSILON else "outside"


def _shares(zones: Sequence[float | None]) -> list[float] | None:
    """Shares of the zone total; a missing zone among present ones is 0 s."""
    seconds = [z or 0.0 for z in zones]
    total = sum(seconds)
    return [z / total for z in seconds] if total > 0 else None
