"""Common web acquisition service (static HTML via the guarded HTTP path).

One HTTP fetch per request goes through :class:`OutboundGateway` (existing
pinned/SSRF-checked ``UrlIngestService`` transport, privacy gateway and per-hop
authority re-evaluation).  The sanitized HTML is parsed by the purpose's
primary backend; at most one configured alternative parser is tried on the
same HTML when the primary fails with a fallback-eligible reason or yields
low quality. Authenticated acquisition restores scoped browser state offline
and uses the same guarded HTTP transport for cookie-authenticated reads.
"""
import asyncio
import inspect
import re
import weakref
import zipfile
from dataclasses import replace
from html import escape
from io import BytesIO
from pathlib import Path

from urllib.parse import urlsplit

from .budgets import effective_deadline, remaining
from .browser_state import authorized_scope, browser_cookie_header, browser_states, scoped_snapshot
from .cache import CacheKey, PublicCache, normalize_url
from .extractors import Extraction, ScraplingExtractor, http_extract, scrapling_version, truncate_extraction
from .firecrawl_local import (
    EXPECTED_VERSION, FirecrawlLocalManager, binary_checksum, detected_chromium_major, job_failure_reason,
)
from .gateway import OutboundGateway, validate_url
from .models import AcquiredDocument, AcquireOptions, AcquisitionError, FailureReason
from .policy import check_unattended, classify_failure, may_fallback, revalidate_authority, status_failure
from .quality import DEFAULT_MIN_SCORE, assess_quality
from .sanitizer import SANITIZER_VERSION, sanitize
from .selection import CORPUS_REVISION, load_selection

PARSER_PURPOSES = frozenset({"html", "selector", "private"})
FIRECRAWL_SCRAPE_PURPOSES = frozenset({"document", "javascript"})
FIRECRAWL_JOB_PURPOSES = frozenset({"map", "crawl", "batch"})
_DOCUMENT_SUFFIXES = (".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp",
                      ".rtf", ".epub")
_DOCUMENT_MEDIA = ("application/pdf", "application/msword", "application/vnd.openxmlformats",
                   "application/vnd.ms-", "application/vnd.oasis.opendocument", "application/rtf",
                   "application/epub")
_RAW_FEED_MEDIA = frozenset({"application/json", "application/feed+json", "application/rss+xml",
                             "application/atom+xml", "application/xml", "text/xml", "text/plain"})
_OFFICE_TYPES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (".docx", "word/document.xml"),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": (".xlsx", "xl/workbook.xml"),
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": (".pptx", "ppt/presentation.xml"),
}
_FALLBACK_MARGIN = 0.1
MAX_BATCH_CONCURRENCY = 16
_shared_caches: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def shared_public_cache(*, ttl_seconds: float | None = 900.0, max_entries: int = 256) -> PublicCache:
    """Process-wide public cache for the running event loop (shared by all agents)."""
    loop = asyncio.get_running_loop()
    cache = _shared_caches.get(loop)
    if cache is None or (cache.ttl_seconds, cache.max_entries) != (ttl_seconds, max_entries):
        cache = PublicCache(ttl_seconds=ttl_seconds, max_entries=max_entries)
        _shared_caches[loop] = cache
    return cache


_firecrawl_managers: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_synchronous_firecrawl_managers: dict = {}


def shared_firecrawl_manager(config):
    """One Firecrawl Local manager per configuration and running event loop."""
    section = _section(config).get("firecrawl_local")
    if not isinstance(section, dict) or not section.get("enabled", False):
        return None
    from .firecrawl_local import resolve_binary, resolve_chrome
    binary = resolve_binary(section.get("binary_path") or None)
    home = str(Path(section.get("home_dir") or "data/web_acquisition/firecrawl_home").resolve())
    chrome = resolve_chrome(section.get("chrome_path") or None)
    browser = str(section.get("browser", "auto"))
    start_timeout = float(section.get("start_timeout_seconds", 20))
    idle_seconds = float(section.get("idle_shutdown_seconds", 600)) or None
    digest = section.get("patched_sha256")
    digest = digest.lower() if isinstance(digest, str) else None
    key = (binary, home, chrome, browser, start_timeout, idle_seconds, digest)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        managers = _synchronous_firecrawl_managers
    else:
        managers = _firecrawl_managers.setdefault(loop, {})
    manager = managers.get(key)
    if manager is None:
        manager = FirecrawlLocalManager(
            binary=binary, home=home, chrome_path=chrome,
            start_timeout=start_timeout,
            idle_seconds=idle_seconds,
            browser=browser, patched_sha256=digest)
        managers[key] = manager
    return manager


async def shutdown_firecrawl_managers():
    loop = asyncio.get_running_loop()
    managers = tuple(_firecrawl_managers.get(loop, {}).values())
    results = await asyncio.gather(*(manager.close(shutdown=True) for manager in managers), return_exceptions=True)
    failures = [result for result in results if isinstance(result, BaseException)]
    if failures:
        raise BaseExceptionGroup("Firecrawl Local shutdown failed", failures)
    _firecrawl_managers.pop(loop, None)


def _section(config) -> dict:
    if isinstance(config, dict):
        section = config.get("web_acquisition", {})
        return section if isinstance(section, dict) else {}
    settings = getattr(config, "config", None)
    if isinstance(settings, dict):
        section = settings.get("web_acquisition", {})
        if isinstance(section, dict):
            return section
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            section = getter("web_acquisition", {})
            if isinstance(section, dict):
                return section
        except Exception:
            pass
    return {}


def _is_textual(media_type: str) -> bool:
    media = (media_type or "").split(";", 1)[0].strip().lower()
    return (not media or media.startswith("text/") or "html" in media or media.endswith("+xml")
            or media in {"application/xml"})


def _shareable_response(response):
    from src.services.url_ingest_service import _public_http_response

    return not response.extensions.get("aoi_private_redirect") and _public_http_response(response)


def _document_extension(media_type, content):
    media = media_type.partition(";")[0].strip().lower()
    if media == "application/pdf" and content.startswith(b"%PDF-") and b"%%EOF" in content[-1024:]:
        return ".pdf"
    office = _OFFICE_TYPES.get(media)
    if office is not None and content.startswith(b"PK\x03\x04"):
        extension, member = office
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                archive.getinfo(member)
        except (zipfile.BadZipFile, KeyError):
            return None
        return extension
    return None


class WebAcquisitionService:
    def __init__(self, *, gateway=None, authorize=None, cache=None, selection_profile=None, config=None,
                 selection_path="config/web_acquisition_selection.json", versions=None, parsers=None,
                 extraction_revision="", adaptive_storage_path=None, min_quality=None, firecrawl=None,
                 privacy_gateway=None):
        self.gateway = gateway if gateway is not None else OutboundGateway(config=config, privacy_gateway=privacy_gateway)
        self.authorize = authorize
        self.config = config
        section = _section(config)
        self.cache = cache if cache is not None else PublicCache(
            ttl_seconds=section.get("public_cache_ttl_seconds", 900.0),
            max_entries=section.get("public_cache_max_entries", 256))
        self.min_quality = float(min_quality if min_quality is not None
                                 else section.get("min_quality_score", DEFAULT_MIN_SCORE))
        storage = adaptive_storage_path if adaptive_storage_path is not None else section.get("adaptive_storage_path")
        self.scrapling = ScraplingExtractor(adaptive_storage_path=storage or None)
        # Parsers receive sanitized HTML only; network-capable adapters require
        # a separate, enforced transport boundary and are not registered here.
        builtin = {"http": self._http_parser}
        if section.get("scrapling_enabled", True):
            builtin["scrapling"] = self._scrapling_parser
        self.parsers = {**builtin, **dict(parsers or {})}
        self.versions = dict(versions or {})
        if "scrapling" in self.parsers and "scrapling_version" not in self.versions and parsers is None:
            self.versions["scrapling_version"] = scrapling_version()
        self.extraction_revision = extraction_revision
        fc = section.get("firecrawl_local") if isinstance(section.get("firecrawl_local"), dict) else {}
        self.firecrawl_limits = {
            "map_limit": int(fc.get("map_limit_max", 500)), "crawl_limit": int(fc.get("crawl_limit_max", 50)),
            "crawl_depth": int(fc.get("crawl_depth_max", 3)), "concurrency": int(fc.get("max_concurrency", 4)),
            "job_timeout": float(fc.get("job_timeout_seconds", 120)),
            "scrape_timeout_ms": int(fc.get("scrape_timeout_ms", 30_000))}
        self.firecrawl = firecrawl if firecrawl is not None else shared_firecrawl_manager(config)
        if selection_profile is None:
            selection_profile = section.get("selection_profile", "conservative")
        selection_versions = self.versions
        if selection_profile == "measured":
            self.versions.setdefault("sanitizer_version", SANITIZER_VERSION)
            self.versions.setdefault("corpus_revision", CORPUS_REVISION)
            if isinstance(self.firecrawl, FirecrawlLocalManager) and self.firecrawl.binary:
                if "firecrawl_checksum" not in self.versions:
                    try:
                        self.versions["firecrawl_checksum"] = binary_checksum(Path(self.firecrawl.binary))
                    except OSError:
                        pass  # No matching measurement can be applied without the digest.
                if "chromium_major" not in self.versions and self.firecrawl.browser != "never":
                    # This Chrome version validates the public backend profile.
                    # It does not identify the separate authenticated browser.
                    selection_versions = {
                        **self.versions,
                        "chromium_major": detected_chromium_major(self.firecrawl.chrome_path),
                    }
        self.selection_profile, self.selection = load_selection(
            selection_profile, selection_path, selection_versions)

    @classmethod
    def shared(cls, *, config=None, authorize=None, **kwargs):
        """Service bound to the process-wide public cache of the running loop."""
        if kwargs.get("privacy_gateway") is None and kwargs.get("gateway") is None:
            from src.services.outbound_privacy_service import OutboundPrivacyGateway
            from src.services.turn_context import get_turn_context

            turn = get_turn_context()
            kwargs["privacy_gateway"] = OutboundPrivacyGateway(
                config, user_id=getattr(turn, "user_id", None), session_id=getattr(turn, "session_id", None),
            )
        section = _section(config)
        cache = shared_public_cache(ttl_seconds=section.get("public_cache_ttl_seconds", 900.0),
                                    max_entries=section.get("public_cache_max_entries", 256))
        return cls(config=config, authorize=authorize, cache=cache, **kwargs)

    def backend_choices(self, purpose):
        """Return the validated (primary, fallback) selection for ``purpose``."""
        return self.selection[purpose]

    def _http_parser(self, html, url, options=None, *, allow_adaptive=True):
        return http_extract(html, url, options)

    def _scrapling_parser(self, html, url, options=None, *, allow_adaptive=True):
        return self.scrapling.extract(html, url, options, allow_adaptive=allow_adaptive)

    async def _run_parser(self, backend, html, url, options, allow_adaptive) -> Extraction:
        parser = self.parsers.get(backend)
        if parser is None:
            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, f"{backend} is not available")
        try:
            if parser in (self._http_parser, self._scrapling_parser):
                result = await asyncio.to_thread(parser, html, url, options, allow_adaptive=allow_adaptive)
            else:
                result = parser(html, url)
                if inspect.isawaitable(result):
                    result = await result
        except AcquisitionError:
            raise
        except Exception as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(reason, FailureReason):
                raise
            raise AcquisitionError(FailureReason.BACKEND_CRASH, f"{backend}: {type(exc).__name__}: {exc}") from exc
        return result if isinstance(result, Extraction) else Extraction(text=str(result or ""))

    def _quality(self, extraction):
        return assess_quality(extraction.text, link_text_chars=extraction.link_text_chars,
                              min_score=self.min_quality)

    async def acquire(self, url, context, *, purpose=None, options=None, backend=None):
        context = replace(context, deadline=effective_deadline(None, context.deadline))
        timeout = remaining(context.deadline)
        private = context.is_private
        if (purpose is None and backend is None and not private and self._firecrawl_available()
                and not (options and (options.css or options.similar or options.adaptive_id or options.screenshot
                                      or options.wait_for_ms is not None))
                and validate_url(url)[0].path.lower().endswith(_DOCUMENT_SUFFIXES)):
            purpose = "document"
        operation = self._acquire(url, context, purpose=purpose, options=options, backend=backend)
        doc = await asyncio.wait_for(operation, timeout) if timeout is not None else await operation
        media = (doc.media_type or "").lower()
        if (purpose is None and backend is None and not private and self._firecrawl_available()
                and not (options and (options.css or options.similar or options.adaptive_id))
                and doc.failure_reason == FailureReason.UNSUPPORTED_FORMAT.value
                and media.startswith(_DOCUMENT_MEDIA)):
            # Limited fallback: one document-capable alternative, recorded on the result.
            timeout = remaining(context.deadline)
            retry = self._acquire(url, context, purpose="document", options=options, backend="firecrawl")
            routed = await asyncio.wait_for(retry, timeout) if timeout is not None else await retry
            attempts = [*doc.provenance.get("attempts", [{"backend": doc.backend,
                                                          "failure": doc.failure_reason}]),
                        *routed.provenance.get("attempts", [])]
            return replace(routed, fallback_from=doc.backend,
                           provenance={**routed.provenance, "attempts": attempts,
                                       "fallback_reason": doc.failure_reason})
        return doc

    async def authorize_target(self, context, url, target_url=None):
        """Recheck execution authority and the current outbound policy for a URL."""
        parts, _ = validate_url(target_url or url)
        await revalidate_authority(context, self.authorize, config=self.config)
        from src.services.outbound_privacy_service import OutboundPrivacyGateway
        from src.services.turn_context import get_turn_context
        turn = context.turn_context or get_turn_context()
        OutboundPrivacyGateway(
            self.config, user_id=getattr(turn, "user_id", None),
            session_id=getattr(turn, "session_id", None),
        ).ensure_provider_allowed("url_ingest", base_url=parts.geturl())
        if isinstance(self.gateway, OutboundGateway):
            ensure_allowed = getattr(self.gateway.privacy_gateway, "ensure_provider_allowed", None)
            if callable(ensure_allowed):
                ensure_allowed("url_ingest", base_url=parts.geturl())

    async def _authorize_browser_scope(self, context, url):
        remaining(context.deadline)
        await self.authorize_target(context, url)
        scope = await authorized_scope(context, url)
        remaining(context.deadline)
        return scope

    async def save_authenticated_browser_state(self, url, context, *, capture_state):
        """Capture a snapshot through a trusted, already authorized scoped login.

        The callback must use a browser context opened for this scope by the
        authenticated login flow. Shared default profiles are ineligible.
        """
        context = replace(context, deadline=effective_deadline(None, context.deadline))
        scope = await self._authorize_browser_scope(context, url)
        timeout = remaining(context.deadline)
        try:
            state = await asyncio.wait_for(capture_state(), timeout)
        except Exception:
            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "browser state capture failed") from None
        snapshot = scoped_snapshot(state, scope[2])
        if await self._authorize_browser_scope(context, url) != scope:
            raise AcquisitionError(FailureReason.AUTHORITY_REVOKED)
        remaining(context.deadline)
        browser_states.save(scope, snapshot)

    async def _acquire_authenticated(self, url, context, options, backend):
        from src.services.local_browser.acquisition_session import offline_context

        if options.screenshot or options.wait_for_ms is not None or backend not in {None, "restricted_browser"}:
            raise AcquisitionError(FailureReason.POLICY_DENIED, "authenticated acquisition is read-only HTTP")
        if not isinstance(self.gateway, OutboundGateway):
            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "guarded HTTP transport is required")
        scope = await self._authorize_browser_scope(context, url)
        snapshot = browser_states.restore(scope)

        async def approve(target):
            if validate_url(target)[1] != scope[2]:
                raise AcquisitionError(FailureReason.POLICY_DENIED, "request outside authenticated origin")
            if await self._authorize_browser_scope(context, target) != scope:
                raise AcquisitionError(FailureReason.AUTHORITY_REVOKED)

        async def approve_hop(target):
            await approve(target)
            if context.ledger is not None:
                await context.ledger.consume("hops")

        if context.ledger is not None:
            await context.ledger.consume("pages")
            await context.ledger.consume("browsers")
        wire_budget = context.ledger.wire_budget if context.ledger is not None else None
        try:
            async with offline_context(snapshot) as browser:
                async def cookies(target):
                    header = await browser_cookie_header(browser, target)
                    if not header:
                        raise AcquisitionError(FailureReason.POLICY_DENIED, "no matching browser cookies")
                    return header

                await approve(url)
                response = await self.gateway.request(
                    url, hop_authorize=approve_hop, send_authorize=approve, wire_budget=wire_budget,
                    cookie_header_for=cookies,
                )
            await approve(str(response.url))
            result = await self._build(url, response, "http", None, options, True, {})
            result.backend = "restricted_browser"
            result.backend_version = self._backend_version(result.backend)
            await approve(result.final_url)
            return result
        except Exception as exc:
            # Browser and transport errors can contain a private URL or raw
            # storage values. Only a classified reason crosses this boundary.
            from src.services.local_browser.runtime import LocalBrowserUnavailable

            reason = (FailureReason.BACKEND_UNAVAILABLE if isinstance(exc, LocalBrowserUnavailable)
                      else classify_failure(exc))
            raise AcquisitionError(reason) from None

    async def _acquire(self, url, context, *, purpose=None, options=None, backend=None):
        validate_url(url)
        check_unattended(context)
        options = options or AcquireOptions()
        auto_purpose = purpose is None
        private = context.is_private
        render_required = options.screenshot or options.wait_for_ms is not None
        if render_required:
            check_unattended(context, screenshot=options.screenshot)
            if private:
                raise AcquisitionError(FailureReason.POLICY_DENIED, "private rendering is unavailable")
            if purpose not in {None, "javascript"} or backend not in {None, "firecrawl"}:
                raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE, "rendering requires a browser backend")
            purpose = "javascript"
        if purpose is None:
            purpose = "private" if private else ("selector" if options.css or options.similar else "html")
        elif private:
            if purpose in FIRECRAWL_SCRAPE_PURPOSES | FIRECRAWL_JOB_PURPOSES:
                raise AcquisitionError(FailureReason.POLICY_DENIED,
                    "authenticated/private content never uses Firecrawl Local; "
                    "logged-in browsing belongs to the existing local_browser broker")
            purpose = "private"
        if context.authenticated:
            return await self._acquire_authenticated(url, context, options, backend)
        feed = purpose == "feed"
        if feed and backend not in {None, "http"}:
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE, "feed acquisition uses HTTP")
        if not feed and purpose not in self.selection:
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE, str(purpose))

        async def authorize_current(ctx, target_url=None):
            await self.authorize_target(ctx, url, target_url)

        await authorize_current(context)
        timeout = remaining(context.deadline)
        primary, fallback = ("http", None) if feed else self.backend_choices(purpose)
        if backend is not None:
            if private and backend == "firecrawl":
                raise AcquisitionError(FailureReason.POLICY_DENIED, "private content cannot use firecrawl")
            primary, fallback = backend, None
        if purpose in FIRECRAWL_JOB_PURPOSES:
            if not self._firecrawl_available():
                raise self._firecrawl_unavailable()
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE,
                                   f"use map_site/crawl_site/acquire_batch for {purpose!r}")
        if purpose == "document" and (options.css or options.similar or options.adaptive_id):
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE, "CSS/adaptive extraction requires HTML")
        guarded_http = isinstance(self.gateway, OutboundGateway)
        if purpose == "document" and backend is None:
            if guarded_http:
                return await self._acquire_public_document(url, context, options, primary, fallback)
            if primary == "document_worker":
                primary, fallback = fallback, None
        document_worker = (guarded_http and not private and purpose in {"html", "document"}
                           and not (options.css or options.similar or options.adaptive_id)
                           and (backend == "document_worker" or (backend is None and auto_purpose)))
        if document_worker and backend == "document_worker":
            purpose = "document"
            primary, fallback = "http", None
        if primary == "firecrawl" and purpose == "javascript" and backend is None and not render_required:
            return await self._acquire_javascript(url, context, options, authorize_current)
        if primary == "firecrawl" and (purpose in FIRECRAWL_SCRAPE_PURPOSES or backend == "firecrawl"):
            return await self._acquire_firecrawl(url, context, purpose, options, authorize_current)
        if ((purpose not in PARSER_PURPOSES and not (document_worker or feed))
                or primary not in {"scrapling", "http"} | set(self.parsers)):
            raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE,
                                   f"{primary} backend for purpose {purpose!r} is not configured")
        selected = primary
        notes = {}
        if selected not in self.parsers:
            if fallback is None or fallback not in self.parsers:
                raise AcquisitionError(FailureReason.BACKEND_UNAVAILABLE,
                                       f"{selected} backend is not available")
            notes["primary_disabled"] = selected
            selected, fallback = fallback, None
        if fallback is not None and fallback not in self.parsers:
            fallback = None

        async def fetch():
            hops = []
            if context.ledger is not None:
                await context.ledger.consume("pages")
            if isinstance(self.gateway, OutboundGateway):
                async def authorize_send(hop_url):
                    remaining(context.deadline)
                    await authorize_current(context, hop_url)
                    remaining(context.deadline)

                async def authorize_hop(hop_url):
                    await authorize_send(hop_url)
                    hops.append(hop_url)
                    if context.ledger is not None:
                        await context.ledger.consume("hops")
                privacy = {"private": True} if private else {}
                response = await self.gateway.request(
                    url, method="GET", hop_authorize=authorize_hop,
                    send_authorize=authorize_send,
                    wire_budget=context.ledger.wire_budget if context.ledger is not None else None,
                    **privacy)
            else:
                response = await self.gateway.request(url, method="GET")
            document = await self._build(url, response, selected, fallback, options, private, notes,
                                         document_worker=bool(document_worker), document_only=purpose == "document",
                                         feed=feed)
            document.provenance["redirect_hops"] = list(dict.fromkeys(hops))
            if hops:
                document.provenance["http_attempts"] = len(hops)
            return document

        async def authorize_result(value):
            # Recheck every recorded destination under the current policy before
            # exposing content fetched through a previously authorized chain.
            for target in dict.fromkeys([*value.provenance.get("redirect_hops", []), value.final_url]):
                await authorize_current(context, target)

        if not private and context.policy_fingerprint and not urlsplit(url).query:
            key = self._cache_key(url, purpose, selected, primary, fallback, options, context,
                                  document_worker=document_worker)
            return await self.cache.get_or_create(key, context, authorize_current, fetch,
                                                  authorize_result=authorize_result)
        value = await asyncio.wait_for(fetch(), timeout) if timeout is not None else await fetch()
        await authorize_result(value)
        remaining(context.deadline)
        return value

    def _cache_key(self, url, purpose, selected, primary, fallback, options, context, *, document_worker=False):
        return CacheKey(normalize_url(url), ("text", "markdown", "html", "links", "metadata"), False,
                        selected, self._backend_version(selected), SANITIZER_VERSION,
                        repr((self.selection_profile, purpose, primary, fallback,
                              self._backend_version(fallback), self.extraction_revision,
                              options.cache_signature(), self.min_quality, document_worker)),
                        context.policy_fingerprint)

    async def _build(self, url, response, selected, fallback, options, private, notes, *,
                     document_worker=False, document_only=False, feed=False):
        final_url = str(response.url)
        media_type = response.headers.get("content-type", "")
        status = str(response.status_code)
        base = dict(source_url=url, final_url=final_url, status=status, media_type=media_type,
                    sanitizer_version=SANITIZER_VERSION, private=private)
        failure = status_failure(response.status_code)
        provenance = {"notes": notes, "response_bytes": len(response.content)}
        if failure is None and document_worker:
            extension = _document_extension(media_type, response.content)
            if extension is not None:
                provenance["cacheable"] = not urlsplit(url).query and _shareable_response(response)
                return await self._convert_document(response.content, extension, options, base, provenance)
        media = media_type.partition(";")[0].strip().casefold()
        if feed and failure is None and media in _RAW_FEED_MEDIA:
            raw = response.text
            provenance["cacheable"] = not private and not urlsplit(url).query and _shareable_response(response)
            return AcquiredDocument(backend=selected, backend_version=self._backend_version(selected),
                                    text=raw[:options.max_chars], provenance=provenance, **base)
        if failure is None and (document_only or (feed and media != "text/html") or not _is_textual(media_type)):
            failure = FailureReason.UNSUPPORTED_FORMAT
        if failure is not None:
            return AcquiredDocument(backend=selected, backend_version=self._backend_version(selected),
                                    failure_reason=failure.value, provenance=provenance, **base)
        raw = response.text
        if media_type.partition(";")[0].strip().lower() in {"text/plain", "text/markdown"}:
            raw = f"<pre>{escape(raw)}</pre>"
        html = sanitize(raw, final_url)
        shareable = not private and not urlsplit(url).query and _shareable_response(response)
        allow_adaptive = shareable
        # The output limit must not make usable content look like a JS shell.
        parse_options = replace(options, max_chars=None)
        attempts = []
        backend, fallback_from, fallback_reason = selected, None, None
        try:
            extraction = await self._run_parser(selected, html, final_url, parse_options, allow_adaptive)
            quality = self._quality(extraction)
            attempts.append({"backend": selected, "score": quality.score, "ok": quality.ok})
            if not quality.ok:
                fallback_reason = FailureReason.LOW_QUALITY
        except AcquisitionError as exc:
            if not may_fallback(exc.reason) or fallback is None:
                raise
            extraction, quality, fallback_reason = None, None, exc.reason
            attempts.append({"backend": selected, "failure": exc.reason.value, "error": str(exc)[:300]})
        if fallback_reason is not None and fallback is not None and fallback != selected:
            # Limited fallback: one alternative parser on the same HTML, no refetch.
            try:
                alternative = await self._run_parser(fallback, html, final_url, parse_options, allow_adaptive)
            except AcquisitionError as exc:
                attempts.append({"backend": fallback, "failure": exc.reason.value, "error": str(exc)[:300]})
                if extraction is None or not may_fallback(exc.reason):
                    raise
            else:
                alt_quality = self._quality(alternative)
                attempts.append({"backend": fallback, "score": alt_quality.score, "ok": alt_quality.ok})
                if (extraction is None or (alt_quality.ok and not quality.ok)
                        or alt_quality.score >= quality.score + _FALLBACK_MARGIN):
                    extraction, quality = alternative, alt_quality
                    backend, fallback_from = fallback, selected
        failure_reason = None if extraction.text.strip() else FailureReason.EMPTY_BODY.value
        render_candidate = (not private and not quality.ok and "fragment" in quality.reasons
                            and bool(re.search(r"<script\b", raw, re.IGNORECASE)))
        if render_candidate and failure_reason is None:
            failure_reason = FailureReason.LOW_QUALITY.value
        extraction = truncate_extraction(extraction, options.max_chars)
        provenance = {"attempts": attempts, "notes": {**notes, **extraction.notes},
                      "fallback_reason": fallback_reason.value if fallback_reason else None,
                      "cacheable": shareable and not render_candidate, "response_bytes": len(response.content),
                      "render_candidate": render_candidate}
        return AcquiredDocument(backend=backend, backend_version=self._backend_version(backend),
                                title=extraction.title, text=extraction.text, markdown=extraction.markdown,
                                sanitized_html=extraction.html or html, links=list(extraction.links),
                                metadata=dict(extraction.metadata), extracted=dict(extraction.extracted),
                                quality=quality.to_dict(), failure_reason=failure_reason,
                                fallback_from=fallback_from, provenance=provenance, **base)

    async def _convert_document(self, content, extension, options, base, provenance):
        from src.tools.documents.office_reader import OFFICE_TIMEOUT_ERROR, convert_web_document_to_markdown

        result = await convert_web_document_to_markdown(content, f"download{extension}")
        if not result["success"]:
            error = result.get("error")
            if error == OFFICE_TIMEOUT_ERROR:
                failure = FailureReason.TIMEOUT
            elif error == "変換結果が空でした" and extension == ".pdf":
                failure = FailureReason.UNSUPPORTED_SCANNED
            else:
                failure = FailureReason.DOCUMENT_UNREADABLE
            provenance["attempts"] = [{"backend": "document_worker", "failure": failure.value}]
            return AcquiredDocument(backend="document_worker", failure_reason=failure.value,
                                    provenance=provenance, **base)
        extraction = Extraction(text=result["content"], markdown=result["content"])
        quality = self._quality(extraction).to_dict()
        extraction = truncate_extraction(extraction, options.max_chars)
        provenance["attempts"] = [{"backend": "document_worker", "score": quality["score"], "ok": quality["ok"]}]
        if extraction.notes:
            provenance["notes"] = {**provenance.get("notes", {}), **extraction.notes}
        return AcquiredDocument(backend="document_worker", text=extraction.text, markdown=extraction.markdown,
                                quality=quality, provenance=provenance, **base)

    def _backend_version(self, backend):
        key = {"scrapling": "scrapling_version", "firecrawl": "firecrawl_checksum",
               "restricted_browser": "chromium_major"}.get(backend, backend)
        return str(self.versions.get(key, EXPECTED_VERSION if backend == "firecrawl" else "")) if key else ""

    async def acquire_many(self, urls, context, *, concurrency=4, **kwargs):
        """Acquire several URLs in parallel; failures become classified documents."""
        semaphore = asyncio.Semaphore(min(MAX_BATCH_CONCURRENCY, max(1, int(concurrency))))

        async def one(target):
            async with semaphore:
                try:
                    return await self.acquire(target, context, **kwargs)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    return failed_document(target, exc, private=context.is_private)
        return await asyncio.gather(*(one(url) for url in urls))

    # ----- Firecrawl Local (public pages only) -------------------------------

    def _firecrawl_available(self) -> bool:
        return isinstance(self.firecrawl, FirecrawlLocalManager) and self.firecrawl.available

    async def _firecrawl_client(self):
        if not self._firecrawl_available():
            raise self._firecrawl_unavailable()
        return await self.firecrawl.client()

    def _firecrawl_unavailable(self):
        if isinstance(self.firecrawl, FirecrawlLocalManager):
            error = self.firecrawl.availability_error()
            if error is not None:
                return error
        return AcquisitionError(FailureReason.BACKEND_UNAVAILABLE, "firecrawl-local is not available")

    @staticmethod
    async def _public_destination(url):
        """Pre/post check: scheme/host policy and that DNS resolves only to public addresses."""
        parts, _ = validate_url(url)
        from src.services.url_ingest_service import UrlIngestService
        try:
            await UrlIngestService._resolve_public_url(parts.geturl())
        except ValueError as exc:
            raise ValueError(f"ssrf_blocked: {exc}") from exc

    def _firecrawl_egress_scope(self, client, kind, urls, context):
        if context.is_private:
            raise AcquisitionError(FailureReason.POLICY_DENIED, "authenticated/private content never uses Firecrawl Local")

        async def authorize(url):
            from ._transport import resolve_public_address

            remaining(context.deadline)
            check_unattended(context)
            await self.authorize_target(context, url)
            parts, (_, _, port) = validate_url(url)
            address = await resolve_public_address(parts.hostname, port)
            await self.authorize_target(context, url)
            if context.ledger is not None:
                await context.ledger.consume("hops")
            return address

        return client.egress_scope(kind, urls, authorize, context.deadline)

    async def _guard_target(self, context, url):
        if not self._firecrawl_available():
            raise self._firecrawl_unavailable()
        validate_url(url)
        check_unattended(context)
        if context.authenticated or context.private:
            raise AcquisitionError(FailureReason.POLICY_DENIED,
                                   "authenticated/private content never uses Firecrawl Local")
        await self.authorize_target(context, url)
        await self._public_destination(url)

    def _filter_discovered(self, root, urls, *, allow_subdomains=False, limit=None):
        """Keep same-site http(s) URLs that pass the static SSRF policy; report the rest."""
        _, (_, root_host, _) = validate_url(root)
        kept, dropped, seen = [], [], set()
        for candidate in urls:
            try:
                parts, (_, host, _) = validate_url(candidate)
            except ValueError:
                dropped.append({"url": candidate, "reason": FailureReason.SSRF_BLOCKED.value})
                continue
            if host != root_host and not (allow_subdomains and host.endswith("." + root_host)):
                dropped.append({"url": candidate, "reason": "external"})
                continue
            key = normalize_url(parts.geturl())
            if key in seen:
                continue
            seen.add(key)
            if limit is not None and len(kept) >= limit:
                dropped.append({"url": candidate, "reason": "limit"})
                continue
            kept.append(candidate)
        return kept, dropped

    def _scrape_options(self, options, purpose):
        from .firecrawl_local import build_scrape_options
        formats = ["markdown", "html", "links"]
        if options.screenshot:
            formats.append("screenshot")
        return build_scrape_options(formats=formats, only_main_content=options.main_content_only,
                                    timeout_ms=self.firecrawl_limits["scrape_timeout_ms"],
                                    wait_for_ms=options.wait_for_ms)

    async def _acquire_javascript(self, url, context, options, authorize_current):
        if options.css or options.similar or options.adaptive_id:
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE, "CSS/adaptive extraction uses Scrapling")
        rendered = None
        tried_firecrawl = self._firecrawl_available()
        try:
            rendered = await self._acquire_firecrawl(url, context, "javascript", options, authorize_current)
        except AcquisitionError as exc:
            reason = exc.reason
            if not may_fallback(reason) or (not tried_firecrawl and not isinstance(self.gateway, OutboundGateway)):
                raise
        else:
            if rendered.failure_reason is None and rendered.quality.get("ok", True):
                return rendered
            reason = FailureReason(rendered.failure_reason or FailureReason.LOW_QUALITY)
        if not may_fallback(reason):
            return rendered
        # Once the renderer has run, try only the primary available HTML parser.
        # With the renderer offline, retain the normal two-parser HTML policy.
        parser = None
        if tried_firecrawl:
            parser = next((item for item in self.backend_choices("html") if item in self.parsers), None)
        static = await self._acquire(url, context, purpose="html", options=options, backend=parser)
        winner = static
        if rendered is not None and rendered.ok and (
            (static.ok and rendered.quality.get("score", 0) >= static.quality.get("score", 0))
            or (static.failure_reason is not None and may_fallback(FailureReason(static.failure_reason)))
        ):
            winner = rendered
        attempt = {"backend": "firecrawl", "failure": reason.value, "attempted": tried_firecrawl}
        if rendered is not None and "score" in rendered.quality:
            attempt["score"] = rendered.quality["score"]
        attempts = [attempt,
                    *static.provenance.get("attempts", [{"backend": static.backend,
                                                          "failure": static.failure_reason}])]
        return replace(winner, fallback_from="firecrawl" if winner is static else None,
                       provenance={**winner.provenance, "fallback_reason": reason.value, "attempts": attempts})

    async def _acquire_firecrawl(self, url, context, purpose, options, authorize_current):
        if not self._firecrawl_available():
            raise self._firecrawl_unavailable()
        if options.css or options.similar or options.adaptive_id:
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE,
                                   "CSS/adaptive extraction uses the selector purpose (Scrapling)")
        if options.screenshot:
            check_unattended(context, screenshot=True)
        client_factory = self._firecrawl_client
        await self._public_destination(url)
        scrape_options = self._scrape_options(options, purpose)

        async def fetch():
            if context.ledger is not None:
                await context.ledger.consume("pages")
            client = await client_factory()
            with self._firecrawl_egress_scope(client, "scrape", (url,), context):
                data = await client.scrape(url, scrape_options)
            return await self._firecrawl_document(url, data, context, options)

        timeout = remaining(context.deadline)
        async def authorize_result(value):
            await authorize_current(context, value.final_url)

        if context.policy_fingerprint and not urlsplit(url).query:
            key = self._cache_key(url, purpose, "firecrawl", "firecrawl", None, options, context)
            return await self.cache.get_or_create(key, context, authorize_current, fetch,
                                                  authorize_result=authorize_result)
        return await asyncio.wait_for(fetch(), timeout) if timeout is not None else await fetch()

    async def _acquire_public_document(self, url, context, options, primary, fallback):
        # Skip an unavailable alternative before attempting a second download.
        if primary == "firecrawl" and not self._firecrawl_available() and fallback == "document_worker":
            primary, fallback = fallback, None
        if fallback == "firecrawl" and not self._firecrawl_available():
            fallback = None
        document = None
        try:
            document = await self._acquire(url, context, purpose="document", options=options, backend=primary)
        except (AcquisitionError, OSError) as exc:
            reason = classify_failure(exc)
            if fallback is None or not may_fallback(reason):
                raise
        else:
            if fallback is None or (document.ok and document.quality.get("ok", True)):
                return document
            reason = FailureReason(document.failure_reason or FailureReason.LOW_QUALITY)
            if not may_fallback(reason):
                return document
        alternative = await self._acquire(url, context, purpose="document", options=options, backend=fallback)
        winner = alternative
        if document is not None and document.ok and (
                (alternative.ok and document.quality.get("score", 0) >= alternative.quality.get("score", 0))
                or (alternative.failure_reason is not None
                    and may_fallback(FailureReason(alternative.failure_reason)))):
            winner = document
        attempt = {"backend": primary, "failure": reason.value}
        if document is not None and "score" in document.quality:
            attempt["score"] = document.quality["score"]
        attempts = [attempt,
                    *alternative.provenance.get("attempts", [{"backend": alternative.backend,
                                                             "failure": alternative.failure_reason}])]
        return replace(winner, fallback_from=primary if winner is alternative else None,
                       provenance={**winner.provenance, "fallback_reason": reason.value, "attempts": attempts})

    async def _firecrawl_document(self, url, data, context, options):
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        final_url = str(metadata.get("url") or metadata.get("sourceURL") or url)
        # Firecrawl Local fetched (and possibly redirected) on its own transport:
        # recheck the final destination against SSRF, outbound policy and authority.
        await self._public_destination(final_url)
        await self.authorize_target(context, url, final_url)
        status_code = int(metadata.get("statusCode") or 200)
        media_type = str(metadata.get("contentType") or "")
        engine = str(metadata.get("engine") or "")
        base = dict(source_url=url, final_url=final_url, status=str(status_code), media_type=media_type,
                    backend="firecrawl", backend_version=self._backend_version("firecrawl"),
                    sanitizer_version=SANITIZER_VERSION)
        # The control response omits origin cache headers and the page's subresource chain.
        # While same-scope in-flight requests can coalesce, do not retain the result.
        provenance = {"engine": engine, "source": data.get("source"), "warning": data.get("warning"),
                      "cacheable": False}
        failure = status_failure(status_code)
        if failure is not None:
            provenance["attempts"] = [{"backend": "firecrawl", "failure": failure.value}]
            return AcquiredDocument(failure_reason=failure.value, provenance=provenance, **base)
        raw_html = data.get("html") if isinstance(data.get("html"), str) else ""
        if raw_html and engine not in {"local-pdf", "local-document"}:
            html = sanitize(raw_html, final_url)
            parser = "scrapling" if "scrapling" in self.parsers else "http"
            parse_options = replace(options, screenshot=False, max_chars=None)
            try:
                extraction = await self._run_parser(parser, html, final_url, parse_options, False)
            except AcquisitionError as exc:
                if parser == "http" or not may_fallback(exc.reason):
                    raise
                provenance["parser_fallback_reason"] = exc.reason.value
                parser = "http"
                extraction = await self._run_parser(parser, html, final_url, parse_options, False)
            provenance["parser"] = parser
        else:
            markdown = str(data.get("markdown") or "")
            extraction = Extraction(title=str(metadata.get("title") or ""), text=markdown, markdown=markdown)
            html = ""
        links, _ = self._filter_discovered(final_url, [l for l in data.get("links") or [] if isinstance(l, str)],
                                           allow_subdomains=True)
        meta = dict(extraction.metadata)
        for key in ("title", "description", "language", "numPages"):
            if metadata.get(key) is not None:
                meta.setdefault(key, metadata.get(key))
        screenshot = data.get("screenshot")
        if options.screenshot and isinstance(screenshot, str) and screenshot.startswith("data:image/png;base64,"):
            meta["screenshot_data_url"] = screenshot
        quality = self._quality(extraction)
        failure_reason = None if extraction.text.strip() else FailureReason.EMPTY_BODY.value
        if options.screenshot and "screenshot_data_url" not in meta:
            failure_reason = FailureReason.PARSE_ERROR.value
        extraction = truncate_extraction(extraction, options.max_chars)
        provenance["attempts"] = [{"backend": "firecrawl", "score": quality.score, "ok": quality.ok,
                                   "failure": failure_reason}]
        if extraction.notes:
            provenance["notes"] = extraction.notes
        return AcquiredDocument(title=extraction.title or str(metadata.get("title") or ""), text=extraction.text,
                                markdown=extraction.markdown, sanitized_html=extraction.html or html,
                                links=links or list(extraction.links), metadata=meta,
                                quality=quality.to_dict(), failure_reason=failure_reason,
                                provenance=provenance, **base)

    def _job_timeout(self, context, timeout):
        limit = self.firecrawl_limits["job_timeout"] if timeout is None else min(float(timeout), self.firecrawl_limits["job_timeout"])
        left = remaining(context.deadline)
        return limit if left is None else min(limit, left)

    async def map_site(self, url, context, *, limit=100, search=None, include_subdomains=False):
        """Discover URLs on one public site. HTTP fallback only inspects the seed page."""
        context = replace(context, deadline=effective_deadline(self.firecrawl_limits["job_timeout"], context.deadline))
        cap = max(1, min(int(limit), self.firecrawl_limits["map_limit"]))
        check_unattended(context)
        if context.is_private:
            raise AcquisitionError(FailureReason.POLICY_DENIED, "map requires a public seed")
        async with asyncio.timeout(remaining(context.deadline)):
            try:
                await self._guard_target(context, url)
                client = await self._firecrawl_client()
                with self._firecrawl_egress_scope(client, "map", (url,), context):
                    links = await client.map(url, limit=cap, search=search, include_subdomains=include_subdomains)
            except AcquisitionError as exc:
                if not isinstance(self.gateway, OutboundGateway) or not may_fallback(exc.reason):
                    raise
                doc = await self.acquire(url, context, purpose="html", options=AcquireOptions(main_content_only=False))
                if doc.failure_reason and doc.failure_reason != FailureReason.EMPTY_BODY.value:
                    raise AcquisitionError(FailureReason(doc.failure_reason))
                links = doc.links if not search else [link for link in doc.links if search.casefold() in link.casefold()]
                kept, dropped = self._filter_discovered(url, links, allow_subdomains=include_subdomains, limit=cap)
                return {"url": url, "links": kept, "dropped": dropped, "backend": doc.backend,
                        "coverage": "seed_links", "fallback_reason": exc.reason.value}
            kept, dropped = self._filter_discovered(url, links, allow_subdomains=include_subdomains, limit=cap)
            return {"url": url, "links": kept, "dropped": dropped, "backend": "firecrawl"}

    async def _job_documents(self, status, context, root, options, *, same_site=True, order=None):
        docs, by_url = [], {}
        state = status.get("status")
        expected = {normalize_url(url) for url in order} if order is not None else None
        job_errors = []
        for item in status.get("data") or []:
            if not isinstance(item, dict):
                continue
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            final = str(metadata.get("url") or metadata.get("sourceURL") or "")
            source = str(metadata.get("sourceURL") or final)
            source_key = self._job_result_key(source)
            if expected is not None and source_key not in expected:
                continue
            try:
                if same_site:
                    if source_key is None or not self._filter_discovered(root, [source])[0]:
                        raise AcquisitionError(FailureReason.POLICY_DENIED, "invalid crawl source")
                    kept, dropped = self._filter_discovered(root, [final], allow_subdomains=False)
                    if not kept:
                        raise AcquisitionError(FailureReason.POLICY_DENIED,
                                               f"discovered URL rejected: {dropped[0]['reason'] if dropped else 'invalid'}")
                doc = await self._firecrawl_document(source or final, item, context, options)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                doc = failed_document(final or root, exc)
            docs.append(doc)
            if source_key is not None:
                by_url[source_key] = doc
        for error in status.get("errors") or []:
            if not isinstance(error, dict):
                continue
            target = error.get("url")
            if target:
                key = self._job_result_key(target)
                if key is None or (expected is not None and key not in expected):
                    continue
                if same_site and not self._filter_discovered(root, [target])[0]:
                    continue
                failed = self._firecrawl_job_failure(target, state, error)
                docs.append(failed)
                by_url.setdefault(key, failed)
            elif state in {"failed", "cancelled"}:
                job_errors.append(error)
        if order is not None:
            default_error = next(iter(job_errors), {})
            return [by_url.get(normalize_url(u)) or self._firecrawl_job_failure(u, state, default_error) for u in order]
        if state in {"failed", "cancelled"}:
            docs[:0] = [self._firecrawl_job_failure(root, state, error) for error in (job_errors or [{}])]
        return docs

    @staticmethod
    def _job_result_key(url):
        try:
            return normalize_url(validate_url(url)[0].geturl())
        except ValueError:
            return None

    def _firecrawl_job_failure(self, url, state, error):
        code = str(error.get("code") or "")[:100]
        message = str(error.get("error") or "no result returned")[:200]
        doc = failed_document(url, AcquisitionError(job_failure_reason(code, state), message))
        doc.backend = "firecrawl"
        doc.backend_version = self._backend_version("firecrawl")
        doc.provenance.update(job_status=state, firecrawl_code=code)
        return doc

    async def crawl_site(self, url, context, *, limit=10, max_depth=2, include_paths=None,
                         exclude_paths=None, timeout=None, options=None):
        """Bounded same-site crawl via Firecrawl Local; every result is re-validated."""
        from .firecrawl_local import build_scrape_options
        context = replace(context, deadline=effective_deadline(self._job_timeout(context, timeout), context.deadline))
        options = options or AcquireOptions()
        check_unattended(context, screenshot=options.screenshot)
        if options.screenshot or options.css or options.similar or options.adaptive_id or options.wait_for_ms is not None:
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE, "unsupported crawl extraction options")
        cap = max(1, min(int(limit), self.firecrawl_limits["crawl_limit"]))
        payload = {"url": url, "limit": cap,
                   "maxDiscoveryDepth": max(0, min(int(max_depth), self.firecrawl_limits["crawl_depth"])),
                   "allowExternalLinks": False, "allowSubdomains": False, "crawlEntireDomain": False,
                   "ignoreRobotsTxt": False, "sitemap": "include",
                   "maxConcurrency": max(1, self.firecrawl_limits["concurrency"]),
                   "scrapeOptions": build_scrape_options(only_main_content=options.main_content_only,
                                                         timeout_ms=self.firecrawl_limits["scrape_timeout_ms"])}
        if include_paths:
            payload["includePaths"] = [str(p) for p in include_paths]
        if exclude_paths:
            payload["excludePaths"] = [str(p) for p in exclude_paths]
        async with asyncio.timeout(remaining(context.deadline)):
            await self._guard_target(context, url)
            if context.ledger is not None:
                await context.ledger.consume("pages", cap)
            client = await self._firecrawl_client()
            with self._firecrawl_egress_scope(client, "crawl", (url,), context):
                status = await client.run_job("crawl", payload, timeout=remaining(context.deadline))
            docs = await self._job_documents(status, context, url, options)
            return docs[:cap]

    async def acquire_batch(self, urls, context, *, options=None, timeout=None):
        """Scrape public URLs in input order with a bounded guarded HTTP fallback."""
        urls = list(urls)
        context = replace(context, deadline=effective_deadline(self._job_timeout(context, timeout), context.deadline))
        options = options or AcquireOptions()
        check_unattended(context, screenshot=options.screenshot)
        if options.css or options.similar or options.adaptive_id:
            raise AcquisitionError(FailureReason.UNSUPPORTED_PURPOSE, "CSS/adaptive extraction uses Scrapling")
        if context.authenticated or context.private:
            raise AcquisitionError(FailureReason.POLICY_DENIED,
                                   "authenticated/private content never uses Firecrawl Local")
        if not self._firecrawl_available():
            return await self._batch_over_http(urls, context, options, self._firecrawl_unavailable())
        accepted, results = [], {}
        async with asyncio.timeout(remaining(context.deadline)):
            for url in urls:
                try:
                    await self._guard_target(context, url)
                    accepted.append(url)
                except PermissionError:
                    raise
                except Exception as exc:
                    results[url] = failed_document(url, exc)
            if not accepted:
                return [results[url] for url in urls]
            try:
                client = await self._firecrawl_client()
            except AcquisitionError as exc:
                docs = await self._batch_over_http(accepted, context, options, exc)
                results.update(zip(accepted, docs))
                return [results[url] for url in urls]
            if context.ledger is not None:
                await context.ledger.consume("pages", len(accepted))
            targets = [validate_url(url)[0].geturl() for url in accepted]
            payload = {"urls": targets, "maxConcurrency": max(1, self.firecrawl_limits["concurrency"]),
                       **self._scrape_options(options, "batch")}
            with self._firecrawl_egress_scope(client, "batch", targets, context):
                status = await client.run_job("batch", payload, timeout=remaining(context.deadline))
            docs = await self._job_documents(status, context, targets[0], options, same_site=False, order=targets)
            for url, doc in zip(accepted, docs):
                results[url] = replace(doc, source_url=url)
        return [results[url] for url in urls]

    async def _batch_over_http(self, urls, context, options, error):
        # Called before any Firecrawl job is submitted. A lost POST response
        # may still have created a job, so never start a replacement then.
        if (options.screenshot or options.wait_for_ms is not None or not isinstance(self.gateway, OutboundGateway)
                or not may_fallback(error.reason)):
            raise error
        docs = await self.acquire_many(urls, context, concurrency=self.firecrawl_limits["concurrency"], options=options)
        return [replace(doc, fallback_from=doc.fallback_from or "firecrawl",
                        provenance={**doc.provenance, "batch_fallback_reason": error.reason.value}) for doc in docs]

def failed_document(url, exc, *, private=False) -> AcquiredDocument:
    """Represent a failure with its classified reason instead of dropping it."""
    reason = classify_failure(exc)
    return AcquiredDocument(source_url=url, final_url=url, status="failed", media_type="", backend="none",
                            failure_reason=reason.value, private=private,
                            provenance={} if private else {"error": f"{type(exc).__name__}: {str(exc)[:300]}"})
