"""Alembic migration helpers for the local PostgreSQL database."""

from __future__ import annotations

import os
import uuid
import logging

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import and_, create_engine, or_, select, text
from sqlalchemy.orm import Session

from src.runtime_paths import SOURCE_ROOT
from ..models.ecc_models import Character
from ..utils.startup_timing import get_startup_timer
from .config import postgres_search_path


_startup_timer = get_startup_timer()
_UNSET_SCHEMA = object()
_logger = logging.getLogger(__name__)
def _schema_connect_args(postgres_schema: object = _UNSET_SCHEMA) -> dict[str, str]:
    """Return libpq options for the optional isolated runtime schema."""

    schema = os.getenv("POSTGRES_SCHEMA") if postgres_schema is _UNSET_SCHEMA else postgres_schema
    search_path = postgres_search_path(schema if isinstance(schema, str) or schema is None else None)
    return {"options": f"-c search_path={search_path}"} if search_path else {}


def run_migrations(
    sync_database_url: str,
    postgres_schema: str | None | object = _UNSET_SCHEMA,
) -> bool:
    """Run and verify Alembic upgrades against the configured database.

    Runtime code must never silently replace a failed migration with
    ``Base.metadata.create_all``.  That path can leave an apparently usable
    but version-inconsistent database, which is especially dangerous for an
    Enterprise deployment.
    """
    repo_root = SOURCE_ROOT
    alembic_ini = repo_root / "alembic.ini"
    script_location = repo_root / "alembic"

    if not alembic_ini.exists() or not script_location.exists():
        raise FileNotFoundError(
            f"Alembic files are missing: ini={alembic_ini}, scripts={script_location}"
        )

    config = Config(str(alembic_ini))
    config.set_main_option("script_location", str(script_location))
    # alembic.ini's CLI default "." would add the changing checkout to sys.path.
    config.set_main_option("prepend_sys_path", "")
    # Alembic's Config uses ConfigParser interpolation. SQLAlchemy URLs
    # percent-encode credentials, so escape percent signs before handing the
    # URL to Alembic (the engine itself still receives the original URL).
    config.set_main_option(
        "sqlalchemy.url", sync_database_url.replace("%", "%%")
    )
    resolved_schema = (
        os.getenv("POSTGRES_SCHEMA")
        if postgres_schema is _UNSET_SCHEMA
        else postgres_schema
    )
    # Never let dotenv substitute a different database between migration
    # and verification. The CLI keeps its explicit project settings.
    config.attributes["bound_database_url"] = True
    config.attributes["postgres_schema"] = resolved_schema
    with _startup_timer.phase("startup.database.migrations.alembic_upgrade"):
        command.upgrade(config, "head")

    script = ScriptDirectory.from_config(config)
    with _startup_timer.phase("startup.database.migrations.expected_head"):
        expected_head = script.get_current_head()
    if not expected_head:
        raise RuntimeError("Alembic migration head is not defined")

    with _startup_timer.phase("startup.database.migrations.revision_verify"):
        verify_engine = create_engine(
            sync_database_url,
            pool_pre_ping=True,
            connect_args=_schema_connect_args(resolved_schema),
        )
        try:
            with verify_engine.connect() as connection:
                current_heads = MigrationContext.configure(connection).get_current_heads()
        finally:
            verify_engine.dispose()

    if tuple(current_heads) != (expected_head,):
        raise RuntimeError(
            "Alembic migration verification failed: "
            f"expected=({expected_head},), current={current_heads}"
        )
    return True
