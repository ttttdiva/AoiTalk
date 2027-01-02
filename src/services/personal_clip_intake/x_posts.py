"""個人用ClipIngestの公開X投稿展開。投稿IDと公開CDNのメディアを取得する。"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from bs4 import BeautifulSoup

from ...utils.url_text import URL_STOP, URL_TRAILING, extract_urls
from ..outbound_privacy_service import PrivacyError
from ..web_acquisition.budgets import remaining
from ..web_acquisition.gateway import OutboundGateway
from ..web_acquisition.integration import (
    bind_public_acquisition_turn,
    build_acquisition_context,
    build_authorizer,
)
from ..web_acquisition.models import AcquisitionContext, AcquisitionError, FailureReason
from ..web_acquisition.policy import classify_failure, status_failure
from ..web_acquisition.service import WebAcquisitionService

MAX_POSTS = 3
REQUEST_SECONDS = 15.0
MEDIA_MAX_BYTES = 200 * 1024 * 1024
MEDIA_TIMEOUT_SECONDS = 300.0
_OEMBED_ENDPOINT = "https://publish.x.com/oembed"
logger = logging.getLogger(__name__)
_POST = re.compile(
    r"(?ai:(?<![a-z0-9_./])https?://(?:[a-z0-9-]+\.)*(?:x|twitter)\.com/"
    r"[a-z0-9_]+/status/([0-9]{1,20}))(?=$|[\s/?#)"
    rf"{re.escape(URL_STOP + URL_TRAILING)}])"
    rf"(?:[/?#][^\s！？){re.escape(URL_STOP)}]*)?",
)


def post_urls(text: str) -> dict[str, str]:
    urls: dict[str, str] = {}
    for match in _POST.finditer(text):
        urls.setdefault(match[1], match[0].rstrip(URL_TRAILING))
        if len(urls) == MAX_POSTS:
            break
    return urls


def remaining_source(text: str) -> str:
    return _POST.sub(" ", text).strip()


def _urls(values: Iterable[Any]) -> list[str]:
    return list(
        dict.fromkeys(
            url for url in values if isinstance(url, str) and url.startswith(("https://", "http://"))
        )
    )


def _video_pixels(url: str) -> int:
    size = re.search(r"/(\d+)x(\d+)/", urlsplit(url).path)
    return int(size[1]) * int(size[2]) if size else 0


def _media_candidates(item: dict) -> list[str]:
    """1件につき原画像、または高解像度・高ビットレート順のMP4候補を返す。"""
    variants = (item.get("video_info") or item).get("variants") or []
    videos = []
    for index, variant in enumerate([*variants, item]):
        url = variant.get("src") or variant.get("url") or ""
        if isinstance(url, str) and re.search(r"\.mp4(?:\?|$)", url, re.I):
            videos.append((_video_pixels(url), int(variant.get("bitrate") or 0), -index, url))
    if videos:
        videos.sort(reverse=True)
        return _urls(url for _, _, _, url in videos)
    if variants or item.get("type") in {"video", "gif", "animated_gif"} or item.get("video_info"):
        return []  # HLSしかない場合はサムネイルで代用しない。
    return _urls([item.get("media_url_https") or item.get("media_url") or item.get("url")])


def _structured(tweet: dict, *, quoted: bool = False, provider: str = "") -> dict:
    author = tweet.get("user") or tweet.get("author") or {}
    if author.get("protected"):
        raise PermissionError("protected post")
    note = tweet.get("note_tweet") or tweet.get("note_tweet_results") or {}
    note = note.get("note_tweet_results", note)
    note = note.get("result", note)
    article = tweet.get("article") or {}
    article = article.get("article_results", article)
    article = article.get("result", article)
    content = article.get("content") or article.get("content_state") or {}
    article_text = article.get("plain_text") or article.get("text")
    if not article_text:
        article_text = (
            content
            if isinstance(content, str)
            else "\n".join(block.get("text", "") for block in content.get("blocks", []))
        )
    body = note.get("text") or tweet.get("full_text") or tweet.get("text") or ""
    links = [
        link.get("expanded_url") or link.get("url")
        for entities in (tweet.get("entities"), note.get("entity_set"))
        for link in (entities or {}).get("urls", [])
    ]
    links.extend(
        facet.get("replacement") or facet.get("original")
        for facet in (tweet.get("raw_text") or {}).get("facets", [])
        if facet.get("type") == "url"
    )
    links.extend(extract_urls(body + "\n" + article_text))
    media = tweet.get("media") or {}
    items = (
        tweet.get("mediaDetails")
        or media.get("all")
        or (media.get("photos", []) + media.get("videos", []) + tweet.get("photos", []))
    )
    if (tweet.get("video") or {}).get("variants") and not any(item.get("video_info") for item in items):
        items = [*items, tweet["video"]]
    media_groups = [_media_candidates(item) for item in items]
    if not body.strip() and not article_text.strip() and not items:
        raise ValueError("empty body")
    has_full_note = bool(
        note.get("text")
        or tweet.get("full_text")
        or (provider == "fxtwitter" and body.strip() and not tweet.get("truncated"))
    )
    post: dict[str, Any] = {
        "name": author.get("name"),
        "username": author.get("screen_name") or author.get("username"),
        "created_at": tweet.get("created_at"),
        "text": body,
        "article_title": article.get("title"),
        "article": article_text,
        "links": _urls(links),
        "media": _urls(group[0] for group in media_groups if group),
        "media_unavailable": any(not group for group in media_groups),
        "complete": not (
            (article and not article_text)
            or (
                (tweet.get("truncated") or tweet.get("isNoteTweet") or tweet.get("is_note_tweet") or note)
                and not has_full_note
            )
            or (re.search(r"…\s*(?:https://t\.co/\w+)?\s*$", body) and not article_text and not note)
        ),
    }
    media_variants = [group for group in media_groups if len(group) > 1]
    if media_variants:
        post["media_variants"] = media_variants
    quote = tweet.get("quoted_tweet") or tweet.get("quote")
    if not quoted and (quote or tweet.get("is_quote_status") or tweet.get("quoted_status_id_str")):
        try:
            post["quote"] = _structured(quote or {}, quoted=True, provider=provider)
        except (AttributeError, KeyError, TypeError, ValueError, PermissionError):
            post["quote_unavailable"] = True
    return post


def _oembed(data: dict, post_id: str) -> dict:
    soup = BeautifulSoup(data["html"], "html.parser")
    paragraph = soup.select_one("blockquote p")
    if not paragraph or not paragraph.get_text(strip=True):
        raise ValueError("missing oEmbed text")
    for br in paragraph.find_all("br"):
        br.replace_with("\n")
    date = soup.select_one("blockquote > a[href*='/status/']")
    if date and not re.search(rf"/status/{post_id}(?:[/?#]|$)", str(date.get("href"))):
        raise ValueError("wrong post")
    return {
        "name": data.get("author_name"),
        "username": data.get("author_url", "").rstrip("/").split("/")[-1],
        "created_at": date.get_text() if date else "",
        "text": paragraph.get_text(),
        "links": _urls(a.get("href") for a in paragraph.find_all("a")),
        "media": [],
        "complete": False,
    }


def _render(post: dict) -> str:
    username = f"@{post['username']}" if post.get("username") else ""
    lines = [
        f"{post.get('name') or ''} {username} {post.get('created_at') or ''}".strip(),
        post["text"],
        post.get("article_title"),
        post.get("article"),
    ]
    lines.extend(f"リンク: {url}" for url in post["links"])
    lines.extend(f"メディア: {url}" for url in post["media"])
    if post.get("quote"):
        lines.append("引用投稿:\n" + _render(post["quote"]))
    return "\n".join(line for line in lines if line)


def expanded_source(source: str, posts: list[dict]) -> str:
    blocks = [f"X投稿:\n{_render(post)}\n元URL: {post['url']}" for post in posts if post.get("provider")]
    return "\n\n".join([source, *blocks])


async def _response(
    service: WebAcquisitionService,
    context: AcquisitionContext,
    endpoint: str,
    *,
    method: str = "GET",
):
    async def approve(target: str) -> None:
        # 同一ホストでも別のパスやクエリへの転送は受け付けない。
        if target != endpoint:
            raise PermissionError("redirect denied")
        await service.authorize_target(context, endpoint, target)

    await approve(endpoint)
    if method == "GET":
        response = await service.gateway.request(endpoint, hop_authorize=approve, send_authorize=approve)
    else:
        response = await service.gateway.request(
            endpoint, method=method, hop_authorize=approve, send_authorize=approve
        )
    await approve(str(response.url))
    failure = status_failure(response.status_code)
    if failure:
        raise AcquisitionError(failure)
    if not response.is_success:
        raise PermissionError("redirect denied")
    return response


async def _request(service: WebAcquisitionService, context: AcquisitionContext, endpoint: str) -> dict:
    response = await _response(service, context, endpoint)
    try:
        return response.json()
    except (ValueError, RecursionError) as exc:
        raise AcquisitionError(FailureReason.PARSE_ERROR) from exc


def _body_quality(post: dict) -> tuple[bool, int, int]:
    return bool(post["complete"]), len(post["text"]), len(post.get("article") or "")


def _merge_content(primary: dict, other: dict, other_provider: str) -> dict:
    """本文の完全性と独立して記事・リンク・メディアを保持する。"""
    merged = primary.copy()
    if len(other.get("article") or "") > len(primary.get("article") or ""):
        merged["article"] = other["article"]
        merged["article_provider"] = other.get("article_provider") or other_provider
        if other.get("article_title"):
            merged["article_title"] = other["article_title"]
    for key in ("article_title", "name", "username", "created_at"):
        if not merged.get(key) and other.get(key):
            merged[key] = other[key]
    merged["media_unavailable"] = bool(primary.get("media_unavailable") or other.get("media_unavailable"))
    for key in ("links", "media"):
        merged[key] = list(dict.fromkeys([*primary[key], *other[key]]))
    variants = [*(primary.get("media_variants") or []), *(other.get("media_variants") or [])]
    if variants:
        seen_groups: list[list[str]] = []
        for group in variants:
            cleaned = _urls(group)
            if cleaned and cleaned not in seen_groups:
                seen_groups.append(cleaned)
        if seen_groups:
            merged["media_variants"] = seen_groups
    return merged


def _post_status(post: dict) -> str:
    if not post["complete"] or post.get("quote_unavailable"):
        return "partial"
    return "success" if post.get("quote", {}).get("complete", True) else "partial"


def _combine_results(previous: dict, current: dict) -> dict:
    """同じ投稿の本文と引用を別々に選び、経路切替や再試行で引用を失わない。"""
    if previous.get("status") != "partial":
        return current
    if current["status"] == "failed":
        return previous
    primary, other = current, previous
    if _body_quality(previous) >= _body_quality(current):
        primary, other = previous, current
    combined = _merge_content(primary, other, other["provider"])
    quotes = [
        (post["quote"], post.get("quote_provider") or post["provider"])
        for post in (primary, other) if post.get("quote")
    ]
    if quotes:
        quotes.sort(key=lambda entry: _body_quality(entry[0]), reverse=True)
        quote, provider = quotes[0]
        if len(quotes) == 2:
            quote = _merge_content(quote, *quotes[1])
        combined["quote"] = quote
        combined["quote_provider"] = provider
        combined.pop("quote_unavailable", None)
    elif other.get("quote_unavailable"):
        combined["quote_unavailable"] = True
    combined["status"] = _post_status(combined)
    return combined


# 経路ごとに別ホストの公開APIなので、syndicationの403等でも次の経路を試す。
# 取得ポリシー自体の拒否（権限・SSRF・予算・期限）だけは打ち切る。
_STOP_REASONS = frozenset({
    FailureReason.POLICY_DENIED,
    FailureReason.AUTHORITY_REVOKED,
    FailureReason.SSRF_BLOCKED,
    FailureReason.BUDGET_EXCEEDED,
    FailureReason.DEADLINE_EXCEEDED,
    FailureReason.CANCELLED,
    FailureReason.UNSUPPORTED_PURPOSE,
})


async def _fetch(service: WebAcquisitionService, context: AcquisitionContext, post_id: str, url: str) -> dict:
    from ...feature_modules.sns.link_preview import _x_fxtwitter_url, _x_syndication_url

    query = urlencode({"url": f"https://x.com/i/status/{post_id}", "omit_script": "true"})
    endpoints = (
        ("syndication", _x_syndication_url(post_id)),
        ("fxtwitter", _x_fxtwitter_url(post_id)),
        ("oembed", f"{_OEMBED_ENDPOINT}?{query}"),
    )
    warnings: list[str] = []
    result: dict[str, Any] = {"url": url, "status": "failed", "provider": None, "warnings": warnings}
    for provider, endpoint in endpoints:
        try:
            seconds = remaining(context.deadline) or REQUEST_SECONDS
            async with asyncio.timeout(min(REQUEST_SECONDS, seconds)):
                data = await _request(service, context, endpoint)
        except Exception as exc:
            reason = classify_failure(exc)
            warnings.append(f"{provider}: {reason.value}")
            if isinstance(exc, PrivacyError) or reason in _STOP_REASONS:
                break
            continue
        try:
            if provider == "oembed":
                post = _oembed(data, post_id)
            else:
                if provider == "fxtwitter" and data.get("code") not in (None, 200):
                    raise ValueError("FxTwitter error")
                tweet = data["tweet"] if provider == "fxtwitter" else data
                if str(tweet.get("id_str") or tweet.get("id")) != post_id:
                    raise ValueError("wrong post")
                post = _structured(tweet, provider=provider)
            # 不正な文字列を台帳の暗号化・保存に持ち込まない。
            _render(post).encode("utf-8")
        except PermissionError:
            warnings.append(f"{provider}: protected")
            break
        except (KeyError, TypeError, ValueError, AttributeError):
            warnings.append(f"{provider}: invalid_payload")
            continue
        status = _post_status(post)
        if status == "partial":
            warnings.append(f"{provider}: incomplete")
        candidate = {
            **post,
            "url": url,
            "provider": provider,
            "warnings": warnings,
            "status": status,
        }
        result = _combine_results(result, candidate)
        if result["status"] == "success":
            break
    return result


async def expand(
    text: str,
    *,
    config: Any,
    user_id: Any,
    previous: Iterable[dict] = (),
    session_id: str | None = None,
    project_id: str | None = None,
) -> list[dict]:
    originals = post_urls(text)
    saved = {post["url"]: post for post in previous}
    urls = {key: url for key, url in originals.items() if saved.get(url, {}).get("status") != "success"}
    if not urls:
        return [saved[url] for url in originals.values()]
    try:
        with bind_public_acquisition_turn(user_id=user_id, session_id=session_id, project_id=project_id):
            service = WebAcquisitionService(
                config=config,
                authorize=build_authorizer(config),
                gateway=OutboundGateway(config=config, max_bytes=1024 * 1024),
            )
            context = build_acquisition_context(config=config, timeout_seconds=3 * REQUEST_SECONDS)
            results = await asyncio.gather(
                *(_fetch(service, context, post_id, url) for post_id, url in urls.items()),
                return_exceptions=True,
            )
    except Exception as exc:
        results = [exc] * len(urls)
    for url, result in zip(urls.values(), results, strict=True):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, BaseException):
            result = {
                "url": url,
                "status": "failed",
                "provider": None,
                "warnings": [classify_failure(result).value],
            }
        saved[url] = _combine_results(saved.get(url, {}), result)
    return [saved[url] for url in originals.values()]


def _with_quotes(posts: list[dict]) -> Iterable[dict]:
    for post in posts:
        yield post
        if post.get("quote"):
            yield post["quote"]


def has_media(posts: list[dict]) -> bool:
    return any(post.get("media") or post.get("media_unavailable") for post in _with_quotes(posts))


def _media_endpoints(posts: list[dict]) -> list[tuple[str, ...]]:
    endpoints: dict[str, tuple[str, ...]] = {}
    for post in _with_quotes(posts):
        if post.get("media_unavailable"):
            raise ValueError("missing original media")
        videos: dict[str, list[tuple[int, int, str]]] = {}
        thumbnails = False
        raw_urls: list[str] = []
        for group in post.get("media_variants") or []:
            if isinstance(group, list):
                raw_urls.extend(url for url in group if isinstance(url, str))
        raw_urls.extend(url for url in post.get("media", []) if isinstance(url, str))
        for order, url in enumerate(dict.fromkeys(raw_urls)):
            parts = urlsplit(url)
            if parts.scheme not in {"http", "https"} or parts.netloc not in {"pbs.twimg.com", "video.twimg.com"}:
                raise ValueError("unexpected CDN")
            parts = parts._replace(scheme="https", fragment="")
            if parts.netloc == "video.twimg.com":
                # 旧台帳はHLS・複数解像度のMP4・サムネイルを同じリストに格納する。
                key = re.split(r"/(?:vid|pl)/", parts.path, maxsplit=1)[0]
                videos.setdefault(key, [])
                if parts.path.lower().endswith(".mp4"):
                    normalized = parts.geturl()
                    videos[key].append((_video_pixels(normalized), order, normalized))
                    endpoints.setdefault(key, ())
            elif parts.path.startswith(("/ext_tw_video_thumb/", "/amplify_video_thumb/", "/tweet_video_thumb/")):
                thumbnails = True
            else:
                query = dict(parse_qsl(parts.query))
                path = parts.path.split(":", 1)[0]
                suffix = re.search(r"\.(jpg|jpeg|png|webp|gif)$", path, re.I)
                if suffix:
                    query["format"] = suffix[1].lower()
                    path = path[:suffix.start()]
                query["name"] = "orig"
                endpoints[path] = (parts._replace(path=path, query=urlencode(query)).geturl(),)
        if (thumbnails and not videos) or any(not candidates for candidates in videos.values()):
            raise ValueError("missing MP4")
        for key, candidates in videos.items():
            candidates.sort(key=lambda item: (-item[0], item[1]))
            endpoints[key] = tuple(dict.fromkeys(url for _, _, url in candidates))
    return list(endpoints.values())


class _MediaTooLargeError(ValueError):
    """すべての候補解像度が取得上限を超過した。"""


def _media_limit_label(max_bytes: int | None = None) -> str:
    limit = MEDIA_MAX_BYTES if max_bytes is None else max_bytes
    if limit >= 1024 * 1024 and limit % (1024 * 1024) == 0:
        return f"{limit // (1024 * 1024)}MB"
    if limit >= 1024 * 1024:
        return f"{limit / (1024 * 1024):.1f}MB"
    return f"{limit}バイト"


async def _head_content_length(
    service: WebAcquisitionService, context: AcquisitionContext, endpoint: str
) -> int | None:
    async def approve(target: str) -> None:
        if target != endpoint:
            raise PermissionError("redirect denied")
        await service.authorize_target(context, endpoint, target)

    await approve(endpoint)
    response = await service.gateway.request(
        endpoint, method="HEAD", hop_authorize=approve, send_authorize=approve
    )
    await approve(str(response.url))
    if response.status_code in {405, 501}:
        return None
    failure = status_failure(response.status_code)
    if failure:
        raise AcquisitionError(failure)
    if not response.is_success:
        raise PermissionError("redirect denied")
    raw_length = response.headers.get("content-length")
    if raw_length in (None, ""):
        return None
    try:
        length = int(str(raw_length).strip())
    except ValueError:
        return None
    return length if length >= 0 else None


async def _download_video(
    service: WebAcquisitionService,
    context: AcquisitionContext,
    candidates: tuple[str, ...],
    *,
    max_bytes: int = MEDIA_MAX_BYTES,
    on_attempt: Any = None,
) -> Any:
    for endpoint in candidates:
        if on_attempt is not None:
            on_attempt(endpoint)
        head_length = await _head_content_length(service, context, endpoint)
        if head_length is not None and head_length > max_bytes:
            continue
        try:
            response = await _response(service, context, endpoint)
        except Exception as exc:
            if classify_failure(exc) == FailureReason.SIZE_CAP_EXCEEDED:
                continue
            raise
        if len(response.content) > max_bytes:
            continue
        return response
    raise _MediaTooLargeError("all video variants exceed media size cap")


def _verify_media(response: Any, video: bool) -> tuple[str, str]:
    mime = response.headers.get("content-type", "").split(";")[0].lower().strip()
    data = response.content
    if response.status_code != 200 or len(data) != int(response.headers.get("content-length", len(data))):
        raise ValueError("incomplete response")
    if video:
        from ..docs_album_video import looks_like_mp4

        if mime != "video/mp4" or not looks_like_mp4(data) or b"moov" not in data or b"mdat" not in data:
            raise ValueError("invalid MP4")
        return "mp4", mime

    from PIL import Image

    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "GIF")) as image:
        if mime != image.get_format_mimetype():
            raise ValueError("unexpected image type")
        image.verify()
    return ("jpg" if mime == "image/jpeg" else mime.removeprefix("image/")), mime


async def download_media(
    posts: list[dict],
    *,
    config: Any,
    user_id: Any,
    max_bytes: int | None = None,
) -> list[tuple[str, str, bytes]]:
    """全件を検証してから返し、部分取得での保存を防ぐ。"""
    from ..clip_ingest.models import ClipIngestNeedsReviewError

    limit = MEDIA_MAX_BYTES if max_bytes is None else max(1, min(MEDIA_MAX_BYTES, int(max_bytes)))
    current_path = ""

    def record_attempt(endpoint: str) -> None:
        nonlocal current_path
        current_path = urlsplit(endpoint).path

    try:
        endpoint_groups = _media_endpoints(posts)
        if len(endpoint_groups) > MAX_POSTS * 2 * 4:
            raise ValueError("too many media")
        with bind_public_acquisition_turn(user_id=user_id):
            service = WebAcquisitionService(
                config=config,
                authorize=build_authorizer(config),
                gateway=OutboundGateway(config=config, max_bytes=limit),
            )
            context = build_acquisition_context(config=config, timeout_seconds=MEDIA_TIMEOUT_SECONDS)
            result = []
            async with asyncio.timeout(MEDIA_TIMEOUT_SECONDS):
                for index, candidates in enumerate(endpoint_groups, 1):
                    video = urlsplit(candidates[0]).hostname == "video.twimg.com"
                    if video:
                        response = await _download_video(
                            service, context, candidates, max_bytes=limit, on_attempt=record_attempt
                        )
                    else:
                        record_attempt(candidates[0])
                        response = await _response(service, context, candidates[0])
                    ext, mime = await asyncio.to_thread(_verify_media, response, video)
                    result.append((f"x-{index}.{ext}", mime, response.content))
            return result
    except _MediaTooLargeError as exc:
        logger.warning("X投稿メディア取得失敗: path=%s error=%s", current_path, type(exc).__name__)
        raise ClipIngestNeedsReviewError(
            f"動画が大きすぎて保存できませんでした（上限{_media_limit_label(limit)}）。",
            review_reason="x_media_failed",
        ) from exc
    except Exception as exc:
        logger.warning("X投稿メディア取得失敗: path=%s error=%s", current_path, type(exc).__name__)
        raise ClipIngestNeedsReviewError(
            "X投稿の画像・動画をすべて取得・検証できませんでした。", review_reason="x_media_failed"
        ) from exc
