"""Shared integration helpers for callers of :class:`WebAcquisitionService`."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from hashlib import sha256
from typing import Any, Awaitable, Callable, Iterable, Mapping
from urllib.parse import urlsplit

from src.retrieval.bm25 import BM25Tokenizer

from .budgets import BudgetLedger, effective_deadline
from .models import (
    AcquiredDocument,
    AcquireOptions,
    AcquisitionContext,
    AcquisitionError,
    EvidenceChunk,
    FailureReason,
)
from .policy import classify_failure, may_fallback
from .service import MAX_BATCH_CONCURRENCY, WebAcquisitionService

logger = logging.getLogger(__name__)


@contextmanager
def bind_public_acquisition_turn(*, user_id=None, project_id=None, session_id=None):
    """Bind identities already resolved by a server-side caller to its public fetches."""
    from src.services.turn_context import get_turn_context, override_turn_context, reset_turn_context

    current = get_turn_context()
    changes = {}
    for name, value in (("user_id", user_id), ("project_id", project_id), ("session_id", session_id)):
        if value is None or value == "":
            continue
        existing = getattr(current, name)
        if existing and str(existing) != str(value):
            raise AcquisitionError(FailureReason.AUTHORITY_REVOKED, f"conflicting {name}")
        if not existing:
            changes[name] = str(value)
    if changes and (current.attempt_id or current.strict_project_scope):
        raise AcquisitionError(FailureReason.AUTHORITY_REVOKED, "incomplete restricted turn scope")
    token = override_turn_context(**changes) if changes else None
    try:
        yield
    finally:
        if token is not None:
            reset_turn_context(token)

_JS_REQUIRED_MARKERS = (
    "enable javascript",
    "javascript is required",
    "requires javascript",
    "please turn javascript on",
    "you need to enable javascript",
    "loading...",
    "__next_data__",
)

_AUTH_OR_CHALLENGE_MARKERS = (
    "sign in",
    "log in",
    "login",
    "captcha",
    "verify you are human",
    "access denied",
    "cloudflare",
    "paywall",
    "ログイン",
    "認証してください",
)


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    if isinstance(config, Mapping):
        value: Any = config
        for part in key.split("."):
            if not isinstance(value, Mapping) or part not in value:
                break
            value = value[part]
        else:
            return value
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            value = getter(key, default)
            if value is not None:
                return value
        except Exception:
            pass
    return default


def resolve_execution_kind(explicit_kind: str | None = None) -> str:
    """Resolve the authoritative execution kind from the server-owned TurnContext."""
    from src.services.turn_context import get_turn_context

    turn = get_turn_context()
    if getattr(turn, "attempt_id", None):
        return "job"
    if getattr(turn, "strict_project_scope", False):
        return "project_steward"
    if explicit_kind in {"interactive", "job", "project_steward", "aoidots"}:
        return explicit_kind
    return "interactive"


def build_policy_fingerprint(config: Any = None) -> str:
    """Build a stable cache fingerprint for the current public egress policy."""
    from src.features import Features
    from src.services.outbound_privacy_service import current_effective_privacy_mode
    from src.services.search_egress_policy import approved_public_egress

    try:
        mode = current_effective_privacy_mode(config)
    except Exception:
        mode = "normal"
    try:
        enterprise = bool(Features.is_enterprise())
    except Exception:
        enterprise = False
    try:
        public_egress = bool(approved_public_egress(config))
    except Exception:
        public_egress = False
    return f"v1:{mode}:ent={int(enterprise)}:pub={int(public_egress)}"


def build_authorizer(config: Any = None, *, privacy_gateway: Any = None):
    """Return an async ``authorize(context)`` callback bound to outbound policy."""

    async def authorize(ctx: AcquisitionContext) -> None:
        from src.services.outbound_privacy_service import OutboundPrivacyGateway
        from src.services.turn_context import get_turn_context

        turn = ctx.turn_context or get_turn_context()
        gateway = privacy_gateway or OutboundPrivacyGateway(
            config,
            user_id=getattr(turn, "user_id", None),
            session_id=getattr(turn, "session_id", None),
        )
        gateway.ensure_provider_allowed("url_ingest")

    return authorize


def build_acquisition_context(
    *,
    config: Any = None,
    execution_kind: str | None = None,
    unattended: bool = False,
    private: bool = False,
    authenticated: bool = False,
    owner_scope: str = "",
    timeout_seconds: float | None = 25.0,
    deadline: float | None = None,
    ledger: BudgetLedger | None = None,
    ledger_key: str = "",
    turn_context: Any = None,
    tool_name: str = "web_search",
) -> AcquisitionContext:
    """Construct an :class:`AcquisitionContext` aligned with the active TurnContext."""
    from src.services.turn_context import get_turn_context

    turn = turn_context if turn_context is not None else get_turn_context()
    kind = resolve_execution_kind(execution_kind)
    is_unattended = bool(
        unattended
        or kind in {"job", "project_steward", "agent_check"}
        or getattr(turn, "attempt_id", None)
        or getattr(turn, "strict_project_scope", False)
    )
    resolved_deadline = effective_deadline(timeout_seconds, deadline)
    resolved_ledger_key = ledger_key or str(
        getattr(turn, "attempt_id", None)
        or getattr(turn, "session_id", None)
        or getattr(turn, "user_id", None)
        or kind
    )
    return AcquisitionContext(
        turn_context=turn,
        ledger_key=resolved_ledger_key,
        deadline=resolved_deadline,
        authenticated=bool(authenticated),
        private=bool(private),
        unattended=is_unattended,
        policy_fingerprint="" if (private or authenticated) else build_policy_fingerprint(config),
        ledger=ledger,
        execution_kind=kind,
        owner_scope=owner_scope,
        tool_name=tool_name,
    )


async def save_authenticated_browser_state(
    url: str, *, capture_state: Callable[[], Awaitable[Mapping[str, Any]]], config: Any = None,
) -> None:
    """Internal handoff from an already authorized, scope-specific login."""
    service = WebAcquisitionService.shared(config=config, authorize=build_authorizer(config))
    context = build_acquisition_context(config=config, authenticated=True)
    await service.save_authenticated_browser_state(url, context, capture_state=capture_state)


def _should_try_dynamic_fallback(doc: AcquiredDocument) -> bool:
    """Return True when a public static HTML fetch yielded a JS-shell/low-quality page."""
    if doc.backend == "firecrawl":
        return False
    reason = doc.failure_reason
    if reason not in {None, FailureReason.LOW_QUALITY.value, FailureReason.EMPTY_BODY.value}:
        return False
    if reason is None and doc.quality.get("ok", True):
        return False
    body_lower = (doc.text or "").casefold()
    title_lower = (doc.title or "").casefold()
    combined = f"{title_lower}\n{body_lower}"
    if doc.provenance.get("render_candidate") and "interstitial_or_block_page" not in doc.quality.get("reasons", []):
        # A short navigation link labelled "Login" does not establish an auth wall.
        return not any(marker in title_lower for marker in _AUTH_OR_CHALLENGE_MARKERS)
    if any(marker in combined for marker in _AUTH_OR_CHALLENGE_MARKERS) and len(doc.text.strip()) < 300:
        return False
    if reason in {FailureReason.LOW_QUALITY.value, FailureReason.EMPTY_BODY.value}:
        return True
    return any(marker in combined for marker in _JS_REQUIRED_MARKERS)


async def acquire_document(
    url: str,
    *,
    config: Any = None,
    purpose: str | None = None,
    options: AcquireOptions | None = None,
    backend: str | None = None,
    execution_kind: str | None = None,
    unattended: bool = False,
    private: bool = False,
    authenticated: bool = False,
    owner_scope: str = "",
    privacy_gateway: Any = None,
    timeout_seconds: float | None = 25.0,
    deadline: float | None = None,
    ledger: BudgetLedger | None = None,
    allow_dynamic_fallback: bool = True,
    service: WebAcquisitionService | None = None,
    tool_name: str = "web_search",
) -> AcquiredDocument:
    """Acquire one URL via the shared :class:`WebAcquisitionService` cache/coalescing."""
    authorize = build_authorizer(config, privacy_gateway=privacy_gateway)
    svc = service or WebAcquisitionService.shared(config=config, authorize=authorize, privacy_gateway=privacy_gateway)
    ctx = build_acquisition_context(
        config=config,
        execution_kind=execution_kind,
        unattended=unattended,
        private=private,
        authenticated=authenticated,
        owner_scope=owner_scope,
        timeout_seconds=timeout_seconds,
        deadline=deadline,
        ledger=ledger,
        tool_name=tool_name,
    )
    doc = await svc.acquire(url, ctx, purpose=purpose, options=options, backend=backend)
    if (
        allow_dynamic_fallback
        and purpose is None
        and backend is None
        and not (private or authenticated)
        and not (options and (options.css or options.similar or options.adaptive_id))
        and svc._firecrawl_available()
        and _should_try_dynamic_fallback(doc)
    ):
        try:
            dynamic_doc = await svc.acquire(
                url,
                ctx,
                purpose="javascript",
                options=options,
                backend="firecrawl",
            )
            dynamic_attempt = {"backend": "firecrawl", "failure": dynamic_doc.failure_reason,
                               "score": dynamic_doc.quality.get("score")}
            primary_attempts = doc.provenance.get("attempts") or [
                {"backend": doc.backend, "failure": doc.failure_reason},
            ]
            attempts = [*primary_attempts, dynamic_attempt]
            if dynamic_doc.ok and (
                not doc.ok
                or float(dynamic_doc.quality.get("score", 0.0)) > float(doc.quality.get("score", 0.0))
            ):
                dynamic_doc.fallback_from = doc.backend
                dynamic_doc.provenance = {
                    **dict(dynamic_doc.provenance or {}),
                    "fallback_reason": doc.failure_reason or "dynamic_render",
                    "attempts": attempts,
                }
                return dynamic_doc
            if dynamic_doc.failure_reason and not may_fallback(FailureReason(dynamic_doc.failure_reason)):
                return dynamic_doc
            doc.provenance["attempts"] = attempts
        except Exception as exc:
            reason = classify_failure(exc)
            if not may_fallback(reason):
                raise
            doc.provenance["attempts"] = [*doc.provenance.get("attempts", []),
                                          {"backend": "firecrawl", "failure": reason.value}]
    return doc


async def acquire_documents(
    urls: Iterable[str],
    *,
    config: Any = None,
    purpose: str | None = None,
    options: AcquireOptions | None = None,
    backend: str | None = None,
    concurrency: int = 4,
    execution_kind: str | None = None,
    unattended: bool = False,
    private: bool = False,
    authenticated: bool = False,
    privacy_gateway: Any = None,
    timeout_seconds: float | None = 25.0,
    deadline: float | None = None,
    ledger: BudgetLedger | None = None,
    allow_dynamic_fallback: bool = True,
    service: WebAcquisitionService | None = None,
) -> list[AcquiredDocument]:
    """Acquire several URLs in parallel through the shared service."""
    import asyncio

    target_urls = [str(u).strip() for u in urls if str(u or "").strip()]
    if not target_urls:
        return []
    authorize = build_authorizer(config, privacy_gateway=privacy_gateway)
    svc = service or WebAcquisitionService.shared(config=config, authorize=authorize, privacy_gateway=privacy_gateway)
    batch_deadline = effective_deadline(timeout_seconds, deadline)
    semaphore = asyncio.Semaphore(min(MAX_BATCH_CONCURRENCY, max(1, int(concurrency))))

    async def _one(target: str) -> AcquiredDocument:
        async with semaphore:
            try:
                return await acquire_document(
                    target,
                    config=config,
                    purpose=purpose,
                    options=options,
                    backend=backend,
                    execution_kind=execution_kind,
                    unattended=unattended,
                    private=private,
                    authenticated=authenticated,
                    privacy_gateway=privacy_gateway,
                    timeout_seconds=None,
                    deadline=batch_deadline,
                    ledger=ledger,
                    allow_dynamic_fallback=allow_dynamic_fallback,
                    service=svc,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                from .service import failed_document

                return failed_document(target, exc, private=private or authenticated)

    return list(await asyncio.gather(*(_one(u) for u in target_urls)))


async def map_site_urls(
    url: str,
    *,
    config: Any = None,
    limit: int = 100,
    search: str | None = None,
    include_subdomains: bool = False,
    execution_kind: str | None = None,
    unattended: bool = False,
    privacy_gateway: Any = None,
    timeout_seconds: float | None = 60.0,
    service: WebAcquisitionService | None = None,
) -> dict[str, Any]:
    """Map URLs on one public site via the shared :class:`WebAcquisitionService`."""
    authorize = build_authorizer(config, privacy_gateway=privacy_gateway)
    svc = service or WebAcquisitionService.shared(config=config, authorize=authorize, privacy_gateway=privacy_gateway)
    ctx = build_acquisition_context(
        config=config,
        execution_kind=execution_kind,
        unattended=unattended,
        timeout_seconds=timeout_seconds,
        tool_name="web_map",
    )
    return await svc.map_site(
        url,
        ctx,
        limit=limit,
        search=search,
        include_subdomains=include_subdomains,
    )


async def crawl_site_pages(
    url: str,
    *,
    config: Any = None,
    limit: int = 10,
    max_depth: int = 2,
    include_paths: list[str] | None = None,
    exclude_paths: list[str] | None = None,
    options: AcquireOptions | None = None,
    execution_kind: str | None = None,
    unattended: bool = False,
    privacy_gateway: Any = None,
    timeout_seconds: float | None = 120.0,
    service: WebAcquisitionService | None = None,
) -> list[AcquiredDocument]:
    """Bounded crawl on one public site via the shared :class:`WebAcquisitionService`."""
    authorize = build_authorizer(config, privacy_gateway=privacy_gateway)
    svc = service or WebAcquisitionService.shared(config=config, authorize=authorize, privacy_gateway=privacy_gateway)
    ctx = build_acquisition_context(
        config=config,
        execution_kind=execution_kind,
        unattended=unattended,
        timeout_seconds=timeout_seconds,
        tool_name="web_crawl",
    )
    return await svc.crawl_site(
        url,
        ctx,
        limit=limit,
        max_depth=max_depth,
        include_paths=include_paths,
        exclude_paths=exclude_paths,
        timeout=timeout_seconds,
        options=options,
    )


def select_evidence_chunks(
    doc: AcquiredDocument,
    query: str = "",
    *,
    max_chars: int = 2400,
    max_windows: int = 3,
    prefer: str = "text",
) -> list[EvidenceChunk]:
    """Select bounded, query-relevant quote windows from an acquired document."""
    original = (doc.markdown if prefer == "markdown" and doc.markdown else doc.text) or ""
    body = original.strip()
    if not body or max_chars <= 0:
        return []
    offset = len(original) - len(original.lstrip())

    url = doc.source_url
    final_url = doc.final_url or doc.source_url
    status = str(doc.failure_reason or doc.status or "unknown")
    if len(body) <= max_chars:
        return [
            EvidenceChunk(
                document_id=doc.document_id,
                url=url,
                final_url=final_url,
                fetched_at=doc.fetched_at,
                fetch_status=status,
                content_digest=doc.content_digest,
                start=offset,
                end=offset + len(body),
                quote_digest=sha256(body.encode("utf-8")).hexdigest(),
                text=body,
            )
        ]

    windows_count = max(1, int(max_windows))
    win_size = max(240, min(max_chars, max_chars // windows_count))
    step = max(120, win_size // 2)
    terms = {
        term
        for term in BM25Tokenizer.tokenize(BM25Tokenizer.normalize(query or ""))
        if len(term) >= 2
    }
    candidates: list[tuple[float, int, int, str]] = []
    pos = 0
    length = len(body)
    while pos < length:
        end = min(length, pos + win_size)
        # Snap end to a whitespace/newline boundary when not at EOF.
        if end < length:
            boundary = body.rfind(" ", pos + win_size // 2, end)
            nl_boundary = body.rfind("\n", pos + win_size // 2, end)
            snap = max(boundary, nl_boundary)
            if snap > pos:
                end = snap
        segment = body[pos:end]
        snippet = segment.strip()
        if snippet:
            if terms:
                tokens = set(BM25Tokenizer.tokenize(BM25Tokenizer.normalize(snippet)))
                hits = terms.intersection(tokens)
                score = float(sum(min(len(t), 12) ** 2 for t in hits))
                if pos == 0:
                    score += 0.5
            else:
                score = 1.0 if pos == 0 else 0.0
            start = pos + len(segment) - len(segment.lstrip())
            candidates.append((score, start, start + len(snippet), snippet))
        if end >= length:
            break
        pos += step

    selected: list[tuple[int, int, str]] = []
    for _score, start, end, snippet in sorted(candidates, key=lambda item: (-item[0], item[1])):
        if len(selected) >= windows_count:
            break
        if any(not (end <= s or start >= e) for s, e, _ in selected):
            continue
        selected.append((start, end, snippet))

    selected.sort(key=lambda item: item[0])
    chunks: list[EvidenceChunk] = []
    remaining_chars = max_chars
    for start, _, snippet in selected:
        if remaining_chars <= 0:
            break
        clipped = snippet[:remaining_chars].strip()
        if not clipped:
            continue
        remaining_chars -= len(clipped)
        chunks.append(
            EvidenceChunk(
                document_id=doc.document_id,
                url=url,
                final_url=final_url,
                fetched_at=doc.fetched_at,
                fetch_status=status,
                content_digest=doc.content_digest,
                start=offset + start,
                end=offset + start + len(clipped),
                quote_digest=sha256(clipped.encode("utf-8")).hexdigest(),
                text=clipped,
            )
        )
    return chunks


def acquisition_evidence(doc: AcquiredDocument, query: str) -> dict[str, Any]:
    """Project acquired content and provenance onto a search result."""
    chunks = select_evidence_chunks(doc, query) if doc.ok else []
    return {
        "acquisition_status": "retrieved" if chunks else (doc.failure_reason or ("empty_body" if doc.ok else "fetch_failed")),
        "acquisition_backend": doc.backend,
        "acquired_url": doc.final_url or doc.source_url,
        "fetched_at": doc.fetched_at.isoformat() if doc.fetched_at else "",
        "content_digest": doc.content_digest,
        "acquired_excerpt": "\n…\n".join(chunk.text for chunk in chunks),
        "evidence_chunks": [
            {"start": chunk.start, "end": chunk.end, "quote_digest": chunk.quote_digest[:16], "text": chunk.text}
            for chunk in chunks
        ],
    }


def format_evidence_excerpt(
    doc: AcquiredDocument,
    query: str = "",
    *,
    max_chars: int = 2400,
    max_windows: int = 3,
    prefer: str = "text",
) -> str:
    """Return a bounded, query-relevant excerpt string preserving key evidence."""
    chunks = select_evidence_chunks(
        doc,
        query,
        max_chars=max_chars,
        max_windows=max_windows,
        prefer=prefer,
    )
    return "\n…\n".join(chunk.text for chunk in chunks if chunk.text)


def is_reserved_test_host(url: str) -> bool:
    """True for RFC 2606/6761 synthetic test hosts used in offline unit tests."""
    try:
        host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    except ValueError:
        return True
    return host == "test" or host.endswith((".test", ".invalid", ".example", ".localhost"))
