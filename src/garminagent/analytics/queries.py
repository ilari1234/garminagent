"""The agent read layer's typed queries (ADR 0013, M6f): the only way agent tools and `report`
read data. They run as the agent role, against the views in schema `agent` alone.

Every query is bounded: a date range of at most MAX_RANGE_DAYS (a longer one is refused, not cut,
so a caller never mistakes part of a range for all of it) and at most MAX_ROWS rows, newest
kept, with `truncated` saying so. Each result names the fields it carries, ready for the tool
call log that docs/contracts/agent-layer.md requires.

Records hold what docs/plan.md allows a model to see: no Garmin IDs, GPS, free text or weight.
The view columns enforce the rest; what NULL means for each is in migration 0011.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import date
from typing import Any, Final, Literal, get_args

from sqlalchemy import text
from sqlalchemy.orm import Session

from garminagent.analytics.sports import GROUPS

type LoadGroup = Literal["all", "run", "ride", "ski", "strength", "other"]
type EffortKind = Literal["distance", "power"]

MAX_RANGE_DAYS: Final = 365
MAX_ROWS: Final = 500
LOAD_GROUPS: Final[tuple[LoadGroup, ...]] = get_args(LoadGroup.__value__)


class QueryRefused(ValueError):
    """The arguments are outside what a query allows. The message is safe to show an agent."""


@dataclass(frozen=True)
class QueryResult[T]:
    rows: list[T]  # oldest first
    fields: tuple[str, ...]
    truncated: bool  # older rows were left out to stay within MAX_ROWS


@dataclass(frozen=True)
class SessionSummary:
    session_ref: str  # `2026-10-12/1`: local date and sequence that day
    session_date: date
    sport_group: str
    duration_s: float | None
    moving_s: int | None
    distance_m: float | None
    avg_hr: float | None
    avg_speed_mps: float | None
    avg_power_w: float | None
    weighted_power_w: float | None
    aerobic_te: float | None
    anaerobic_te: float | None
    load: float | None
    load_method: str
    efficiency_factor: float | None
    ef_basis: str | None
    decoupling: float | None  # steady sessions only
    thresholds_backfilled: bool


@dataclass(frozen=True)
class ZoneDistribution:
    session_ref: str
    session_date: date
    sport_group: str
    hr_zone_0_s: int | None  # below zone 1
    hr_zone_1_s: int | None
    hr_zone_2_s: int | None
    hr_zone_3_s: int | None
    hr_zone_4_s: int | None
    hr_zone_5_s: int | None
    three_zone_low_s: int | None
    three_zone_mid_s: int | None
    three_zone_high_s: int | None
    power_level_1_s: int | None
    power_level_2_s: int | None
    power_level_3_s: int | None
    power_level_4_s: int | None
    power_level_5_s: int | None
    power_level_6_s: int | None
    power_level_7_s: int | None
    thresholds_backfilled: bool


@dataclass(frozen=True)
class DayLoad:
    calendar_date: date
    sport_group: str
    load: float
    sessions: int
    moving_s: int
    activities_unloaded: int
    activities_pending: int
    thresholds_backfilled: bool
    fitness: float | None  # NULL, like the next three, until fitness_reliable
    fatigue: float | None
    form: float | None
    ramp: float | None
    fitness_reliable: bool


@dataclass(frozen=True)
class WeekLoad:
    week_start: date  # Monday
    sport_group: str
    days: int  # under 7: a partial week
    load: float
    sessions: int
    moving_s: int
    activities_unloaded: int
    activities_pending: int
    thresholds_backfilled: bool
    fitness: float | None  # as of the week's last day; NULL until fitness_reliable
    fatigue: float | None
    form: float | None
    ramp: float | None
    fitness_reliable: bool


@dataclass(frozen=True)
class BestEffort:
    sport_group: str
    kind: str
    span: int  # metres for `distance`, seconds for `power`
    seconds: float | None
    power_w: float | None
    approximate: bool
    session_date: date


@dataclass(frozen=True)
class RecoveryDay:
    calendar_date: date
    hrv_days: int
    hrv_ms: float | None
    hrv_baseline_days: int
    hrv_baseline_ms: float | None
    hrv_band_low_ms: float | None
    hrv_band_high_ms: float | None
    hrv_trend: str | None
    rhr_days: int
    rhr_bpm: float | None
    rhr_baseline_days: int
    rhr_baseline_bpm: float | None
    rhr_band_low_bpm: float | None
    rhr_band_high_bpm: float | None
    rhr_trend: str | None


@dataclass(frozen=True)
class CurrentThreshold:
    sport_group: str
    value_type: str
    value: float
    source: str
    valid_from: date
    backfilled: bool


def sessions(session: Session, start: date, end: date) -> QueryResult[SessionSummary]:
    """Per-session summaries, every sport. An activity without metrics yet isn't listed;
    `training_load` counts those in `activities_pending`."""
    return _dated(session, SessionSummary, "session", "session_date", start, end, tiebreak="session_ref")


def zone_distribution(session: Session, start: date, end: date) -> QueryResult[ZoneDistribution]:
    """Seconds in HR zones and power levels, per session."""
    return _dated(session, ZoneDistribution, "zone_distribution", "session_date", start, end, tiebreak="session_ref")


def training_load(session: Session, start: date, end: date, group: LoadGroup = "all") -> QueryResult[DayLoad]:
    """Daily load, fitness, fatigue, form and ramp for one sport group, or `all`."""
    return _dated(session, DayLoad, "training_load", "calendar_date", start, end, group=group)


def weekly_load(session: Session, start: date, end: date, group: LoadGroup = "all") -> QueryResult[WeekLoad]:
    """Weekly rollup of the weeks whose Monday is in the range: a week that began before `start`
    is left out, and the last week may include days after `end`."""
    return _dated(session, WeekLoad, "weekly_load", "week_start", start, end, group=group)


def recovery_trend(session: Session, start: date, end: date) -> QueryResult[RecoveryDay]:
    """HRV and resting HR against their baselines. Trends, not diagnoses."""
    return _dated(session, RecoveryDay, "recovery_trend", "calendar_date", start, end)


def best_efforts(session: Session, start: date | None, end: date) -> QueryResult[BestEffort]:
    """The best per sport group, kind and span up to `end`: from `start`, or of all time when it
    is None. That is one row per span however long the range, so all time needs no cap. Ties go
    to the earlier date. After an algorithm change only recomputed activities count until
    `analyze` has caught up. Dates are explicit, so no time zone decides what a period covers."""
    if start is not None:
        _check_range(start, end)
    names = _names(BestEffort)
    rows = session.execute(
        text(
            f"SELECT DISTINCT ON (sport_group, kind, span) {', '.join(names)} FROM agent.best_effort"  # noqa: S608
            " WHERE session_date <= :end AND (CAST(:start AS date) IS NULL OR session_date >= :start)"
            " ORDER BY sport_group, kind, span, seconds ASC NULLS LAST, power_w DESC NULLS LAST, session_date"
        ),
        {"start": start, "end": end},
    ).mappings()
    return QueryResult([BestEffort(**r) for r in rows], names, truncated=False)


def current_thresholds(session: Session, group: LoadGroup | None = None) -> QueryResult[CurrentThreshold]:
    """The thresholds in effect today (the database's day, UTC), resolved as the metrics resolve
    them."""
    if group is not None:
        _check_group(group)
    names = _names(CurrentThreshold)
    rows = session.execute(
        text(
            f"SELECT {', '.join(names)} FROM agent.current_threshold"  # noqa: S608 - field names only
            " WHERE CAST(:sport AS text) IS NULL OR sport_group = :sport ORDER BY sport_group, value_type"
        ),
        {"sport": group},
    ).mappings()
    return QueryResult([CurrentThreshold(**r) for r in rows], names, truncated=False)


def _dated[T](
    session: Session,
    record: type[T],
    view: str,
    date_column: str,
    start: date,
    end: date,
    *,
    group: LoadGroup | None = None,
    tiebreak: str | None = None,
) -> QueryResult[T]:
    """Rows of a view in a date range. `view`, `date_column` and `tiebreak` are constants of this
    module and columns are the record's field names; everything from a caller is bound."""
    _check_range(start, end)
    names = _names(record)
    params: dict[str, Any] = {"start": start, "end": end, "limit": MAX_ROWS + 1}
    where = f"{date_column} BETWEEN :start AND :end"
    if group is not None:
        _check_group(group)
        params["sport"] = group
        where += " AND sport_group = :sport"
    # session_ref sorts as text, so `/10` would come before `/2`: order by its length first.
    order = f"{date_column} DESC" + (f", length({tiebreak}) DESC, {tiebreak} DESC" if tiebreak else "")
    found: list[Mapping[Any, Any]] = list(
        session.execute(
            text(f"SELECT {', '.join(names)} FROM agent.{view} WHERE {where} ORDER BY {order} LIMIT :limit"),  # noqa: S608
            params,
        ).mappings()
    )
    kept = found[:MAX_ROWS]
    return QueryResult([record(**r) for r in reversed(kept)], names, truncated=len(found) > MAX_ROWS)


def _names(record: type[Any]) -> tuple[str, ...]:
    return tuple(f.name for f in fields(record))


def _check_range(start: date, end: date) -> None:
    if end < start:
        raise QueryRefused("the range ends before it starts")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise QueryRefused(f"the range is longer than {MAX_RANGE_DAYS} days")


def _check_group(group: str) -> None:
    if group not in LOAD_GROUPS:
        raise QueryRefused(f"sport group must be one of: {', '.join(LOAD_GROUPS)}")


if ("all", *GROUPS) != LOAD_GROUPS:
    raise ImportError("the query sport groups are out of step with the analytics groups")
