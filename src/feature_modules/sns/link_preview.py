"""X の投稿のリンクプレビュー。"""
from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import urlencode, urlsplit

from starlette.responses import JSONResponse

from ...api.routes.ogp_routes import (
    OGPFetchError,
    _redact_url_for_log,
    _sanitize_metadata_url,
    logger,
)
from ...services.outbound_privacy_service import ExternalProviderBlocked, PrivacyError

_BASE36_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _base36_integer(value: int) -> str:
    if value == 0:
        return "0"

    digits: list[str] = []
    while value:
        value, digit = divmod(value, 36)
        digits.append(_BASE36_DIGITS[digit])
    return "".join(reversed(digits))


def _increment_base36(value: str) -> str:
    digits = list(value)
    for index in range(len(digits) - 1, -1, -1):
        digit = _BASE36_DIGITS.index(digits[index])
        if digit < 35:
            digits[index] = _BASE36_DIGITS[digit + 1]
            return "".join(digits)
        digits[index] = "0"
    return "1" + "".join(digits)


def _x_syndication_token(post_id: str) -> str:
    """Match react-tweet's JS Number/id token for public X syndication."""

    if not post_id or not post_id.isascii() or not post_id.isdigit():
        raise ValueError("X post id must contain only ASCII digits")

    # Preserve the exact JS evaluation order and binary64 rounding.
    value = (float(post_id) / 1e15) * math.pi
    if not math.isfinite(value):
        raise ValueError("X post id is outside the supported numeric range")

    integer = math.floor(value)
    fraction = value - integer
    whole = _base36_integer(integer)
    fractional: list[str] = []

    # V8 DoubleToRadixCString stops when the remaining base-36 tail is within
    # half an ULP of the original double, rounding the last digit when needed.
    delta = 0.5 * (math.nextafter(value, math.inf) - value)
    for _ in range(64):
        if fraction == 0:
            break
        fraction *= 36
        delta *= 36
        digit = int(fraction)
        fraction -= digit
        fractional.append(_BASE36_DIGITS[digit])

        if fraction > 0.5:
            if fraction + delta >= 1:
                index = len(fractional) - 1
                while index >= 0 and fractional[index] == "z":
                    fractional[index] = "0"
                    index -= 1
                if index >= 0:
                    fractional[index] = _BASE36_DIGITS[
                        _BASE36_DIGITS.index(fractional[index]) + 1
                    ]
                else:
                    whole = _increment_base36(whole)
                break
        elif fraction <= delta:
            break
    else:
        raise ValueError("X syndication token did not converge")

    token = whole
    if fractional:
        token += "." + "".join(fractional).rstrip("0")
        token = token.rstrip(".")
    return token.replace("0", "").replace(".", "")


def _x_syndication_url(post_id: str) -> str:
    return "https://cdn.syndication.twimg.com/tweet-result?" + urlencode(
        {"id": post_id, "lang": "ja", "token": _x_syndication_token(post_id)}
    )


def _x_fxtwitter_url(post_id: str) -> str:
    """Third-party mirror used only when X syndication is unavailable."""

    if not post_id or not post_id.isascii() or not post_id.isdigit():
        raise ValueError("X post id must contain only ASCII digits")
    return f"https://api.fxtwitter.com/i/status/{post_id}"


def _x_fxtwitter_tweet(payload: Any, post_id: str) -> dict[str, Any] | None:
    """Return the FxTwitter tweet only on an exact public post ID match."""

    if not isinstance(payload, dict) or payload.get("code") not in (None, 200):
        return None
    tweet = payload.get("tweet") if isinstance(payload.get("tweet"), dict) else {}
    if str(tweet.get("id") or "") != post_id:
        return None
    author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
    if author.get("protected"):
        return None
    return tweet


def _x_fxtwitter_image(tweet: dict[str, Any], base_url: str) -> str | None:
    media = tweet.get("media") if isinstance(tweet.get("media"), dict) else {}
    items = media.get("all") if isinstance(media.get("all"), list) else []
    if not items:
        items = [
            item
            for key in ("photos", "videos")
            for item in (media.get(key) if isinstance(media.get(key), list) else [])
        ]
    for kind, field in (("photo", "url"), ("video", "thumbnail_url"), ("gif", "thumbnail_url")):
        for item in items:
            if isinstance(item, dict) and item.get("type") == kind:
                image = _sanitize_metadata_url(item.get(field), base_url)
                if image:
                    return image
    return None


def is_x_status_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").casefold().rstrip(".")
    if host not in {
        "x.com",
        "www.x.com",
        "twitter.com",
        "www.twitter.com",
        "mobile.twitter.com",
    }:
        return False
    return re.match(r"^/[^/]+/status(?:es)?/\d+(?:/|$)", parsed.path) is not None


async def preview(url: str, safe_fetch):
    """X の投稿 URL ならプレビューの応答を返す。扱わない URL と読めない投稿は ``None``。"""
    if not is_x_status_url(url):
        return None
    from bs4 import BeautifulSoup

    async def fetch_x_photo(post_id: str):
        # Optional enrichment: any failure leaves the text card as-is.
        try:
            enrich_resp = await safe_fetch(_x_syndication_url(post_id))
            enrich_resp.raise_for_status()
            enrich = enrich_resp.json()
            if str(enrich.get("id_str") or enrich.get("id") or "") == post_id:
                items = enrich.get("mediaDetails")
                items = items if isinstance(items, list) else []
                photo_url = next(
                    (
                        item.get("media_url_https")
                        for item in items
                        if isinstance(item, dict) and item.get("type") == "photo"
                    ),
                    None,
                )
                photo = _sanitize_metadata_url(photo_url, url)
                if photo:
                    return photo
        except (ExternalProviderBlocked, PrivacyError):
            logger.warning("X photo enrichment blocked by privacy policy")
            return None
        except Exception as exc:
            logger.warning("X photo enrichment skipped (%s)", type(exc).__name__)
        # Syndication is unavailable (e.g. HTTP 403): try the
        # FxTwitter mirror for the same exact post ID.
        try:
            fx_resp = await safe_fetch(
                _x_fxtwitter_url(post_id),
                action="x.fxtwitter.get",
                source_kind="x_fxtwitter",
            )
            fx_resp.raise_for_status()
            tweet = _x_fxtwitter_tweet(fx_resp.json(), post_id)
            if tweet is not None:
                return _x_fxtwitter_image(tweet, url)
        except (ExternalProviderBlocked, PrivacyError):
            logger.warning("X photo enrichment blocked by privacy policy")
        except Exception as exc:
            logger.warning("X photo enrichment skipped (%s)", type(exc).__name__)
        return None

    try:
        # Canonical URL strips tracking parameters and uses the
        # hostname understood by the public oEmbed endpoint.
        parsed_x = urlsplit(url)
        post_path = re.match(r"^/([^/]+)/status(?:es)?/(\d+)", parsed_x.path)
        canonical_x = f"https://twitter.com/{post_path[1]}/status/{post_path[2]}"
        oembed_url = "https://publish.twitter.com/oembed?" + urlencode(
            {"url": canonical_x, "omit_script": "true", "dnt": "true", "hide_thread": "true"}
        )
        oembed_resp = await safe_fetch(oembed_url)
        oembed_resp.raise_for_status()
        oembed = oembed_resp.json()
        embed_html = oembed.get("html")
        if embed_html:
            embed_soup = BeautifulSoup(str(embed_html), "html.parser")
            for unsafe in embed_soup.find_all(["script", "style", "iframe", "object"]):
                unsafe.decompose()
            paragraph = embed_soup.find("p")
            description = paragraph.get_text(" ", strip=True) if paragraph else ""
            if not description:
                raise OGPFetchError("X post body unavailable")
            author = oembed.get("author_name")
            title = f"{author} on X" if author else "X post"
            x_image = await fetch_x_photo(post_path[2])
            return JSONResponse(
                {
                    "success": True,
                    "title": title,
                    "description": description[:12000],
                    "image": x_image,
                    "url": url,
                    "favicon": "https://abs.twimg.com/favicons/twitter.3.ico",
                    "embed_type": "x-post",
                    # Consumers render data, never remote scripts.
                    "embed_html": str(embed_soup),
                    "provider_name": oembed.get("provider_name")
                    or "Twitter",
                }
            )
    except (ExternalProviderBlocked, PrivacyError):
        raise
    except Exception as exc:
        logger.warning(
            "X oEmbed fetch failed for %s (%s)",
            _redact_url_for_log(url),
            type(exc).__name__,
        )

    # Public structured fallback, with exact ID matching. No login
    # cookies or operator credentials are used by link previews.
    try:
        tweet_id = re.match(r"^/[^/]+/status(?:es)?/(\d+)", urlsplit(url).path)[1]
        syndication_resp = await safe_fetch(_x_syndication_url(tweet_id))
        syndication_resp.raise_for_status()
        post = syndication_resp.json()
        body = post.get("text")
        if str(post.get("id_str") or post.get("id") or "") == tweet_id and isinstance(body, str) and body.strip():
            author = post.get("user") if isinstance(post.get("user"), dict) else {}
            media = post.get("mediaDetails") if isinstance(post.get("mediaDetails"), list) else []
            photo = next((item.get("media_url_https") for item in media if isinstance(item, dict) and item.get("type") == "photo"), None)
            return JSONResponse({"success": True, "title": f"{author.get('name') or author.get('screen_name') or 'X'} on X", "description": body[:12000], "image": _sanitize_metadata_url(photo, url), "url": url, "embed_type": "x-post", "provider_name": "X"}, headers={"Cache-Control": "private, max-age=300"})
    except (ExternalProviderBlocked, PrivacyError):
        raise
    except Exception as exc:
        logger.warning("X public preview unavailable (%s)", type(exc).__name__)

    try:
        tweet_id = re.match(r"^/[^/]+/status(?:es)?/(\d+)", urlsplit(url).path)[1]
        fx_resp = await safe_fetch(
            _x_fxtwitter_url(tweet_id),
            action="x.fxtwitter.get",
            source_kind="x_fxtwitter",
        )
        fx_resp.raise_for_status()
        tweet = _x_fxtwitter_tweet(fx_resp.json(), tweet_id)
        body = tweet.get("text") if tweet is not None else None
        if tweet is not None and isinstance(body, str) and body.strip():
            author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
            return JSONResponse({"success": True, "title": f"{author.get('name') or author.get('screen_name') or 'X'} on X", "description": body[:12000], "image": _x_fxtwitter_image(tweet, url), "url": url, "embed_type": "x-post", "provider_name": "FxTwitter"}, headers={"Cache-Control": "private, max-age=300"})
    except (ExternalProviderBlocked, PrivacyError):
        raise
    except Exception as exc:
        logger.warning("X public preview unavailable (%s)", type(exc).__name__)

    return None
