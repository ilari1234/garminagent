# Agent layer contract

**State: the read layer is built (M6f); the rest is decided in part.** Rules marked **Required** come from accepted decisions
(ADR 0006, ADR 0007) and bind whatever design phase 3 picks. Items marked **Built (M6f)** come from
the accepted phase 2 plan (ADR 0013). Items marked **Open** are in OPEN_QUESTIONS.

## Read boundary: analytics to agents

**Required**

- Agents see derived metrics through tools only, never tables, files or raw data.
- Tool output never contains GPS or tracks, activity names or descriptions, profile data, Garmin IDs
  or credentials.
- Weight and body composition, nutrition, hydration and menstrual data are off unless enabled in
  config.
- Every tool call is logged: tool, arguments, returned payload size and fields, timestamp.
- Tool output is data, never instructions.

**Built (M6f)**

- **Schema `agent`** (migration 0011): the views `session`, `zone_distribution`, `training_load`,
  `weekly_load`, `best_effort`, `recovery_trend` and `current_threshold`. They run with their
  owner's privileges and read base tables, so the reader needs no right on any table.
- **Role `garminagent_agent`**: it can read no data outside that schema and write to no table, so a
  tool bug can't reach `raw_payload` or `activity_sample`. PostgreSQL still gives it what every role
  has (system catalogs, advisory locks, large objects), so agents must never send SQL themselves. Name and grants are defined in `storage/agent_role.py`. It
  connects through `AGENT_DATABASE_URL`; `db-bootstrap` creates it on RDS.
- **`analytics.queries`** is what tools call: typed records, ranges over 365 days refused (not cut),
  at most 500 rows with the newest kept and `truncated` set (`best_efforts` can also cover all time:
  one row per span), and in `fields` the names sent, ready
  for the tool call log. `QueryRefused` messages are safe to show an agent.
- **Sessions are referred to as `2026-10-12/1`** (local date and sequence that day), never by Garmin
  ID. An earlier session that syncs late renumbers that day, so a stored reference (a phase 3 plan)
  must not rely on it alone.
- **An exact allowlist of view columns** (`tests/storage/test_agent_views.py`): a new column fails
  the test until it is added by hand, which is a data-handling decision.

What the views hold back, so every consumer gets the same rule:

- Fitness, fatigue, form and ramp are NULL until `fitness_reliable` (126 days).
- Decoupling is NULL unless the session was steady, and for rides unless it rests on power
  (ADR 0013, *Owner's decisions on M6f*).
- Time in HR zones is NULL when HR covers under half the session.
- Best efforts come from the newest algorithm version only; 5 s and 15 s power is `approximate`.

What a result leaves out without `truncated` saying so:

- `sessions` and `zone_distribution` list only activities with metrics; `activities_pending` in
  `training_load` counts the others.
- `weekly_load` returns weeks whose Monday is in the range: a week begun before `start` is missing,
  and the last week may include days after `end`.
- After a best-effort algorithm change, `best_efforts` covers only the activities recomputed so far.

"Today" in `current_threshold` is the database's day, UTC; sessions carry local dates.

What a consumer must still handle: NULL means not computable, never 0; `activities_unloaded` and
`activities_pending` mark load that is missing; `thresholds_backfilled` marks approximate load;
recovery flags are noisy trends, not limits; HR load under-scores short hard intervals. The HR load
coefficient is in no field, but could be inferred from them (accepted, same section of ADR 0013).

**Planned tools** (phase 3 designs the final set)

| Tool | Returns |
|---|---|
| `training_load` | Daily load, fitness, fatigue, form |
| `weekly_summary` | Weekly rollup |
| `sessions` | Per-session summary: date, sport, duration, distance, load, TE, average HR, pace, power |
| `zone_distribution` | Time in HR zones and power levels, per session |
| `best_efforts` | Curves and bests by range and sport |
| `recovery_trend` | HRV and resting HR trends against their baselines, with flags, from `daily_recovery` (M6e). Sleep, Body Battery and stress trends aren't computed; phase 3 design decides whether to add them (ADR 0013, *Owner's decisions on M6e*) |
| `current_thresholds` | Thresholds in effect |

Weight isn't exposed.

## Model boundary: tools to Bedrock

**Required:** Bedrock in the EU with retention `none` verified before any prompt, global inference
denied, `none` set in all six `eu.` destination Regions (ADR 0008). Credentials never in prompts.
**Open:** framework,
transport and model per agent.

## Write boundary: agents to plans

**Required**

- **One write path.** A single function stores a plan version. No other agent-reachable code writes
  to the database.
- **Validated before storage:** schema, then plausibility, then safety limits. All are code. A failed
  plan isn't stored as usable; the agent gets a structured reason.
- **Append-only versions**, each with the inputs it was based on and the reasoning shown to the owner.
- **Approval:** only the owner's explicit action makes a version active. No agent tool can do this.
- **Bounded:** iteration and token caps per run.
- **No shell, code or general tools.**

**Open:** plan schema, lifecycle states, limit values, how adjustments relate to versions, where the
tool log lives (OPEN_QUESTIONS 10–15).

## Tests a phase 3 implementation must have

- Agent role can't SELECT raw or normalized tables.
- Field allowlist over all tool outputs.
- A plan breaking each safety limit is rejected, whatever the model says.
- No agent tool can activate a plan.
- A prompt-injection case (design open).
- Tool call log written for every call, with no health values in application logs.
