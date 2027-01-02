"""X の投稿を URL 取り込みで読む(``UrlIngestService`` に足す mixin)。"""
from __future__ import annotations

import html
import json
import os
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from bs4 import BeautifulSoup

from ...services.deep_research_service import DeepResearchSource
from ...services.outbound_privacy_service import ExternalProviderBlocked, PrivacyError
from ...services.x_cookie_service import (
    XCookieResolution,
    load_global_x_cookie,
    resolve_x_cookie,
)
from ...services.yahoo_realtime_search_service import canonicalize_x_url, x_status_id

if TYPE_CHECKING:
    from ...services.url_ingest_service import UrlFetchResult

_X_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}


class _Ingest:
    """共通側の module を遅延して参照する(共通側の読み込み途中に組み込まれるため)。"""

    def __getattr__(self, name: str) -> Any:
        from ...services import url_ingest_service

        return getattr(url_ingest_service, name)


ingest = _Ingest()


class PostIngestMixin:
    async def _request_credential(self, session: Any, user_id: UUID, urls) -> XCookieResolution | None:
        """投稿の URL を含むときだけ、利用者の認証情報を 1 回読む。"""
        if not any((urlsplit(url).hostname or "").casefold() in _X_HOSTS for url in urls):
            return None
        return await resolve_x_cookie(session, user_id)

    async def _fetch_special(
        self, client, url: str, *, user_id: UUID | None, session: Any, credential: Any
    ) -> UrlFetchResult | None:
        if (urlsplit(url).hostname or "").casefold() not in _X_HOSTS:
            return None
        return await self._fetch_x(
            client, url, user_id=user_id, session=session, x_cookie=credential
        )

    @staticmethod
    def _canonical_x_url(url: str) -> str:
        """Return the shared service's credential-free X URL form."""

        canonical = canonicalize_x_url(url)
        if not canonical or not x_status_id(canonical):
            raise ValueError("X投稿IDをURLから判別できません")
        return canonical

    async def _fetch_x_from_yahoo(
        self,
        client: httpx.AsyncClient,
        *,
        requested_url: str,
        canonical_url: str,
        tweet_id: str,
    ) -> UrlFetchResult | None:
        """Fetch one exact status from the shared Yahoo realtime boundary."""

        base_url = self._yahoo_search_client._yahoo_realtime_url()
        # URL ingestion has no caller-supplied config in the historical API,
        # but still participates in the same local_only policy boundary.
        self._privacy_gateway.ensure_provider_allowed(
            "yahoo_realtime",
            base_url=base_url,
        )
        search = getattr(self._yahoo_search_client, "search_yahoo_realtime", None)
        if not callable(search):
            search = getattr(self._yahoo_search_client, "_search_yahoo_realtime", None)
        if not callable(search):
            return None
        result = await search(client, canonical_url, limit=10)
        # DeepResearchSearchClient returns citation sources; accept a shared
        # result envelope/list as well so this remains test-double friendly.
        if hasattr(result, "posts"):
            candidates = list(getattr(result, "posts", ()) or ())
            status = str(getattr(result, "status", "success") or "success")
            if status in {"blocked", "privacy_blocked"}:
                raise ExternalProviderBlocked("Yahoo realtime search was blocked")
        elif isinstance(result, dict):
            candidates = result.get("posts") or result.get("results") or []
            status = str(result.get("status") or "success")
            if status in {"blocked", "privacy_blocked"}:
                raise ExternalProviderBlocked("Yahoo realtime search was blocked")
        else:
            candidates = list(result or ())
        for item in candidates:
            if isinstance(item, DeepResearchSource):
                source_url = item.url
                title = item.title
                body = item.snippet
                author = str(item.raw.get("author") or "")
                published = str(item.published_at or item.raw.get("published_at") or "")
                raw = item.raw
            elif isinstance(item, dict):
                source_url = str(item.get("url") or item.get("canonical_url") or "")
                title = str(item.get("title") or "")
                body = str(item.get("text") or item.get("body") or item.get("snippet") or "")
                author = str(
                    item.get("author")
                    or item.get("author_name")
                    or item.get("author_handle")
                    or ""
                )
                published = str(item.get("published_at") or item.get("created_at") or "")
                raw = item
            else:
                source_url = str(getattr(item, "url", "") or getattr(item, "canonical_url", "") or "")
                title = str(getattr(item, "title", "") or "")
                body = str(
                    getattr(item, "text", "")
                    or getattr(item, "body", "")
                    or getattr(item, "snippet", "")
                    or ""
                )
                author = str(
                    getattr(item, "author", "")
                    or getattr(item, "author_name", "")
                    or getattr(item, "author_handle", "")
                    or ""
                )
                published = str(getattr(item, "published_at", "") or "")
                raw = getattr(item, "raw", {}) or {}
            # Yahoo can return neighboring statuses.  Only the exact numeric
            # status ID is acceptable; no title/text similarity fallback.
            if x_status_id(source_url) != tweet_id:
                continue
            body = re.sub(r"\s+", " ", body or "").strip()
            if not body:
                continue
            return ingest.UrlFetchResult(
                requested_url=requested_url,
                final_url=canonical_url,
                success=True,
                provider="yahoo_realtime",
                title=title or f"X投稿 {tweet_id}",
                body=body[: self.max_body_chars],
                author=author,
                published_at=published,
                error="",
            )
        return None

    async def _fetch_x(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        user_id: UUID | None = None,
        session: Any = None,
        x_cookie: XCookieResolution | None = None,
    ) -> UrlFetchResult:
        canonical_url = self._canonical_x_url(url)
        tweet_id = x_status_id(canonical_url) or ""
        observed_statuses: list[str] = []
        # Yahoo realtime is the first, shared public boundary for X posts.  A
        # neighboring result must never be accepted: _fetch_x_from_yahoo
        # compares the exact numeric status ID before constructing success.
        try:
            yahoo_result = await self._fetch_x_from_yahoo(
                client,
                requested_url=url,
                canonical_url=canonical_url,
                tweet_id=tweet_id,
            )
            if yahoo_result is not None:
                return yahoo_result
            observed_statuses.append("empty_body")
        except (ExternalProviderBlocked, PrivacyError):
            # local_only/review failures are a privacy boundary, not a reason
            # to silently fall through to other external X providers.
            raise
        except Exception as exc:
            observed_statuses.append(self._status_from_exception(exc))
        # 公開syndicationは本文・投稿者・日時・引用・mediaを構造化して返す。
        try:
            response = await self._privacy_get(
                client,
                "https://cdn.syndication.twimg.com/tweet-result",
                params={"id": tweet_id, "lang": "ja"},
                action="x.syndication.get",
                source_kind="x_syndication",
            )
            response.raise_for_status()
            data = response.json()
            text = str(data.get("text") or "").strip()
            if text:
                user = data.get("user") if isinstance(data.get("user"), dict) else {}
                quoted = data.get("quoted_tweet") if isinstance(data.get("quoted_tweet"), dict) else {}
                media = data.get("mediaDetails") if isinstance(data.get("mediaDetails"), list) else []
                return ingest.UrlFetchResult(
                    requested_url=url,
                    final_url=url,
                    success=True,
                    provider="x_syndication",
                    title=f"X投稿 by {user.get('name') or user.get('screen_name') or 'unknown'}",
                    body=text,
                    author=str(user.get("name") or user.get("screen_name") or ""),
                    published_at=str(data.get("created_at") or ""),
                    quoted_post=str(quoted.get("text") or ""),
                    external_links=[str(item.get("expanded_url")) for item in data.get("entities", {}).get("urls", []) if isinstance(item, dict) and item.get("expanded_url")],
                    media_descriptions=[str(item.get("ext_alt_text") or item.get("type") or "") for item in media if isinstance(item, dict)],
                    preview_images=[{"url": str(item["media_url_https"]), "kind": "x"} for item in media if isinstance(item, dict) and item.get("type") == "photo" and item.get("media_url_https")][:4],
                )
            observed_statuses.append(self._x_payload_status(data))
        except (ExternalProviderBlocked, PrivacyError):
            # local_only/review failures are a privacy boundary, not a reason
            # to silently fall through to other external X providers.
            raise
        except Exception as exc:
            observed_statuses.append(self._status_from_exception(exc))
        # syndicationが403等で使えない場合の第三者ミラー（FxTwitter）。
        # 投稿IDの完全一致を確認できた場合だけ採用し、失敗時はoEmbedへ落とす。
        # 送信するのは公開投稿IDだけで、Cookieや認証情報は付けない。
        try:
            response = await self._privacy_get(
                client,
                f"https://api.fxtwitter.com/i/status/{tweet_id}",
                action="x.fxtwitter.get",
                source_kind="x_fxtwitter",
            )
            if bool(getattr(response, "is_redirect", False)) or int(
                getattr(response, "status_code", 200) or 200
            ) in range(300, 400):
                observed_statuses.append("access_denied")
                raise RuntimeError("redirect rejected")
            response.raise_for_status()
            fx_result = self._x_fxtwitter_result(url, tweet_id, response.json())
            if fx_result is not None:
                return fx_result
            observed_statuses.append("empty_body")
        except (ExternalProviderBlocked, PrivacyError):
            raise
        except Exception as exc:
            observed_statuses.append(self._status_from_exception(exc))
        # oEmbedは認証不要の別経路。本文を含むblockquoteだけを成功とする。
        try:
            response = await self._privacy_get(
                client,
                "https://publish.twitter.com/oembed",
                params={"url": url, "omit_script": "true"},
                action="x.oembed.get",
                source_kind="x_oembed",
            )
            response.raise_for_status()
            data = response.json()
            soup = BeautifulSoup(html.unescape(str(data.get("html") or "")), "html.parser")
            paragraph = soup.find("p")
            text = paragraph.get_text(" ", strip=True) if paragraph else ""
            if text:
                return ingest.UrlFetchResult(
                    requested_url=url, final_url=url, success=True, provider="x_oembed",
                    title=f"X投稿 by {data.get('author_name') or 'unknown'}", body=text,
                    author=str(data.get("author_name") or ""),
                )
            observed_statuses.append("empty_body")
        except (ExternalProviderBlocked, PrivacyError):
            raise
        except Exception as exc:
            observed_statuses.append(self._status_from_exception(exc))

        # 明示設定されたBearerがある場合だけ公式APIを試す。tokenや失敗例外は結果へ含めない。
        bearer = os.getenv("X_BEARER_TOKEN") or os.getenv("TWITTER_BEARER_TOKEN")
        if bearer:
            try:
                response = await self._privacy_get(
                    client,
                    f"https://api.x.com/2/tweets/{tweet_id}",
                    params={
                        "tweet.fields": "created_at,author_id,conversation_id,in_reply_to_user_id,entities,attachments,referenced_tweets",
                        "expansions": "author_id,attachments.media_keys,referenced_tweets.id",
                        "user.fields": "name,username",
                        "media.fields": "alt_text,type,url,preview_image_url",
                    },
                    headers={**self.headers, "Authorization": f"Bearer {bearer}"},
                    action="x.api.tweet.get",
                    source_kind="x_api",
                )
                if bool(getattr(response, "is_redirect", False)) or int(
                    getattr(response, "status_code", 200) or 200
                ) in range(300, 400):
                    observed_statuses.append("access_denied")
                    raise RuntimeError("redirect rejected")
                response.raise_for_status()
                payload = response.json()
                api_result = await self._x_api_result(
                    client,
                    url=url,
                    tweet_id=tweet_id,
                    payload=payload,
                    bearer=bearer,
                )
                if api_result is not None:
                    return api_result
                observed_statuses.append(self._x_payload_status(payload))
            except (ExternalProviderBlocked, PrivacyError):
                raise
            except Exception as exc:
                observed_statuses.append(self._status_from_exception(exc))

        # Cookieは取得層だけで使う。認証済み呼び出しでは所有ユーザーの個人
        # credential/tombstone を先に解決し、行が存在しない場合だけ明示設定の
        # operator-managed shared fallback を許可する。
        if x_cookie is not None:
            resolution = x_cookie
            cookies = dict(resolution.cookies) if resolution.configured else {}
            csrf_token = cookies.get("ct0", "")
        elif session is not None and user_id is not None:
            resolution = await resolve_x_cookie(session, user_id)
            cookies = dict(resolution.cookies)
            csrf_token = cookies.get("ct0", "")
        else:
            cookies, csrf_token = self._load_x_cookie_secret()
        if cookies:
            try:
                response = await self._privacy_get(
                    client,
                    url,
                    cookies=cookies,
                    headers={
                        **self.headers,
                        "x-csrf-token": csrf_token,
                        "x-twitter-auth-type": "OAuth2Session",
                        "x-twitter-active-user": "yes",
                    },
                    action="x.authenticated_html.get",
                    source_kind="x_authenticated_html",
                )
                if bool(getattr(response, "is_redirect", False)) or int(
                    getattr(response, "status_code", 200) or 200
                ) in range(300, 400):
                    observed_statuses.append("access_denied")
                    response = None
                if response is None:
                    raise RuntimeError("redirect rejected")
                response.raise_for_status()
                cookie_result = self._x_authenticated_html_result(url, response.text)
                if cookie_result is not None:
                    return cookie_result
                observed_statuses.append(self._x_html_status(response.text))
            except (ExternalProviderBlocked, PrivacyError):
                raise
            except Exception as exc:
                observed_statuses.append(self._status_from_exception(exc))

        final_status = self._most_specific_x_status(observed_statuses)
        return ingest.UrlFetchResult(
            requested_url=url,
            final_url=url,
            provider="x",
            error=self._status_message(final_status),
            acquisition_status=final_status,
        )

    def _x_fxtwitter_result(
        self,
        url: str,
        tweet_id: str,
        payload: Any,
    ) -> UrlFetchResult | None:
        """Normalize one FxTwitter payload; exact post ID match only."""

        if not isinstance(payload, dict):
            return None
        if payload.get("code") not in (None, 200):
            return None
        tweet = payload.get("tweet") if isinstance(payload.get("tweet"), dict) else {}
        if str(tweet.get("id") or "") != tweet_id:
            return None
        author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
        if author.get("protected"):
            return None
        text = str(tweet.get("text") or "").strip()
        if not text:
            return None
        quoted = tweet.get("quote") if isinstance(tweet.get("quote"), dict) else {}
        media = tweet.get("media") if isinstance(tweet.get("media"), dict) else {}
        items = media.get("all") if isinstance(media.get("all"), list) else []
        if not items:
            items = [
                item
                for key in ("photos", "videos")
                for item in (media.get(key) if isinstance(media.get(key), list) else [])
            ]
        preview_images: list[dict[str, Any]] = []
        media_descriptions: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "")
            media_descriptions.append(
                str(item.get("altText") or item.get("alt_text") or kind or "")
            )
            image_url = ""
            if kind == "photo":
                image_url = str(item.get("url") or "")
            elif kind in {"video", "gif", "animated_gif"}:
                image_url = str(item.get("thumbnail_url") or "")
            parts = urlsplit(image_url)
            if (
                image_url
                and parts.scheme == "https"
                and (parts.hostname or "").casefold().endswith(".twimg.com")
                and len(preview_images) < 4
            ):
                preview_images.append({"url": image_url, "kind": "x"})
        external_links: list[str] = []
        raw_text = tweet.get("raw_text") if isinstance(tweet.get("raw_text"), dict) else {}
        facets = raw_text.get("facets") if isinstance(raw_text.get("facets"), list) else []
        for facet in facets:
            if not isinstance(facet, dict) or facet.get("type") != "url":
                continue
            link = str(facet.get("replacement") or facet.get("original") or "")
            if link.startswith(("https://", "http://")) and link not in external_links:
                external_links.append(link)
        return ingest.UrlFetchResult(
            requested_url=url,
            final_url=url,
            success=True,
            provider="x_fxtwitter",
            title=f"X投稿 by {author.get('name') or author.get('screen_name') or 'unknown'}",
            body=text[: self.max_body_chars],
            author=str(author.get("name") or author.get("screen_name") or ""),
            published_at=str(tweet.get("created_at") or ""),
            quoted_post=str(quoted.get("text") or ""),
            external_links=external_links,
            media_descriptions=media_descriptions,
            preview_images=preview_images,
        )

    async def _x_api_result(
        self,
        client: httpx.AsyncClient,
        *,
        url: str,
        tweet_id: str,
        payload: dict[str, Any],
        bearer: str,
    ) -> UrlFetchResult | None:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        text = str(data.get("text") or "").strip()
        if not text:
            return None
        includes = payload.get("includes") if isinstance(payload.get("includes"), dict) else {}
        users = includes.get("users") if isinstance(includes.get("users"), list) else []
        media = includes.get("media") if isinstance(includes.get("media"), list) else []
        author = users[0] if users and isinstance(users[0], dict) else {}
        entities = data.get("entities") if isinstance(data.get("entities"), dict) else {}
        thread_context: list[str] = []
        conversation_id = str(data.get("conversation_id") or "")
        username = str(author.get("username") or "")
        if conversation_id and username:
            try:
                thread_response = await self._privacy_get(
                    client,
                    "https://api.x.com/2/tweets/search/recent",
                    params={
                        "query": f"conversation_id:{conversation_id} from:{username}",
                        "max_results": "20",
                        "tweet.fields": "created_at,referenced_tweets",
                    },
                    headers={**self.headers, "Authorization": f"Bearer {bearer}"},
                    action="x.api.thread.search",
                    source_kind="x_api",
                )
                if not bool(getattr(thread_response, "is_redirect", False)) and int(
                    getattr(thread_response, "status_code", 200) or 200
                ) not in range(300, 400) and thread_response.is_success:
                    thread_payload = thread_response.json()
                    thread_context = [
                        str(tweet.get("text") or "")
                        for tweet in thread_payload.get("data", [])
                        if isinstance(tweet, dict)
                        and str(tweet.get("id")) != tweet_id
                        and tweet.get("text")
                    ]
            except Exception:
                thread_context = []
        return ingest.UrlFetchResult(
            requested_url=url,
            final_url=url,
            success=True,
            provider="x_api_v2",
            title=f"X投稿 by {author.get('name') or author.get('username') or 'unknown'}",
            body=text,
            author=str(author.get("name") or author.get("username") or ""),
            published_at=str(data.get("created_at") or ""),
            quoted_post="\n".join(
                str(item.get("text") or "")
                for item in includes.get("tweets", [])
                if isinstance(item, dict)
            ),
            thread_context=thread_context,
            external_links=[
                str(item.get("expanded_url"))
                for item in entities.get("urls", [])
                if isinstance(item, dict) and item.get("expanded_url")
            ],
            media_descriptions=[
                str(item.get("alt_text") or item.get("type") or "")
                for item in media
                if isinstance(item, dict)
            ],
            preview_images=[{"url": str(item["url"]), "kind": "x"} for item in media if isinstance(item, dict) and item.get("type") == "photo" and item.get("url")][:4],
        )

    @staticmethod
    def _x_payload_status(payload: Any) -> str:
        text = json.dumps(payload, ensure_ascii=False).casefold() if isinstance(payload, (dict, list)) else str(payload).casefold()
        if any(token in text for token in ("age-restricted", "age restricted", "sensitive content", "possibly_sensitive", "センシティブ", "年齢制限")):
            return "restricted"
        if any(token in text for token in ("protected", "private account", "非公開")):
            return "private"
        if any(token in text for token in ("login", "authorization", "authenticate", "認証")):
            return "auth_required"
        if any(token in text for token in ("not found", "deleted", "does not exist", "削除")):
            return "deleted"
        return "empty_body"

    @staticmethod
    def _x_html_status(value: str) -> str:
        text = str(value or "").casefold()
        if any(token in text for token in ("age-restricted", "age restricted", "sensitive content", "sensitive media", "センシティブ", "年齢制限")):
            return "restricted"
        if any(token in text for token in ("this account’s posts are protected", "these posts are protected", "非公開")):
            return "private"
        if any(token in text for token in ("log in to x", "sign in to x", "ログイン")):
            return "auth_required"
        if any(token in text for token in ("this post is unavailable", "doesn’t exist", "deleted", "削除")):
            return "deleted"
        return "empty_body"

    @classmethod
    def _most_specific_x_status(cls, statuses: list[str]) -> str:
        priority = (
            "private",
            "restricted",
            "auth_required",
            "access_denied",
            "rate_limited",
            "deleted",
            "network_error",
            "empty_body",
            "fetch_failed",
        )
        return next((status for status in priority if status in statuses), "fetch_failed")

    @staticmethod
    def _load_x_cookie_secret() -> tuple[dict[str, str], str]:
        resolution = load_global_x_cookie()
        if not resolution.configured:
            return {}, ""
        cookies = dict(resolution.cookies)
        return cookies, cookies.get("ct0", "")

    @classmethod
    def _x_authenticated_html_result(
        cls,
        url: str,
        value: str,
    ) -> UrlFetchResult | None:
        soup = BeautifulSoup(str(value or ""), "html.parser")
        description = ""
        for attr, key in (("property", "og:description"), ("name", "twitter:description")):
            node = soup.find("meta", attrs={attr: key})
            candidate = str(node.get("content") or "").strip() if node else ""
            if candidate:
                description = candidate
                break
        if not description or cls._x_html_status(description) != "empty_body":
            return None
        title_node = soup.find("meta", attrs={"property": "og:title"})
        title = str(title_node.get("content") or "").strip() if title_node else "X投稿"
        return ingest.UrlFetchResult(
            requested_url=url,
            final_url=url,
            success=True,
            provider="x_authenticated_html",
            title=title or "X投稿",
            body=description,
        )
