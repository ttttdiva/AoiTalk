"""再利用可能なURL直接取得サービス。

検索結果の推測と、元URLから取得できた事実を混同しないため、URLごとに
直接取得結果を独立して返す。GitHubとHugging Faceは
リポジトリAPIとREADMEを優先して試す。Civitaiのモデルページは公開REST APIを使う。
"""

from __future__ import annotations

import asyncio
import errno
import http.client
import ipaddress
import inspect
import json
import os
import re
import select
import socket
import ssl
import threading
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Callable
from uuid import UUID
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import certifi
import httpx
from bs4 import BeautifulSoup

from .. import feature_modules
from .deep_research_service import DeepResearchSearchClient
from .outbound_privacy_service import (
    EgressDescriptor,
    ExternalProviderBlocked,
    OutboundPrivacyGateway,
    PrivacyError,
    get_privacy_policy_context,
)


_GITHUB_HOSTS = {"github.com", "www.github.com"}
_HUGGING_FACE_HOSTS = {"huggingface.co", "www.huggingface.co"}
_CIVITAI_HOSTS = {
    "civitai.com",
    "www.civitai.com",
    "civitai.red",
    "www.civitai.red",
}
_CIVITAI_API_ORIGIN = "https://civitai.com"
_CIVITAI_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class _CivitaiRef:
    host: str
    model_id: int | None = None
    version_id: int | None = None
    slug: str | None = None


@dataclass
class UrlFetchResult:
    requested_url: str
    final_url: str = ""
    success: bool = False
    provider: str = "http"
    title: str = ""
    og_title: str = ""
    og_description: str = ""
    body: str = ""
    author: str = ""
    published_at: str = ""
    quoted_post: str = ""
    thread_context: list[str] = field(default_factory=list)
    external_links: list[str] = field(default_factory=list)
    media_descriptions: list[str] = field(default_factory=list)
    preview_images: list[dict[str, Any]] = field(default_factory=list)
    # JSON is kept as a parsed, bounded response for public metadata callers.
    # ``body`` remains the textual excerpt used by the historical clip path.
    json_data: Any = None
    status_code: int = 0
    response_headers: dict[str, str] = field(default_factory=dict)
    error: str = ""
    acquisition_status: str = "fetch_failed"
    fetched_at: str = ""
    backend: str = ""
    markdown: str = ""
    content_digest: str = ""
    quality: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.success:
            self.acquisition_status = "success"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _ByteBudgetExceeded(ValueError):
    """Raised when one UrlIngestService instance has no wire budget left."""


class _TransportCancelled(Exception):
    """Raised inside the synchronous pinned transport after ``cancel()``."""


class _IdleConnectionClosed(ConnectionResetError):
    """A previously idle connection dropped before giving response headers."""


def _public_http_response(response: httpx.Response) -> bool:
    headers = response.headers
    directives = {part.partition("=")[0].strip().lower() for part in headers.get("cache-control", "").split(",")}
    vary = {part.strip().lower() for part in headers.get("vary", "").split(",")}
    return not ("set-cookie" in headers or "set-cookie2" in headers
                or directives & {"private", "no-store", "no-cache"}
                or vary & {"*", "cookie", "authorization"}
                or response.url.query)


def _consume_transport_task(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except BaseException:
        return


class _ByteBudgetReservation:
    """Thread-safe reservation held by one pinned request.

    ``_pinned_request`` runs in a worker thread because ``http.client`` is
    synchronous.  Reserving the maximum number of bytes before creating that
    thread is intentional: cancellation cannot leave an unbounded response
    reader running after the caller has stopped waiting.
    """

    def __init__(self, budget: "_ByteBudget", reserved: int) -> None:
        self._budget = budget
        self.reserved = int(reserved)
        self._settled = False
        self._lock = threading.Lock()

    def settle(self, actual: int) -> None:
        with self._lock:
            if self._settled:
                return
            self._settled = True
        self._budget.settle(self.reserved, max(0, int(actual)))

    @property
    def settled(self) -> bool:
        with self._lock:
            return self._settled


class _ByteBudget:
    """Per-service wire budget; no mutable process-global accounting."""

    def __init__(self, limit: int | None) -> None:
        self.limit = None if limit is None else max(0, int(limit))
        self.used = 0
        self._lock = threading.Lock()

    @property
    def remaining(self) -> int | None:
        with self._lock:
            if self.limit is None:
                return None
            return max(0, self.limit - self.used)

    def reserve(self, requested: int) -> _ByteBudgetReservation:
        requested = max(1, int(requested))
        with self._lock:
            if self.limit is None:
                reserved = requested
            else:
                remaining = self.limit - self.used
                if remaining <= 0:
                    raise _ByteBudgetExceeded("取得全体のサイズ上限に達しました")
                reserved = min(requested, remaining)
            self.used += reserved
        return _ByteBudgetReservation(self, reserved)

    def settle(self, reserved: int, actual: int) -> None:
        # A response can be shorter than its reservation.  Keep the actual
        # bytes visible to callers and return only unused reservation capacity.
        unused = max(0, int(reserved) - max(0, int(actual)))
        if unused:
            with self._lock:
                self.used = max(0, self.used - unused)


class _SpecialSources:
    """個別の取得元を足す差し込み口。登録が無ければ汎用の取得だけを使う。"""

    async def _request_credential(self, session: Any, user_id: UUID, urls) -> Any:
        """この依頼の間だけ使う認証情報。"""
        return None

    async def _fetch_special(
        self, client: httpx.AsyncClient, url: str, *,
        user_id: UUID | None, session: Any, credential: Any,
    ) -> UrlFetchResult | None:
        """専用の読み方がある URL の結果。扱わない URL は ``None``。"""
        return None


class UrlIngestService(*feature_modules.url_ingest_mixins(), _SpecialSources):
    def __init__(
        self,
        *,
        timeout_seconds: float = 25.0,
        max_body_chars: int = 60_000,
        max_total_bytes: int | None = None,
        max_response_bytes: int = 8 * 1024 * 1024,
        checkpoint: Callable[..., Any] | None = None,
        config: Any = None,
        privacy_gateway: OutboundPrivacyGateway | None = None,
        yahoo_search_client: DeepResearchSearchClient | None = None,
        session_context: Mapping[str, Any] | None = None,
        project_metadata: Mapping[str, Any] | None = None,
        acquisition_tool_name: str = "web_search",
    ):
        self.timeout = httpx.Timeout(timeout_seconds, connect=8.0)
        self.max_body_chars = max_body_chars
        self.max_total_bytes = None if max_total_bytes is None else max(0, int(max_total_bytes))
        self.max_response_bytes = max(0, int(max_response_bytes))
        self._byte_budget = _ByteBudget(self.max_total_bytes)
        self.checkpoint = checkpoint
        self.config = config
        self.acquisition_tool_name = acquisition_tool_name
        self.session_context = (
            dict(session_context) if isinstance(session_context, Mapping) else None
        )
        self.project_metadata = (
            dict(project_metadata) if isinstance(project_metadata, Mapping) else None
        )
        self._privacy_gateway = privacy_gateway or OutboundPrivacyGateway(
            config,
            session_context=self.session_context,
            project_metadata=self.project_metadata,
        )
        self._yahoo_search_client = yahoo_search_client or DeepResearchSearchClient(
            config=config,
            timeout_seconds=timeout_seconds,
            session_context=self.session_context,
            project_metadata=self.project_metadata,
        )
        # Reuse this request/service privacy scope for the shared Yahoo client;
        # otherwise a configured local_only policy could be lost on the nested
        # DeepResearchSearchClient boundary.
        if hasattr(self._yahoo_search_client, "_privacy_gateway"):
            self._yahoo_search_client._privacy_gateway = self._privacy_gateway
        self.headers = {
            "User-Agent": "Mozilla/5.0 (compatible; AoiTalkClip/1.0; +https://github.com/)",
            "Accept-Language": "ja,en;q=0.8",
        }
        # The pinned transport is synchronous and runs in a worker thread.
        # Keep cancellation state on this service instance so cancelling one
        # expansion cannot affect another user's request or a different
        # service instance.
        self._cancel_event = threading.Event()
        self._active_connections_lock = threading.RLock()
        self._active_connections: set[Any] = set()
        self._pinned_connection_pool = None

    def cancel(self) -> None:
        """Abort in-flight pinned requests and prevent new transport work."""

        self._cancel_event.set()
        with self._active_connections_lock:
            connections = list(self._active_connections)
        for connection in connections:
            self._abort_connection(connection)

    def close(self) -> None:
        """Close the service's in-flight transport context."""

        self.cancel()

    def _raise_if_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise _TransportCancelled("URL取得がキャンセルされました")

    @staticmethod
    def _abort_connection(connection: Any) -> None:
        """Shutdown and close a socket so a blocked worker read is released."""

        sock = (
            getattr(connection, "sock", None)
            or getattr(connection, "_aoi_pending_sock", None)
            or getattr(connection, "_aoi_transport_sock", None)
        )
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        try:
            connection.close()
        except Exception:
            pass

    @property
    def bytes_used(self) -> int:
        """Wire bytes observed by this instance, including error/redirect bodies."""

        return int(self._byte_budget.used)

    @property
    def bytes_remaining(self) -> int | None:
        """Remaining total wire budget, or ``None`` when unlimited."""

        return self._byte_budget.remaining

    async def _privacy_get(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        cookies: Mapping[str, str] | None = None,
        action: str = "url.fetch",
        source_kind: str = "url_fetch",
    ) -> httpx.Response:
        """Perform one URL-ingest GET through the privacy gateway.

        URL destinations and provider credentials are control-plane values;
        query parameters (notably oEmbed URLs and X/GitHub identifiers) are
        user-derived and therefore the payload protected by the gateway.
        ``sender`` owns the actual httpx call so a failed review cannot fall
        through to an unprotected request.
        """

        async def sender(protected_payload: Any) -> httpx.Response:
            if not isinstance(protected_payload, Mapping) or "params" not in protected_payload:
                raise PrivacyError("URL ingest reviewed payload is malformed")
            protected_params = protected_payload.get("params")
            if not isinstance(protected_params, Mapping):
                raise PrivacyError("URL ingest reviewed params are malformed")
            return await client.get(
                url,
                params=dict(protected_params),
                headers=dict(headers) if headers is not None else None,
                cookies=dict(cookies) if cookies is not None else None,
                follow_redirects=False,
            )

        return await self._privacy_gateway.execute(
            {"params": dict(params or {})},
            provider="url_ingest",
            descriptor=EgressDescriptor(
                action=action,
                transport="httpx",
                destination=url,
                provider="url_ingest",
            ),
            sender=sender,
            base_url=url,
            source_kind=source_kind,
        )

    async def fetch_all(
        self,
        urls: list[str],
        *,
        user_id: UUID | None = None,
        session: Any = None,
    ) -> list[UrlFetchResult]:
        # URL ingestion is often launched from a background clip worker, but
        # interactive requests do provide a user id.  Bind that identity to
        # the shared gateway so review-required content cannot silently use an
        # anonymous scope; the background path intentionally remains
        # fail-closed when no interactive session is present.
        if user_id is not None and not getattr(self._privacy_gateway, "user_id", ""):
            context = get_privacy_policy_context()
            session_context = context.session_context or self.session_context or {}
            session_id = str(
                session_context.get("session_id")
                or session_context.get("id")
                or ""
            )
            self._privacy_gateway = OutboundPrivacyGateway(
                self.config,
                user_id=str(user_id),
                session_id=session_id,
                session_context=context.session_context or self.session_context,
                project_metadata=context.project_metadata or self.project_metadata,
            )
        async with httpx.AsyncClient(
            timeout=self.timeout, follow_redirects=False, headers=self.headers
        ) as client:
            if user_id is None and session is None:
                # Preserve the simple call shape used by direct callers and
                # older test doubles.
                return await asyncio.gather(*(self._fetch_one(client, url) for url in urls))
            credential = None
            if user_id is not None and session is not None:
                # One request-scoped DB lookup is shared by all URL tasks;
                # AsyncSession must not be used concurrently by each gather
                # branch.
                credential = await self._request_credential(session, user_id, urls)
            return await asyncio.gather(
                *(
                    self._fetch_one(
                        client,
                        url,
                        user_id=user_id,
                        session=session,
                        credential=credential,
                    )
                    for url in urls
                )
            )

    async def _fetch_one(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        user_id: UUID | None = None,
        session: Any = None,
        credential: Any = None,
    ) -> UrlFetchResult:
        host = urlsplit(url).hostname or ""
        try:
            await self._assert_public_url(url)
            special = await self._fetch_special(
                client, url, user_id=user_id, session=session, credential=credential
            )
            if special is not None:
                return special
            if host.casefold() in _GITHUB_HOSTS:
                github = await self._fetch_github(client, url)
                if github.success:
                    return github
            if host.casefold() in _HUGGING_FACE_HOSTS:
                try:
                    hugging_face = await self._fetch_hugging_face(client, url)
                    if hugging_face.success:
                        return hugging_face
                except (httpx.HTTPError, ValueError):
                    pass
            if host.casefold() in _CIVITAI_HOSTS:
                civitai = await self._fetch_civitai(client, url)
                if civitai is not None:
                    return civitai
            return await self._fetch_html(client, url)
        except (httpx.HTTPError, ValueError) as exc:
            status = self._status_from_exception(exc)
            return UrlFetchResult(
                requested_url=url,
                final_url=url,
                error=self._status_message(status),
                acquisition_status=status,
            )
        except (ExternalProviderBlocked, PrivacyError):
            # Privacy/local-only denials are terminal for this URL.  Never
            # fall through to an alternate provider or direct HTML fetch.
            return UrlFetchResult(
                requested_url=url,
                final_url=url,
                error="外部送信がプライバシーポリシーで拒否されました",
                acquisition_status="privacy_blocked",
            )
        except Exception:  # URL単位で隔離し、全件の状態を必ず返す
            return UrlFetchResult(
                requested_url=url,
                final_url=url,
                error=self._status_message("fetch_failed"),
                acquisition_status="fetch_failed",
            )

    @staticmethod
    def _status_from_exception(exc: Exception) -> str:
        if isinstance(exc, httpx.HTTPStatusError):
            status_code = exc.response.status_code
            if status_code == 401:
                return "auth_required"
            if status_code == 403:
                return "access_denied"
            if status_code in {404, 410}:
                return "deleted"
            if status_code == 429:
                return "rate_limited"
        if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
            return "network_error"
        if isinstance(exc, (OSError, http.client.HTTPException)):
            return "network_error"
        message = str(exc).casefold()
        if "サイズ上限" in str(exc) or "byte budget" in message:
            return "byte_budget_exhausted"
        if "content-type" in message:
            return "unsupported_content"
        if "encoding" in message or "compressed" in message or "圧縮" in str(exc):
            return "unsupported_content"
        if "本文" in str(exc) or "空" in str(exc):
            return "empty_body"
        return "fetch_failed"

    @staticmethod
    def _status_message(status: str) -> str:
        return {
            "auth_required": "認証が必要です",
            "access_denied": "アクセスが拒否されました",
            "restricted": "年齢またはセンシティブ設定により表示が制限されています",
            "private": "非公開コンテンツです",
            "rate_limited": "取得先のレート制限に達しました",
            "deleted": "削除済みまたは存在しないコンテンツです",
            "network_error": "ネットワーク接続に失敗しました",
            "empty_body": "取得応答に本文がありません",
            "unsupported_content": "本文として扱えない形式です",
            "byte_budget_exhausted": "取得全体のサイズ上限に達しました",
            "inaccessible": "公開本文を確認できないページです",
            "fetch_failed": "本文の取得に失敗しました",
        }.get(status, "本文の取得に失敗しました")

    def _uses_custom_transport(self) -> bool:
        """True when a caller/test subclassed or monkeypatched the low-level transport."""
        return (
            "_safe_get" in self.__dict__
            or type(self)._safe_get is not UrlIngestService._safe_get
            or UrlIngestService._pinned_request is not _DEFAULT_PINNED_REQUEST
            or UrlIngestService._resolve_public_url is not _DEFAULT_RESOLVE_PUBLIC_URL
        )

    def _shared_ledger_adapter(self):
        if self.max_total_bytes is None:
            return None
        budget = self._byte_budget

        class _LedgerAdapter:
            def __init__(self, wire_budget):
                self.wire_budget = wire_budget

            async def consume(self, _kind, _amount=1):
                return self.wire_budget.remaining

        return _LedgerAdapter(budget)

    @staticmethod
    def _status_from_acquisition_reason(reason: str | None) -> str:
        mapping = {
            "http_401": "auth_required",
            "http_403": "access_denied",
            "http_404": "deleted",
            "http_410": "deleted",
            "http_429": "rate_limited",
            "policy_denied": "privacy_blocked",
            "authority_revoked": "privacy_blocked",
            "ssrf_blocked": "ssrf_blocked",
            "size_cap_exceeded": "byte_budget_exhausted",
            "budget_exceeded": "byte_budget_exhausted",
            "unsupported_format": "unsupported_content",
            "unsupported_scanned": "unsupported_content",
            "document_unreadable": "unsupported_content",
            "low_quality": "inaccessible",
            "empty_body": "empty_body",
            "timeout": "network_error",
            "deadline_exceeded": "network_error",
            "connection_reset": "network_error",
            "network_error": "network_error",
            "parse_error": "parse_failed",
        }
        return mapping.get(str(reason or "").casefold(), "fetch_failed")

    def _extract_html_with_acquisition(self, html_text: str, url: str) -> tuple[str, str, list[str], str]:
        """Extract clean body text, markdown, and links using web_acquisition."""
        try:
            from .web_acquisition.extractors import ScraplingExtractor, http_extract
            from .web_acquisition.models import AcquireOptions
            from .web_acquisition.sanitizer import sanitize

            cleaned = sanitize(html_text, url)
            options = AcquireOptions(main_content_only=True)
            extraction = None
            try:
                extraction = ScraplingExtractor().extract(cleaned, url, options, allow_adaptive=False)
            except Exception:
                extraction = None
            if extraction is None or not extraction.text.strip():
                extraction = http_extract(cleaned, url, options)
            return (
                extraction.text or "",
                extraction.markdown or "",
                list(extraction.links or []),
                extraction.title or "",
            )
        except Exception:
            return "", "", [], ""

    async def _acquire_via_shared_service(
        self,
        url: str,
        *,
        max_body_chars: int | None = None,
    ):
        from .web_acquisition.integration import acquire_document

        # Checkpoint must still run when configured (e.g. Imozuru cancellation).
        if self.checkpoint is not None:
            result = self.checkpoint("before_acquire")
            if inspect.isawaitable(result):
                await result

        timeout = float(getattr(self.timeout, "read", None) or 25.0)
        return await acquire_document(
            url,
            config=self.config,
            privacy_gateway=self._privacy_gateway,
            timeout_seconds=timeout,
            ledger=self._shared_ledger_adapter(),
            allow_dynamic_fallback=True,
            tool_name=self.acquisition_tool_name,
        )

    async def _fetch_html(self, client: httpx.AsyncClient, url: str) -> UrlFetchResult:
        if not self._uses_custom_transport():
            try:
                doc = await self._acquire_via_shared_service(url, max_body_chars=self.max_body_chars)
                if doc.ok and len((doc.text or "").strip()) >= 80:
                    meta = doc.metadata if isinstance(doc.metadata, dict) else {}
                    preview_images = []
                    if doc.sanitized_html:
                        soup = BeautifulSoup(doc.sanitized_html, "html.parser")
                        for attr, name in (("property", "og:image"), *feature_modules.card_meta_keys("image")):
                            image = self._meta(soup, attr, name)
                            if image:
                                preview_images.append({"url": urljoin(doc.final_url or url, image), "kind": name})
                    return UrlFetchResult(
                        requested_url=url,
                        final_url=doc.final_url or url,
                        success=True,
                        provider=doc.backend or "web_acquisition",
                        title=doc.title or str(meta.get("title") or ""),
                        og_title=str(meta.get("og:title") or doc.title or ""),
                        og_description=str(meta.get("og:description") or meta.get("description") or ""),
                        preview_images=preview_images,
                        body=(doc.text or "")[: self.max_body_chars],
                        markdown=(doc.markdown or "")[: self.max_body_chars],
                        external_links=list(doc.links or [])[:100],
                        status_code=int(doc.status) if str(doc.status).isdigit() else 200,
                        fetched_at=doc.fetched_at.isoformat() if doc.fetched_at else "",
                        backend=doc.backend or "",
                        content_digest=doc.content_digest or "",
                        quality=dict(doc.quality or {}),
                    )
                if doc.failure_reason in {"policy_denied", "authority_revoked"}:
                    raise PrivacyError("外部送信がプライバシーポリシーで拒否されました")
                if doc.failure_reason == "ssrf_blocked":
                    raise ValueError("公開IPアドレスを解決できません")
                if doc.failure_reason in {"size_cap_exceeded", "budget_exceeded"}:
                    raise _ByteBudgetExceeded("取得全体のサイズ上限に達しました")
                if doc.failure_reason == "unsupported_format":
                    raise ValueError(f"本文として扱えないContent-Typeです: {doc.media_type or '不明'}")
                raise ValueError("本文を必要な水準で取得できませんでした")
            except (ExternalProviderBlocked, PrivacyError, _ByteBudgetExceeded, asyncio.CancelledError):
                raise
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError("本文の取得に失敗しました") from exc

        response = await self._safe_get(client, url)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type and "text/" not in content_type:
            raise ValueError(f"本文として扱えないContent-Typeです: {content_type or '不明'}")
        soup = BeautifulSoup(response.text, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        og_title = self._meta(soup, "property", "og:title")
        og_description = self._meta(soup, "property", "og:description")
        preview_images = []
        for attr, name in (("property", "og:image"), *feature_modules.card_meta_keys("image")):
            image = self._meta(soup, attr, name)
            if image:
                preview_images.append({"url": urljoin(str(response.url), image), "kind": name})
        links = self._external_links(soup, str(response.url))
        acq_body, acq_md, acq_links, acq_title = self._extract_html_with_acquisition(response.text, str(response.url))
        if acq_body:
            body = acq_body[: self.max_body_chars]
            title = title or acq_title
            for link in acq_links:
                if link not in links:
                    links.append(link)
        else:
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            main = soup.find("article") or soup.find("main") or soup.body or soup
            body = re.sub(r"\n{3,}", "\n\n", main.get_text("\n", strip=True))[: self.max_body_chars]
        if len(body.strip()) < 80:
            raise ValueError("本文を必要な水準で取得できませんでした")
        return UrlFetchResult(
            requested_url=url,
            final_url=str(response.url),
            success=True,
            title=title,
            og_title=og_title,
            og_description=og_description,
            preview_images=preview_images,
            body=body,
            markdown=acq_md[: self.max_body_chars] if acq_md else "",
            external_links=links[:100],
            backend="scrapling" if acq_body else "http",
        )

    def _public_shell_check(self, soup: BeautifulSoup, title: str, body: str) -> bool:
        shell_text = f"{title}\n{body}".casefold()
        normalized_title = re.sub(r"\s+", " ", title).strip().casefold()
        title_shell = bool(
            re.fullmatch(
                r"(?:login|required sign in|sign in|log in|access denied|captcha|verify you are human|cloudflare(?: challenge)?|paywall|ログイン|認証してください)(?:\s*[-|:].*)?",
                normalized_title,
            )
        )
        body_length = len(body.strip())
        short_shell_markers = (
            "sign in",
            "log in",
            "login",
            "captcha",
            "access denied",
            "verify you are human",
            "enable javascript",
            "paywall",
            "cloudflare",
            "ログイン",
            "認証してください",
        )
        has_auth_form = False
        for form in soup.find_all("form"):
            form_text = form.get_text(" ", strip=True).casefold()
            form_action = str(form.get("action") or "").casefold()
            input_types = {
                str(node.get("type") or "text").casefold()
                for node in form.find_all("input")
            }
            if (
                {"password", "email"} & input_types
                or "login" in form_action
                or "sign-in" in form_action
                or any(marker in form_text for marker in ("sign in", "log in", "login", "captcha", "ログイン"))
            ):
                has_auth_form = True
                break
        short_shell = body_length < 200 and any(
            marker in shell_text for marker in short_shell_markers
        )
        form_shell = has_auth_form and body_length < 600
        return title_shell or short_shell or form_shell or body_length < 80

    async def fetch_public(
        self,
        url: str,
        *,
        kind: str = "auto",
        max_body_chars: int | None = None,
    ) -> UrlFetchResult:
        """Fetch one public HTML/JSON URL through the pinned safe path.

        This method deliberately does not dispatch to the historical X,
        GitHub, Hugging Face, Civitai, or cookie-backed provider adapters.
        Research expansion uses it for public evidence only, so an article
        page or metadata endpoint cannot trigger a credential-provider
        shortcut by hostname.
        """

        requested_url = str(url or "").strip()
        if not requested_url:
            return UrlFetchResult(
                requested_url=requested_url,
                final_url=requested_url,
                error="URLが空です",
                acquisition_status="fetch_failed",
            )
        requested_kind = str(kind or "auto").strip().lower()
        if requested_kind not in {"auto", "html", "json"}:
            return UrlFetchResult(
                requested_url=requested_url,
                final_url=requested_url,
                error=self._status_message("fetch_failed"),
                acquisition_status="fetch_failed",
            )

        if requested_kind in {"auto", "html"} and not self._uses_custom_transport():
            try:
                doc = await self._acquire_via_shared_service(requested_url, max_body_chars=max_body_chars)
                media_lower = (doc.media_type or "").casefold()
                if requested_kind == "auto" and doc.failure_reason == "unsupported_format" and "json" in media_lower:
                    pass  # Fall through to strict JSON transport below.
                else:
                    final_url = doc.final_url or requested_url
                    status_code = int(doc.status) if str(doc.status).isdigit() else 0
                    meta = doc.metadata if isinstance(doc.metadata, dict) else {}
                    title = str(doc.title or meta.get("title") or "")
                    og_title = str(meta.get("og:title") or title)
                    og_description = str(meta.get("og:description") or meta.get("description") or "")
                    author = str(meta.get("author") or meta.get("citation_author") or "")
                    published_at = str(
                        meta.get("article:published_time")
                        or meta.get("citation_publication_date")
                        or meta.get("date")
                        or ""
                    )
                    links = list(doc.links or [])
                    is_shell = False
                    if doc.sanitized_html:
                        soup = BeautifulSoup(doc.sanitized_html, "html.parser")
                        doi_url = self._citation_doi_url(self._meta(soup, "name", "citation_doi"))
                        if doi_url and doi_url not in links:
                            links.insert(0, doi_url)
                        for link in self._public_link_hints(soup, final_url):
                            if link not in links:
                                links.append(link)
                            if len(links) >= 100:
                                break
                        is_shell = self._public_shell_check(soup, title, doc.text or "")
                    body = (doc.text or "")[: max_body_chars or self.max_body_chars]
                    if not doc.ok or is_shell or len(body.strip()) < 80:
                        acq_status = (
                            self._status_from_acquisition_reason(doc.failure_reason)
                            if doc.failure_reason
                            else ("inaccessible" if body.strip() else "empty_body")
                        )
                        return UrlFetchResult(
                            requested_url=requested_url,
                            final_url=final_url,
                            provider=doc.backend or "web_acquisition",
                            title=title,
                            og_title=og_title,
                            og_description=og_description,
                            body="",
                            author=author,
                            published_at=published_at,
                            external_links=links[:100],
                            status_code=status_code,
                            error=self._status_message(acq_status),
                            acquisition_status=acq_status,
                            fetched_at=doc.fetched_at.isoformat() if doc.fetched_at else "",
                            backend=doc.backend or "",
                            content_digest=doc.content_digest or "",
                            quality=dict(doc.quality or {}),
                        )
                    return UrlFetchResult(
                        requested_url=requested_url,
                        final_url=final_url,
                        success=True,
                        provider=doc.backend or "web_acquisition",
                        title=title,
                        og_title=og_title,
                        og_description=og_description,
                        body=body,
                        markdown=(doc.markdown or "")[: max_body_chars or self.max_body_chars],
                        author=author,
                        published_at=published_at,
                        external_links=links[:100],
                        status_code=status_code,
                        acquisition_status="success",
                        fetched_at=doc.fetched_at.isoformat() if doc.fetched_at else "",
                        backend=doc.backend or "",
                        content_digest=doc.content_digest or "",
                        quality=dict(doc.quality or {}),
                    )
            except (ExternalProviderBlocked, PrivacyError):
                raise
            except asyncio.CancelledError:
                self.cancel()
                raise
            except Exception as exc:
                from .web_acquisition.policy import classify_failure

                reason = classify_failure(exc)
                if reason.value in {"policy_denied", "authority_revoked"}:
                    raise PrivacyError(str(exc)) from exc
                acq_status = self._status_from_acquisition_reason(reason.value)
                return UrlFetchResult(
                    requested_url=requested_url,
                    final_url=requested_url,
                    error=self._status_message(acq_status),
                    acquisition_status=acq_status,
                )

        # ``_safe_get`` uses the pinned transport and privacy gateway and does
        # not depend on the AsyncClient instance.  A tiny client object keeps
        # the call shape compatible with older embedding/test doubles.
        async with httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=False,
            headers=self.headers,
        ) as client:
            try:
                response = await self._safe_get(client, requested_url)
                final_url = str(getattr(response, "url", "") or requested_url)
                content_type = str(response.headers.get("content-type", ""))
                status_code = int(getattr(response, "status_code", 0) or 0)
                response_headers = {
                    str(key).lower(): str(value)
                    for key, value in dict(getattr(response, "headers", {}) or {}).items()
                }
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    status = self._status_from_exception(exc)
                    error_body = getattr(response, "content", b"")
                    if isinstance(error_body, (bytes, bytearray)):
                        error_text = bytes(error_body).decode("utf-8", errors="replace")
                    else:
                        error_text = str(getattr(response, "text", "") or "")
                    return UrlFetchResult(
                        requested_url=requested_url,
                        final_url=final_url,
                        body=error_text[: max_body_chars or self.max_body_chars],
                        status_code=status_code,
                        response_headers=response_headers,
                        error=self._status_message(status),
                        acquisition_status=status,
                    )
                raw_body = getattr(response, "content", b"")
                if isinstance(raw_body, str):
                    raw_body = raw_body.encode("utf-8", errors="replace")
                if not isinstance(raw_body, (bytes, bytearray)):
                    raw_body = str(getattr(response, "text", "") or "").encode(
                        "utf-8", errors="replace"
                    )
                text = bytes(raw_body).decode("utf-8", errors="replace")
                requested_kind = str(kind or "auto").strip().lower()
                if requested_kind not in {"auto", "html", "json"}:
                    raise ValueError("公開URLの取得種別が不正です")
                is_json = requested_kind == "json" or (
                    requested_kind == "auto" and "json" in content_type.casefold()
                )
                if is_json:
                    try:
                        def reject_json_constant(value: str) -> None:
                            raise ValueError(f"JSON定数が不正です: {value}")

                        payload = json.loads(text, parse_constant=reject_json_constant)
                    except (TypeError, ValueError) as exc:
                        return UrlFetchResult(
                            requested_url=requested_url,
                            final_url=final_url,
                            body=text[: max_body_chars or self.max_body_chars],
                            status_code=status_code,
                            response_headers=response_headers,
                            error="公開JSONを解釈できませんでした",
                            acquisition_status="parse_failed",
                        )
                    return UrlFetchResult(
                        requested_url=requested_url,
                        final_url=final_url,
                        success=True,
                        provider="public_http",
                        body=text[: max_body_chars or self.max_body_chars],
                        json_data=payload,
                        status_code=status_code,
                        response_headers=response_headers,
                    )
                if "html" not in content_type.casefold() and "text/" not in content_type.casefold():
                    return UrlFetchResult(
                        requested_url=requested_url,
                        final_url=final_url,
                        body=text[: max_body_chars or self.max_body_chars],
                        status_code=status_code,
                        response_headers=response_headers,
                        error="本文として扱えない形式です",
                        acquisition_status="unsupported_content",
                    )
                soup = BeautifulSoup(text, "html.parser")
                title = soup.title.get_text(" ", strip=True) if soup.title else ""
                og_title = self._meta(soup, "property", "og:title")
                og_description = self._meta(soup, "property", "og:description")
                author = ""
                for attr, key in (
                    ("name", "author"),
                    ("name", "citation_author"),
                    ("property", "article:author"),
                    *feature_modules.card_meta_keys("author"),
                ):
                    author = self._meta(soup, attr, key)
                    if author:
                        break
                published_at = ""
                for attr, key in (
                    ("property", "article:published_time"),
                    ("name", "citation_publication_date"),
                    ("name", "date"),
                ):
                    published_at = self._meta(soup, attr, key)
                    if published_at:
                        break
                citation_doi = self._meta(soup, "name", "citation_doi")
                # Keep link extraction before decomposing script/style nodes so
                # hostile script text cannot become a candidate URL.
                links = self._external_links(soup, final_url)
                doi_url = self._citation_doi_url(citation_doi)
                if doi_url and doi_url not in links:
                    links.insert(0, doi_url)
                for link in self._public_link_hints(soup, final_url):
                    if link not in links:
                        links.append(link)
                    if len(links) >= 100:
                        break
                acq_body, acq_md, acq_links, acq_title = self._extract_html_with_acquisition(text, final_url)
                if acq_body:
                    body = acq_body[: max_body_chars or self.max_body_chars]
                    title = title or acq_title
                    for link in acq_links:
                        if link not in links:
                            links.append(link)
                        if len(links) >= 100:
                            break
                else:
                    for tag in soup(["script", "style", "noscript", "svg"]):
                        tag.decompose()
                    main = soup.find("article") or soup.find("main") or soup.body or soup
                    body = re.sub(r"\n{3,}", "\n\n", main.get_text("\n", strip=True))
                    body = body[: max_body_chars or self.max_body_chars]
                if self._public_shell_check(soup, title, body):
                    return UrlFetchResult(
                        requested_url=requested_url,
                        final_url=final_url,
                        provider="public_http",
                        title=title,
                        og_title=og_title,
                        og_description=og_description,
                        body="",
                        author=author,
                        published_at=published_at,
                        external_links=links[:100],
                        status_code=status_code,
                        response_headers=response_headers,
                        error="公開本文を確認できないページです",
                        acquisition_status="inaccessible" if body.strip() else "empty_body",
                    )
                return UrlFetchResult(
                    requested_url=requested_url,
                    final_url=final_url,
                    success=len(body.strip()) >= 80,
                    provider="public_http",
                    title=title,
                    og_title=og_title,
                    og_description=og_description,
                    body=body,
                    markdown=acq_md[: max_body_chars or self.max_body_chars] if acq_md else "",
                    author=author,
                    published_at=published_at,
                    external_links=links[:100],
                    status_code=status_code,
                    response_headers=response_headers,
                    acquisition_status="success" if len(body.strip()) >= 80 else "inaccessible",
                    backend="scrapling" if acq_body else "http",
                )
            except (ExternalProviderBlocked, PrivacyError):
                raise
            except (httpx.HTTPError, ValueError, OSError, http.client.HTTPException) as exc:
                status = self._status_from_exception(exc)
                return UrlFetchResult(
                    requested_url=requested_url,
                    final_url=requested_url,
                    error=self._status_message(status),
                    acquisition_status=status,
                )
            except asyncio.CancelledError:
                self.cancel()
                raise


    async def _fetch_github(self, client: httpx.AsyncClient, url: str) -> UrlFetchResult:
        parts = [part for part in urlsplit(url).path.split("/") if part]
        if len(parts) < 2:
            return await self._fetch_html(client, url)
        owner, repo = parts[0], parts[1].removesuffix(".git")
        api_url = f"https://api.github.com/repos/{quote(owner)}/{quote(repo)}"
        api = await self._privacy_get(
            client,
            api_url,
            action="github.repository.get",
            source_kind="github_api",
        )
        api.raise_for_status()
        meta = api.json()
        readme_text = ""
        readme = await self._privacy_get(
            client,
            f"https://api.github.com/repos/{quote(owner)}/{quote(repo)}/readme",
            headers={**self.headers, "Accept": "application/vnd.github.raw+json"},
            action="github.repository.readme",
            source_kind="github_api",
        )
        if readme.is_success:
            readme_text = readme.text[: self.max_body_chars]
        body = "\n\n".join(
            item for item in [str(meta.get("description") or ""), readme_text] if item.strip()
        )
        if len(body.strip()) < 40:
            raise ValueError("GitHubリポジトリの説明またはREADMEを取得できませんでした")
        return UrlFetchResult(
            requested_url=url,
            final_url=str(meta.get("html_url") or url),
            success=True,
            provider="github_api",
            title=str(meta.get("full_name") or repo),
            og_description=str(meta.get("description") or ""),
            body=body,
            external_links=[str(meta.get("homepage"))] if meta.get("homepage") else [],
        )

    async def _fetch_hugging_face(
        self,
        client: httpx.AsyncClient,
        url: str,
    ) -> UrlFetchResult:
        """Hugging Faceのモデルページを公開APIとmodel cardから取得する。"""
        parts = [part for part in urlsplit(url).path.split("/") if part]
        if len(parts) >= 3 and parts[0] == "models":
            owner, repo = parts[1], parts[2]
        elif len(parts) >= 2 and parts[0] not in {
            "datasets",
            "spaces",
            "docs",
            "blog",
            "pricing",
            "login",
            "join",
            "settings",
        }:
            owner, repo = parts[0], parts[1]
        else:
            return UrlFetchResult(requested_url=url)
        repo_id = f"{owner}/{repo}"
        encoded_id = f"{quote(owner, safe='')}/{quote(repo, safe='')}"
        api = await self._privacy_get(
            client,
            f"https://huggingface.co/api/models/{encoded_id}",
            action="huggingface.model.get",
            source_kind="huggingface_api",
        )
        api.raise_for_status()
        meta = api.json()
        readme_text = ""
        readme = await self._privacy_get(
            client,
            f"https://huggingface.co/{encoded_id}/resolve/main/README.md",
            action="huggingface.model.readme",
            source_kind="huggingface_api",
        )
        if readme.is_success:
            readme_text = readme.text[: self.max_body_chars]
        selected_meta = {
            key: meta.get(key)
            for key in (
                "modelId",
                "pipeline_tag",
                "library_name",
                "tags",
                "cardData",
                "downloads",
                "likes",
            )
            if meta.get(key) not in (None, "", [], {})
        }
        body = "\n\n".join(
            value
            for value in [
                json.dumps(selected_meta, ensure_ascii=False),
                readme_text,
            ]
            if value.strip()
        )
        if len(body.strip()) < 80:
            raise ValueError(
                "Hugging Faceのモデル情報またはREADMEを取得できませんでした"
            )
        return UrlFetchResult(
            requested_url=url,
            final_url=f"https://huggingface.co/{repo_id}",
            success=True,
            provider="huggingface_api",
            title=str(meta.get("modelId") or repo_id),
            og_description=str(
                (meta.get("cardData") or {}).get("model_name")
                if isinstance(meta.get("cardData"), dict)
                else ""
            ),
            body=body[: self.max_body_chars],
            external_links=[
                f"https://huggingface.co/{repo_id}/blob/main/README.md"
            ],
        )

    async def _fetch_civitai(
        self,
        client: httpx.AsyncClient,
        url: str,
    ) -> UrlFetchResult | None:
        """Civitaiのモデルページを公開REST APIから取得する。HTMLとCookieは使わない。"""
        ref = self._parse_civitai_ref(url)
        if ref is None:
            return None
        model: dict[str, Any] | None = None
        version: dict[str, Any] | None = None
        if ref.model_id is not None:
            response = await self._privacy_get(
                client,
                f"{_CIVITAI_API_ORIGIN}/api/v1/models/{ref.model_id}",
                action="civitai.model.get",
                source_kind="civitai_api",
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Civitaiモデル情報を取得できませんでした")
            model = payload
        if ref.version_id is not None and (
            model is None or not self._civitai_version_in_model(model, ref.version_id)
        ):
            try:
                response = await self._privacy_get(
                    client,
                    f"{_CIVITAI_API_ORIGIN}/api/v1/model-versions/{ref.version_id}",
                    action="civitai.model_version.get",
                    source_kind="civitai_api",
                )
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError):
                if model is None:
                    raise
                payload = None
            if isinstance(payload, dict) and self._civitai_version_belongs(payload, model, ref):
                version = payload
                if model is None:
                    model_id = payload.get("modelId")
                    if not isinstance(model_id, int):
                        raise ValueError("Civitaiモデル情報を取得できませんでした")
                    response = await self._privacy_get(
                        client,
                        f"{_CIVITAI_API_ORIGIN}/api/v1/models/{model_id}",
                        action="civitai.model.get",
                        source_kind="civitai_api",
                    )
                    response.raise_for_status()
                    model_payload = response.json()
                    if not isinstance(model_payload, dict):
                        raise ValueError("Civitaiモデル情報を取得できませんでした")
                    model = model_payload
        if model is None:
            raise ValueError("Civitaiモデル情報を取得できませんでした")
        if version is None:
            version = self._civitai_selected_version(model, ref.version_id)
        model_id = model.get("id") if isinstance(model.get("id"), int) else ref.model_id
        version_id = (
            version.get("id")
            if isinstance(version, dict) and isinstance(version.get("id"), int)
            else ref.version_id
        )
        creator = model.get("creator") if isinstance(model.get("creator"), dict) else {}
        author = str(creator.get("username") or "").strip()
        description = self._html_to_text(str(model.get("description") or ""))
        version_description = (
            self._html_to_text(str(version.get("description") or ""))
            if isinstance(version, dict)
            else ""
        )
        selected_meta = {
            key: value
            for key, value in {
                "id": model_id,
                "name": model.get("name"),
                "type": model.get("type"),
                "creator": author or None,
                "tags": model.get("tags"),
                "baseModels": model.get("baseModels"),
                # edition:personal begin nsfw
                "nsfw": model.get("nsfw"),
                # edition:personal end nsfw
                "allowCommercialUse": model.get("allowCommercialUse"),
                "allowDerivatives": model.get("allowDerivatives"),
                "stats": self._civitai_stats(model.get("stats")),
                "version": self._civitai_version_meta(version) if version else None,
            }.items()
            if value not in (None, "", [], {})
        }
        body = "\n\n".join(
            value
            for value in [
                json.dumps(selected_meta, ensure_ascii=False),
                description,
                version_description,
            ]
            if value.strip()
        )
        if len(body.strip()) < 80:
            raise ValueError("Civitaiのモデル情報を取得できませんでした")
        title = str(model.get("name") or "").strip() or f"Civitai model {model_id}"
        version_name = str(version.get("name") or "").strip() if isinstance(version, dict) else ""
        if version_name:
            title = f"{title} - {version_name}"
        return UrlFetchResult(
            requested_url=url,
            final_url=self._civitai_page_url(ref.host, model_id, ref.slug, version_id),
            success=True,
            provider="civitai_api",
            title=title,
            og_title=title,
            og_description=description[:400],
            preview_images=[
                {"url": str(image["url"]), "kind": "civitai", "metadata": image.get("meta") or {}}
                for image in ((version or {}).get("images") or [])
                if isinstance(image, dict) and image.get("url") and image.get("type", "image") == "image"
            ][:4] if isinstance(version, dict) else [],
            body=body[: self.max_body_chars],
            author=author,
            published_at=str(
                (version or {}).get("publishedAt") or model.get("publishedAt") or ""
            )
            if isinstance(version, dict) or model.get("publishedAt")
            else "",
            external_links=[
                self._civitai_page_url("civitai.com", model_id, ref.slug, version_id)
            ],
        )

    @staticmethod
    def _parse_civitai_ref(url: str) -> _CivitaiRef | None:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold().rstrip(".")
        if host not in _CIVITAI_HOSTS:
            return None
        segments = [segment for segment in parts.path.split("/") if segment]
        model_id: int | None = None
        version_id: int | None = None
        slug: str | None = None
        if (
            len(segments) >= 2
            and segments[0].casefold() == "models"
            and segments[1].isdigit()
        ):
            model_id = int(segments[1])
            if len(segments) >= 3 and _CIVITAI_SLUG_RE.fullmatch(segments[2]):
                slug = segments[2]
        elif (
            len(segments) >= 4
            and segments[0].casefold() == "api"
            and segments[1].casefold() == "v1"
            and segments[2].casefold() == "models"
            and segments[3].isdigit()
        ):
            model_id = int(segments[3])
        elif (
            len(segments) >= 4
            and segments[0].casefold() == "api"
            and segments[1].casefold() == "v1"
            and segments[2].casefold() == "model-versions"
            and segments[3].isdigit()
        ):
            version_id = int(segments[3])
        raw_version = (parse_qs(parts.query).get("modelVersionId") or [""])[0]
        if str(raw_version).isdigit():
            version_id = int(raw_version)
        if model_id is None and version_id is None:
            return None
        return _CivitaiRef(
            host=host,
            model_id=model_id,
            version_id=version_id,
            slug=slug,
        )

    @staticmethod
    def _civitai_page_url(
        host: str,
        model_id: int | None,
        slug: str | None,
        version_id: int | None,
    ) -> str:
        safe_host = host if host in _CIVITAI_HOSTS else "civitai.com"
        if model_id is None:
            return f"https://{safe_host}/"
        path = f"/models/{model_id}"
        if slug and _CIVITAI_SLUG_RE.fullmatch(slug):
            path += f"/{slug}"
        page = f"https://{safe_host}{path}"
        if version_id is not None:
            page += f"?modelVersionId={version_id}"
        return page

    @staticmethod
    def _civitai_version_in_model(model: dict[str, Any], version_id: int) -> bool:
        versions = model.get("modelVersions")
        if not isinstance(versions, list):
            return False
        return any(
            isinstance(item, dict) and item.get("id") == version_id for item in versions
        )

    @staticmethod
    def _civitai_version_belongs(
        version: dict[str, Any],
        model: dict[str, Any] | None,
        ref: _CivitaiRef,
    ) -> bool:
        model_id = version.get("modelId")
        if model is not None:
            return model_id in {model.get("id"), ref.model_id}
        return model_id == ref.model_id or ref.model_id is None

    @staticmethod
    def _civitai_selected_version(
        model: dict[str, Any],
        version_id: int | None,
    ) -> dict[str, Any] | None:
        versions = [
            item
            for item in (model.get("modelVersions") or [])
            if isinstance(item, dict)
        ]
        if version_id is not None:
            matched = next((item for item in versions if item.get("id") == version_id), None)
            if matched is not None:
                return matched
        return versions[0] if versions else None

    @staticmethod
    def _civitai_stats(value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        stats = {
            key: value.get(key)
            for key in ("downloadCount", "thumbsUpCount", "commentCount")
            if value.get(key) not in (None, "")
        }
        return stats or None

    @classmethod
    def _civitai_version_meta(cls, version: dict[str, Any]) -> dict[str, Any]:
        files: list[dict[str, Any]] = []
        for item in version.get("files") or []:
            if not isinstance(item, dict):
                continue
            hashes = item.get("hashes") if isinstance(item.get("hashes"), dict) else {}
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            file_meta = {
                key: file_value
                for key, file_value in {
                    "name": item.get("name"),
                    "sizeKB": item.get("sizeKB"),
                    "type": item.get("type"),
                    "format": metadata.get("format"),
                    "fp": metadata.get("fp"),
                    "sha256": hashes.get("SHA256") or hashes.get("AutoV2"),
                    "primary": True if item.get("primary") else None,
                }.items()
                if file_value not in (None, "")
            }
            if file_meta:
                files.append(file_meta)
        return {
            key: value
            for key, value in {
                "id": version.get("id"),
                "name": version.get("name"),
                "baseModel": version.get("baseModel"),
                "publishedAt": version.get("publishedAt"),
                "files": files,
            }.items()
            if value not in (None, "", [])
        }

    @staticmethod
    def _html_to_text(value: str) -> str:
        soup = BeautifulSoup(value or "", "html.parser")
        return re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()

    @staticmethod
    async def _resolve_public_url(url: str) -> tuple[Any, str]:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("http/httpsの公開URLではありません")
        if parts.username is not None or parts.password is not None:
            raise ValueError("URLの認証情報は許可されていません")
        host = parts.hostname.casefold().rstrip(".")
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
            raise ValueError("ローカルアドレスは取得できません")
        try:
            addresses = await asyncio.to_thread(
                socket.getaddrinfo, host, parts.port or (443 if parts.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise ValueError(f"ホスト名を解決できません: {host}") from exc
        public_addresses: list[str] = []
        for address in {item[4][0] for item in addresses}:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
            if not ip.is_global:
                raise ValueError("プライベートまたは予約済みアドレスは取得できません")
            public_addresses.append(address)
        if not public_addresses:
            raise ValueError("公開IPアドレスを解決できません")
        return parts, public_addresses[0]

    @classmethod
    async def _assert_public_url(cls, url: str) -> None:
        await cls._resolve_public_url(url)

    @staticmethod
    def _verified_ssl_context() -> ssl.SSLContext:
        """既定の信頼ストアを保ちつつ、最新の公開CAも検証候補へ追加する。"""
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=certifi.where())
        return context

    @staticmethod
    def _register_connection(
        connection: Any,
        *,
        active_connections: set[Any] | None,
        active_connections_lock: threading.RLock | None,
        cancel_event: threading.Event | None,
    ) -> None:
        if active_connections is None or active_connections_lock is None:
            if cancel_event is not None and cancel_event.is_set():
                raise _TransportCancelled("URL取得がキャンセルされました")
            return
        with active_connections_lock:
            active_connections.add(connection)
            cancelled = bool(cancel_event is not None and cancel_event.is_set())
        if cancelled:
            try:
                UrlIngestService._abort_connection(connection)
            finally:
                raise _TransportCancelled("URL取得がキャンセルされました")

    @staticmethod
    def _unregister_connection(
        connection: Any,
        *,
        active_connections: set[Any] | None,
        active_connections_lock: threading.RLock | None,
    ) -> None:
        if active_connections is None or active_connections_lock is None:
            return
        with active_connections_lock:
            active_connections.discard(connection)

    @staticmethod
    def _pinned_request(
        parts,
        address: str,
        *,
        max_bytes: int | None = None,
        max_response_bytes: int | None = None,
        method: str = "GET",
        cookie_header: str | None = None,
        reservation: _ByteBudgetReservation | None = None,
        cancel_event: threading.Event | None = None,
        active_connections: set[Any] | None = None,
        active_connections_lock: threading.RLock | None = None,
        connection_pool: Any = None,
    ) -> httpx.Response:
        """Issue one DNS-pinned GET and account every received byte.

        The historical default remains an 8 MiB response cap.  When a caller
        supplies a reservation, the reservation is made before this function
        runs in a worker thread and the read cap includes one probe byte when
        capacity allows, so a single oversized response is detected without
        exceeding the total budget.
        """

        host = str(parts.hostname)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query

        actual_read = 0
        connection: Any = None
        borrowed = False
        headers_received = False
        reusable = False
        pool_key = None
        if connection_pool is not None and method == "GET" and not (cookie_header or parts.query):
            pool_key = (parts.scheme, parts.netloc, address)

        def is_cancelled() -> bool:
            return bool(cancel_event is not None and cancel_event.is_set())

        def track_pending_socket(conn: Any, sock: Any) -> None:
            if active_connections_lock is None:
                if is_cancelled():
                    sock.close()
                    raise _TransportCancelled("URL取得がキャンセルされました")
                conn._aoi_pending_sock = sock
                return
            with active_connections_lock:
                cancelled = is_cancelled()
                if not cancelled:
                    conn._aoi_pending_sock = sock
            if cancelled:
                sock.close()
                raise _TransportCancelled("URL取得がキャンセルされました")

        def attach_connected_socket(conn: Any, sock: Any) -> None:
            if active_connections_lock is None:
                if is_cancelled():
                    sock.close()
                    raise _TransportCancelled("URL取得がキャンセルされました")
                conn.sock = sock
                conn._aoi_transport_sock = sock
                conn._aoi_pending_sock = None
                return
            with active_connections_lock:
                cancelled = is_cancelled()
                if not cancelled:
                    conn.sock = sock
                    conn._aoi_transport_sock = sock
                    conn._aoi_pending_sock = None
            if cancelled:
                UrlIngestService._abort_connection(conn)
                raise _TransportCancelled("URL取得がキャンセルされました")

        def pinned_connect(conn: Any) -> None:
            if is_cancelled():
                raise _TransportCancelled("URL取得がキャンセルされました")
            tls_context = UrlIngestService._verified_ssl_context() if parts.scheme == "https" else None
            ip = ipaddress.ip_address(address.split("%", 1)[0])
            family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.setblocking(False)
            track_pending_socket(conn, sock)
            try:
                if family == socket.AF_INET6:
                    scope = address.partition("%")[2]
                    try:
                        scope_id = int(scope) if scope else 0
                    except ValueError:
                        scope_id = socket.if_nametoindex(scope)
                    sockaddr = (address.split("%", 1)[0], port, 0, scope_id)
                else:
                    sockaddr = (address, port)
                if is_cancelled():
                    raise _TransportCancelled("URL取得がキャンセルされました")
                # Poll nonblocking connect in short intervals so cancellation
                # does not depend on whether Windows interrupts a blocking
                # connect when another thread closes the socket.
                connect_error = sock.connect_ex(sockaddr)
                pending_errors = {
                    errno.EINPROGRESS,
                    errno.EALREADY,
                    errno.EWOULDBLOCK,
                    errno.EINTR,
                    10035,  # WSAEWOULDBLOCK
                    10036,  # WSAEINPROGRESS
                    10037,  # WSAEALREADY
                }
                connected_errors = {0, errno.EISCONN, 10056}  # WSAEISCONN
                deadline = time.monotonic() + 25.0
                while connect_error not in connected_errors:
                    if is_cancelled():
                        raise _TransportCancelled("URL取得がキャンセルされました")
                    if connect_error not in pending_errors:
                        raise OSError(connect_error, os.strerror(connect_error))
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise socket.timeout("公開URL接続がタイムアウトしました")
                    _, writable, exceptional = select.select(
                        [], [sock], [sock], min(0.1, remaining)
                    )
                    if is_cancelled():
                        raise _TransportCancelled("URL取得がキャンセルされました")
                    if exceptional:
                        connect_error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    elif writable:
                        connect_error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                        if connect_error == 0:
                            break
                    if connect_error and connect_error not in pending_errors:
                        raise OSError(connect_error, os.strerror(connect_error))
                sock.settimeout(25)
                if is_cancelled():
                    raise _TransportCancelled("URL取得がキャンセルされました")
                if tls_context is not None:
                    if active_connections_lock is None:
                        if is_cancelled():
                            raise _TransportCancelled("URL取得がキャンセルされました")
                        secure_sock = tls_context.wrap_socket(
                            sock,
                            server_hostname=host,
                            do_handshake_on_connect=False,
                        )
                        conn.sock = secure_sock
                        conn._aoi_transport_sock = secure_sock
                        conn._aoi_pending_sock = None
                    else:
                        with active_connections_lock:
                            if is_cancelled():
                                cancelled = True
                            else:
                                secure_sock = tls_context.wrap_socket(
                                    sock,
                                    server_hostname=host,
                                    do_handshake_on_connect=False,
                                )
                                conn.sock = secure_sock
                                conn._aoi_transport_sock = secure_sock
                                conn._aoi_pending_sock = None
                                cancelled = is_cancelled()
                        if cancelled:
                            UrlIngestService._abort_connection(conn)
                            raise _TransportCancelled("URL取得がキャンセルされました")
                    secure_sock.setblocking(False)
                    tls_deadline = time.monotonic() + 25.0
                    while True:
                        if is_cancelled():
                            raise _TransportCancelled("URL取得がキャンセルされました")
                        try:
                            secure_sock.do_handshake()
                            break
                        except ssl.SSLWantReadError:
                            read_socks, write_socks = [secure_sock], []
                        except ssl.SSLWantWriteError:
                            read_socks, write_socks = [], [secure_sock]
                        remaining = tls_deadline - time.monotonic()
                        if remaining <= 0:
                            raise socket.timeout("TLS接続がタイムアウトしました")
                        readable, writable, exceptional = select.select(
                            read_socks, write_socks, [secure_sock], min(0.1, remaining)
                        )
                        if is_cancelled():
                            raise _TransportCancelled("URL取得がキャンセルされました")
                        if exceptional:
                            raise OSError("TLSソケット接続に失敗しました")
                        if not readable and not writable:
                            continue
                    secure_sock.settimeout(25)
                    if is_cancelled():
                        raise _TransportCancelled("URL取得がキャンセルされました")
                else:
                    attach_connected_socket(conn, sock)
            except BaseException:
                UrlIngestService._abort_connection(conn)
                raise

        def pinned_send(conn: Any, data: Any) -> None:
            if conn.sock is None:
                conn.connect()
            if active_connections_lock is None:
                if is_cancelled():
                    raise _TransportCancelled("URL取得がキャンセルされました")
                sock = conn.sock
            else:
                with active_connections_lock:
                    if is_cancelled():
                        raise _TransportCancelled("URL取得がキャンセルされました")
                    sock = conn.sock
            if sock is None:
                if is_cancelled():
                    raise _TransportCancelled("URL取得がキャンセルされました")
                raise OSError("接続ソケットがありません")
            if isinstance(data, str):
                data = data.encode("ascii")
            try:
                sock.sendall(data)
            except OSError:
                if is_cancelled():
                    raise _TransportCancelled("URL取得がキャンセルされました") from None
                raise

        try:
            if cookie_header and (parts.scheme != "https" or method not in {"GET", "HEAD"}):
                raise ValueError("policy_denied")
            class PinnedConnection(http.client.HTTPConnection):
                def connect(self):
                    pinned_connect(self)

                def send(self, data):
                    pinned_send(self, data)

            connection = PinnedConnection(host, port=port, timeout=25)
            UrlIngestService._register_connection(
                connection,
                active_connections=active_connections,
                active_connections_lock=active_connections_lock,
                cancel_event=cancel_event,
            )
            if pool_key is not None:
                pooled_socket = connection_pool.take(pool_key)
                if pooled_socket is not None:
                    attach_connected_socket(connection, pooled_socket)
                    borrowed = True
            if cancel_event is not None and cancel_event.is_set():
                raise _TransportCancelled("URL取得がキャンセルされました")
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            authority = f"[{host}]" if ":" in host else host
            connection.putheader("Host", authority if parts.port is None else f"{authority}:{parts.port}")
            connection.putheader("User-Agent", "Mozilla/5.0 (compatible; AoiTalkClip/1.0)")
            connection.putheader("Accept-Language", "ja,en;q=0.8")
            connection.putheader("Accept-Encoding", "identity")
            if cookie_header:
                connection.putheader("Cookie", cookie_header)
            connection.endheaders()
            if cancel_event is not None and cancel_event.is_set():
                raise _TransportCancelled("URL取得がキャンセルされました")
            raw = connection.getresponse()
            headers_received = True
            response_limit = (
                8 * 1024 * 1024 if max_response_bytes is None else max(0, int(max_response_bytes))
            )
            if max_bytes is None:
                read_limit = response_limit + 1
                exact_cap_requires_length = False
            else:
                budget_limit = max(0, int(max_bytes))
                response_limit = min(response_limit, budget_limit)
                # A one-byte probe is available only when the remaining
                # instance budget is larger than the per-response cap.
                read_limit = response_limit + 1 if budget_limit > response_limit else budget_limit
                exact_cap_requires_length = budget_limit <= response_limit

            getheader = getattr(raw, "getheader", None)
            content_length_header = getheader("Content-Length") if callable(getheader) else None
            content_length: int | None = None
            if method != "HEAD" and content_length_header not in (None, ""):
                try:
                    content_length = int(str(content_length_header))
                except (TypeError, ValueError) as exc:
                    raise ValueError("取得本文のサイズ情報が不正です") from exc
                if content_length < 0:
                    raise ValueError("取得本文のサイズ情報が不正です")
                if content_length > response_limit:
                    raise ValueError("取得本文がサイズ上限を超えました")

            chunks: list[bytes] = []
            remaining = read_limit
            while remaining > 0:
                if cancel_event is not None and cancel_event.is_set():
                    raise _TransportCancelled("URL取得がキャンセルされました")
                try:
                    chunk = raw.read(min(64 * 1024, remaining))
                except (OSError, http.client.HTTPException):
                    if is_cancelled():
                        raise _TransportCancelled("URL取得がキャンセルされました") from None
                    raise
                if is_cancelled():
                    raise _TransportCancelled("URL取得がキャンセルされました")
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", errors="replace")
                chunk = bytes(chunk)
                chunks.append(chunk)
                actual_read += len(chunk)
                remaining -= len(chunk)
                if len(chunk) > 64 * 1024:
                    # A non-conforming test double or response object must not
                    # make the loop read beyond the reservation.
                    remaining = max(0, remaining)
            content = b"".join(chunks)
            content_encoding = (
                str((getheader("Content-Encoding") if callable(getheader) else "") or "")
                .strip()
                .casefold()
            )
            if max_bytes is not None and content_encoding not in {"", "identity"}:
                raise ValueError("圧縮された取得本文は扱えません")
            if content_length is not None:
                if actual_read < content_length:
                    raise ValueError("取得本文が不完全です")
                if actual_read > content_length:
                    raise ValueError("取得本文のサイズ情報が不正です")
            if len(content) > response_limit:
                raise ValueError("取得本文がサイズ上限を超えました")
            if exact_cap_requires_length and len(content) == response_limit:
                # With no probe byte remaining, an unknown-length response
                # filling the cap could be truncated at the total budget.
                if content_length is None:
                    raise ValueError("取得本文がサイズ上限を超えた可能性があります")
            url = parts.geturl()
            response = httpx.Response(
                raw.status, headers=raw.getheaders(), content=content,
                request=httpx.Request(method, url),
            )
            if pool_key is not None:
                reusable = UrlIngestService._can_reuse_pinned_connection(raw) and _public_http_response(response)
            return response
        except ConnectionError as exc:
            if borrowed and not headers_received and not is_cancelled():
                raise _IdleConnectionClosed("idle connection closed before response headers") from exc
            raise
        finally:
            if reservation is not None:
                reservation.settle(actual_read)
            if connection is not None:
                if reusable and active_connections_lock is not None:
                    with active_connections_lock:
                        if not is_cancelled() and connection.sock is not None:
                            idle_socket = connection.sock
                            connection.sock = None
                            connection._aoi_transport_sock = None
                            connection_pool.put(pool_key, idle_socket)
                UrlIngestService._unregister_connection(
                    connection,
                    active_connections=active_connections,
                    active_connections_lock=active_connections_lock,
                )
                UrlIngestService._abort_connection(connection)

    @staticmethod
    def _can_reuse_pinned_connection(raw: http.client.HTTPResponse) -> bool:
        if raw.will_close or not raw.isclosed() or not 200 <= raw.status < 400:
            return False
        if raw.status in {204, 205, 304}:
            return False
        headers = raw.headers
        lengths = headers.get_all("Content-Length", [])
        encodings = headers.get_all("Transfer-Encoding", [])
        if encodings:
            return not lengths and len(encodings) == 1 and encodings[0].strip().lower() == "chunked"
        return len(lengths) == 1

    async def _safe_get(
        self, client: httpx.AsyncClient, url: str, *, method: str = "GET", cookie_header_for=None,
    ) -> httpx.Response:
        """各redirect先を接続前に検証し、SSRFを防ぐ。

        The low-level pinned request is still a real external egress, so each
        hop is its own gateway transaction.  Redirects are never delegated to
        httpx (which is configured with ``follow_redirects=False``); every hop
        is revalidated and reviewed independently.
        """
        if method not in {"GET", "HEAD"}:
            raise ValueError("policy_denied")
        current = url
        visited: set[str] = set()
        retrying = False
        retried = False
        public_redirects = True
        while retrying or len(visited) < 8:
            if self._cancel_event.is_set():
                raise asyncio.CancelledError
            await self._run_checkpoint("url_http_hop")
            # Redirect cycles are bounded as an explicit condition, rather
            # than spending all eight hops on the same two destinations.
            current_key = UrlIngestService._canonical_public_url(current)
            if not retrying:
                if current_key in visited:
                    raise ValueError("リダイレクト循環を検出しました")
                visited.add(current_key)
            ensure_allowed = getattr(self._privacy_gateway, "ensure_provider_allowed", None)
            if callable(ensure_allowed):
                ensure_allowed("url_ingest", base_url=current)
            reservation: _ByteBudgetReservation | None = None
            max_bytes: int | None = None
            response_cap = self.max_response_bytes
            if self.max_total_bytes is not None:
                # Reserve before starting the worker thread.  The per-response
                # cap defaults to 8 MiB; a small remaining total budget narrows
                # the read to the remaining capacity.
                reservation = self._byte_budget.reserve(response_cap + 1)
                max_bytes = reservation.reserved
            try:
                parts, address = await self._resolve_public_url(current)
                cookie_header = await cookie_header_for(parts.geturl()) if cookie_header_for is not None else None
            except BaseException:
                if reservation is not None:
                    reservation.settle(0)
                raise

            request_started = threading.Event()

            async def sender(_protected_payload: Any) -> httpx.Response:
                self._raise_if_cancelled()
                request_started.set()
                pinned = self._pinned_request
                kwargs: dict[str, Any] = {}
                # Keep narrow test doubles and existing embedders callable
                # while passing the cancellation context to the canonical
                # transport implementation.
                try:
                    parameters = inspect.signature(pinned).parameters
                    accepts_kwargs = any(
                        item.kind is inspect.Parameter.VAR_KEYWORD
                        for item in parameters.values()
                    )
                except (TypeError, ValueError):
                    parameters = {}
                    accepts_kwargs = True
                optional = {
                    "max_bytes": max_bytes,
                    "max_response_bytes": response_cap,
                    "method": method,
                    "cookie_header": cookie_header,
                    "reservation": reservation,
                    "cancel_event": self._cancel_event,
                    "active_connections": self._active_connections,
                    "active_connections_lock": self._active_connections_lock,
                    "connection_pool": self._pinned_connection_pool if public_redirects and not retrying else None,
                }
                for name, value in optional.items():
                    if accepts_kwargs or name in parameters:
                        if value is not None:
                            kwargs[name] = value
                worker = asyncio.create_task(
                    asyncio.to_thread(pinned, parts, address, **kwargs)
                )
                try:
                    return await asyncio.shield(worker)
                except asyncio.CancelledError:
                    # Shield keeps the underlying thread future alive while
                    # the connection is shut down.  Await it briefly so a
                    # cancelled fetch does not leave a worker holding the
                    # service's reservation or active-connection slot.
                    self.cancel()
                    try:
                        await asyncio.wait_for(asyncio.shield(worker), timeout=1.0)
                    except BaseException:
                        worker.add_done_callback(_consume_transport_task)
                    raise

            try:
                response = await self._privacy_gateway.execute(
                    {},
                    provider="url_ingest",
                    descriptor=EgressDescriptor(
                        action="url.http." + method.lower(),
                        transport="http.client",
                        destination=current,
                        provider="url_ingest",
                    ),
                    sender=sender,
                    base_url=current,
                    source_kind="url_http_fetch",
                )
            except (ExternalProviderBlocked, PrivacyError):
                if reservation is not None and not request_started.is_set():
                    # No transport bytes were observed when the gateway denied
                    # the request before invoking the sender.
                    reservation.settle(0)
                raise
            except _TransportCancelled as exc:
                if reservation is not None and not request_started.is_set():
                    reservation.settle(0)
                raise asyncio.CancelledError from exc
            except asyncio.CancelledError:
                # ``asyncio.to_thread`` cannot stop a running synchronous
                # reader by itself.  Close the registered connection before
                # propagating cancellation so the worker exits promptly.
                self.cancel()
                if reservation is not None and not request_started.is_set():
                    reservation.settle(0)
                raise
            except _IdleConnectionClosed:
                if retried:
                    raise
                # Repeat DNS, authority and budget checks before a fresh socket
                # is allowed to send the read request again.
                retrying = retried = True
                continue
            except Exception:
                if reservation is not None and not request_started.is_set():
                    reservation.settle(0)
                raise
            else:
                retrying = False
                if reservation is not None:
                    actual = len(getattr(response, "content", b"") or b"")
                    reservation.settle(actual)
            if self._cancel_event.is_set():
                raise asyncio.CancelledError
            if response.is_redirect:
                location = response.headers.get("location")
                if location:
                    public_redirects = public_redirects and _public_http_response(response)
                    current = urljoin(current, location)
                    continue
            if not public_redirects:
                response.extensions["aoi_private_redirect"] = True
            return response
        raise ValueError("リダイレクト回数が上限を超えました")

    async def _run_checkpoint(self, stage: str) -> None:
        if self._cancel_event.is_set():
            raise asyncio.CancelledError
        callback = self.checkpoint
        if callback is None:
            return
        try:
            signature = inspect.signature(callback)
            accepts_stage = any(
                parameter.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                )
                for parameter in signature.parameters.values()
            )
        except (TypeError, ValueError):
            accepts_stage = True
        value = callback(stage) if accepts_stage else callback()
        if inspect.isawaitable(value):
            value = await value
        if value is False:
            self.cancel()
            raise asyncio.CancelledError

    @staticmethod
    def _canonical_public_url(url: str) -> str:
        """Normalize only scheme/hostname and remove fragments for loop checks."""

        parts = urlsplit(str(url or ""))
        hostname = (parts.hostname or "").casefold().rstrip(".")
        if not hostname:
            return str(url or "")
        netloc = hostname
        if parts.port is not None:
            netloc = f"{hostname}:{parts.port}"
        return parts._replace(
            scheme=parts.scheme.casefold(),
            netloc=netloc,
            fragment="",
        ).geturl()

    @staticmethod
    def _meta(soup: BeautifulSoup, attr: str, value: str) -> str:
        node = soup.find("meta", attrs={attr: value})
        return str(node.get("content") or "").strip() if node else ""

    @staticmethod
    def _citation_doi_url(value: str) -> str:
        """Normalize one citation DOI metadata value to a public DOI URL."""

        text = str(value or "").strip()
        if text.casefold().startswith("doi:"):
            text = text[4:].strip()
        try:
            parts = urlsplit(text)
        except ValueError:
            return ""
        if parts.scheme in {"http", "https"} and (parts.hostname or "").casefold() in {
            "doi.org",
            "dx.doi.org",
            "www.doi.org",
        }:
            text = parts.path.lstrip("/")
        if not re.fullmatch(r"10\.\d{4,9}/\S+", text, flags=re.IGNORECASE):
            return ""
        return "https://doi.org/" + quote(text, safe="/._-()")

    @staticmethod
    def _external_links(soup: BeautifulSoup, base_url: str) -> list[str]:
        base_host = (urlsplit(base_url).hostname or "").casefold()
        links: list[str] = []
        for anchor in soup.find_all("a", href=True):
            link = urljoin(base_url, str(anchor["href"]))
            if urlsplit(link).scheme in {"http", "https"} and (urlsplit(link).hostname or "").casefold() != base_host:
                if link not in links:
                    links.append(link)
        return links[:100]

    @staticmethod
    def _public_link_hints(soup: BeautifulSoup, base_url: str) -> list[str]:
        """Return bounded same-site author/reference links from article markup.

        Ordinary external-link extraction intentionally excludes same-host
        navigation.  Citation expansion needs only explicit author/reference
        hints, so retain those rel/class/path signals while ignoring generic
        menus and links embedded in script text.
        """

        base_host = (urlsplit(base_url).hostname or "").casefold()
        hints: list[str] = []
        path_markers = ("/author", "/authors", "/reference", "/references", "/citation", "/bibliograph")
        for anchor in soup.find_all("a", href=True):
            href = str(anchor.get("href") or "").strip()
            if not href:
                continue
            link = urljoin(base_url, href)
            parts = urlsplit(link)
            if parts.scheme not in {"http", "https"}:
                continue
            if (parts.hostname or "").casefold() != base_host:
                continue
            rel = " ".join(str(item) for item in (anchor.get("rel") or [])).casefold()
            classes = " ".join(str(item) for item in (anchor.get("class") or [])).casefold()
            text = anchor.get_text(" ", strip=True).casefold()
            path = parts.path.casefold()
            if (
                "author" in rel
                or "citation" in rel
                or "reference" in rel
                or "author" in classes
                or "byline" in classes
                or any(marker in path for marker in path_markers)
                or text in {"author", "authors", "references", "citations"}
            ):
                normalized = parts._replace(fragment="").geturl()
                if normalized not in hints:
                    hints.append(normalized)
                if len(hints) >= 32:
                    break
        return hints


_DEFAULT_PINNED_REQUEST = UrlIngestService._pinned_request
_DEFAULT_RESOLVE_PUBLIC_URL = UrlIngestService._resolve_public_url
