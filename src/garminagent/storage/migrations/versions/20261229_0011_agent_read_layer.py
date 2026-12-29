"""Phase 2 M6f: the agent read layer, schema `agent`.

Views exposing only what an agent may see (docs/plan.md, data handling; ADR 0013): derived
metrics and per-session summaries. No Garmin IDs, no `athlete_id`, no GPS, names, event types,
weight or Garmin type keys. A session is `session_ref`, its local date and sequence that day.

**The views run with their owner's privileges**, unlike the rollups in `public`: the agent role
has no right on any table. For the same reason they read base tables, never the rollup views: a
`security_invoker` view inside another view still checks the calling role. `security_barrier`
keeps a caller's own functions from seeing rows a view filters out.

Rules held here, so no reader can miss them:

- Fitness, fatigue, form and ramp are NULL until `fitness_reliable`.
- Decoupling is NULL unless at most 5 % of the session's HR-zone time was in zones 4-5, and for
  rides unless it rests on power (owner's decision, 2026-12-29).
- Time in HR zones is NULL when HR covers under half the moving time (MIN_COVERAGE in
  `garminagent.analytics.metrics`, as for every load), so minutes never pass for a whole session.
- Best efforts come from the newest `algo_version` present only; 5 s and 15 s power is marked
  `approximate`, since smart recording can fill the whole window from one sample.
- `current_threshold` repeats the precedence of `garminagent.analytics.thresholds` in SQL, for
  today; `tests/storage/test_agent_views.py` holds the two together.

Only the first athlete's rows are shown, as everywhere in this single-user app: without an
`athlete_id` column, a reader couldn't tell two athletes apart.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-29 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

from garminagent.config import get_settings
from garminagent.storage.agent_role import grant_sql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ONE_ATHLETE = "athlete_id = (SELECT min(id) FROM public.athlete)"

# Sequence numbers count every activity of the day, with or without metrics, so a session keeps
# its reference when its metrics arrive. Columns are listed, not `a.*`: a view depends on every
# column it selects, and `a.*` would stop later migrations from changing unrelated ones.
LOCAL_START = "coalesce(a.start_time_local, a.start_time_utc AT TIME ZONE 'UTC')"
NUMBERED = f"""
    SELECT
        a.athlete_id, a.activity_id, a.duration_s, a.distance_m, a.avg_hr, a.avg_power_w,
        a.aerobic_te, a.anaerobic_te,
        {LOCAL_START}::date AS session_date,
        to_char({LOCAL_START}, 'YYYY-MM-DD') || '/' || row_number() OVER (
            PARTITION BY {LOCAL_START}::date ORDER BY a.start_time_utc, a.activity_id
        ) AS session_ref
    FROM public.activity AS a
    WHERE a.{ONE_ATHLETE}
"""  # noqa: S608 - constants only

SESSION = f"""
WITH numbered AS ({NUMBERED})
SELECT
    n.session_ref,
    n.session_date,
    m.sport_group,
    n.duration_s,
    m.moving_s,
    n.distance_m,
    n.avg_hr,
    CASE WHEN n.duration_s > 0 THEN n.distance_m / n.duration_s END AS avg_speed_mps,
    n.avg_power_w,
    m.weighted_power_w,
    n.aerobic_te,
    n.anaerobic_te,
    m.load,
    m.load_method,
    m.efficiency_factor,
    m.ef_basis,
    CASE
        WHEN m.three_zone_high_s <= 0.05 * nullif(m.three_zone_low_s + m.three_zone_mid_s + m.three_zone_high_s, 0)
            AND (m.sport_group <> 'ride' OR m.ef_basis = 'power')
        THEN m.decoupling
    END AS decoupling,
    m.thresholds_backfilled
FROM numbered AS n
JOIN public.activity_metrics AS m USING (athlete_id, activity_id)
"""  # noqa: S608 - constants only

ZONE_DISTRIBUTION = f"""
WITH numbered AS ({NUMBERED})
SELECT
    n.session_ref,
    n.session_date,
    m.sport_group,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.hr_zone_0_s END AS hr_zone_0_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.hr_zone_1_s END AS hr_zone_1_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.hr_zone_2_s END AS hr_zone_2_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.hr_zone_3_s END AS hr_zone_3_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.hr_zone_4_s END AS hr_zone_4_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.hr_zone_5_s END AS hr_zone_5_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.three_zone_low_s END AS three_zone_low_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.three_zone_mid_s END AS three_zone_mid_s,
    CASE WHEN m.hr_coverage >= 0.5 THEN m.three_zone_high_s END AS three_zone_high_s,
    m.power_level_1_s, m.power_level_2_s, m.power_level_3_s, m.power_level_4_s,
    m.power_level_5_s, m.power_level_6_s, m.power_level_7_s,
    m.thresholds_backfilled
FROM numbered AS n
JOIN public.activity_metrics AS m USING (athlete_id, activity_id)
"""  # noqa: S608 - constants only

TRAINING_LOAD = f"""
SELECT
    calendar_date,
    sport_group,
    load,
    sessions,
    moving_s,
    activities_unloaded,
    activities_pending,
    thresholds_backfilled,
    CASE WHEN fitness_reliable THEN fitness END AS fitness,
    CASE WHEN fitness_reliable THEN fatigue END AS fatigue,
    CASE WHEN fitness_reliable THEN form END AS form,
    CASE WHEN fitness_reliable THEN ramp END AS ramp,
    fitness_reliable
FROM public.daily_load
WHERE {ONE_ATHLETE}
"""  # noqa: S608 - constants only

# daily_load_weekly's rollup, over the table itself (see the docstring), with the same gate.
WEEKLY_LOAD = f"""
WITH weeks AS (
    SELECT
        date_trunc('week', calendar_date::timestamp)::date AS week_start,
        sport_group,
        count(*)::integer AS days,
        sum(load) AS load,
        sum(sessions)::integer AS sessions,
        sum(moving_s)::integer AS moving_s,
        sum(activities_unloaded)::integer AS activities_unloaded,
        sum(activities_pending)::integer AS activities_pending,
        bool_or(thresholds_backfilled) AS thresholds_backfilled,
        max(calendar_date) AS last_day
    FROM public.daily_load
    WHERE {ONE_ATHLETE}
    GROUP BY 1, 2
)
SELECT
    w.week_start,
    w.sport_group,
    w.days,
    w.load,
    w.sessions,
    w.moving_s,
    w.activities_unloaded,
    w.activities_pending,
    w.thresholds_backfilled,
    CASE WHEN d.fitness_reliable THEN d.fitness END AS fitness,
    CASE WHEN d.fitness_reliable THEN d.fatigue END AS fatigue,
    CASE WHEN d.fitness_reliable THEN d.form END AS form,
    CASE WHEN d.fitness_reliable THEN d.ramp END AS ramp,
    d.fitness_reliable
FROM weeks AS w
JOIN public.daily_load AS d
    ON d.{ONE_ATHLETE} AND d.calendar_date = w.last_day AND d.sport_group = w.sport_group
"""  # noqa: S608 - constants only

BEST_EFFORT = f"""
SELECT
    activity_date AS session_date,
    sport_group,
    kind,
    span,
    seconds,
    power_w,
    (kind = 'power' AND span <= 15) AS approximate
FROM public.activity_best_effort
WHERE {ONE_ATHLETE}
    AND (seconds IS NOT NULL OR power_w IS NOT NULL)
    AND algo_version = (SELECT max(algo_version) FROM public.activity_best_effort)
"""  # noqa: S608 - constants only

# HRV back in ms; the band is the baseline mean +/- 0.5 SD that the trend codes were judged by
# (BAND_SD in garminagent.analytics.daily_recovery).
RECOVERY_TREND = f"""
SELECT
    calendar_date,
    hrv_days,
    exp(hrv_ln_mean) AS hrv_ms,
    hrv_baseline_days,
    exp(hrv_baseline_ln_mean) AS hrv_baseline_ms,
    exp(hrv_baseline_ln_mean - 0.5 * hrv_baseline_ln_sd) AS hrv_band_low_ms,
    exp(hrv_baseline_ln_mean + 0.5 * hrv_baseline_ln_sd) AS hrv_band_high_ms,
    hrv_trend,
    rhr_days,
    rhr_mean AS rhr_bpm,
    rhr_baseline_days,
    rhr_baseline_mean AS rhr_baseline_bpm,
    rhr_baseline_mean - 0.5 * rhr_baseline_sd AS rhr_band_low_bpm,
    rhr_baseline_mean + 0.5 * rhr_baseline_sd AS rhr_band_high_bpm,
    rhr_trend
FROM public.daily_recovery
WHERE {ONE_ATHLETE}
"""  # noqa: S608 - constants only

# Tier 1: a dated value, by source, then the group's own row before `all`, then the latest.
# Tier 2: resting HR from the 7 daily summaries before today, at least 3 of them.
# Tier 3: the type's earliest row carried back, the group's own before `all`.
CURRENT_THRESHOLD = f"""
WITH groups (sport_group) AS (
    VALUES ('all'), ('run'), ('ride'), ('ski'), ('strength'), ('other')
), timeline AS (
    SELECT
        g.sport_group, t.value_type, t.value, t.source, t.valid_from,
        (t.sport = 'all')::integer AS general,
        CASE t.source WHEN 'manual' THEN 0 WHEN 'garmin_zones' THEN 1 ELSE 2 END AS source_rank,
        t.valid_from - DATE '2000-01-01' AS day_number
    FROM public.athlete_threshold AS t
    JOIN groups AS g ON t.sport IN (g.sport_group, 'all')
    WHERE t.{ONE_ATHLETE}
), resting AS (
    SELECT avg(resting_hr)::double precision AS value
    FROM public.daily_summary
    WHERE {ONE_ATHLETE}
        AND calendar_date BETWEEN CURRENT_DATE - 7 AND CURRENT_DATE - 1
        AND resting_hr IS NOT NULL
    HAVING count(*) >= 3
), candidates AS (
    SELECT
        sport_group, value_type, value, source, valid_from, false AS backfilled,
        1 AS tier, source_rank AS k1, general AS k2, -day_number AS k3
    FROM timeline
    WHERE valid_from <= CURRENT_DATE
    UNION ALL
    SELECT g.sport_group, 'resting_hr', r.value, 'daily_summary', CURRENT_DATE - 1, false, 2, 0, 0, 0
    FROM groups AS g CROSS JOIN resting AS r
    UNION ALL
    SELECT sport_group, value_type, value, source, valid_from, true, 3, general, day_number, source_rank
    FROM timeline
    WHERE valid_from > CURRENT_DATE
)
SELECT DISTINCT ON (sport_group, value_type)
    sport_group, value_type, value, source, valid_from, backfilled
FROM candidates
ORDER BY sport_group, value_type, tier, k1, k2, k3
"""  # noqa: S608 - constants only

VIEWS = {
    "session": SESSION,
    "zone_distribution": ZONE_DISTRIBUTION,
    "training_load": TRAINING_LOAD,
    "weekly_load": WEEKLY_LOAD,
    "best_effort": BEST_EFFORT,
    "recovery_trend": RECOVERY_TREND,
    "current_threshold": CURRENT_THRESHOLD,
}


def upgrade() -> None:
    op.execute("CREATE SCHEMA agent")
    for name, query in VIEWS.items():
        op.execute(f"CREATE VIEW agent.{name} WITH (security_barrier = true) AS {query}")
    op.execute(grant_sql(_agent_role()))


def downgrade() -> None:
    for name in reversed(VIEWS):
        op.execute(f"DROP VIEW agent.{name}")
    op.execute("DROP SCHEMA agent")


def _agent_role() -> str:
    config = op.get_context().config
    role = config.attributes.get("agent_role") if config is not None else None
    return role if isinstance(role, str) else get_settings().db_agent_role
