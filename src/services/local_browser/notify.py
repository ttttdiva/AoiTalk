"""Owner notifications for the managed local browser, without exposing secrets."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import threading
import time
import uuid
from typing import Any, Callable

from src.runtime_paths import HOME_ROOT
from . import owner_store


_OWNER_ENV = "AOITALK_LOCAL_BROWSER_OWNER_USER_ID"
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_logger = logging.getLogger(__name__)
_owner_warning_lock = threading.Lock()
_owner_warning_emitted = False


def configured_owner_user_id(environ: Mapping[str, str] | None = None) -> str | None:
    """Return the configured owner UUID, warning once if it is absent or invalid."""
    env = os.environ if environ is None else environ
    raw = env.get(_OWNER_ENV)
    if not isinstance(raw, str) or not _UUID_RE.fullmatch(raw.strip()):
        warn_owner_not_configured_once()
        return None
    try:
        return str(uuid.UUID(raw.strip()))
    except (ValueError, AttributeError):
        warn_owner_not_configured_once()
        return None


def warn_owner_not_configured_once() -> None:
    global _owner_warning_emitted
    with _owner_warning_lock:
        if _owner_warning_emitted:
            return
        _owner_warning_emitted = True
    _logger.warning(
        "local browser owner is not configured (%s)", "owner_not_configured"
    )


class OwnerNotifier:
    """Queue one deduplicated owner alert into the owner's own inbox."""

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        repository_root: Path | None = None,
        unix_time: Callable[[], float] = time.time,
        notification_queue: Callable[..., bool] | None = None,
    ) -> None:
        self._environ = environ
        self._repository_root = repository_root or HOME_ROOT
        self._unix_time = unix_time
        self._queue = notification_queue or self._queue_in_store

    def _queue_in_store(
        self, user_id: str, dedupe_key: str, title: str, message: str
    ) -> bool:
        return owner_store.queue_owner_notification(
            user_id,
            dedupe_key,
            title,
            message,
            environ=self._environ,
            repository_root=self._repository_root,
        )

    def notify(self, reason: str, title: str, message: str) -> bool:
        """Queue a deduplicated owner notification; failures are intentionally contained."""
        if not isinstance(reason, str) or not _REASON_RE.fullmatch(reason):
            self._warn_failure("notify_failed")
            return False
        user_id = configured_owner_user_id(self._environ)
        if user_id is None:
            return False
        if not isinstance(title, str) or not title.strip() or len(title) > 255:
            self._warn_failure("notify_failed")
            return False
        if not isinstance(message, str) or not message.strip() or len(message) > 4000:
            self._warn_failure("notify_failed")
            return False
        try:
            hour = datetime.fromtimestamp(self._unix_time(), timezone.utc).strftime(
                "%Y%m%d%H"
            )
            dedupe_key = f"browser:{reason}:{hour}"
            inserted = self._queue(user_id, dedupe_key, title, message)
            if type(inserted) is not bool:
                self._warn_failure("notify_failed")
                return False
            return inserted
        except Exception:
            self._warn_failure("notify_failed")
            return False

    @staticmethod
    def _warn_failure(code: str) -> None:
        _logger.warning("local browser notification failed (%s)", code)
