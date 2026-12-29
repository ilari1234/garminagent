# Analytics build notes (phase 2)

What was built for each phase 2 milestone, choices made where
[ADR 0013](../../decisions/0013-analytics-design.md) left room, and what real data showed.
The ADR holds the decisions; this file holds how they were carried out
([ADR 0017](../../decisions/0017-build-notes-out-of-adrs.md)). Each milestone PR adds its own
section. Counts only: this repository is public.

## M6a as built (2026-11-07)

Choices made where ADR 0013 left room. They change no milestone, table or metric
definition above.

- **Threshold sports are `all` or a sport group** (`run`, `ride`, `ski`, `strength`, `other`).
  Garmin's zone sport DEFAULT maps to `all`, RUNNING to `run`, CYCLING to `ride`; SWIMMING and
  ROWING map to no group and stay in `athlete_zones` only (counted as `zones_sports_skipped`).
- **Precedence is by source first, then specificity:** manual for the group, manual for `all`,
  Garmin zones for the group, Garmin zones for `all`, activity values. A manual value for `all`
  therefore outranks Garmin's running zones. Within a source, the latest row on or before the date
  holds; a NULL in a later zones row is not a change.
- **Activity values feed only the sports they describe:** LTHR counts for the activity's own group;
  FTP only from rides (for `ride`), threshold speed only from runs (for `run`). Garmin's FTP is a
  cycling value, and power exists only in ski sessions: carrying it to skiing would produce a wrong
  power load where M6b would otherwise fall back to HR load. The owner can set a ski FTP by hand.
- **Zones are requested with `generateDefaults=false`:** generated (age-based) defaults would
  outrank activity values without being the athlete's.
- **Zone history starts at the first fetch.** `valid_from` is the sync day a change was first
  seen; a second change the same day replaces that day's row. Dates before the first fetch fall
  back to activity values.
- **Derived threshold rows are rebuilt by each `analyze`** from `athlete_zones` and `activity`,
  touching only rows that differ (counts `thresholds_inserted`, `_updated`, `_deleted`). Manual
  rows are never read or written by analytics.
- **`thresholds unset`** was added next to `set` and `list`: without it, a mistaken manual value
  would outrank Garmin's values for good.
- **One range table for every source** (`THRESHOLD_RANGES` in `normalize.py`): LTHR 80–230 bpm, max
  HR 100–250, resting HR 25–120, FTP 30–700 W, threshold speed 0.5–10 m/s. Activity and zone values
  outside become NULL; manual input is refused with exit code 2. `getlactateThresholdSpeed` is
  converted from the spec's cm/ms to m/s. Garmin's TSS (0–2000) and IF (0–3, a fraction) are
  stored as `garmin_tss` and `garmin_if` for cross-checks only.
- **`renormalize` covers all five range datasets and activities**, not only activities, so the
  range checks of ADR 0015 also reach old daily summaries. The newest stored version of each record
  wins; it inserts and updates, never deletes, as a sync does.
- **`renormalize` and `analyze` hold the sync lock** and print `already_running` if a sync holds it,
  so they can't interleave with a sync writing the same rows.
- **The `analyze` step needs no blob store in M6a**; when a later part reads files it gets one from
  `make_blob_store(settings)` (B3a).
- **Migration 0006 grants explicitly**, and a test checks the grants with 0001's default
  privileges revoked.
- What these fields hold on real data is recorded below, under *Real-data findings for M6b*.

## Real-data findings for M6b (2026-11-07)

The real-data check's `thresholds` section (#29) ran on the owner's database after M6a's first
`renormalize activities` and `analyze`. It settles the Garmin questions M6a left open (former
OPEN_QUESTIONS 38). Counts only:

- **Activity threshold fields** across 558 activities: `lactateThresholdBpm` arrives on 3 runs with
  2 distinct values. These are the runs where the watch detected a lactate threshold, not a profile
  value copied into every activity, and they are change points in the timeline as built.
  `getlactateThresholdSpeed` and `maxFtp` never arrive, and no other spelling of a threshold key
  does either. The cm/ms conversion therefore stays unconfirmed, but no phase 2 metric uses
  threshold speed (running load is HR-only).
- **`intensityFactor` and `trainingStressScore`** arrive on 15 ski sessions, which are exactly the
  ski sessions with power. Every IF value is on the fraction scale, so `garmin_if` parsing is right.
  These 15 sessions are what `analyze --check` can compare power load against.
- **HR zones** (`generateDefaults=false`) return one zone set: DEFAULT, method `HR_MAX`, all five
  floors, max HR and LTHR. Resting HR is null because the account has Garmin's resting-HR
  auto-update on (`restingHrAutoUpdateUsed`, a key M6a doesn't parse). The timeline therefore holds
  max HR and LTHR for `all` from 2026-11-07 on, and nothing from zones before that.
- **No ride has power**, which confirms the 2026-11-03 finding.

Consequences for M6b. HR load needs max HR, resting HR and LTHR valid on the activity date (HR reserve
fraction, scaled so 1 h at LTHR = 100):

- **Resting HR has no threshold source.** Zones don't carry it and activities never do. The daily
  summaries carry it on every synced day. Decided in ADR 0013, *Owner's decisions on M6b's inputs*.
- **History before the first zones fetch has no max HR**, and LTHR only for runs from the first
  detection on. Without more input, HR load would be "none" for nearly all of the two-year history,
  and fitness needs 126 days of it (see *Consequences*). Decided in ADR 0013, *Owner's decisions on M6b's inputs*.
- **Ski power load needs a ski FTP set by hand** (`thresholds set ftp … --sport ski`). Without one,
  ski sessions use HR load like everything else.

## M6b as built (2026-11-09)

`activity_metrics` (migration 0007) holds one row per activity, written by the `analyze` step's
third part (`garminagent.analytics.activity_metrics`, formulas in `analytics/metrics.py`).
Choices made where ADR 0013 left room; they change no milestone or table.

- **The gap rule, exactly.** A sample covers the seconds until the next sample when that gap is at
  most 10 s, carrying its values; before a longer gap (a pause) and at the end it covers its own
  second only, so 3600 samples at 1 Hz are an hour. "Moving time" (`moving_s`) is time not paused
  by this rule; a standstill the watch kept recording counts as moving. Seconds whose covering
  sample lacks a value stay empty, never filled from a neighbour.
- **Coverage gates every channel at 50 % of moving time** (`MIN_COVERAGE`): weighted power and
  the power metrics need power on half the seconds, HR load and efficiency need HR on half.
  Missing seconds are not extrapolated, so HR load with 60 % coverage counts only those seconds.
  Coverages are stored as fractions.
- **Weighted power** windows cross neither pauses nor seconds without power. It is reported for
  any group, but **intensity, power load and power levels are never computed for runs**, even with
  power and a manual FTP for `all`: running load is HR-only in phase 2.
- **Power load uses moving time** as `s`. Power levels count each second's own power with
  inclusive upper bounds at 55, 75, 90, 105, 120 and 150 % of FTP.
- **HR load**: x is floored at 0 (HR below resting adds nothing) and not capped at 1 (HR above a
  stale max HR still counts). No HR load without max HR, resting HR and LTHR, a positive reserve
  and LTHR above resting.
- **Chosen load**: power load if computed, else HR load if computed, else none
  (`load_method` `power`, `hr`, `none`). An activity without samples (no FIT file yet, or a file
  that couldn't be used) gets a row with `moving_s` NULL and no load; the row is recomputed when a
  file is parsed.
- **HR zones** use Garmin's floors from `athlete_zones`: the group's own zone sport (RUNNING for
  runs, CYCLING for rides) before DEFAULT, latest row on or before the day, only rows with all
  five floors. Zone 0 (below zone 1) is stored too, so zone seconds add up to the seconds with HR.
  Dates before the first zones fetch use the first fetch's floors (the owner's backward fill,
  applied to floors as to thresholds) and set `thresholds_backfilled`.
- **3-zone split**: below zone 3 is low, zone 3 mid, zones 4–5 high, from HR zones only. A
  convention: Garmin's HR zones don't mark LT1 and LT2 (OPEN_QUESTIONS 40 would give real ones).
- **Efficiency factor** is mean output over mean HR on the seconds having both: power (W) when
  power covers half the session, else speed (m/s); `ef_basis` says which. Plain mean output, not
  weighted power, so the whole-session value and the decoupling halves use one definition.
- **Decoupling is not gated on steadiness.** No published rule says what "steady" is, so the code
  computes it for every session of at least 60 min moving time with an efficiency factor (first
  600 moving seconds excluded, the rest halved by moving seconds). Consumers must read it only for
  steady aerobic sessions; M6f's agent view does so (ADR 0013, *Owner's decisions on M6f*).
- **Resting HR and backward fill live in the resolver** (`ThresholdTimeline`), so
  `thresholds list --at` shows what the metrics use, including `backfilled` and a
  `daily_summary` source. The fill also applies to resting HR from threshold rows; the daily
  summaries themselves are never filled back.
- **Thresholds recorded** per row: FTP, LTHR, max and resting HR, resting HR's source, the zone
  sport and `valid_from` of the floors, and `thresholds_backfilled` (any of them filled back).
  The HR load coefficient is not stored; it only feeds the fingerprint.
- **The fingerprint** is SHA-256 over the activity's day and sport group, its FIT files (content
  hash, parse status, parser version), the resolved thresholds with their source, sport, date and
  fill flag, the zone floors, the coefficient and `algo_version`. A reader with every other input
  could tell which coefficient was used, but the same reader has HR load and HR samples, which
  tell the same. *Corrected in M6f:* HR load, average HR and the thresholds do reach agents, so
  they could infer it too; the owner accepted that (ADR 0013, *Owner's decisions on M6f*).
- **Cap and order**: `ANALYTICS_MAX_ACTIVITIES` (default 200, at least 1) rows per run, newest
  activities first, in transactions of 25; `analyze --full` has no cap. Counts: `metrics_computed`,
  `metrics_current`, `metrics_pending`, `metrics_no_samples`, `metrics_backfilled`,
  `hr_load_not_configured` (this run), and `load_power`, `load_hr`, `load_none` over all rows. An
  error in one activity's arithmetic is counted under `errors` and skips that activity only.
- **Settings**: `ANALYTICS_TRIMP_B` is a float that must equal 1.92 or 1.67; `config` shows it as
  `set`. Settings validation errors no longer echo the input (`hide_input_in_errors`), so a typo
  can't show which coefficient was meant. `status` lists `hr_load_not_configured` under
  `warnings` while it is unset, and `analyze` logs a warning every run; neither changes health.
- **Deleted activities**: the metrics row cascades from `activity`; there is no reconciliation with
  Garmin (ADR 0013, *Owner's decisions on M6b's inputs*).

## M6c as built (2026-11-12)

`daily_load` (migration 0008) holds one row per day and sport group, rebuilt by the `analyze`
step's fourth part (`garminagent.analytics.daily_load`) from `activity_metrics.load`; the view
`daily_load_weekly` rolls it up per ISO week. The owner's decisions (ramp, range, groups, missing
load, reliability, weeks) are in ADR 0013, *Owner's decisions on M6c*. Choices made where the ADR
left room; they change no milestone or metric definition.

- **Full rebuild, minimal writes.** The series is computed from scratch every run and compared
  with the stored rows; only differing rows are upserted and rows outside the new series are
  deleted, all in one transaction. So `daily_load.updated_at` means "last changed", unlike
  `activity_metrics` (last computed) and the normalized tables (last written). Each day's
  load is summed with `math.fsum`, which is exactly rounded, so the result doesn't depend on the
  order Postgres returns activities in (a running sum of three or more loads did, by about 1e-14,
  which the M6c review caught). Rows are compared with a relative tolerance of 1e-12, so a server
  that rounds `float8` output (a lowered `extra_float_digits`) can't make every row look changed.
- **The activity's own day and group** come from `activity` (local start day, else UTC; the
  current sport key), as in M6b, not from the metrics row, which may be stale until recomputed.
  An activity whose metrics row is stale but not yet recomputed (over the per-run cap) keeps its
  stored load until then; only an activity with no metrics row counts as pending.
- **Each group's series starts on the first activity of any group**, not its own first activity.
  Before a group's first session its rows are zeros, which is what a zero start gives anyway, and
  `history_days` and `fitness_reliable` then mean the same in every group.
- **Groups without any activity get no rows** (no ski rows for an athlete who never skis).
- **`moving_s`** sums the metrics' moving time; activities without samples add 0 seconds but
  still count as `sessions`.
- **The weekly view** is `security_invoker`, so it shows only what the reader may read in
  `daily_load`; its migration revokes 0001's default privileges on it (they cover views too) and
  grants SELECT only. Its fitness, fatigue, form, ramp and `fitness_reliable` are the week's last
  stored day's, so the current week shows the latest values; `days` under 7 marks a partial week.
- **Counts:** `daily_load_days` (days in the series), `daily_load_rows`, `_inserted`,
  `_updated`, `_deleted`, `daily_load_reliable_days`, and over the whole series
  `daily_load_activities_unloaded` and `daily_load_activities_pending`. No value leaves the
  database.
- **Hand-computed tests:** a constant load of 100 gives fitness 63.65 after 42 days, fatigue
  100 × (1 − (6/7)^7) after 7, form 100/42 − 100/7 ≈ −11.90 on day 2 and ramp
  100 × (41/42 − (41/42)^8) ≈ 15.15 on day 8; ramp is NULL for the first 7 days; fitness is
  reliable on day 126. Also tested: the series is identical for any input order, and a first run
  above the 1000-row write batch writes and then leaves every row.

What later work must know:

- **Fitness starts from 0 on the first activity's day.** If an older activity is synced later,
  the series start moves and every row changes once. On real data the first ~126 days are
  `fitness_reliable = false`; agents must not read fitness, form or ramp there (M6f's views can
  filter on it).
- **Ramp has no limit in phase 2.** A phase 3 safety limit on it needs a documented source
  (OPEN_QUESTIONS 11).

## Real-data check for M6c (2026-11-17)

The owner ran `analyze` on the real database after migration 0008, with the series already
written by an earlier run. Counts only:

- **751 days, 4506 rows:** 751 × 6, so `all` plus all five sport groups have activities,
  including `other` (Garmin sport keys not yet grouped; `analyze` lists them under
  `unmapped_sport_keys`).
- **626 reliable days:** 751 − 125, as `fitness_reliable` from day 126 implies.
- **0 inserted, 0 updated, 0 deleted** on the rerun: the full rebuild left every stored row as it
  was, including days with several activities, which confirms the review's M1 fix on real data.
- **0 pending, 3 unloaded:** every activity has metrics; three have no load (no samples, or HR on
  under half the session) and add 0 to their days, consistent with M6b's `load_none`.

## M6d as built (2026-11-22)

`activity_best_effort` (migration 0009) holds one row per activity, kind (`distance`, `power`)
and span (metres or seconds), written by the `analyze` step's fifth part
(`garminagent.analytics.activity_best_efforts`, rules in `analytics/best_efforts.py`). The views
`best_effort_curve` and `best_effort_pb` read it. The owner's decisions (pauses, the spans,
`distance_m`, spike limits, the views) are in ADR 0013, *Owner's decisions on M6d*. Choices made
where the ADR left room; they change no milestone or metric definition.

- **Every span the group is looked for has a row**, with `seconds` or `power_w` NULL when the
  activity doesn't reach it (or has no samples). So every activity has rows (every group has
  power windows), the stored fingerprint tells whether an activity is current without a second
  table, and a NULL reads as "looked for, not reached". The views skip NULL rows.
- **Spans are whole metres**: the half marathon is stored as 21098, the mile as 1609; the
  arithmetic uses the exact distances.
- **The shortest time is exact, not sampled.** Distance against time is piecewise linear within a
  piece, so the minimum lies where the effort starts or ends on a sample; both are tried for
  every sample, with binary search for the other end. A brute-force test checks it on random
  uneven tracks.
- **Distance pieces need two samples with distance.** A sample without `distance_m` breaks the
  track (never filled), as do pauses and counter drops. A spike step keeps its time but adds no
  distance (version 2, below). Time standing still while the watch recorded counts, as in M6b's
  moving time.
- **Power windows** reuse M6b's 1 s expansion and its runs of seconds with power
  (`metrics.channel_runs`, formerly private), so a window crosses neither a pause nor a second
  without power; there's no coverage gate, since a window is whole or absent. Runs get power
  windows too (only running *load* is HR-only).
- **The fingerprint** is SHA-256 over the activity's day and sport group, its FIT files (content
  hash, parse status, parser version) and its own `algo_version` (`BEST_EFFORT_ALGO_VERSION`).
  Thresholds aren't inputs, so a threshold change recomputes metrics but not best efforts. An
  activity's rows are deleted and inserted together, since a new sport group changes its spans.
- **Cap**: the same `ANALYTICS_MAX_ACTIVITIES` as the metrics, applied separately, newest first,
  in transactions of 25; `analyze --full` has no cap. After the upgrade, every activity is
  pending once.
- **Ties** go to the earlier date, then the lower activity ID. The PB view's previous best is the
  best set on an earlier day, so a second effort on the PB's own day isn't a previous best.
- **The curve's periods** count back from `CURRENT_DATE` when the view is read, in the session's
  time zone: `period_days` 42 covers today and the 41 days before; NULL is all time.
- **Counts:** `best_effort_computed`, `_current`, `_pending`, and for this run's computed
  activities `best_effort_with_distance`, `_with_power`, `_spikes` and `_counter_drops`. No value
  leaves the database. `scripts/real_data_check.py` adds a `best_efforts` section: rows and
  reached spans per group, runs and rides with distance samples but no distance effort, and
  implausible efforts (runs faster than 6.5 m/s, rides faster than 16.7 m/s, 5 s power over
  2000 W), which should be 0.

What later work must know:

- **A best effort is only as good as the watch's distance.** Spikes faster than the limits are
  caught; GPS cutting corners or drifting slowly is not, and can't be from the samples alone.
  Indoor and treadmill sessions use the watch's estimated distance.
- **Periods depend on the reader's time zone** near midnight; M6f's typed queries should pass
  the date explicitly if that matters.
- **Short power windows on smart-recorded files are held, not measured.** The gap rule carries a
  sample forward up to 10 s, so one high sample before a gap fills a whole 5 s window. M6f
  shouldn't present 5 s and 15 s power from such files as precise (M6d review, L2).
- **After a `BEST_EFFORT_ALGO_VERSION` bump the views mix versions** until every activity is
  recomputed (`best_effort_pending` > 0): run `analyze --full` after a bump, or have M6f's agent
  views filter on the current version (M6d review, L4).
- **Any decrease in `distance_m` is a counter drop**, even a centimetre. The owner's real-data
  run found none (below), so no tolerance is needed (M6d review, L1, closed).

## Real-data check for M6d (2026-11-22)

The owner ran migration 0009, `analyze --full` and `scripts/real_data_check.py` on the real
database, then a one-off read-only query for spikes per group. Counts only:

- **Every activity computed once:** 370 in the `--full` run plus 200 by the scheduler's sync just
  before it (the per-run cap), 0 pending.
- **0 counter drops** (closes review L1) and **0 implausible** efforts (runs, rides, 5 s power).
- **Runs complete:** all 233 reach 400 m and 1 km, 232 the mile, 226 5 km, 76 10 km, 4 the half
  marathon; none with distance samples lacks a distance effort.
- **Power only on skis:** 15 of 18 ski sessions, matching the samples; no run or ride has power.
- **Spikes are common:** 112 spike steps in 93 of 268 rides, 54 in 44 of 233 runs. With version 1
  each broke the track. Leaving out spike steps and pauses, 154 rides and 94 runs still cover
  10 km, but only 124 and 76 got a 10 km effort: about one in five lost it to the breaks.
- **One sport key not yet grouped:** `lap_swimming` (one activity, counted as `other`).

**Version 2 (owner's decision, same day):** a spike step keeps its time but adds no distance, and
the piece goes on, so efforts across a spike come back, slower than the truth rather than
missing. Pauses still break, as decided. `BEST_EFFORT_ALGO_VERSION` is 2, so every activity is
recomputed once; the owner's rerun should show more rides and runs reaching 10 km (up to the 154
and 94 above, less those cut by pauses).

**The rerun with version 2 (2026-11-23)**, counts only:

- **Rides reaching 10 km: 124 → 149** of the 154 that cover it; the other 5 are cut by pauses.
  Rides with distance samples but no distance effort fell from 144 to 119, now rides shorter
  than 10 km.
- **Runs reaching 10 km: 76, unchanged.** The 18 runs between 76 and 94 cover 10 km only across
  a pause (a stop over 10 s), not across a spike: the spike query summed distance over
  pause-separated pieces. One run now reaches the marathon (0 before), where a spike had cut it.
- **Unchanged:** 139 spike steps, 0 counter drops, 0 implausible, 0 pending (370 computed in the
  run plus 200 by the scheduler's sync before it).

What later work must know: pauses are now the only thing cutting long efforts. If the curves
look too thin, bridging short stops (for example up to 30 s, their time counted) would recover
those runs, but it reverses the owner's first M6d decision and needs a new one.

## M6e as built (2026-11-24)

`daily_recovery` (migration 0010) holds one row per day, rebuilt by the `analyze` step's last
part (`garminagent.analytics.daily_recovery`) from `hrv_summary.last_night_avg` and
`daily_summary.resting_hr`. The definitions are the owner's (ADR 0013, *Owner's decisions on
M6e*). Choices made where the ADR left room:

- **Same rebuild as M6c.** The whole series is computed every run, compared with the stored rows
  at a relative tolerance of 1e-12, and only differing rows are upserted; rows outside the new
  series are deleted, in one transaction. Means and SDs use `math.fsum`, so the result doesn't
  depend on the order rows come back in. The write helpers are copied from `daily_load`, not
  shared, so neither milestone's code changes under the other.
- **The series runs from the first to the last day with either input**, not to "today", so no
  timezone setting decides where it ends, as in M6c. Days inside the range with no night stay
  as rows with lower day counts.
- **The band changed once during the build.** It was first built from the SD of the 7-day means
  in the baseline (after the TrainingPeaks summary in ADR 0013); the review's M1 showed it flags
  about two days in three when nothing changes, and the owner chose the SD of single days, as
  first built. `algo_version` stayed 1, because no row was ever stored with the other rule.
- **An HRV of 0 ms is dropped** before the log. Parsing range-checks it away already; the guard
  keeps `log(0)` out if that ever changes.
- **CHECK constraints** keep trend codes to `below`, `within`, `above` and make a trend exist
  exactly when its recent mean, baseline mean and SD do, so a reader can never see a flag
  without what it was computed from.
- **The analyze part runs last**, after best efforts. It reads only wellness tables, so its place
  in the order doesn't matter, and a failure in it can't hold up the activity metrics.
- **Counts:** `daily_recovery_days`, `_inserted`, `_updated`, `_deleted`, `_hrv_days`,
  `_rhr_days`, `_hrv_flagged_days`, `_rhr_flagged_days`. How the flags split (below, within,
  above) is not in `analyze`'s counts, which reach `sync_run` and the logs; the real-data check
  prints it in the owner's terminal, with a cross-count against Garmin's HRV status code.
- **Hand-computed tests:** with value = day index, day 80's baseline is days 14..73, mean 43.5
  and sample SD √305; alternating 48/52 bpm nights give a baseline of 50 with SD 2·√(60/59) and a
  band of 50 ± 1.008; alternating 40/60 ms HRV gives a band of 44.2–54.3 ms; a spike on day 59 is
  in the baseline from day 66 to day 125; with nights every day the first flag comes on day 36;
  minimums of 4 and 30 at the edges; both measures' CHECK constraints are refused in the
  database (Alembic's drift check doesn't compare them); the series is identical for any input
  order.
- **Expected flag share** (synthetic steady nights, 2026-11-24, in ADR 0013): 17–25 % of
  flagged days are `below` or `above` with nothing changing, and a sustained 10 % HRV drop is
  caught within 2 to 9 days. That is a floor for pure noise: real nightly series drift and
  resemble the night before, so they flag more often, and the share alone is no verdict.
- **Real-data check (2026-11-24):** the owner ran `analyze` and the real-data check after the
  merge; the series and flags behaved as defined. Its counts are wellness data and stay out of
  this public repository (owner's decision).

What later work must know:

- **The first 36 days of the series have no flags**, and gaps in wearing the watch push that
  further. M6f's views can filter on the trend being non-NULL.
- **Flags are frequent.** About one in five is noise even on steady synthetic data, and real
  series flag more often. Agents should look for flags that last, not single days.
- **The flags are not training limits.** A phase 3 rule built on them needs a documented source,
  and ±0.5 SD itself rests on a secondary source until OPEN_QUESTIONS 31 is closed.

## M6f as built (2026-12-29)

The agent read layer: schema `agent` with seven views (migration 0011), the role
`garminagent_agent` (`garminagent.storage.agent_role`), typed queries
(`garminagent.analytics.queries`), `analyze --check` (`analytics/check.py`) and `report`
(`analytics/report.py`). The owner's decisions (decoupling, the coefficient, `report`, the
tolerances) are in ADR 0013, *Owner's decisions on M6f*. Choices made where the ADR left room:

- **The agent views read base tables, not the rollup views.** `daily_load_weekly` and the best
  effort views are `security_invoker`, and such a view still checks the calling role when it is
  read through another view, so the agent role would be refused. The weekly rollup is therefore
  written twice; a test compares every column for three groups. The views have `security_barrier`.
- **`db-upgrade` grants the agent role on every run**, not only in migration 0011. A database older
  than the role ran 0011 without it; creating the role and running `db-upgrade` again is enough.
- **`db-bootstrap` gives the schema owner CREATE on the database**, or `CREATE SCHEMA agent` would
  fail on RDS, where the owner isn't a superuser. It now requires `AGENT_DATABASE_URL` too, so a
  missing agent secret fails loudly instead of leaving the role out.
- **`DB_AGENT_ROLE` is a setting**, like `DB_APP_ROLE`, with its default from `agent_role.py`: roles
  are shared by a whole server, so tests need a name of their own.
- **One athlete:** the views have no `athlete_id`, so they show the first athlete only, as the
  commands do. Two athletes would otherwise be mixed without a trace.
- **Session numbers count every activity of the day**, also those without metrics yet, which aren't
  listed. The number doesn't change when metrics arrive.
- **Best efforts are one row per session and span**, not the curve and PB views: the query takes
  explicit dates, so the reader's time zone doesn't decide what "the last 90 days" covers, and one
  view serves both ranges and all-time bests. All time isn't capped: it returns one row per span.
- **`current_threshold` repeats the resolver in SQL**, for today only, because the agent role can't
  read the tables the Python resolver needs. A test compares the two on 40 random timelines and
  checks that every source, the daily resting HR and the backward fill came up.
- **Garmin's sport key, event type and elevation are left out** of `session`: docs/plan.md doesn't
  list them, and the sport group is enough.
- **Time in HR zones is NULL in the agent view under 50 % HR coverage** (phase 2 review, L5). M6b
  stores zone seconds for any HR at all; the view applies the rule every load already follows, so
  a few minutes of HR never read as a session's distribution.
- **HR zone shares in `--check` leave out time below zone 1**, which Garmin doesn't report.

What later work must know:

- **A `session_ref` can move:** an earlier session that syncs late renumbers its day. Phase 3 plans
  that point at a session should store its date and sport as well.
- **`QueryResult.fields` is ready for the tool call log**, which phase 3 still has to build
  (OPEN_QUESTIONS 15). Nothing logs a query today.
- **A new column in an agent view is a data-handling decision:** the allowlist in
  `tests/storage/test_agent_views.py` fails until it is added by hand.
- **`BAND_SD`, the threshold precedence and the weekly rollup are repeated in SQL.** Changing one in
  Python needs a migration that replaces the view.
- **B3c must provide `AGENT_DATABASE_URL`** to the `db-bootstrap` task.
- **HR load has no outside check.** `analyze --check` can't cover it (ADR 0013), so fitness and
  fatigue rest on the hand-computed tests.
- **Real-data check: not run yet.** The owner runs `analyze --check` and `report` after the merge
  (docs/operations.md); only the check's counts come back.
