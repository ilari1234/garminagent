#!/bin/sh
# Runs once, when the compose Postgres volume is first initialized. Creates the app's
# least-privilege login role and the agent role (reads schema `agent` only); grants come from the migrations (run as the owner).
set -eu

: "${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set}"
: "${AGENT_DB_PASSWORD:?AGENT_DB_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_password="$APP_DB_PASSWORD" -v agent_password="$AGENT_DB_PASSWORD" -v db_name="$POSTGRES_DB" <<'EOSQL'
CREATE ROLE garminagent_app LOGIN PASSWORD :'app_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE garminagent_agent LOGIN PASSWORD :'agent_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
REVOKE ALL ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO garminagent_app, garminagent_agent;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
EOSQL
