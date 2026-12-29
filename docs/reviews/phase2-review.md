# Phase 2 review

Independent review under ADR 0012, done 2026-12-29 by the `reviewer` subagent. It compares phase 2 with what docs/plan.md, ADR 0013, the storage-schema and agent-layer contracts and SECURITY.md say it does. M6a–M6e were read as merged on `origin/main` (0889371). M6f was read as the uncommitted working tree of branch `m6f-agent-read-layer`, based on that commit. Most of the effort went into M6f.

## Verdict

**Done: no high or medium findings.** Every plan and ADR 0013 item for phase 2 is delivered or explicitly deferred, and the code implements the owner's four M6f decisions as written. The agent role reached no table, sequence or raw data in any probe. The SQL that repeats Python rules agreed with the Python.

The eight low findings don't block the milestone. **Fix L1 before M6f's PR**, because migration 0011 shouldn't be edited once applied. L2, L3 and L4 are small and best fixed in the same PR. The rest can be documented or deferred.

This verdict covers the code. The owner's real-data run of `analyze --check` and `report` is still to come, after the merge.

| Part | Verdict | Findings |
|---|---|---|
| M6a thresholds, zones, `renormalize` | Matches ADR 0013 | none |
| M6b per-activity metrics | Formulas confirmed by probe | L5 |
| M6c daily load | Matches; its earlier medium finding is fixed | none |
| M6d best efforts | Matches | L6 (through the agent view) |
| M6e recovery trends | Matches; its earlier medium finding is fixed | none |
| M6f migration 0011, role, grants | Boundary holds; upgrade and downgrade work | L1, L3, L7 |
| M6f typed queries | Bounded and bound | L4, L6, L8 |
| M6f `analyze --check` | Matches the four comparisons and tolerances | none |
| M6f `report` | Matches the decision; doesn't mark approximate values | L2, L8 |
| Docs | Mostly consistent | L4 |

## Scope and method

**Read:**
- CLAUDE.md, ADR 0013 in full, docs/plan.md (data handling, phase 2), both contracts, and the M6c, M6d and M6e reviews.
- The M6f diff and all its new files, and the relevant parts of SECURITY.md, docs/operations.md, docs/aws-deployment.md, OPEN_QUESTIONS.md and the build notes.
- All of `garminagent.analytics`, `renormalize.py`, `parse_hr_zones`, `storage/bootstrap.py`, `db.py`, `migrate.py`, the Alembic env, and the views and grants in migrations 0001, 0008, 0009 and 0011.
- `docs/reviews/` has no file for M6a or M6b, so their analytics code was read in full here.

**Ran**, in a scratch copy outside the repository:
- `uv sync --locked`, `ruff check`, `ruff format --check` (149 files) and `pyright` were all clean.
- `pytest` against a throwaway Postgres 18: **691 passed, 1 skipped** (POSIX permission bits, on Windows).

**The tree moved during the review.** `docker-compose.yml` and SECURITY.md changed after the copy was taken; no source or test file did. The compose change blanks the agent credentials in `scheduler`. I read the new versions and checked that `config` still works with those settings blank.

**Probes**, all on synthetic data:
- 0010 to head without the role, then role created, then `db-upgrade`: the role can read. Down to 0010 and up again: it can still read.
- The new init script on a fresh volume, then `db-upgrade`, `report` and `analyze --check` through the CLI: all worked.
- 18 statements run as the agent role (see L7).
- `agent.weekly_load` against `daily_load_weekly` over 260 random days with several sports: 152 rows, identical in every column once the reliability gate is applied.
- `agent.recovery_trend`: 445 trend codes, none disagreeing with the band shown beside it.
- Formulas: an hour at FTP and an hour at LTHR both give 100, with either coefficient; a constant load of 100 gives fitness 63.65 after 42 days; the 100/300 W square wave gives 221.9 W over a finite hour (221.8 in theory).

**Clean-up:** both containers, their databases and roles, and the scratch copy are removed. Nothing in the worktree was changed. `.env*`, `data/`, the Garmin API and AWS weren't touched, nor were the `garminagent-*` and `m6f-test-pg` containers.

## Findings

| ID | Sev | Finding | Part |
|---|---|---|---|
| L1 | Low | Two agent views depend on every column of `activity`, so later migrations can't drop or retype any of them | Migration 0011 |
| L2 | Low | `report` shows approximate loads and carried-back thresholds without marking them | `report` |
| L3 | Low | `db-upgrade` says nothing when the agent role doesn't exist | `migrate.py` |
| L4 | Low | Docs out of step with the code in five places | Docs |
| L5 | Low | HR zone times have no coverage gate, and agents can't see the coverage | M6b, `zone_distribution` |
| L6 | Low | Missing sessions and best efforts aren't signalled to the caller | Queries, views |
| L7 | Low | "SELECT and nothing else" is stricter than what Postgres enforces | Role |
| L8 | Low | "Today" is the UTC day, while sessions use local dates | `report`, `current_threshold` |

### L1 — Two agent views depend on every column of `activity`

**Evidence.** `NUMBERED` in `20261229_0011_agent_read_layer.py` selects `a.*`, and `session` and `zone_distribution` build on it. Postgres records a dependency on each column. In a probe at head, dropping `vo2max`, `file_status`, `raw_payload_id` or `elevation_gain_m` was refused (`DependentObjectsStillExist`), and so was widening `activity.sport` (`FeatureNotSupported`). No agent view exposes any of them.

**What follows.** A later migration that changes an unrelated `activity` column fails until it drops and recreates both views.

**Fix.** List only the needed columns in `NUMBERED`: the keys, start times, duration, distance, average HR, average power and the two training effects. Do it before 0011 is applied anywhere. A test could drop an unused column inside a rolled-back transaction.

### L2 — `report` doesn't mark approximate values

**Evidence.** `report._weekly` ignores `thresholds_backfilled`, and `report._thresholds` ignores `backfilled`. A probe with a backfilled week and an LTHR valid from three days ahead printed both with no mark; the threshold reads as "from" a future date. The agent-layer contract lists `thresholds_backfilled` among the things a consumer must handle.

**What follows.** The owner may read an approximate load as exact, although `report` is meant to show what an agent sees.

**Fix.** Add a note line for weeks with `thresholds_backfilled`, and "(carried back)" on backfilled thresholds. Cover both in the report test.

### L3 — `db-upgrade` is silent when the agent role is missing

**Evidence.** `grant_sql` only raises a Postgres NOTICE, which nothing logs. Running `db-upgrade` with `DB_AGENT_ROLE` set to a role that doesn't exist exited 0, and its output didn't mention the role.

**What follows.** On an existing volume, a skipped or misspelled role shows up only later, as `report failed: OperationalError`. docs/operations.md does explain that symptom.

**Fix.** After the grant, check `pg_roles` and log a warning that names the role and the docs section. Test both cases.

### L4 — Docs out of step with the code

**Evidence.**
- docs/aws-deployment.md still treats the agent secret as future: "is added once M6f has defined that role", and "two, three once M6f exists" for `db-bootstrap`. `db-bootstrap` now refuses to run without `AGENT_DATABASE_URL`.
- docs/contracts/ingestion.md, *Configuration*, lacks `AGENT_DATABASE_URL` and `DB_AGENT_ROLE`.
- agent-layer.md and SECURITY.md say ranges over 365 days are refused and results hold at most 500 rows. `best_efforts(start=None)` covers all time and has no cap. That is harmless (one row per span) and is in the build notes, but not in the contract.
- The contract doesn't say that `weekly_load` returns only weeks whose Monday is in the range. A range starting midweek leaves out that first week, and the last week may include days after `end`.
- The build notes say a test compares the weekly rollup with the agent view. The test uses only group `all` and doesn't compare `thresholds_backfilled`, or fitness, fatigue, form and ramp, with the rollup. My probe did, and they match.

**What follows.** The B3c session could plan one secret too few, and phase 3 tools could misread a partial range.

**Fix.** Correct the four texts, and extend the rollup test to several groups and all columns.

### L5 — HR zone times have no coverage gate

**Evidence.** `metrics.compute` returns zone seconds whenever any second has HR. HR load, efficiency and the power metrics need 50 % coverage. A probe with HR on 5 % of an hour gave no load but a full zone row of 180 s, all in zone 3. SECURITY.md says "no value without 50 % channel coverage", and `agent.zone_distribution` has no coverage or moving-time column.

**What follows.** An agent could read a few minutes of HR as a session's intensity distribution. It can detect this only by comparing the zone total with `moving_s` from `sessions`. Decoupling isn't affected, because it needs the coverage anyway.

**Fix.** Either gate the zone columns in the agent view at 50 % coverage, or add `hr_coverage` to the view and the allowlist. This is a data-handling choice for the owner. Until then, note it in the contract and correct the SECURITY.md sentence.

### L6 — Missing data isn't signalled

**Evidence.**
- `agent.best_effort` keeps only the newest `algo_version`. In a probe with one recomputed run (300 s) and two older-version runs (200 s and 190 s), the all-time best came back as 300 s, with nothing in the result saying it was incomplete.
- `sessions` leaves out activities that have no metrics row yet, and `truncated` stays false.

**What follows.** After an algorithm bump, all-time bests are understated until the capped recompute finishes, which takes several syncs. Filtering by version was the right choice from the M6d review; the missing part is a signal. For sessions, `activities_pending` in `training_load` shows the gap.

**Fix.** State both in the agent-layer contract, and make `analyze --full` a required step after a best-effort version bump in docs/operations.md. Phase 3 could add a pending count to the tool output.

### L7 — "SELECT on that schema and nothing else" is stricter than Postgres enforces

**Evidence.** As the agent role, these were refused: reading a sequence or `pg_authid`, temporary tables, `COPY ... TO PROGRAM`, server file reads, switching to the app role, and inserting through a view. The suite covers every table and view in `public`. These were allowed, through rights Postgres gives every role:
- `lo_create` and `lo_from_bytea`, which store data.
- `pg_try_advisory_lock` with the sync's own key, which would make every sync report `already_running` while it is held.
- Reading table and column structure and row-count statistics from the system catalogs.
- Changing its own role settings.

**What follows.** No health data is exposed, and all of this needs free-form SQL, which the typed queries don't allow. It matters if phase 3 ever gives an agent a SQL path.

**Fix.** Reword the contract and the SECURITY.md row to "can read no data outside schema `agent`", and record the advisory lock and large objects as accepted residual risk. Keep the rule that agents never send SQL.

### L8 — "Today" is the UTC day

**Evidence.** `report` uses `datetime.now(UTC).date()`, and `agent.current_threshold` uses `CURRENT_DATE`, which follows the session's time zone setting (confirmed by probe). Sessions carry local dates.

**What follows.** East of UTC, between local midnight and the UTC offset, `report` leaves out a session dated the new local day, and thresholds resolve for the previous day. It corrects itself within hours. `thresholds set` already defaults to the UTC day and says so.

**Fix.** Say "UTC" in the `report` help text, the `current_thresholds` docstring and the contract.

## Phase 2 as a whole

| Item | State |
|---|---|
| M6a–M6f scope in docs/plan.md and ADR 0013 | Delivered |
| Sleep, Body Battery and stress trends | Deferred by owner decision (ADR 0013, M6e) |
| Running load from pace; Minetti coefficients | Deferred (OPEN_QUESTIONS 30) |
| Primary source for the ±0.5 SD factor | Open (OPEN_QUESTIONS 31) |
| Lab test input | Deferred (OPEN_QUESTIONS 40) |
| Ramp limit, tool-call log | Phase 3 (OPEN_QUESTIONS 11, 15) |
| OPEN_QUESTIONS 41 (steady decoupling) | Closed by M6f, matching the owner's rule |

**Earlier medium findings, checked in the code:**
- **M6c M1** (row order changed daily sums): fixed. Loads are summed with `math.fsum` and rows compared at 1e-12.
- **M6e M1** (band flagged most days): fixed. The SD is taken over single days, and the agent view uses the same 0.5 factor.
- **M6d** had no medium findings. Its notes for M6f are carried out: activity IDs are left out, 5 s and 15 s power is marked approximate, and versions aren't mixed.

**Owner's decisions on M6f, against the code:**

| Decision | Implemented? |
|---|---|
| Decoupling only with at most 5 % of HR-zone time in zones 4–5; rides also need power; stored values unchanged | Yes, tested at the exact edge |
| Coefficient in no view, output or log; inference accepted | Yes |
| `report`: weekly load (`--weeks`, default 8), recovery, thresholds, 90-day and all-time bests, through the agent role, stdout only | Yes |
| `analyze --check`: four comparisons at ±5 %, ±5 %, ±10 % and ±5 points; dated zone floors only; exit code 0 | Yes, tolerances tested at their edges |

## Contract invariants

| Invariant | Holds? | Evidence |
|---|---|---|
| Agents read no table directly | Yes | Every `public` table and view refused in the suite |
| No GPS, names, Garmin IDs, profile data or weight in agent output | Yes | Exact column allowlist test; view SQL read |
| Fitness, fatigue, form and ramp NULL until reliable | Yes | Daily and weekly views; test and probe |
| Ranges over 365 days refused; at most 500 rows, newest kept | Yes, except all-time best efforts | L4 |
| `current_threshold` matches the resolver | Yes | 40 random timelines in the suite; precedence compared by reading |
| Weekly view matches the rollup | Yes | Probe over several groups |
| Derived data rebuildable; missing means NULL | Yes | 0011 adds no tables |
| Explicit grants; migrations run as a non-superuser owner | Yes | `test_bootstrap.py` runs all migrations that way; `db-bootstrap` adds and verifies CREATE on the database |
| Agent views never nest a `security_invoker` view | Yes | 0011 reads base tables only |
| Linear numbering, next 0012 | Yes | `down_revision = "0010"` |
| Every tool call logged | Not yet due | Phase 3; `QueryResult.fields` is ready for it |

## Security checklist

- **New secret:** the agent role's password. `AGENT_DATABASE_URL` is a `SecretStr`, hidden by `config`, has no default password, and is blanked in the `scheduler` container.
- **New personal data:** none stored. `report` prints health values to stdout only. Its errors carry the exception class only (tested), and `--check` prints counts only.
- **External input:** query arguments are bound, and groups and ranges are refused when invalid. Interpolated names are constants, record fields or validated role names.
- **New dependency, action or image:** none.
- **`/security-review`:** recorded in SECURITY.md as run with no findings; I didn't re-run it. Its statements on grants, `check_tls` and the compose blanks match the code. Its note that `db-bootstrap` doesn't check role memberships is accurate.
- **Threat model:** updated for the agent role, `report` and the inferable coefficient. L5 and L7 each ask for one sentence to be corrected.

## What wasn't checked

- **Real data:** `analyze --check` and `report` on the owner's database are the owner's to run. HR load has no outside comparison, so it rests on hand-computed tests.
- **RDS itself:** only an RDS-like non-superuser master was tested, through the suite.
- **The interactive `\password` step** in docs/operations.md. The equivalent role creation, grant and upgrade were tested.
- **Published sources** cited in ADR 0013 were not fetched again.
- **The phase 1 review's findings** were not rechecked.
- **CI** hasn't run on M6f, because it isn't committed.

## After the review (2026-12-29)

Added by the M6f session, not the reviewer. All eight findings were handled before the PR:

| ID | What was done |
|---|---|
| L1 | Fixed: the views list the `activity` columns they use; a test drops unused ones in a rolled-back transaction |
| L2 | Fixed: `report` names the weeks with approximate load and marks thresholds "(carried back)" (tested) |
| L3 | Fixed: `db-upgrade` logs a warning when the agent role is missing (tested) |
| L4 | Fixed: the texts are corrected, and the rollup test covers three groups and every column |
| L5 | Fixed in the view: time in HR zones is NULL under 50 % HR coverage, the rule the loads already follow (tested). `activity_metrics` still stores it |
| L6 | Documented in the agent-layer contract, the query docstrings and docs/operations.md; a pending count in tool output is left to phase 3 |
| L7 | Reworded in the contract and SECURITY.md; the residual rights are recorded there as accepted |
| L8 | Documented: days are UTC in `report` and `current_threshold` |
