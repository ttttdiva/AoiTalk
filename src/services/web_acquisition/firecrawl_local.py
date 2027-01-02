"""Firecrawl Local (``firecrawl-local serve``) process manager and loopback client.

Firecrawl Local is AGPL-3.0. AoiTalk runs the supported build as a
separate process and talks to it only over its loopback HTTP API; it is never
linked or embedded.  Cloud hand-off is disabled by forcing ``FIRECRAWL_CLOUD=off``
(an unset value means *fallback to Cloud* upstream), no API key is passed,
``FIRECRAWL_API_URL`` points at a closed loopback port as defence in depth,
and responses that report a Cloud source or non-zero credits are rejected.

Set ``web_acquisition.firecrawl_local.binary_path`` to the reviewed egress
build when available. ``/health`` must report its engine, version and protocol.

Boundaries
  * Public pages only.  Authenticated/private content is refused before any
    request; logged-in browsing stays with ``src.services.local_browser``
    (owner session broker), which Firecrawl never sees.  No state-changing
    ``actions``, headers, cookies, locations, webhooks or ``alexandria``
    are ever sent; only ``/health``, ``/v2/scrape``, ``/v2/map``,
    ``/v2/crawl`` and ``/v2/batch/scrape`` (+ job GET/DELETE) are called.
  * The server binds 127.0.0.1 on a free port (never 3002) and the client
    only accepts that loopback origin (no proxies, no redirects).
  * Shutdown addresses only our own child PID (and the Chrome tree under it).

Current restriction
  The manager refuses to start Firecrawl until both network stacks can be
  confined to an enforced per-request transport. The pinned upstream binary
  and its Chrome child issue their own requests. The loopback control API does
  not provide a pre-send hook for those requests.

Limitations
  JS rendering is chosen by ``--browser auto`` (no per-request switch);
  screenshots force Chrome and are refused for unattended runs.  Batch
  results are not cached per URL.  The process-wide manager holds an asyncio
  lock bound to the first event loop that uses it.  Scoped browser storage is
  not implemented here: the only existing scoped-state mechanism is the
  local_browser owner session, which deliberately stays separate.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import importlib.metadata
import importlib.util
from dataclasses import dataclass
from functools import lru_cache
from hashlib import file_digest
import logging
import os
import re
from secrets import token_hex
import shutil
import socket
import subprocess
import sys
from tempfile import mkdtemp
import time
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx

from ._firecrawl_egress import PROTOCOL as EGRESS_PROTOCOL, FirecrawlEgressBridge
from .gateway import validate_url
from .models import AcquisitionError, FailureReason
from .policy import status_failure

logger = logging.getLogger(__name__)

EXPECTED_ENGINE = "firecrawl-local"
EXPECTED_VERSION = "0.1.1"
# Add a digest only after the corresponding build enforces and passes the egress contract.
_REVIEWED_EGRESS_DIGESTS: frozenset[str] = frozenset({
    "e56944e56b3e259e2e6dd5fa10dae7573a57a17044f908703f5ca1fb0fd3f7f7",  # Windows x64, offline TLS validation
})
FIRECRAWL_EGRESS_UNAVAILABLE = (
    "firecrawl-local disabled: Firecrawl HTTP and Chrome require an enforced per-request outbound boundary"
)
RESERVED_PORTS = frozenset({3002})  # AoiTalk production / firecrawl default
SCRAPLING_EXPECTED_VERSION = "0.5.1"


@dataclass(frozen=True)
class PreflightDiagnostic:
    code: str
    detail: str
    blocking: bool = True


def classify_startup_failure(exc=None, exit_code=None) -> str:
    winerror = getattr(exc, "winerror", None) if exc is not None else None
    errno_value = getattr(exc, "errno", None) if exc is not None else None
    if winerror in {126, 1157} or errno_value in {126, 1157}:
        return "dll_missing"
    if exit_code is not None and (exit_code & 0xFFFFFFFF) == 0xC0000135:
        return "dll_missing"
    if winerror in {2, 3} or errno_value in {2, 3}:
        return "binary_missing"
    return "startup_failure"


def version_diagnostic(engine, version):
    if engine != EXPECTED_ENGINE or str(version) != EXPECTED_VERSION:
        return PreflightDiagnostic("version_mismatch", f"unexpected engine/version {engine!r} {version!r}; expected {EXPECTED_ENGINE} {EXPECTED_VERSION}")
    return None


def scrapling_diagnostic():
    if importlib.util.find_spec("scrapling") is None:
        return PreflightDiagnostic("scrapling_missing", f"scrapling {SCRAPLING_EXPECTED_VERSION} not installed")
    try:
        found = importlib.metadata.version("scrapling")
    except Exception:
        return PreflightDiagnostic("scrapling_version_mismatch", "scrapling version unreadable")
    if found != SCRAPLING_EXPECTED_VERSION:
        return PreflightDiagnostic("scrapling_version_mismatch", f"scrapling {found} != {SCRAPLING_EXPECTED_VERSION}")
    return PreflightDiagnostic("scrapling_ok", f"scrapling {found}", blocking=False)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1"})
_SCRAPE_KEYS = frozenset({"formats", "onlyMainContent", "includeTags", "excludeTags", "timeout", "waitFor"})
_ALLOWED_FORMATS = frozenset({"markdown", "html", "rawHtml", "links", "screenshot", "screenshot@fullPage"})
_CRAWL_DISABLED_FLAGS = frozenset({"allowExternalLinks", "allowSubdomains", "crawlEntireDomain", "ignoreRobotsTxt"})
_CRAWL_KEYS = _CRAWL_DISABLED_FLAGS | {
    "url", "limit", "maxDiscoveryDepth", "sitemap", "maxConcurrency", "scrapeOptions", "includePaths", "excludePaths",
}
_FORBIDDEN_KEYS = frozenset({"alexandria", "actions", "headers", "location", "proxy", "jsonOptions",
                             "changeTrackingOptions", "webhook", "zeroDataRetention"})
_TRANSIENT_STATUS = frozenset({502, 503, 504})
_JOB_ID = re.compile(r"[A-Za-z0-9_-]+")
_ERROR_REASONS = {
    "UNSUPPORTED_CONTENT_TYPE": FailureReason.UNSUPPORTED_FORMAT,
    "SCRAPE_TIMEOUT": FailureReason.TIMEOUT,
    "BLOCKED": FailureReason.POLICY_DENIED,
    "URL_BLOCKED": FailureReason.SSRF_BLOCKED,
    "BLOCKED_TARGET": FailureReason.SSRF_BLOCKED,
    "ROBOTS_DENIED": FailureReason.ROBOTS_DENIED,
    "FETCH_FAILED": FailureReason.NETWORK_ERROR,
}


def binary_checksum(path: Path):
    stat = path.stat()
    return _binary_checksum(path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))


@lru_cache(maxsize=8)
def _binary_checksum(path: Path, _file_identity):
    with path.open("rb") as binary:
        return file_digest(binary, "sha256").hexdigest()


def detected_chromium_major(executable: str | None) -> str:
    """Read Windows Chrome version metadata without launching the browser."""
    if not executable or sys.platform != "win32":
        return ""
    try:
        from win32api import GetFileVersionInfo, error
    except ImportError:
        return ""
    try:
        major = GetFileVersionInfo(executable, "\\")["ProductVersionMS"] >> 16
    except (error, KeyError):
        return ""
    return str(major) if major else ""


def job_failure_reason(code: str, status: str) -> FailureReason:
    return _ERROR_REASONS.get(
        code, FailureReason.CANCELLED if status == "cancelled" else FailureReason.UNKNOWN,
    )


class FirecrawlPolicyViolation(AcquisitionError):
    def __init__(self, message: str):
        super().__init__(FailureReason.POLICY_DENIED, f"firecrawl: {message}")


class FirecrawlVersionMismatch(AcquisitionError):
    def __init__(self, engine: Any, version: Any):
        super().__init__(FailureReason.BACKEND_UNAVAILABLE,
                         f"unexpected firecrawl engine/version {engine!r} {version!r}; "
                         f"expected {EXPECTED_ENGINE} {EXPECTED_VERSION}")


def _child_env(home: Path, chrome_path: str | None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Allowlisted child environment with Cloud hand-off forced off."""
    try:
        from src.utils.subprocess_env import build_aoitalk_subprocess_env
        env = build_aoitalk_subprocess_env(base)
    except Exception:  # pragma: no cover - minimal fallback outside AoiTalk
        source = os.environ if base is None else base
        env = {k: v for k, v in source.items() if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR"}}
    for key in list(env):
        if key.upper().startswith(("FIRECRAWL", "AOITALK_EGRESS_BRIDGE_")):
            env.pop(key)  # never inherit a key, Cloud URL, token or allow-private flag
    env["FIRECRAWL_CLOUD"] = "off"
    env["FIRECRAWL_API_URL"] = "http://127.0.0.1:9"  # closed port: Cloud calls cannot leave the host
    env["FIRECRAWL_LOCAL_HOME"] = str(home)
    # Allow-private stays off: the clap flag/env FIRECRAWL_LOCAL_ALLOW_PRIVATE is stripped above
    # and --allow-private is never passed.  FIRECRAWL_LOCAL_TOKEN / _BROWSER are stripped too.
    if chrome_path:
        env["FIRECRAWL_CHROME_PATH"] = str(chrome_path)
    return env


def _kill_own_tree(process: subprocess.Popen) -> None:
    """Stop the POSIX process group, including after the root has exited."""
    import signal

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(5)


def _remove_process_temp(path: Path) -> None:
    def ignore_missing(_operation, _filename, exc):
        if not isinstance(exc, FileNotFoundError):
            raise exc

    deadline = time.monotonic() + 4
    while True:
        try:
            shutil.rmtree(path, onexc=ignore_missing)
            return
        except OSError as exc:
            # Windows can briefly retain Chrome's file handles after the job exits.
            if getattr(exc, "winerror", None) not in {5, 32, 145} or time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def _free_port() -> int:
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in RESERVED_PORTS:
            return port
    raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "no free loopback port")


def _resolve_executable_file(candidate: str | Path | None) -> str | None:
    if not candidate:
        return None
    try:
        path = Path(candidate).resolve(strict=True)
        return str(path) if path.is_file() else None
    except (OSError, ValueError, RuntimeError):
        # Python 3.12 reports a symlink loop as a RuntimeError.
        return None


def resolve_binary(configured: str | None = None) -> str | None:
    return _resolve_executable_file(configured or shutil.which(EXPECTED_ENGINE))


def resolve_chrome(configured: str | None = None) -> str | None:
    if configured:
        return _resolve_executable_file(configured)
    try:
        from src.services.system_chrome import resolve_system_chrome

        return _resolve_executable_file(resolve_system_chrome())
    except Exception:
        return None


def build_scrape_options(*, formats=("markdown", "html", "links"), only_main_content=True,
                         timeout_ms: int = 30_000, wait_for_ms: int | None = None,
                         include_tags=None, exclude_tags=None) -> dict[str, Any]:
    """Allowlisted read-only scrape options (no actions, headers, alexandria)."""
    bad = [f for f in formats if f not in _ALLOWED_FORMATS]
    if bad:
        raise FirecrawlPolicyViolation(f"unsupported format {bad}")
    options: dict[str, Any] = {"formats": list(formats), "onlyMainContent": bool(only_main_content),
                               "timeout": int(max(1_000, min(timeout_ms, 120_000)))}
    if wait_for_ms:
        options["waitFor"] = int(max(0, min(wait_for_ms, 30_000)))
    if include_tags:
        options["includeTags"] = [str(t) for t in include_tags]
    if exclude_tags:
        options["excludeTags"] = [str(t) for t in exclude_tags]
    return options


def _assert_payload(payload: Mapping[str, Any]) -> None:
    def walk(value):
        if isinstance(value, Mapping):
            for key, item in value.items():
                if key in _FORBIDDEN_KEYS:
                    raise FirecrawlPolicyViolation(f"forbidden request key {key!r}")
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
    walk(payload)


def _control_target(url: str) -> str:
    try:
        parts, _ = validate_url(url)
    except ValueError as exc:
        raise AcquisitionError(FailureReason.SSRF_BLOCKED, "firecrawl: invalid or prohibited target") from exc
    return parts.geturl()


def _check_scrape_options(options: Mapping[str, Any]) -> None:
    if not isinstance(options, Mapping) or options.keys() - _SCRAPE_KEYS:
        raise FirecrawlPolicyViolation("unrecognized scrape options")
    if "formats" in options:
        formats = options["formats"]
        if not isinstance(formats, (list, tuple)) or any(
                not isinstance(item, str) or item not in _ALLOWED_FORMATS for item in formats):
            raise FirecrawlPolicyViolation("unsupported scrape format")


def assert_local_result(item: Mapping[str, Any]) -> None:
    """Reject anything that reports a Cloud source or consumed credits."""
    source = item.get("source")
    if source is not None and source != "local":
        raise FirecrawlPolicyViolation(f"non-local source {source!r}")
    metadata = item.get("metadata") if isinstance(item.get("metadata"), Mapping) else {}
    for container in (item, metadata):
        credits = container.get("creditsUsed")
        if credits not in (None, 0):
            raise FirecrawlPolicyViolation(f"creditsUsed={credits!r}")
    engine = metadata.get("engine")
    if engine is not None and not str(engine).startswith("local-"):
        raise FirecrawlPolicyViolation(f"non-local engine {engine!r}")


class FirecrawlLocalClient:
    """HTTP client bound to one loopback Firecrawl Local instance and fixed routes."""

    ROUTES = {"health": ("GET", "/health"), "scrape": ("POST", "/v2/scrape"), "map": ("POST", "/v2/map"),
              "crawl": ("POST", "/v2/crawl"), "batch": ("POST", "/v2/batch/scrape")}

    def __init__(self, base_url: str, *, timeout: float = 60.0, retries: int = 2, backoff: float = 0.5,
                 transport: httpx.AsyncBaseTransport | None = None, on_interrupted=None,
                 egress_bridge: FirecrawlEgressBridge | None = None, control_token: str | None = None):
        parts = urlsplit(base_url)
        if parts.scheme != "http" or parts.hostname not in _LOOPBACK_HOSTS or not parts.port:
            raise FirecrawlPolicyViolation("client only talks to a 127.0.0.1 loopback port")
        if parts.port in RESERVED_PORTS:
            raise FirecrawlPolicyViolation(f"port {parts.port} is reserved")
        self.base_url = f"http://127.0.0.1:{parts.port}"
        self.retries = max(0, int(retries))
        self.backoff = backoff
        self._on_interrupted = on_interrupted
        self._egress_bridge = egress_bridge
        self._scope = ContextVar("firecrawl_operation_scope", default=None) if egress_bridge is not None else None
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout, trust_env=False,
                                         follow_redirects=False, transport=transport,
                                         headers={"Authorization": f"Bearer {control_token}"} if control_token else None)
        self._active = 0
        self._last_activity = time.monotonic()

    @contextmanager
    def egress_scope(self, kind, urls, authorize, deadline):
        if self._egress_bridge is None:
            yield
            return
        with self._egress_bridge.scope(kind, urls, authorize, deadline) as operation:
            previous = self._scope.set((kind, operation))
            try:
                yield
            finally:
                self._scope.reset(previous)

    @contextmanager
    def _operation(self):
        self._active += 1
        try:
            yield
        finally:
            self._active -= 1
            self._last_activity = time.monotonic()

    def _revoke_egress_scope(self):
        scope = self._scope.get() if self._scope is not None else None
        if scope is not None:
            self._egress_bridge.revoke(scope[1])

    def idle_for(self, seconds: float) -> bool:
        return not self._active and time.monotonic() - self._last_activity >= seconds

    async def aclose(self) -> None:
        await self._client.aclose()

    def _control_payload(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        _assert_payload(payload)
        if path == self.ROUTES["batch"][1]:
            urls = payload.get("urls")
            if not isinstance(urls, (list, tuple)) or not urls:
                raise FirecrawlPolicyViolation("batch requires a list of targets")
            _check_scrape_options({k: v for k, v in payload.items() if k not in {"urls", "maxConcurrency"}})
            return {**payload, "urls": [_control_target(url) for url in urls]}
        if path == self.ROUTES["crawl"][1]:
            if payload.keys() - _CRAWL_KEYS or any(payload.get(flag, False) is not False for flag in _CRAWL_DISABLED_FLAGS):
                raise FirecrawlPolicyViolation("unrecognized or prohibited crawl options")
            _check_scrape_options(payload.get("scrapeOptions", {}))
            return {**payload, **dict.fromkeys(_CRAWL_DISABLED_FLAGS, False), "url": _control_target(payload.get("url"))}
        if path == self.ROUTES["scrape"][1]:
            _check_scrape_options({k: v for k, v in payload.items() if k != "url"})
        elif path != self.ROUTES["map"][1] or payload.keys() - {"url", "limit", "search", "includeSubdomains", "sitemap"}:
            raise FirecrawlPolicyViolation("unrecognized control payload")
        return {**payload, "url": _control_target(payload.get("url"))}

    async def _call(self, method: str, path: str, payload: Mapping[str, Any] | None = None,
                    *, retry: bool = True) -> dict[str, Any]:
        with self._operation():
            return await self._request(method, path, payload, retry=retry)

    async def _request(self, method: str, path: str, payload: Mapping[str, Any] | None,
                       *, retry: bool) -> dict[str, Any]:
        if (method, path) not in self.ROUTES.values():
            route, _, job_id = path.rpartition("/")
            job_routes = {self.ROUTES[kind][1] for kind in ("crawl", "batch")}
            if method not in {"GET", "DELETE"} or route not in job_routes or not _JOB_ID.fullmatch(job_id):
                raise FirecrawlPolicyViolation("unrecognized loopback control operation")
        headers = None
        if method == "POST":
            if not isinstance(payload, Mapping):
                raise FirecrawlPolicyViolation("control operation requires an object payload")
            payload = self._control_payload(path, payload)
            if self._egress_bridge is not None:
                scope = self._scope.get()
                if scope is None or self.ROUTES[scope[0]] != (method, path) or not self._egress_bridge.active(scope[1]):
                    raise FirecrawlPolicyViolation("missing Firecrawl egress operation scope")
                headers = {"X-AoiTalk-Egress-Operation": scope[1]}
        elif payload is not None:
            raise FirecrawlPolicyViolation("control operation does not accept a payload")
        attempts = (self.retries + 1) if retry else 1
        last: Exception | None = None
        for attempt in range(attempts):
            if self._client.is_closed:
                raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "firecrawl-local client is closed")
            if headers and not self._egress_bridge.active(scope[1]):
                raise FirecrawlPolicyViolation("expired Firecrawl egress operation scope")
            try:
                response = await self._client.request(method, path, json=payload, headers=headers)
            except httpx.TimeoutException as exc:
                last = AcquisitionError(FailureReason.TIMEOUT, f"firecrawl-local timeout: {exc}")
            except httpx.TransportError as exc:
                last = AcquisitionError(FailureReason.BACKEND_CRASH, f"firecrawl-local connection: {exc}")
            else:
                if response.status_code in _TRANSIENT_STATUS:
                    last = AcquisitionError(FailureReason.HTTP_5XX, f"firecrawl-local HTTP {response.status_code}")
                else:
                    return self._decode(response)
            if attempt + 1 < attempts:
                await asyncio.sleep(self.backoff * (2 ** attempt))
        raise last  # bounded retries exhausted

    @staticmethod
    def _decode(response: httpx.Response) -> dict[str, Any]:
        if 300 <= response.status_code < 400:
            raise FirecrawlPolicyViolation("loopback control API returned a redirect")
        try:
            body = response.json()
        except ValueError as exc:
            raise AcquisitionError(FailureReason.PARSE_ERROR, f"firecrawl-local non-JSON HTTP {response.status_code}") from exc
        if not isinstance(body, dict):
            raise AcquisitionError(FailureReason.PARSE_ERROR, "firecrawl-local response is not an object")
        if response.status_code >= 400 or body.get("success") is False:
            code = str(body.get("code") or "")
            message = f"firecrawl-local {response.status_code} {code}: {str(body.get('error') or '')[:300]}"
            if code == "CLOUD_ONLY":
                raise FirecrawlPolicyViolation(message)
            reason = _ERROR_REASONS.get(code) or status_failure(response.status_code) or FailureReason.HTTP_4XX
            raise AcquisitionError(reason, message)
        return body

    async def health(self) -> dict[str, Any]:
        body = await self._call("GET", "/health", retry=False)
        if body.get("engine") != EXPECTED_ENGINE or str(body.get("version")) != EXPECTED_VERSION:
            raise FirecrawlVersionMismatch(body.get("engine"), body.get("version"))
        if body.get("status") != "ok":
            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "firecrawl-local /health did not report status=ok")
        return body

    async def _request_page(self, kind, payload):
        try:
            return await self._call("POST", self.ROUTES[kind][1], payload)
        except (AcquisitionError, asyncio.CancelledError) as exc:
            if self._on_interrupted is not None and (
                    isinstance(exc, asyncio.CancelledError)
                    or exc.reason in {FailureReason.TIMEOUT, FailureReason.BACKEND_CRASH}):
                self._revoke_egress_scope()
                # These operations have no job ID and cannot confirm teardown.
                cleanup = asyncio.create_task(self._on_interrupted(self, False))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await asyncio.shield(cleanup)
                    raise
            raise

    async def scrape(self, url: str, options: Mapping[str, Any]) -> dict[str, Any]:
        payload = {"url": url, **{k: v for k, v in options.items() if k in _SCRAPE_KEYS}}
        body = await self._request_page("scrape", payload)
        assert_local_result(body)
        data = body.get("data")
        if not isinstance(data, Mapping):
            raise AcquisitionError(FailureReason.PARSE_ERROR, "firecrawl-local scrape without data")
        merged = dict(data)
        merged.setdefault("source", body.get("source", data.get("source")))
        assert_local_result(merged)
        return merged

    async def map(self, url: str, *, limit: int, search: str | None = None,
                  include_subdomains: bool = False, sitemap: str = "include") -> list[str]:
        payload: dict[str, Any] = {"url": url, "limit": int(limit), "includeSubdomains": bool(include_subdomains),
                                   "sitemap": sitemap if sitemap in {"include", "skip", "only"} else "include"}
        if search:
            payload["search"] = str(search)
        body = await self._request_page("map", payload)
        assert_local_result(body)
        links = []
        for item in body.get("links") or []:
            value = item.get("url") if isinstance(item, Mapping) else item
            if isinstance(value, str):
                links.append(value)
        return links

    async def start_job(self, kind: str, payload: Mapping[str, Any]) -> str:
        if kind not in {"crawl", "batch"}:
            raise FirecrawlPolicyViolation(f"unknown job kind {kind!r}")
        # Starting a job is not idempotent: never retry the POST.
        body = await self._call("POST", self.ROUTES[kind][1], payload, retry=False)
        assert_local_result(body)
        job_id = str(body.get("id") or "")
        if not _JOB_ID.fullmatch(job_id):
            raise AcquisitionError(FailureReason.PARSE_ERROR, "firecrawl-local job without a valid id")
        return job_id

    async def job_status(self, kind: str, job_id: str) -> dict[str, Any]:
        body = await self._call("GET", f"{self.ROUTES[kind][1]}/{job_id}")
        assert_local_result(body)
        return body

    async def cancel_job(self, kind: str, job_id: str) -> None:
        body = await self._call("DELETE", f"{self.ROUTES[kind][1]}/{job_id}", retry=False)
        if body.get("status") != "cancelled":
            raise AcquisitionError(FailureReason.PARSE_ERROR, "firecrawl-local did not confirm cancellation")

    async def run_job(self, kind: str, payload: Mapping[str, Any], *, timeout: float,
                      poll_interval: float = 0.5) -> dict[str, Any]:
        """Start a crawl/batch job, poll to completion, DELETE it on timeout/cancel."""
        if kind not in {"crawl", "batch"}:
            raise FirecrawlPolicyViolation(f"unknown job kind {kind!r}")
        if not isinstance(payload, Mapping):
            raise FirecrawlPolicyViolation("control operation requires an object payload")
        self._control_payload(self.ROUTES[kind][1], payload)
        with self._operation():
            return await self._run_job(kind, payload, timeout=timeout, poll_interval=poll_interval)

    async def _run_job(self, kind, payload, *, timeout, poll_interval):
        # Keep the non-idempotent POST alive while unwinding cancellation: its
        # reply may hold the only ID that can cancel the job on the server.
        start = asyncio.create_task(self.start_job(kind, payload))
        job_id = None
        finished = False
        try:
            async with asyncio.timeout(max(0.0, timeout)):
                job_id = await asyncio.shield(start)
                while True:
                    status = await self.job_status(kind, job_id)
                    state = status.get("status")
                    if state in {"completed", "failed", "cancelled"}:
                        finished = True
                        for item in status.get("data") or []:
                            if isinstance(item, Mapping):
                                assert_local_result(item)
                        return status
                    await asyncio.sleep(poll_interval)
        except TimeoutError as exc:
            raise AcquisitionError(FailureReason.TIMEOUT, f"firecrawl-local {kind} job timed out") from exc
        finally:
            if not finished:
                self._revoke_egress_scope()
                async def cleanup():
                    confirmed = False
                    try:
                        async with asyncio.timeout(2.0):
                            accepted_id = job_id or await start
                            await self.cancel_job(kind, accepted_id)
                            confirmed = True
                    except (AcquisitionError, TimeoutError):
                        pass
                    finally:
                        if self._on_interrupted is not None:
                            await self._on_interrupted(self, confirmed)

                cleanup_task = asyncio.create_task(cleanup())
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    await asyncio.shield(cleanup_task)
                    raise


class FirecrawlLocalManager:
    """Own a loopback Firecrawl child only under an enforced egress boundary."""

    def __init__(self, *, binary: str | None, home: str | Path, chrome_path: str | None = None,
                 start_timeout: float = 20.0, idle_seconds: float | None = 600.0,
                 browser: str = "auto", client_factory=None, patched_sha256: str | None = None):
        self.binary = _resolve_executable_file(binary)
        self.home = Path(home).resolve()
        self.chrome_path = _resolve_executable_file(chrome_path)
        self.start_timeout = start_timeout
        self.idle_seconds = idle_seconds
        self.browser = browser if browser in {"auto", "never", "always"} else "auto"
        self._client_factory = client_factory
        self._patched_sha256 = patched_sha256
        self._egress_bridge: FirecrawlEgressBridge | None = None
        self._process: subprocess.Popen | None = None
        self._process_temp: Path | None = None
        self._owned_tree = None
        self._client: FirecrawlLocalClient | None = None
        self._lock = asyncio.Lock()
        self._last_used = 0.0
        self._idle_task: asyncio.Task | None = None
        self._shutdown = False
        self.health_info: dict[str, Any] = {}
        self.env: dict[str, str] = {}

    @property
    def available(self) -> bool:
        return self.availability_error() is None

    def availability_error(self) -> AcquisitionError | None:
        if self._shutdown:
            return AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "firecrawl-local service shut down")
        if not _resolve_executable_file(self.binary):
            return AcquisitionError(FailureReason.BACKEND_UNAVAILABLE,
                                    f"{EXPECTED_ENGINE} {EXPECTED_VERSION} binary not found")
        if self.browser != "never" and not _resolve_executable_file(self.chrome_path):
            return AcquisitionError(FailureReason.BACKEND_UNAVAILABLE,
                                    f"firecrawl-local Chrome executable not found for browser={self.browser}")
        try:
            self._require_egress_boundary()
        except AcquisitionError as exc:
            return exc
        return None

    def _require_egress_boundary(self) -> str:
        expected = self._patched_sha256
        if isinstance(expected, str) and expected in _REVIEWED_EGRESS_DIGESTS and self.binary:
            try:
                if binary_checksum(Path(self.binary)) == expected:
                    return expected
            except OSError:
                pass
        raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, FIRECRAWL_EGRESS_UNAVAILABLE)

    def diagnose(self, health_info=None):
        """Preflight only: never spawns a child and never creates self.home."""
        out = []
        if not _resolve_executable_file(self.binary):
            out.append(PreflightDiagnostic("binary_missing", f"{EXPECTED_ENGINE} {EXPECTED_VERSION} binary not found"))
        if self.browser != "never" and not _resolve_executable_file(self.chrome_path):
            out.append(PreflightDiagnostic("chrome_missing", f"firecrawl-local Chrome executable not found for browser={self.browser}"))
        if health_info is not None:
            vd = version_diagnostic(health_info.get("engine"), health_info.get("version"))
            if vd is not None:
                out.append(vd)
        try:
            self._require_egress_boundary()
        except AcquisitionError as exc:
            out.append(PreflightDiagnostic("egress_boundary_missing", str(exc)))
        out.append(scrapling_diagnostic())
        return tuple(out)

    def live_preconditions(self, health_info=None):
        diags = self.diagnose(health_info=health_info)
        blocking = tuple(d for d in diags if d.blocking)
        return {"can_start": not blocking, "diagnostics": diags, "blocking_codes": tuple(d.code for d in blocking), "authorized_live_destination": None, "egress_boundary_established": not any(d.code == "egress_boundary_missing" for d in diags), "note": "No Job-local live destination is authorized while the egress boundary is missing; loopback SSRF refusal is unchanged and --allow-private is never used."}

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process is not None and self._process.poll() is None else None

    def command(self, port: int) -> list[str]:
        return [str(self.binary), "--browser", self.browser, "serve", "--host", "127.0.0.1", "--port", str(port)]

    async def _spawn(self, port, log):
        options = dict(env=self.env, cwd=str(self.home), stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        if sys.platform == "win32":
            from src.services.app_job_isolation import AppJobIsolationError
            from src.services.shared_resources.process_tree import spawn_owned

            async def record(_identity):
                # This daemon's ownership is tied to the in-process job handle.
                pass

            try:
                self._owned_tree = await spawn_owned(self.command(port), record=record,
                                                     creationflags=subprocess.CREATE_NO_WINDOW, **options)
            except AppJobIsolationError as exc:
                raise OSError("could not start an owned firecrawl-local process tree") from exc
            return self._owned_tree.process
        return subprocess.Popen(self.command(port), start_new_session=True, **options)

    async def client(self) -> FirecrawlLocalClient:
        async with self._lock:
            error = self.availability_error()
            if error is not None:
                raise error
            self._last_used = time.monotonic()
            if self._client is not None and self.pid is not None:
                return self._client
            await self._stop_locked()
            self.health_info = {}
            port = _free_port()
            self.env = _child_env(self.home, self.chrome_path)
            control_token = None
            try:
                self.home.mkdir(parents=True, exist_ok=True)
                self._process_temp = Path(mkdtemp(prefix="tmp-", dir=self.home))
                log = (self.home / "serve.log").open("ab")
            except OSError as exc:
                await self._stop_locked()
                code = getattr(exc, "winerror", None) or exc.errno
                raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE,
                                       f"could not prepare firecrawl-local home or log (OS error {code})") from exc
            # The executable creates throwaway Chrome profiles under the OS
            # temp directory. A forced stop skips its own profile cleanup.
            self.env.update({key: str(self._process_temp) for key in ("TEMP", "TMP", "TMPDIR")})
            try:
                if self._require_egress_boundary():
                    self._egress_bridge = FirecrawlEgressBridge()
                    self.env.update(await self._egress_bridge.start())
                    control_token = token_hex(32)
                    self.env["FIRECRAWL_LOCAL_TOKEN"] = control_token
                self._process = await self._spawn(port, log)
            except OSError as exc:
                await self._stop_locked()
                winerror = getattr(exc, "winerror", None)
                code = winerror or exc.errno
                detail = f"could not start firecrawl-local binary (OS error {code})"
                if winerror in {126, 1157}:  # ERROR_MOD_NOT_FOUND, ERROR_DLL_NOT_FOUND
                    detail += ": required DLL not found"
                raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE,
                                       detail) from exc
            except BaseException:
                await self._stop_locked()
                raise
            finally:
                for name in ("FIRECRAWL_LOCAL_TOKEN", "AOITALK_EGRESS_BRIDGE_TOKEN"):
                    self.env.pop(name, None)
                log.close()
            try:
                base_url = f"http://127.0.0.1:{port}"
                if self._client_factory is not None:
                    self._client = self._client_factory(base_url)
                else:
                    self._client = FirecrawlLocalClient(base_url, on_interrupted=self._finish_interrupted_operation,
                                                        egress_bridge=self._egress_bridge, control_token=control_token)
                return await self._await_ready(self._client)
            except BaseException:
                await self._stop_locked()
                raise

    async def _await_ready(self, client: FirecrawlLocalClient) -> FirecrawlLocalClient:
        last_error: Exception | None = None
        try:
            async with asyncio.timeout(self.start_timeout):
                while True:
                    if self._process.poll() is not None:
                        code = self._process.returncode
                        detail = f"firecrawl-local exited before /health (exit code {code})"
                        if sys.platform == "win32" and (code & 0xFFFFFFFF) == 0xC0000135:
                            detail += ": required DLL not found"
                        raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, detail)
                    try:
                        self.health_info = await client.health()
                    except (FirecrawlPolicyViolation, FirecrawlVersionMismatch):
                        raise
                    except Exception as exc:
                        last_error = exc
                        await asyncio.sleep(0.2)
                    else:
                        if self._egress_bridge is not None and (
                                self.health_info.get("egress_bridge") != EGRESS_PROTOCOL
                                or not self._egress_bridge.probed):
                            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE,
                                                   "Firecrawl egress protocol handshake failed")
                        self._client = client
                        self._start_idle_watch()
                        return client
        except TimeoutError as exc:
            detail = f"firecrawl-local /health did not become ready within {self.start_timeout:g} seconds"
            if last_error is not None:
                detail += f": {last_error}"
            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, detail) from exc

    def _start_idle_watch(self) -> None:
        if self._idle_task is not None and not self._idle_task.done():
            return

        async def watch():
            interval = min(1.0, self.idle_seconds) if self.idle_seconds else 1.0
            while True:
                await asyncio.sleep(interval)
                async with self._lock:
                    if self._process is None:
                        return
                    if self.pid is None or (self.idle_seconds and self._client is not None
                            and self._client.idle_for(self.idle_seconds)
                            and time.monotonic() - self._last_used >= self.idle_seconds):
                        await self._stop_locked()
                        return

        self._idle_task = asyncio.get_running_loop().create_task(watch())

    async def _finish_interrupted_operation(self, client, confirmed):
        # In 0.1.1 DELETE aborts the Rust task, which can skip closing the CDP
        # page. Recycle the owning process tree for any interrupted browser job.
        if confirmed and self.browser == "never":
            return
        async with self._lock:
            if self._client is client:
                await self._stop_locked()

    async def _stop_locked(self) -> None:
        client, self._client = self._client, None
        bridge, self._egress_bridge = self._egress_bridge, None
        process, self._process = self._process, None
        tree, self._owned_tree = self._owned_tree, None
        process_temp, self._process_temp = self._process_temp, None
        try:
            # End the owned clients of the bridge before waiting for its
            # stream shutdown. A browser can still hold a bridge connection.
            try:
                if tree is not None:
                    await asyncio.to_thread(tree.terminate_and_wait, 5)
                elif process is not None:
                    await asyncio.to_thread(_kill_own_tree, process)
            except (TimeoutError, subprocess.TimeoutExpired, OSError) as exc:
                logger.warning("Firecrawl process shutdown was not confirmed; retained scratch: %s", process_temp)
                raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "Firecrawl process shutdown was not confirmed") from exc
            if process_temp is not None:
                try:
                    await asyncio.to_thread(_remove_process_temp, process_temp)
                except OSError:
                    logger.warning("Firecrawl temporary directory cleanup failed: %s", process_temp, exc_info=True)
        finally:
            for label, close_resource in (("egress bridge", bridge.close if bridge is not None else None),
                                          ("client", client.aclose if client is not None else None)):
                if close_resource is not None:
                    try:
                        async with asyncio.timeout(5):
                            await close_resource()
                    except (TimeoutError, OSError):
                        logger.warning("Firecrawl %s cleanup did not complete", label, exc_info=True)

    async def close(self, *, shutdown=False) -> None:
        if shutdown:
            self._shutdown = True

        async def stop():
            async with self._lock:
                if self._idle_task is not None:
                    self._idle_task.cancel()
                    await asyncio.gather(self._idle_task, return_exceptions=True)
                    self._idle_task = None
                await self._stop_locked()

        cleanup = asyncio.create_task(stop())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await asyncio.shield(cleanup)
            raise
