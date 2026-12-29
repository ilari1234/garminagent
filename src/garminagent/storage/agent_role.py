"""The agent role's name and grants, defined once (ADR 0013): migration 0011, `db-upgrade`, the
settings default and `db-bootstrap` all take them from here.

The role may read the views in schema `agent` and nothing else. The views run with their
owner's privileges (not `security_invoker`), so the role needs no right on any table beneath
them, and a bug in an agent tool can't reach `raw_payload` or `activity_sample`.

The login role is created where its password lives: the compose init script, a documented
one-off command for older volumes, or `db-bootstrap` on RDS. It may therefore appear after
migration 0011 ran, so `migrate.upgrade` applies these grants again on every run.

No garminagent imports here: `garminagent.config` takes the default role name from this module.
"""

import re
from typing import Final

AGENT_ROLE: Final = "garminagent_agent"
AGENT_SCHEMA: Final = "agent"
_ROLE_NAME: Final = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def grant_sql(role: str) -> str:
    """USAGE on the schema and SELECT on its views; a no-op when the role or the schema doesn't
    exist. Idempotent. Role names can't be bind parameters, so the name is validated here."""
    if not _ROLE_NAME.fullmatch(role):
        raise ValueError("invalid agent role name")
    return f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = '{AGENT_SCHEMA}') THEN
            RETURN;
          END IF;
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
            GRANT USAGE ON SCHEMA {AGENT_SCHEMA} TO {role};
            GRANT SELECT ON ALL TABLES IN SCHEMA {AGENT_SCHEMA} TO {role};
          ELSE
            RAISE NOTICE 'role % does not exist; no agent grants applied', '{role}';
          END IF;
        END $$;
        """  # noqa: S608 - role validated above; schema is a constant
