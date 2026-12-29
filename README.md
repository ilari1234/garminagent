# garminagent

AI-assisted training planning on Garmin Connect data: agents create, update and evaluate
training plans for off-season training and events (half marathon to ultra, road and gravel
cycling), using your history from the Garmin Connect Personal API.

See [PROJECT_STATE.md](PROJECT_STATE.md) for where the project stands,
[docs/plan.md](docs/plan.md) for decisions, architecture and milestones,
[decisions/](decisions/README.md) for the reasoning behind them,
[SECURITY.md](SECURITY.md) for the threat model, controls and routines, and
[CLAUDE.md](CLAUDE.md) for the rules AI-assisted sessions follow, and
[docs/operations.md](docs/operations.md) for running it day to day.

## Requirements

- [uv](https://docs.astral.sh/uv/) 0.14.0 exactly (pinned by `required-version` in `pyproject.toml`;
  `uv self update 0.14.0`). uv installs Python 3.15 itself.
- Docker with Compose v2

## Setup

```bash
uv sync
cp .env.example .env   # then fill in GARMIN_PERSONAL_API_KEY
```

Create the key in Garmin Connect web on the Personal API Key page. It is shown only once.
`.env` is gitignored and never leaves your machine.

## Usage

```bash
uv run garminagent --help
uv run garminagent config      # effective settings, secrets masked
uv run garminagent db-check    # can we reach Postgres?
uv run garminagent auth-check  # does the Garmin API key work? (prints only the token expiry)
uv run garminagent db-upgrade  # apply migrations (as the schema owner)
uv run garminagent db-bootstrap  # RDS only: create the owner, app and agent roles with the master login
uv run garminagent sync       # fetch new Garmin data (resumable; re-run until complete)
uv run garminagent schedule   # sync now and then on a schedule (what the compose scheduler runs)
uv run garminagent status     # sync health; --max-age-hours N for health checks
uv run garminagent sync --since 2019-01-01  # extend history backwards
uv run garminagent parse-fit  # (re)parse downloaded FIT files; no Garmin requests
uv run garminagent renormalize activities  # re-parse stored responses after an upgrade; no Garmin requests
uv run garminagent analyze    # sport groups, thresholds, per-activity metrics, daily load; --full lifts the cap
uv run garminagent analyze --check  # counts: our metrics against Garmin's own values
uv run garminagent report     # load, recovery, thresholds, best efforts (real values: terminal only)
uv run garminagent thresholds list --at 2026-11-01 --sport run  # thresholds in effect, with sources
uv run garminagent thresholds set ftp 250 --sport ride  # a manual value outranks Garmin's
uv run garminagent purge-data --yes  # delete ALL stored data (rows and files)
```

With Docker:

```bash
docker compose up -d                 # db, migrations, and the scheduler (syncs every 6 h)
docker compose run --rm app status   # last run, synced ranges, pending files
docker compose run --rm app sync     # one run now
```

`sync` fetches HR zones (once a day), daily summaries (including stress and Body Battery), sleep,
HRV and weight, then activities, then activity files, within a request budget per run (`SYNC_MAX_REQUESTS`,
at least 10). A long backfill therefore takes several runs; each run
continues where the last one stopped and prints a JSON report (counts only). Exit codes:
`0` complete or stopped at the budget, `75` Garmin rate limited (try later), `1` error.
Command output goes to stdout, logs to stderr.

At the end of every run, `sync` also parses newly downloaded FIT files into per-second
samples and laps (no GPS), then runs the `analyze` step (counts in the report under
`analytics`; it never fails the run). `parse-fit` and `analyze` each do only their step. See
docs/operations.md for thresholds and `renormalize`.

FIT decoding uses Garmin's `garmin-fit-sdk` under the *FIT Protocol License Agreement*; by
using this project you use the SDK under those terms. Built images contain the SDK and must
not be published (see SECURITY.md).

Postgres has three roles: `garminagent` owns the schema and runs migrations, `garminagent_app`
(what the app connects as) can only read and write data, and `garminagent_agent` (what `report`
and, later, agents connect as) can only read the views in schema `agent`. The last two are
created by `docker/postgres/init` when the database volume is first initialized; for a volume
older than the agent role, see docs/operations.md (Adding the agent role).
On RDS, which has no init script, `db-bootstrap` creates the roles instead (docs/operations.md,
Moving to AWS).
There are no default passwords: set `POSTGRES_PASSWORD`, `APP_DB_PASSWORD` and `AGENT_DB_PASSWORD` in `.env` first
(see `.env.example`); compose refuses to start without them.

## Configuration

All settings come from environment variables (or `.env`):

| Variable | Default | Purpose |
|---|---|---|
| `GARMIN_PERSONAL_API_KEY` | – | Personal API key |
| `GARMIN_API_KEY_EXPIRES` | – | Key expiry date (`YYYY-MM-DD`), for advance warnings |
| `DATABASE_URL` | local Postgres as `garminagent_app`, no password | App connection (data access only), `postgresql+psycopg://…` |
| `MIGRATION_DATABASE_URL` | local Postgres as `garminagent`, no password | Schema owner, used only by `db-upgrade` |
| `DB_APP_ROLE` | `garminagent_app` | Role the migrations grant data access to |
| `AGENT_DATABASE_URL` | local Postgres as `garminagent_agent`, no password | Secret. Read-only connection to the agent views, used by `report` and `db-bootstrap` |
| `DB_AGENT_ROLE` | `garminagent_agent` | Role that may read schema `agent` only |
| `DB_REQUIRE_VERIFY_FULL` | `false` | `true` refuses a non-local database URL without `sslmode=verify-full` (set on AWS) |
| `DB_MASTER_USERNAME`, `DB_MASTER_PASSWORD` | – | Secrets. RDS master login, used only by `db-bootstrap` |
| `DATA_DIR` | `data` (`/data` in the image) | Raw activity files (`DATA_DIR/blobs`) with the local backend |
| `BLOB_BACKEND` | `local` | `local` (under `DATA_DIR/blobs`) or `s3` |
| `BLOB_S3_BUCKET` | – | Bucket for `BLOB_BACKEND=s3`; region and credentials come from the default AWS chain (the ECS task role), never from settings |
| `SYNC_START_DATE` | two years ago | Oldest date to backfill (`YYYY-MM-DD`) |
| `SYNC_MAX_REQUESTS` | `300` | Garmin requests per sync run (at 1 req/s, about 5 minutes; minimum 10) |
| `SYNC_REFETCH_DAYS` | `3` | Recent days of daily summaries, sleep, HRV and weight re-fetched each run (Garmin revises them) |
| `SYNC_ACTIVITY_REFETCH_DAYS` | `7` | Recent days of activities re-fetched each run (late uploads, edits) |
| `SCHEDULE_INTERVAL_HOURS` | `6` | `schedule`: time between runs once caught up (minimum 1) |
| `SCHEDULE_CATCH_UP_MINUTES` | `15` | `schedule`: time between runs while a backfill is in progress (minimum 5) |
| `ANALYTICS_TRIMP_B` | – | `1.92` or `1.67` (Banister's coefficients for men, women); required for HR load, never shown or logged |
| `ANALYTICS_MAX_ACTIVITIES` | `200` | Activities' metrics recomputed per run at most (`analyze --full` has no cap; minimum 1) |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `LOG_FORMAT` | `text` (`json` in the image) | `text` or `json` |
| `GARMIN_BASE_URL` | `https://personal.connectapi.garmin.com` | Personal API base URL |
| `GARMIN_MIN_REQUEST_INTERVAL` | `1.0` | Minimum seconds between Garmin requests |
| `GARMIN_MAX_RETRIES` | `4` | Retries on 429, 5xx and network errors before giving up |

## Development

```bash
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest
```

Database tests are marked `integration` and run only when `TEST_DATABASE_URL` is set. Each run
creates and drops its own throwaway database and roles (so the URL needs a role allowed to
create both, like the compose owner) and never touches the real database:

```bash
TEST_DATABASE_URL="postgresql+psycopg://garminagent:$POSTGRES_PASSWORD@127.0.0.1:5432/garminagent" uv run pytest
```
