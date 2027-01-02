"""Private, process-local snapshots for authenticated acquisition."""

import json
import re
import time
from collections import OrderedDict
from threading import Lock
from urllib.parse import urlsplit
from uuid import UUID

from .gateway import validate_url
from .models import AcquisitionError, FailureReason
from .policy import check_unattended

_MAX_STATE_BYTES = 4 * 1024 * 1024
_STATE_TTL_SECONDS = 3600
_MAX_SESSIONS = 32
_COOKIE_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_COOKIE_VALUE = re.compile(r'[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*')


async def authorized_scope(context, url):
    """Resolve the current owner, project and HTTPS origin from server authority."""
    from src.memory.database import get_database_manager
    from src.memory.models import Project, User
    from src.services.local_browser.notify import configured_owner_user_id
    from src.services.project_context import has_project_read_access
    from src.services.turn_context import get_turn_context

    check_unattended(context)
    current = get_turn_context()
    if (not context.authenticated or context.execution_kind != "interactive" or current.job_id
            or any(getattr(context.turn_context, field, None) != getattr(current, field)
                   for field in ("user_id", "project_id", "session_id"))):
        raise AcquisitionError(FailureReason.AUTHORITY_REVOKED)
    try:
        owner = UUID(current.user_id or "")
        project_id = UUID(current.project_id) if current.project_id is not None else None
    except (ValueError, AttributeError, TypeError):
        raise AcquisitionError(FailureReason.AUTHORITY_REVOKED) from None
    if str(owner) != configured_owner_user_id():
        raise AcquisitionError(FailureReason.AUTHORITY_REVOKED)
    parts, origin = validate_url(url)
    if origin[0] != "https" or parts.hostname.endswith("."):
        raise AcquisitionError(FailureReason.POLICY_DENIED, "authenticated acquisition requires an HTTPS origin")

    session = await get_database_manager().get_session()
    try:
        user = await session.get(User, owner)
        if user is None or not user.is_active:
            raise AcquisitionError(FailureReason.AUTHORITY_REVOKED)
        if project_id is not None:
            project = await session.get(Project, project_id)
            if (project is None or project.deleted_at is not None
                    or not await has_project_read_access(session, project, user_id=str(owner), user_role=user.role)):
                raise AcquisitionError(FailureReason.AUTHORITY_REVOKED)
    finally:
        await session.close()
    return owner, project_id, origin


def _valid_cookie(cookie):
    return (
        isinstance(cookie, dict)
        and isinstance(cookie.get("name"), str) and _COOKIE_NAME.fullmatch(cookie["name"])
        and isinstance(cookie.get("value"), str) and _COOKIE_VALUE.fullmatch(cookie["value"])
        # A partition key cannot be represented in a manually sent Cookie header.
        and not cookie.get("partitionKey")
    )


def _matches_host(cookie, host):
    domain = cookie.get("domain")
    return isinstance(domain, str) and (domain == host or (domain.startswith(".")
        and (host == domain[1:] or host.endswith(domain))))


def scoped_snapshot(state, origin):
    try:
        if not isinstance(state["cookies"], list) or not isinstance(state["origins"], list):
            raise TypeError
        cookies = [cookie for cookie in state["cookies"]
                   if _valid_cookie(cookie) and _matches_host(cookie, origin[1])]
        origins = []
        for item in state["origins"]:
            try:
                parts, item_origin = validate_url(item["origin"])
            except ValueError:
                continue
            if parts.path in ("", "/") and not parts.query and item_origin == origin and not parts.hostname.endswith("."):
                port = "" if origin[2] == 443 else f":{origin[2]}"
                host = f"[{origin[1]}]" if ":" in origin[1] else origin[1]
                origins.append({**item, "origin": f"https://{host}{port}"})
        snapshot = json.dumps({"cookies": cookies, "origins": origins}, ensure_ascii=True, allow_nan=False)
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
        raise AcquisitionError(FailureReason.POLICY_DENIED, "invalid browser state") from None
    if len(snapshot) > _MAX_STATE_BYTES:
        raise AcquisitionError(FailureReason.SIZE_CAP_EXCEEDED)
    return snapshot


async def browser_cookie_header(browser, url):
    parts = urlsplit(url)
    path = parts.path or "/"
    matching = []
    for cookie in await browser.cookies([url]):
        if not _valid_cookie(cookie) or not _matches_host(cookie, parts.hostname):
            continue
        cookie_path = cookie["path"]
        prefix = cookie_path if cookie_path.endswith("/") else cookie_path + "/"
        if cookie_path.startswith("/") and (path == cookie_path or path.startswith(prefix)):
            matching.append(cookie)
    matching.sort(key=lambda cookie: -len(cookie["path"]))
    return "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in matching)


class BrowserStateStore:
    def __init__(self):
        self._snapshots = OrderedDict()
        self._lock = Lock()

    def _prune(self, now):
        for scope, (expiry, _) in tuple(self._snapshots.items()):
            if expiry <= now:
                del self._snapshots[scope]

    def save(self, scope, snapshot):
        with self._lock:
            now = time.monotonic()
            self._prune(now)
            self._snapshots[scope] = (now + _STATE_TTL_SECONDS, snapshot)
            self._snapshots.move_to_end(scope)
            while len(self._snapshots) > _MAX_SESSIONS:
                self._snapshots.popitem(last=False)

    def restore(self, scope):
        with self._lock:
            self._prune(time.monotonic())
            item = self._snapshots.get(scope)
        if item is None:
            raise AcquisitionError(FailureReason.POLICY_DENIED, "no browser state for this scope")
        return json.loads(item[1])


browser_states = BrowserStateStore()
