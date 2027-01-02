"""Owner-facing Postgres work for the dedicated local browser.

Two things the dedicated browser needs from the owner's own data:

* ``issue_owner_session_cookie`` signs AoiTalk's session cookie so the dedicated
  profile can reach AoiTalk itself, and
* ``queue_owner_notification`` queues the alert the owner sees when the browser
  stays unusable.

Both used to shell out to the Web UI's Node helpers (``frontend/scripts/
issue-local-browser-session.mjs`` and ``notify-owner.mjs``) with ``cwd=frontend``.
That tree is retired, so its ``node_modules`` is gone and the helpers now die on
their first import (``jose`` / ``postgres``): the owner session was never seeded
(``login_issue_failed``) and no alert was ever queued (``notify_failed``).  The
work itself is small and already specified, so it lives here in Python with the
same statements, the same cookie claim set and the same dedupe key.

Both entry points run on the broker watcher thread, which has no event loop, so
this module uses the synchronous Postgres driver rather than the app's async
engine.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
import os
from pathlib import Path
import re
import time
import uuid
from typing import Any, Callable

import jwt
import psycopg
from psycopg.rows import tuple_row
from urllib.parse import quote

_logger = logging.getLogger(__name__)

#: Keep in sync with the Web UI session cookie lifetime (``src/lib/auth.ts``).
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 7
#: ``notification_deliveries.notification_type`` used for browser alerts.
NOTIFICATION_TYPE = "system_alert"
DEFAULT_COOKIE_NAME = "aoitalk_session"
DEFAULT_DATABASE = "aoitalk_memory"
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_BASE_PATH_RE = re.compile(r"^/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*$")
_DEDUPE_KEY_LIMIT = 255
_TITLE_LIMIT = 255
_MESSAGE_LIMIT = 4000
_CONNECT_TIMEOUT_SECONDS = 5

_env_file_cache: dict[str, dict[str, str]] = {}


class OwnerStoreError(RuntimeError):
    """A fixed-code failure the caller reports without exposing any secret."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _read_env_file(repository_root: Path | None) -> dict[str, str]:
    """Read ``KEY=VALUE`` pairs from the repository root ``.env``, if present.

    The retired Node helpers did the same relative to their own working
    directory.  The values are used only to reach Postgres and to sign the
    cookie; nothing read here is ever logged.
    """
    if repository_root is None:
        return {}
    key = str(repository_root)
    cached = _env_file_cache.get(key)
    if cached is not None:
        return cached
    values: dict[str, str] = {}
    try:
        text = (repository_root / ".env").read_text(encoding="utf-8")
    except OSError:
        text = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, raw = stripped.partition("=")
        name = name.strip()
        if not name:
            continue
        value = raw.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    _env_file_cache[key] = values
    return values


class _Env:
    """Look up a setting in the given mapping, the process, then the ``.env``."""

    def __init__(
        self,
        environ: Mapping[str, str] | None,
        repository_root: Path | None,
    ) -> None:
        self._environ = environ
        self._repository_root = repository_root
        self._file: dict[str, str] | None = None

    def get(self, name: str) -> str | None:
        if self._environ is not None:
            value = self._environ.get(name)
            if isinstance(value, str) and value:
                return value
        value = os.environ.get(name)
        if isinstance(value, str) and value:
            return value
        if self._file is None:
            self._file = _read_env_file(self._repository_root)
        value = self._file.get(name)
        return value if isinstance(value, str) and value else None


def database_dsn(
    environ: Mapping[str, str] | None = None,
    repository_root: Path | None = None,
) -> str:
    """Return the Postgres DSN, from ``DATABASE_URL`` or the ``POSTGRES_*`` keys."""
    env = _Env(environ, repository_root)
    configured = env.get("DATABASE_URL")
    if configured and configured.strip():
        return configured.strip()
    user = quote(env.get("POSTGRES_USER") or "aoitalk", safe="")
    password = quote(env.get("POSTGRES_PASSWORD") or "", safe="")
    host = env.get("POSTGRES_HOST") or "127.0.0.1"
    port = env.get("POSTGRES_PORT") or "5432"
    database = env.get("POSTGRES_DB") or DEFAULT_DATABASE
    return f"postgresql://{user}:{password}@{host}:{port}/{database}"


def cookie_path(environ: Mapping[str, str] | None = None) -> str:
    """Return the cookie path implied by ``NEXT_PUBLIC_BASE_PATH``."""
    raw = (_Env(environ, None).get("NEXT_PUBLIC_BASE_PATH") or "").strip()
    if not raw or raw == "/":
        return "/"
    normalized = "/" + raw.strip("/")
    if not _BASE_PATH_RE.fullmatch(normalized):
        raise OwnerStoreError("invalid_base_path")
    return normalized


def issue_owner_session_cookie(
    user_id: str,
    *,
    environ: Mapping[str, str] | None = None,
    repository_root: Path | None = None,
    unix_time: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Sign the owner's AoiTalk session cookie for the dedicated profile.

    Raises :class:`OwnerStoreError` with a fixed code; the caller turns any of
    them into ``login_issue_failed`` and never logs the value.
    """
    env = _Env(environ, repository_root)
    secret = (env.get("NEXTAUTH_SECRET") or "").strip()
    if not secret:
        raise OwnerStoreError("session_secret_unavailable")
    name = (env.get("AOITALK_SESSION_COOKIE_NAME") or "").strip() or DEFAULT_COOKIE_NAME
    if not _COOKIE_NAME_RE.fullmatch(name):
        raise OwnerStoreError("invalid_cookie_name")
    path = cookie_path(environ)

    try:
        with psycopg.connect(
            database_dsn(environ, repository_root),
            connect_timeout=_CONNECT_TIMEOUT_SECONDS,
            row_factory=tuple_row,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "select is_active, is_password_reset_required, session_version "
                    "from users where id = %s::uuid limit 1",
                    (user_id,),
                )
                row = cursor.fetchone()
    except OwnerStoreError:
        raise
    except Exception:
        raise OwnerStoreError("user_lookup_failed") from None
    if row is None:
        raise OwnerStoreError("user_not_found")
    is_active, password_reset_required, session_version = row
    if not is_active:
        raise OwnerStoreError("user_inactive")
    if password_reset_required:
        raise OwnerStoreError("user_password_reset_required")

    now = int(unix_time())
    expires_at = now + SESSION_MAX_AGE_SECONDS
    try:
        version = max(1, int(session_version or 1))
    except (TypeError, ValueError):
        version = 1
    try:
        token = jwt.encode(
            {
                "sub": user_id,
                "password_reset_required": False,
                "session_version": version,
                "iat": now,
                "jti": str(uuid.uuid4()),
                "exp": expires_at,
            },
            secret,
            algorithm="HS256",
        )
    except Exception:
        raise OwnerStoreError("session_token_failed") from None
    if not isinstance(token, str) or not token:
        raise OwnerStoreError("session_token_failed")
    # Keep the issued value only in this short-lived in-memory object.
    return {"name": name, "value": token, "path": path, "expires": expires_at}


def queue_owner_notification(
    user_id: str,
    dedupe_key: str,
    title: str,
    message: str,
    *,
    environ: Mapping[str, str] | None = None,
    repository_root: Path | None = None,
) -> bool:
    """Queue one in-app ``system_alert`` for the owner; return whether it was new.

    The insert is guarded by the ``dedupe_key`` unique constraint, so an alert
    that is still on screen is never duplicated.
    """
    dedupe_key = dedupe_key.strip()
    title = title.strip()
    message = message.strip()
    if not dedupe_key or len(dedupe_key) > _DEDUPE_KEY_LIMIT:
        raise OwnerStoreError("invalid_dedupe_key")
    if not title or len(title) > _TITLE_LIMIT:
        raise OwnerStoreError("invalid_title")
    if not message or len(message) > _MESSAGE_LIMIT:
        raise OwnerStoreError("invalid_message")

    try:
        with psycopg.connect(
            database_dsn(environ, repository_root),
            connect_timeout=_CONNECT_TIMEOUT_SECONDS,
            row_factory=tuple_row,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "select is_active from users where id = %s::uuid limit 1",
                    (user_id,),
                )
                user_row = cursor.fetchone()
                if user_row is None:
                    raise OwnerStoreError("user_not_found")
                if not user_row[0]:
                    raise OwnerStoreError("user_inactive")
                # notification_deliveries.project_id is required; anchor the alert
                # to the owner's oldest live project so it lands in their inbox.
                cursor.execute(
                    "select id from projects where owner_id = %s::uuid "
                    "and deleted_at is null order by created_at asc limit 1",
                    (user_id,),
                )
                project_row = cursor.fetchone()
                if project_row is None:
                    raise OwnerStoreError("owner_project_not_found")
                cursor.execute(
                    "insert into notification_deliveries ("
                    "id, project_id, user_id, channel, notification_type, dedupe_key, "
                    "title, message, scheduled_for, status, payload, created_at, updated_at"
                    ") values ("
                    "%s::uuid, %s, %s::uuid, 'in_app', %s, %s, %s, %s, "
                    "(now() at time zone 'utc'), 'pending', '{}'::json, "
                    "(now() at time zone 'utc'), (now() at time zone 'utc')"
                    ") on conflict (dedupe_key) do nothing returning id",
                    (
                        str(uuid.uuid4()),
                        project_row[0],
                        user_id,
                        NOTIFICATION_TYPE,
                        dedupe_key,
                        title,
                        message,
                    ),
                )
                inserted = cursor.fetchone() is not None
            connection.commit()
    except OwnerStoreError:
        raise
    except Exception:
        raise OwnerStoreError("notify_failed") from None
    return inserted
