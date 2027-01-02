"""Short-lived Playwright operations for login metadata and owner session seeding."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
import math
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit, urlunsplit

from pc_bridge.sites import AUTO_OPEN_ORIGINS, OPEN_TARGET_URLS

from src.runtime_paths import HOME_ROOT
from . import owner_store
from .broker import managed_browser_endpoint, open_visible_browser
from .notify import configured_owner_user_id


_AoiTALK_URL = "http://127.0.0.1:3002"


class BrowserSearchInProgress(RuntimeError):
    """A scheduled search currently owns the dedicated browser.

    Switching to the visible login window would stop the Edge the search is
    using, so the login open is refused with a code the caller can show as
    "a search is running; try again once it finishes" instead of breaking
    the search mid-run.
    """

    code = "browser_search_in_progress"

    def __init__(self) -> None:
        super().__init__(self.code)


def _bridge_operation_lock() -> Any:
    """The process-wide bridge lock that search runs hold while they work."""
    from .local_bridge import bridge

    return bridge().operation_lock
_SESSION_REFRESH_SECONDS = 48 * 60 * 60
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_COOKIE_PATH_RE = re.compile(r"^/(?:[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*)?$")


def _site_origin(url: Any) -> str:
    if not isinstance(url, str) or not url.strip():
        raise ValueError("login_site_url_invalid")
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        raise ValueError("login_site_url_invalid") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("login_site_url_invalid")
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    authority = host if port is None or (parsed.scheme, port) in {("http", 80), ("https", 443)} else f"{host}:{port}"
    return urlunsplit((parsed.scheme, authority, "", "", ""))


class LocalBrowserLogin:
    """Read cookie metadata or seed AoiTalk's session in the dedicated profile."""

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        repository_root: Path | None = None,
        endpoint_provider: Callable[[], str | None] | None = None,
        visible_browser_opener: Callable[[], str | None] | None = None,
        operation_lock_provider: Callable[[], Any] | None = None,
        unix_time: Callable[[], float] = time.time,
        cookie_issuer: Callable[..., dict[str, Any]] | None = None,
        playwright_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._environ = environ
        self._repository_root = repository_root or HOME_ROOT
        self._endpoint_provider = endpoint_provider or managed_browser_endpoint
        self._visible_browser_opener = visible_browser_opener or open_visible_browser
        self._operation_lock_provider = operation_lock_provider or _bridge_operation_lock
        self._unix_time = unix_time
        self._cookie_issuer = cookie_issuer or self._issue_cookie_in_store
        self._playwright_factory = playwright_factory

    def _issue_cookie_in_store(self, user_id: str) -> dict[str, Any]:
        """Sign the owner cookie from the owner's own database row."""
        return owner_store.issue_owner_session_cookie(
            user_id,
            environ=self._environ,
            repository_root=self._repository_root,
            unix_time=self._unix_time,
        )

    def open_login_browser(self, site_url: str | None = None) -> dict[str, Any]:
        """Reopen the dedicated Edge visibly if needed and bring the login tab to front.

        The switch stops the headless Edge, so it must hold the same operation
        lock the scheduled searches hold: while a search owns the browser this
        refuses with ``browser_search_in_progress`` instead of killing the
        browser mid-search.
        """
        site_url = site_url or min(OPEN_TARGET_URLS, default=None)
        if site_url is None:
            raise ValueError("login_site_required")
        target_origin = _site_origin(site_url)
        lock = self._operation_lock_provider()
        if not lock.acquire(blocking=False):
            raise BrowserSearchInProgress()
        try:
            return self._open_login_browser_locked(target_origin, site_url)
        finally:
            lock.release()

    def _open_login_browser_locked(self, target_origin: str, site_url: str) -> dict[str, Any]:
        endpoint = self._visible_browser_opener()
        if not isinstance(endpoint, str) or not endpoint:
            raise RuntimeError("browser_unavailable")
        with self._connected_context_for(endpoint) as context:
            target_page = None
            reused_tab = False
            for page in tuple(getattr(context, "pages", ())):
                is_closed = getattr(page, "is_closed", None)
                if callable(is_closed) and is_closed():
                    continue
                try:
                    if _site_origin(getattr(page, "url", "")) == target_origin:
                        target_page = page
                        reused_tab = True
                        break
                except ValueError:
                    continue
            if target_page is None:
                target_page = context.new_page()
                target_page.goto(site_url, wait_until="domcontentloaded", timeout=30_000)
            bring_to_front = getattr(target_page, "bring_to_front", None)
            if callable(bring_to_front):
                bring_to_front()
        return {"opened": True, "visible": True, "reused_tab": reused_tab, "origin": target_origin}

    def close_site_tabs(self) -> int:
        """Close idle registered-site pages in the dedicated profile, keeping cookies.

        The caller owns the local browser operation lock. Never touch a
        different browser profile or a different origin.
        """
        origins = set(AUTO_OPEN_ORIGINS)

        def is_site_page(page):
            try:
                return not page.is_closed() and _site_origin(page.url) in origins
            except ValueError:
                return False

        with self.managed_context() as context:
            live_pages = [page for page in context.pages if not page.is_closed()]
            targets = [page for page in live_pages if is_site_page(page)]
            if targets and len(targets) == len(live_pages):
                # Closing Edge's last page can stop the persistent browser.
                context.new_page()
            for page in targets:
                if is_site_page(page):
                    page.close(run_before_unload=False)
            if any(is_site_page(page) for page in context.pages):
                raise RuntimeError("site_tab_cleanup_unverified")
            return len(targets)

    def login_state(self, site_url: str) -> dict[str, bool | int | float | None]:
        """Synchronously connect to the managed browser and read cookie count/expiry metadata."""
        try:
            with self.managed_context() as context:
                cookies = context.cookies([site_url])
            if not isinstance(cookies, (list, tuple)):
                raise ValueError("cookie_metadata_invalid")
            expiries: list[float] = []
            logged_in = False
            now = self._unix_time()
            for cookie in cookies:
                if not isinstance(cookie, dict):
                    continue
                expiry = cookie.get("expires")
                if type(expiry) in (int, float) and math.isfinite(expiry):
                    expiry = float(expiry)
                    if expiry > 0:
                        expiries.append(expiry)
                        if expiry > now:
                            logged_in = True
                    else:
                        # Playwright uses a nonpositive expiry for a session cookie.
                        logged_in = True
            return {
                "logged_in": logged_in,
                "cookie_count": len(cookies),
                "expires_unix": max(expiries) if expiries else None,
            }
        except Exception:
            raise RuntimeError("login_state_failed") from None

    def ensure_owner_session(self) -> str:
        """Refresh the AoiTalk cookie only when missing or within 48 hours of expiry."""
        user_id = configured_owner_user_id(self._environ)
        if user_id is None:
            return "owner_not_configured"
        try:
            state = self.login_state(_AoiTALK_URL)
        except Exception:
            return "login_cookie_set_failed"
        expiry = state.get("expires_unix")
        if (
            state.get("logged_in") is True
            and type(expiry) in (int, float)
            and expiry - self._unix_time() >= _SESSION_REFRESH_SECONDS
        ):
            return "login_not_needed"

        cookie = self._issue_cookie(user_id)
        if cookie is None:
            return "login_issue_failed"
        try:
            with self.managed_context() as context:
                context.add_cookies(
                    [
                        {
                            "name": cookie["name"],
                            "value": cookie["value"],
                            "domain": "127.0.0.1",
                            "path": cookie["path"],
                            "httpOnly": True,
                            "secure": False,
                            "sameSite": "Lax",
                            "expires": cookie["expires"],
                        }
                    ]
                )
            return "login_seeded"
        except Exception:
            return "login_cookie_set_failed"

    def _issue_cookie(self, user_id: str) -> dict[str, Any] | None:
        """Issue the owner cookie, keeping only the fields the injection needs.

        The store reports a fixed code for every failure and never hands back a
        value it could not fully verify, so a bad cookie name or path can never
        reach ``add_cookies``.
        """
        try:
            payload = self._cookie_issuer(user_id)
            if not isinstance(payload, dict):
                return None
            name = payload.get("name")
            value = payload.get("value")
            path = payload.get("path")
            expires = payload.get("expires")
            if (
                not isinstance(name, str)
                or not _COOKIE_NAME_RE.fullmatch(name)
                or not isinstance(value, str)
                or not value
                or not isinstance(path, str)
                or not _COOKIE_PATH_RE.fullmatch(path)
                or type(expires) not in (int, float)
                or not math.isfinite(expires)
            ):
                return None
            # Keep the issued value only in this short-lived in-memory object.
            return {
                "name": name,
                "value": value,
                "path": path,
                "expires": float(expires),
            }
        except Exception:
            return None

    @contextmanager
    def managed_context(self) -> Iterator[Any]:
        """Use a short-lived client on the managed browser's bound context."""
        endpoint = self._endpoint_provider()
        if not isinstance(endpoint, str) or not endpoint:
            raise RuntimeError("browser_unavailable")
        with self._connected_context_for(endpoint) as context:
            yield context

    @contextmanager
    def _connected_context_for(self, endpoint: str) -> Iterator[Any]:
        manager = self._new_playwright()
        with manager as playwright:
            browser = playwright.chromium.connect(endpoint)
            try:
                contexts = browser.contexts
                if not contexts:
                    raise RuntimeError("browser_context_unavailable")
                yield contexts[0]
            finally:
                browser.close()

    def _new_playwright(self) -> Any:
        if self._playwright_factory is not None:
            return self._playwright_factory()
        # Keep Playwright out of module import and out of non-login code paths.
        from playwright.sync_api import sync_playwright

        return sync_playwright()
