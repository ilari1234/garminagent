"""`garminagent report`: a short text summary for the owner's terminal (ADR 0013, M6f).

It reads through the agent role and `analytics.queries`, so the owner sees the numbers an agent
would get, and each run exercises the read boundary on real data. It prints real health values:
stdout only, never logs or `sync_run`. Plain ASCII, so any Windows console can show it.
"""

from datetime import date, timedelta
from typing import Final

from sqlalchemy.orm import Session

from garminagent.analytics import queries
from garminagent.analytics.queries import BestEffort, CurrentThreshold, RecoveryDay, WeekLoad

MAX_WEEKS: Final = 52  # whole weeks that fit queries.MAX_RANGE_DAYS
BEST_EFFORT_DAYS: Final = 90
RECOVERY_LOOKBACK_DAYS: Final = 14
UNITS: Final = {"ftp": "W", "lthr": "bpm", "max_hr": "bpm", "resting_hr": "bpm", "threshold_speed": "m/s"}


def build_report(session: Session, today: date, weeks: int) -> str:
    monday = today - timedelta(days=today.weekday())
    weekly = queries.weekly_load(session, monday - timedelta(weeks=weeks - 1), today).rows
    recovery = queries.recovery_trend(session, today - timedelta(days=RECOVERY_LOOKBACK_DAYS - 1), today).rows
    thresholds = queries.current_thresholds(session).rows
    recent = queries.best_efforts(session, today - timedelta(days=BEST_EFFORT_DAYS - 1), today).rows
    all_time = queries.best_efforts(session, None, today).rows
    sections = [
        ("Weekly load, all sports", _weekly(weekly)),
        ("Recovery (trends, not diagnoses)", _recovery(recovery)),
        ("Thresholds in effect", _thresholds(thresholds)),
        (f"Best efforts, last {BEST_EFFORT_DAYS} days and all time", _best_efforts(recent, all_time)),
    ]
    return "\n\n".join("\n".join([title, "-" * len(title), *lines]) for title, lines in sections)


def _weekly(rows: list[WeekLoad]) -> list[str]:
    if not rows:
        return ["no data"]
    lines = [
        f"{'week from':<12}{'load':>7}{'sessions':>10}{'moving':>9}{'fitness':>9}{'fatigue':>9}{'form':>7}{'ramp':>7}"
    ]
    for r in rows:
        partial = f"  ({r.days} days)" if r.days < 7 else ""
        lines.append(
            f"{r.week_start.isoformat():<12}{r.load:>7.0f}{r.sessions:>10}{_clock(r.moving_s):>9}"
            f"{_number(r.fitness):>9}{_number(r.fatigue):>9}{_number(r.form):>7}{_number(r.ramp):>7}{partial}"
        )
    missing = sum(r.activities_unloaded + r.activities_pending for r in rows)
    if missing:
        lines.append(f"{missing} sessions have no load and count as 0")
    if any(r.thresholds_backfilled for r in rows):
        weeks = ", ".join(r.week_start.isoformat() for r in rows if r.thresholds_backfilled)
        lines.append(f"approximate, from thresholds carried back: weeks from {weeks}")
    if not all(r.fitness_reliable for r in rows):
        lines.append("fitness, fatigue, form and ramp need 126 days of history; '-' before that")
    return lines


def _recovery(rows: list[RecoveryDay]) -> list[str]:
    """The latest day with a mean, per measure: today's night may not have synced yet."""
    hrv = next((r for r in reversed(rows) if r.hrv_ms is not None), None)
    rhr = next((r for r in reversed(rows) if r.rhr_bpm is not None), None)
    return [
        "HRV         no recent data"
        if hrv is None
        else _trend(
            "HRV", "ms", hrv.calendar_date, hrv.hrv_ms, hrv.hrv_band_low_ms, hrv.hrv_band_high_ms, hrv.hrv_trend
        ),
        "Resting HR  no recent data"
        if rhr is None
        else _trend(
            "Resting HR",
            "bpm",
            rhr.calendar_date,
            rhr.rhr_bpm,
            rhr.rhr_band_low_bpm,
            rhr.rhr_band_high_bpm,
            rhr.rhr_trend,
        ),
    ]


def _trend(
    name: str, unit: str, day: date, value: float | None, low: float | None, high: float | None, trend: str | None
) -> str:
    against = "no baseline yet" if trend is None else f"{trend} baseline band {_number(low)}-{_number(high)}"
    return f"{name:<12}{_number(value)} {unit} (7-day mean to {day.isoformat()}), {against}"


def _thresholds(rows: list[CurrentThreshold]) -> list[str]:
    """`all`, then each group's values that differ from it."""
    general = {r.value_type: (r.value, r.source) for r in rows if r.sport_group == "all"}
    shown = [r for r in rows if r.sport_group == "all" or general.get(r.value_type) != (r.value, r.source)]
    lines = [
        f"{r.sport_group:<10}{r.value_type:<17}{r.value:>7.1f} {UNITS.get(r.value_type, ''):<5}"
        f"{r.source} from {r.valid_from.isoformat()}{' (carried back)' if r.backfilled else ''}"
        for r in sorted(shown, key=lambda r: (r.sport_group != "all", r.sport_group, r.value_type))
    ]
    return lines or ["none"]


def _best_efforts(recent: list[BestEffort], all_time: list[BestEffort]) -> list[str]:
    if not all_time:
        return ["none"]
    latest = {(r.sport_group, r.kind, r.span): r for r in recent}
    lines = [f"{'sport':<10}{'span':<12}{'recent':>10}{'all time':>10}  set on"]
    for best in all_time:
        now = latest.get((best.sport_group, best.kind, best.span))
        span = f"{best.span} m" if best.kind == "distance" else f"{best.span} s power"
        mark = "  (approximate)" if best.approximate else ""
        lines.append(
            f"{best.sport_group:<10}{span:<12}{_effort(now):>10}{_effort(best):>10}  "
            f"{best.session_date.isoformat()}{mark}"
        )
    return lines


def _effort(effort: BestEffort | None) -> str:
    if effort is None:
        return "-"
    if effort.seconds is not None:
        return _clock(round(effort.seconds))
    return f"{effort.power_w:.0f} W" if effort.power_w is not None else "-"


def _clock(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}"
