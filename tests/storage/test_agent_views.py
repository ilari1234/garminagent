"""The agent read layer against a real Postgres: what the agent role can and can't reach, which
fields exist at all, the rules the views hold, the typed queries' bounds, and `report`.
Synthetic values only."""

import json
import logging
import random
import re
from collections.abc import Callable
from dataclasses import asdict, fields
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, get_args

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker
from typer.testing import CliRunner

from garminagent.analytics import queries
from garminagent.analytics.queries import QueryRefused
from garminagent.analytics.thresholds import SOURCES, THRESHOLD_SPORTS, VALUE_TYPES, thresholds_at
from garminagent.cli import app
from garminagent.storage import migrate
from garminagent.storage.agent_role import grant_sql
from garminagent.storage.models import (
    Activity,
    ActivityBestEffort,
    ActivityMetrics,
    AthleteThreshold,
    Base,
    DailyLoad,
    DailyRecovery,
    DailySummary,
)
from garminagent.storage.repository import ensure_athlete
from tests.storage.conftest import PgDatabase
from tests.storage.test_schema import FORBIDDEN

pytestmark = pytest.mark.integration

DAY = date(2026, 3, 2)  # a Monday
GARMIN_ID = 987654321

# The allowlist: every column an agent can see. Adding one is a data-handling decision
# (docs/plan.md, "What may reach a model"), so it must be added here by hand.
ALLOWED = {
    "session": {
        "session_ref", "session_date", "sport_group", "duration_s", "moving_s", "distance_m", "avg_hr",
        "avg_speed_mps", "avg_power_w", "weighted_power_w", "aerobic_te", "anaerobic_te", "load", "load_method",
        "efficiency_factor", "ef_basis", "decoupling", "thresholds_backfilled",
    },
    "zone_distribution": {
        "session_ref", "session_date", "sport_group", "thresholds_backfilled",
        *(f"hr_zone_{k}_s" for k in range(6)), *(f"power_level_{k}_s" for k in range(1, 8)),
        "three_zone_low_s", "three_zone_mid_s", "three_zone_high_s",
    },
    "training_load": {
        "calendar_date", "sport_group", "load", "sessions", "moving_s", "activities_unloaded", "activities_pending",
        "thresholds_backfilled", "fitness", "fatigue", "form", "ramp", "fitness_reliable",
    },
    "weekly_load": {
        "week_start", "sport_group", "days", "load", "sessions", "moving_s", "activities_unloaded",
        "activities_pending", "thresholds_backfilled", "fitness", "fatigue", "form", "ramp", "fitness_reliable",
    },
    "best_effort": {"session_date", "sport_group", "kind", "span", "seconds", "power_w", "approximate"},
    "recovery_trend": {
        "calendar_date", "hrv_days", "hrv_ms", "hrv_baseline_days", "hrv_baseline_ms", "hrv_band_low_ms",
        "hrv_band_high_ms", "hrv_trend", "rhr_days", "rhr_bpm", "rhr_baseline_days", "rhr_baseline_bpm",
        "rhr_band_low_bpm", "rhr_band_high_bpm", "rhr_trend",
    },
    "current_threshold": {"sport_group", "value_type", "value", "source", "valid_from", "backfilled"},
}  # fmt: skip
RECORDS: dict[str, type[Any]] = {
    "session": queries.SessionSummary,
    "zone_distribution": queries.ZoneDistribution,
    "training_load": queries.DayLoad,
    "weekly_load": queries.WeekLoad,
    "best_effort": queries.BestEffort,
    "recovery_trend": queries.RecoveryDay,
    "current_threshold": queries.CurrentThreshold,
}


def add_session(session: Session, athlete: int, activity_id: int, day: date, hour: int = 6, **metrics: Any) -> None:
    session.add(
        Activity(
            athlete_id=athlete,
            activity_id=activity_id,
            start_time_utc=datetime.combine(day, time(hour), tzinfo=UTC),
            start_time_local=datetime.combine(day, time(hour)),
            sport="running",
            event_type="race",
            duration_s=4000.0,
            distance_m=12000.0,
        )
    )
    session.flush()
    values: dict[str, Any] = {"sport_group": "run", "load_method": "none", "thresholds_backfilled": False, **metrics}
    session.add(
        ActivityMetrics(
            athlete_id=athlete,
            activity_id=activity_id,
            activity_date=day,
            algo_version=1,
            input_fingerprint="0" * 64,
            **values,
        )
    )


def add_load(session: Session, athlete: int, day: date, *, reliable: bool, load: float = 10.0) -> None:
    session.add(
        DailyLoad(
            athlete_id=athlete, calendar_date=day, sport_group="all", algo_version=1, load=load, sessions=1,
            moving_s=600, activities_unloaded=0, activities_pending=0, thresholds_backfilled=False, fitness=40.0,
            fatigue=50.0, form=-10.0, ramp=2.0, history_days=200 if reliable else 5, fitness_reliable=reliable,
        )
    )  # fmt: skip


def add_effort(session: Session, athlete: int, activity_id: int, day: date, span: int, **values: Any) -> None:
    fixed: dict[str, Any] = {"kind": "distance", "algo_version": 2, **values}
    session.add(
        ActivityBestEffort(
            athlete_id=athlete, activity_id=activity_id, span=span, activity_date=day, sport_group="run",
            input_fingerprint="0" * 64, **fixed,
        )
    )  # fmt: skip


# --- the boundary ---


def test_the_views_expose_exactly_the_allowlist(owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        found: dict[str, set[str]] = {}
        for view, column in conn.execute(
            text("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'agent'")
        ):
            found.setdefault(view, set()).add(column)
    assert found == ALLOWED
    for view, columns in found.items():
        bad = [c for c in columns if c == "id" or c.endswith("_id") or any(word in c for word in FORBIDDEN)]
        assert not bad, f"agent.{view} has {bad}"
        assert not columns & {"weight_kg", "bmi", "body_fat", "event_type", "sport"}
    for view, record in RECORDS.items():
        assert {f.name for f in fields(record)} <= ALLOWED[view]


def test_the_agent_role_reads_its_views_and_no_table(
    owner_engine: Engine, agent_sessions: sessionmaker[Session]
) -> None:
    with agent_sessions() as session:
        for view in ALLOWED:
            session.execute(text(f"SELECT * FROM agent.{view}"))  # noqa: S608 - constants
    with owner_engine.connect() as conn:
        public = (
            conn.execute(
                text(
                    "SELECT relname FROM pg_class JOIN pg_namespace n ON n.oid = relnamespace"
                    " WHERE nspname = 'public' AND relkind IN ('r', 'v')"
                )
            )
            .scalars()
            .all()
        )
    assert set(Base.metadata.tables) <= set(public)
    for relation in public:
        with agent_sessions() as session, pytest.raises(ProgrammingError, match="permission denied"):
            session.execute(text(f"SELECT * FROM public.{relation}"))  # noqa: S608 - names from the catalog


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM agent.training_load",
        "UPDATE agent.training_load SET load = 0",
        "DROP VIEW agent.session",
        "CREATE VIEW agent.intruder AS SELECT 1",
        "CREATE TABLE public.intruder (id int)",
        "CREATE SCHEMA intruder",
        "CREATE ROLE intruder",
    ],
)
def test_the_agent_role_changes_nothing(agent_sessions: sessionmaker[Session], statement: str) -> None:
    with agent_sessions() as session, pytest.raises(ProgrammingError, match=r"permission denied|must be owner"):
        session.execute(text(statement))


def test_a_role_created_after_the_migration_is_granted_by_the_next_upgrade(
    migrated: PgDatabase, owner_engine: Engine, agent_sessions: sessionmaker[Session]
) -> None:
    role = migrated.agent_role
    with owner_engine.begin() as conn:  # as if 0011 had run without the role
        conn.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA agent FROM {role}"))
        conn.execute(text(f"REVOKE ALL ON SCHEMA agent FROM {role}"))
    with agent_sessions() as session, pytest.raises(ProgrammingError, match="permission denied"):
        session.execute(text("SELECT * FROM agent.session"))
    migrate.upgrade(migrated.owner_url, migrated.app_role, agent_role=role)
    with agent_sessions() as session:
        session.execute(text("SELECT * FROM agent.session"))


def test_grants_refuse_an_unsafe_role_name() -> None:
    with pytest.raises(ValueError, match="invalid agent role name"):
        grant_sql("x; DROP TABLE athlete")


def test_upgrade_warns_when_the_agent_role_is_missing(
    migrated: PgDatabase, owner_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        migrate.upgrade(migrated.owner_url, migrated.app_role, agent_role=migrated.agent_role)
        assert "agent role" not in caplog.text
        migrate.upgrade(migrated.owner_url, migrated.app_role, agent_role="ga_no_such_role")
    assert "agent role ga_no_such_role does not exist" in caplog.text


@pytest.mark.parametrize("column", ["vo2max", "elevation_gain_m", "event_type", "raw_payload_id"])
def test_views_do_not_pin_activity_columns_they_do_not_show(owner_engine: Engine, column: str) -> None:
    with owner_engine.connect() as conn:  # never committed: rolled back on close
        conn.execute(text(f"ALTER TABLE activity DROP COLUMN {column}"))


# --- the rules the views hold ---


def test_sessions_are_numbered_per_day_and_never_carry_garmins_id(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session]
) -> None:
    with app_sessions.begin() as session:
        athlete = ensure_athlete(session)
        add_session(session, athlete, GARMIN_ID, DAY, hour=18)
        add_session(session, athlete, GARMIN_ID + 1, DAY, hour=7)  # earlier that day, higher ID
        add_session(session, athlete, GARMIN_ID + 2, DAY + timedelta(days=1))
        # Not analyzed yet: not listed, but it already holds its number.
        session.add(
            Activity(
                athlete_id=athlete, activity_id=5, start_time_utc=datetime.combine(DAY, time(12), tzinfo=UTC),
                duration_s=60.0,
            )
        )  # fmt: skip
    with agent_sessions() as session:
        result = queries.sessions(session, DAY, DAY + timedelta(days=1))
    assert [r.session_ref for r in result.rows] == ["2026-03-02/1", "2026-03-02/3", "2026-03-03/1"]
    assert result.rows[0].avg_speed_mps == pytest.approx(3.0)
    assert str(GARMIN_ID)[:-1] not in repr(result)
    assert "race" not in repr(result)


@pytest.mark.parametrize(
    ("group", "basis", "split", "shown"),
    [
        ("run", "speed", (3000, 610, 190), True),  # exactly 5 % high
        ("run", "speed", (3000, 609, 191), False),
        ("run", "speed", (0, 3800, 0), True),  # drifting into zone 3 is what it should show
        ("run", "speed", (None, None, None), False),  # no zones: steadiness unknown
        ("run", "speed", (0, 0, 0), False),
        ("ride", "speed", (3800, 0, 0), False),
        ("ride", "power", (3800, 0, 0), True),
        ("ski", "speed", (3800, 0, 0), True),
    ],
)
def test_decoupling_is_shown_for_steady_sessions_only(
    app_sessions: sessionmaker[Session],
    agent_sessions: sessionmaker[Session],
    group: str,
    basis: str,
    split: tuple[int | None, int | None, int | None],
    shown: bool,
) -> None:
    low, mid, high = split
    with app_sessions.begin() as session:
        add_session(
            session, ensure_athlete(session), 1, DAY, sport_group=group, ef_basis=basis, decoupling=0.07,
            three_zone_low_s=low, three_zone_mid_s=mid, three_zone_high_s=high,
        )  # fmt: skip
    with agent_sessions() as session:
        [row] = queries.sessions(session, DAY, DAY).rows
    assert row.decoupling == (0.07 if shown else None)


@pytest.mark.parametrize(("coverage", "shown"), [(0.5, True), (0.499, False), (None, False)])
def test_zone_times_need_half_the_session_with_hr(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session], coverage: float | None, shown: bool
) -> None:
    with app_sessions.begin() as session:
        add_session(
            session, ensure_athlete(session), 1, DAY, hr_coverage=coverage, hr_zone_0_s=0, hr_zone_3_s=180,
            three_zone_mid_s=180, power_level_2_s=60,
        )  # fmt: skip
    with agent_sessions() as session:
        [row] = queries.zone_distribution(session, DAY, DAY).rows
    assert (row.hr_zone_0_s, row.hr_zone_3_s, row.three_zone_mid_s) == ((0, 180, 180) if shown else (None,) * 3)
    assert row.power_level_2_s == 60  # power levels have their own coverage rule, in the metrics


def test_weekly_load_matches_the_rollup_in_every_column_and_group(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session]
) -> None:
    rng = random.Random(7)  # noqa: S311 - test data
    with app_sessions.begin() as session:
        athlete = ensure_athlete(session)
        for n in range(150):
            for group in ("all", "run", "ride"):
                session.add(
                    DailyLoad(
                        athlete_id=athlete, calendar_date=DAY + timedelta(days=n + 2), sport_group=group,
                        algo_version=1, load=rng.uniform(0, 200), sessions=rng.randint(0, 3),
                        moving_s=rng.randint(0, 9000), activities_unloaded=rng.randint(0, 1),
                        activities_pending=rng.randint(0, 1), thresholds_backfilled=rng.random() < 0.1,
                        fitness=rng.uniform(0, 90), fatigue=rng.uniform(0, 90), form=rng.uniform(-40, 40),
                        ramp=rng.choice([None, 1.5]), history_days=n + 1, fitness_reliable=n + 1 >= 126,
                    )
                )  # fmt: skip
    names = [f.name for f in fields(queries.WeekLoad)]
    gated = ("fitness", "fatigue", "form", "ramp")
    for group in ("all", "run", "ride"):
        with agent_sessions() as session:
            weeks = queries.weekly_load(session, DAY, DAY + timedelta(days=200), group).rows
        with app_sessions() as session:
            rollup = session.execute(
                text(
                    f"SELECT {', '.join(names)} FROM daily_load_weekly"  # noqa: S608 - field names
                    " WHERE sport_group = :g ORDER BY week_start"
                ),
                {"g": group},
            ).mappings()
            expected = [
                {k: None if k in gated and not row["fitness_reliable"] else v for k, v in row.items()} for row in rollup
            ]
        assert len(expected) == 22
        assert [asdict(w) for w in weeks] == [{**e, "load": pytest.approx(e["load"])} for e in expected]
    assert any(w.fitness is None for w in weeks) and any(w.fitness is not None for w in weeks)


def test_fitness_is_hidden_until_reliable(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session]
) -> None:
    with app_sessions.begin() as session:
        athlete = ensure_athlete(session)
        for n in range(9):  # reliable from the second Monday
            add_load(session, athlete, DAY + timedelta(days=n), reliable=n >= 7, load=float(n))
    end = DAY + timedelta(days=8)
    with agent_sessions() as session:
        days = queries.training_load(session, DAY, end).rows
        weeks = queries.weekly_load(session, DAY, end).rows
    assert [(d.fitness, d.fatigue, d.form, d.ramp) for d in days[:7]] == [(None,) * 4] * 7
    assert [(d.fitness, d.fatigue, d.form, d.ramp) for d in days[7:]] == [(40.0, 50.0, -10.0, 2.0)] * 2
    assert [(w.week_start, w.days, w.load, w.fitness) for w in weeks] == [
        (DAY, 7, 21.0, None),
        (DAY + timedelta(days=7), 2, 15.0, 40.0),
    ]


def test_best_efforts_by_range_with_ties_versions_and_approximate_power(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session]
) -> None:
    later = DAY + timedelta(days=30)
    with app_sessions.begin() as session:
        athlete = ensure_athlete(session)
        for activity_id, day in ((1, DAY), (2, later), (3, later + timedelta(days=1))):
            add_session(session, athlete, activity_id, day)
        session.flush()
        add_effort(session, athlete, 1, DAY, 1000, seconds=200.0)
        add_effort(session, athlete, 2, later, 1000, seconds=210.0)
        add_effort(session, athlete, 3, later + timedelta(days=1), 1000, seconds=210.0)  # a tie
        add_effort(session, athlete, 1, DAY, 400, seconds=50.0, algo_version=1)  # an old version
        add_effort(session, athlete, 1, DAY, 5000)  # not reached
        add_effort(session, athlete, 1, DAY, 15, kind="power", power_w=600.0)
        add_effort(session, athlete, 1, DAY, 30, kind="power", power_w=500.0)
        add_effort(session, athlete, 2, later, 30, kind="power", power_w=510.0)
    with agent_sessions() as session:
        recent = queries.best_efforts(session, later, later + timedelta(days=5)).rows
        all_time = queries.best_efforts(session, None, later + timedelta(days=5)).rows
        before = queries.best_efforts(session, None, later - timedelta(days=1)).rows

    def best(rows: list[queries.BestEffort]) -> dict[tuple[str, int], tuple[float | None, date, bool]]:
        return {(r.kind, r.span): (r.seconds or r.power_w, r.session_date, r.approximate) for r in rows}

    assert best(recent) == {("distance", 1000): (210.0, later, False), ("power", 30): (510.0, later, False)}
    assert best(all_time) == {
        ("distance", 1000): (200.0, DAY, False),
        ("power", 15): (600.0, DAY, True),
        ("power", 30): (510.0, later, False),
    }
    assert best(before)["power", 30] == (500.0, DAY, False)


def test_recovery_is_in_ms_with_the_band_the_flag_used(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session]
) -> None:
    with app_sessions.begin() as session:
        session.add(
            DailyRecovery(
                athlete_id=ensure_athlete(session), calendar_date=DAY, algo_version=1, hrv_days=7, hrv_ln_mean=3.0,
                hrv_baseline_days=60, hrv_baseline_ln_mean=4.0, hrv_baseline_ln_sd=0.2, hrv_trend="below",
                rhr_days=7, rhr_mean=50.0, rhr_baseline_days=60, rhr_baseline_mean=50.0, rhr_baseline_sd=4.0,
                rhr_trend="within",
            )
        )  # fmt: skip
    with agent_sessions() as session:
        [row] = queries.recovery_trend(session, DAY, DAY).rows
    assert (row.hrv_ms, row.hrv_baseline_ms) == (pytest.approx(20.0855, abs=1e-4), pytest.approx(54.5982, abs=1e-4))
    assert (row.hrv_band_low_ms, row.hrv_band_high_ms) == (
        pytest.approx(49.4024, abs=1e-4),  # e^3.9
        pytest.approx(60.3403, abs=1e-4),  # e^4.1
    )
    assert (row.rhr_band_low_bpm, row.rhr_band_high_bpm, row.hrv_trend) == (48.0, 52.0, "below")


def test_current_thresholds_match_the_resolver(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session], owner_engine: Engine
) -> None:
    """The view repeats the resolver's precedence in SQL; random timelines, seeded, hold them
    together: sources, group before `all`, future-only values filled back, daily resting HR."""
    rng = random.Random(6)  # noqa: S311 - test data
    kinds_seen: set[tuple[str, bool]] = set()
    for _ in range(40):
        with owner_engine.begin() as conn:
            conn.execute(text("TRUNCATE athlete_threshold, daily_summary"))
        with app_sessions.begin() as session:
            athlete = ensure_athlete(session)
            today: date = session.execute(text("SELECT CURRENT_DATE")).scalar_one()
            keys = {
                (kind, sport, source, today + timedelta(days=rng.randint(-20, 12)))
                for kind in VALUE_TYPES
                for sport in THRESHOLD_SPORTS
                for source in SOURCES
                for _ in range(2)
                if rng.random() < 0.12
            }
            for n, (kind, sport, source, day) in enumerate(sorted(keys)):
                session.add(
                    AthleteThreshold(
                        athlete_id=athlete, value_type=kind, sport=sport, source=source, valid_from=day, value=100.0 + n
                    )
                )
            for back in range(9):
                if rng.random() < 0.45:
                    session.add(
                        DailySummary(
                            athlete_id=athlete,
                            calendar_date=today - timedelta(days=back),
                            resting_hr=rng.choice([None, 48, 50, 53]),
                        )
                    )
        with agent_sessions() as session:
            seen = {
                (r.sport_group, r.value_type): (round(r.value, 9), r.source, r.valid_from, r.backfilled)
                for r in queries.current_thresholds(session).rows
            }
        expected: dict[tuple[str, str], tuple[float, str, date, bool]] = {}
        with app_sessions() as session:
            for sport in THRESHOLD_SPORTS:
                for kind, resolved in thresholds_at(session, athlete, today, sport).items():
                    if resolved is not None:
                        expected[sport, kind] = (
                            round(resolved.value, 9),
                            resolved.source,
                            resolved.valid_from,
                            resolved.backfilled,
                        )
                        kinds_seen.add((resolved.source, resolved.backfilled))
        assert seen == expected
    # The timelines did exercise every tier.
    assert kinds_seen >= {(s, b) for s in SOURCES for b in (False, True)} | {("daily_summary", False)}


# --- the queries' bounds ---

type DatedQuery = Callable[[Session, date, date], queries.QueryResult[Any]]
DATED: dict[str, DatedQuery] = {
    "sessions": queries.sessions,
    "zone_distribution": queries.zone_distribution,
    "training_load": queries.training_load,
    "weekly_load": queries.weekly_load,
    "recovery_trend": queries.recovery_trend,
    "best_efforts": queries.best_efforts,
}


@pytest.mark.parametrize("name", DATED)
def test_ranges_are_capped_and_fields_reported(agent_sessions: sessionmaker[Session], name: str) -> None:
    query = DATED[name]
    with agent_sessions() as session:
        result = query(session, DAY, DAY + timedelta(days=364))
        assert (result.rows, result.truncated) == ([], False)
        assert result.fields
        with pytest.raises(QueryRefused, match="longer than 365 days"):
            query(session, DAY, DAY + timedelta(days=365))
        with pytest.raises(QueryRefused, match="ends before it starts"):
            query(session, DAY, DAY - timedelta(days=1))


def test_row_limit_keeps_the_newest_and_says_so(
    app_sessions: sessionmaker[Session], agent_sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(queries, "MAX_ROWS", 10)
    with app_sessions.begin() as session:
        athlete = ensure_athlete(session)
        for n in range(12):  # one day, so `/10` to `/12` must sort after `/9`
            add_session(session, athlete, n + 1, DAY, hour=n)
    with agent_sessions() as session:
        result = queries.sessions(session, DAY, DAY)
    assert [r.session_ref for r in result.rows] == [f"2026-03-02/{n}" for n in range(3, 13)]
    assert result.truncated
    assert set(asdict(result.rows[0])) == set(result.fields)


def test_unknown_sport_groups_are_refused(agent_sessions: sessionmaker[Session]) -> None:
    bad: Any = "run' OR true --"
    assert bad not in get_args(queries.LoadGroup.__value__)
    with agent_sessions() as session:
        with pytest.raises(QueryRefused, match="sport group must be one of"):
            queries.training_load(session, DAY, DAY, bad)
        with pytest.raises(QueryRefused, match="sport group must be one of"):
            queries.weekly_load(session, DAY, DAY, bad)
        with pytest.raises(QueryRefused, match="sport group must be one of"):
            queries.current_thresholds(session, bad)


# --- the commands ---


def seed_report(sessions: sessionmaker[Session]) -> None:
    today = datetime.now(UTC).date()
    with sessions.begin() as session:
        athlete = ensure_athlete(session)
        add_session(session, athlete, GARMIN_ID, today)
        session.flush()
        add_load(session, athlete, today, reliable=True, load=123.0)
        add_effort(session, athlete, GARMIN_ID, today, 5000, seconds=1234.0)
        session.add(
            AthleteThreshold(
                athlete_id=athlete, value_type="lthr", sport="all", source="manual", valid_from=today, value=161.0
            )
        )


def test_report_prints_values_to_stdout_only_and_reads_as_the_agent(
    migrated: PgDatabase,
    app_sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seed_report(app_sessions)
    monkeypatch.setenv("AGENT_DATABASE_URL", migrated.agent_url)  # DATABASE_URL stays unset
    with caplog.at_level(logging.DEBUG):
        result = CliRunner().invoke(app, ["report", "--weeks", "2"])
    assert result.exit_code == 0, result.output
    for shown in ("123", "0:20:34", "161.0 bpm", "manual", "no recent data"):
        assert shown in result.stdout
    assert str(GARMIN_ID) not in result.stdout
    assert result.stdout.isascii()
    for value in ("0:20:34", "161.0"):
        assert value not in caplog.text


def test_report_marks_approximate_loads_and_thresholds(
    migrated: PgDatabase, app_sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    today = datetime.now(UTC).date()
    with app_sessions.begin() as session:
        athlete = ensure_athlete(session)
        add_load(session, athlete, today, reliable=False)
        session.flush()
        session.execute(text("UPDATE daily_load SET thresholds_backfilled = true"))
        session.add(
            AthleteThreshold(
                athlete_id=athlete, value_type="lthr", sport="all", source="garmin_zones",
                valid_from=today + timedelta(days=3), value=161.0,
            )
        )  # fmt: skip
    monkeypatch.setenv("AGENT_DATABASE_URL", migrated.agent_url)
    result = CliRunner().invoke(app, ["report"])
    assert result.exit_code == 0, result.output
    monday = today - timedelta(days=today.weekday())
    assert f"approximate, from thresholds carried back: weeks from {monday.isoformat()}" in result.stdout
    assert f"garmin_zones from {(today + timedelta(days=3)).isoformat()} (carried back)" in result.stdout


def test_report_on_an_empty_database(
    migrated: PgDatabase, owner_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_DATABASE_URL", migrated.agent_url)
    result = CliRunner().invoke(app, ["report", "--weeks", "52"])
    assert result.exit_code == 0, result.output
    assert "no data" in result.stdout


def test_report_failure_names_the_error_class_only(
    migrated: PgDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    wrong = re.sub(r"/[^/]+$", "/no_such_database", migrated.agent_url)
    monkeypatch.setenv("AGENT_DATABASE_URL", wrong)
    result = CliRunner().invoke(app, ["report"])
    assert result.exit_code == 1
    assert "report failed: OperationalError" in result.output + caplog.text
    assert "no_such_database" not in result.output + caplog.text


def test_analyze_check_prints_counts_only(
    migrated: PgDatabase, app_sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with app_sessions.begin() as session:
        athlete = ensure_athlete(session)
        add_session(session, athlete, GARMIN_ID, DAY, moving_s=3990)
        add_session(session, athlete, GARMIN_ID + 1, DAY, moving_s=2000)
        add_session(session, athlete, GARMIN_ID + 2, DAY)
    monkeypatch.setenv("DATABASE_URL", migrated.app_url)
    result = CliRunner().invoke(app, ["analyze", "--check"])
    assert result.exit_code == 0, result.output
    counts = json.loads(result.stdout)["check"]
    assert counts["moving_time"] == {"within": 1, "outside": 1, "not_comparable": 1}
    assert counts["hr_zones"] == {"within": 0, "outside": 0, "not_comparable": 3}
    assert set(counts) == {"moving_time", "weighted_power", "power_load", "hr_zones"}

    refused = CliRunner().invoke(app, ["analyze", "--check", "--full"])
    assert refused.exit_code == 2
