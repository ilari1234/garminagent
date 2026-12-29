"""Run Alembic migrations from inside the package (no alembic.ini needed at runtime).

The database URL is handed to Alembic in memory (`Config.attributes`), never written into
an ini file or logged. `app_role` is the least-privilege role the migrations grant data
access to; it must already exist (created by the database's init script or by an operator).
`agent_role` is the role that may read the `agent` schema; if it is created later, the next
`upgrade` grants it.
"""

import logging
from importlib.resources import files

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text

from garminagent.storage.agent_role import AGENT_ROLE, grant_sql
from garminagent.storage.db import make_engine

log = logging.getLogger(__name__)


def alembic_config(url: str, app_role: str, agent_role: str = AGENT_ROLE) -> Config:
    config = Config()
    config.set_main_option("script_location", str(files("garminagent.storage") / "migrations"))
    config.attributes["url"] = url
    config.attributes["app_role"] = app_role
    config.attributes["agent_role"] = agent_role
    return config


def upgrade(url: str, app_role: str, revision: str = "head", *, agent_role: str = AGENT_ROLE) -> None:
    """Migrate, then grant the agent role again: on a database older than the role, migration
    0011 ran before the role existed and granted nothing. A missing role is only a warning: sync
    doesn't need it."""
    command.upgrade(alembic_config(url, app_role, agent_role), revision)
    engine = make_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(grant_sql(agent_role)))
            missing = connection.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'agent')"
                    " AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :role)"
                ),
                {"role": agent_role},
            ).scalar_one()
        if missing:
            log.warning(
                "agent role %s does not exist, so `report` can't connect (docs/operations.md, Adding the agent role)",
                agent_role,
            )
    finally:
        engine.dispose()


def downgrade(url: str, app_role: str, revision: str) -> None:
    command.downgrade(alembic_config(url, app_role), revision)


def check(url: str, app_role: str) -> None:
    """Raise if the models and the migrations disagree."""
    command.check(alembic_config(url, app_role))


def head_revision() -> str | None:
    """The newest migration shipped with this version of the code."""
    return ScriptDirectory.from_config(alembic_config("", "unused")).get_current_head()


def current_revision(url: str) -> str | None:
    engine = make_engine(url)
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()
