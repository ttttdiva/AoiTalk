"""Explicit xAI Responses and X API search providers."""
import os
import re
import time

import httpx

from .outbound_privacy_service import EgressDescriptor, OutboundPrivacyGateway, PrivacyError, get_privacy_policy_context
from .x_search_types import XSearchPost, XSearchResult, grok_search_prompt, x_post_sources
from ..tools.external_llm_permission import check_permission
from ..tools.external.x_search_mcp.api_client import (
    XAI_DEFAULT_API_BASE, XAI_DEFAULT_MODEL_NAME, build_x_search_tool,
    extract_text_from_response, normalize_xai_response_usage, persist_xai_usage_async,
    require_protected_x_payload,
)

def _citation_urls(payload):
    """Read only provider citation fields, never text or echoed tool arguments."""
    urls = []
    def citations(value):
        if isinstance(value, str):
            urls.append(value)
        elif isinstance(value, list):
            for child in value:
                citations(child)
        elif isinstance(value, dict):
            url = value.get("url")
            if isinstance(url, str):
                urls.append(url)
            nested = value.get("url_citation")
            if isinstance(nested, dict):
                citations(nested)
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in ("annotations", "citations"):
                    citations(child)
                elif key in ("output", "content"):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(payload)
    return urls


def _gateway(config, user_id):
    context = get_privacy_policy_context()
    return OutboundPrivacyGateway(config, user_id=str(user_id or ""),
                                  session_context=context.session_context,
                                  project_metadata=context.project_metadata)


def _error(status):
    if status in (401, 403):
        return XSearchResult(status="auth_required", detail="API認証または利用権限を確認してください。")
    if status == 429:
        return XSearchResult(status="rate_limited", detail="API利用上限に達しました。")
    return XSearchResult(status="unavailable", detail="検索APIがエラーを返しました。")


async def _request(*, config, user_id, provider, url, payload, headers, timeout, method):
    gateway = _gateway(config, user_id)
    descriptor = EgressDescriptor(action=provider + "_x_search", transport="httpx." + method,
                                  destination=url, provider=provider, tool="x_search")
    async def send(protected):
        if not isinstance(protected, dict):
            raise ValueError("invalid protected payload")
        if method == "post":
            protected = require_protected_x_payload(protected)
        elif not isinstance(protected.get("query"), str) or not protected["query"].strip():
            raise ValueError("missing protected query")
        # Create a client only after the privacy gateway has approved the send.
        async with httpx.AsyncClient(follow_redirects=False, timeout=timeout) as client:
            if method == "post":
                return await client.post(url, json=protected, headers=headers)
            return await client.get(url, params=protected, headers=headers)
    response = await gateway.execute(payload, provider=provider, descriptor=descriptor,
                                     sender=send, base_url=url, source_kind=provider + "_x_search")
    return response, gateway


async def search_grok_api(query, *, max_results, timeout_seconds, config, user_id=None, mode=None):
    key = os.getenv("XAI_API_KEY") or os.getenv("GROK_API_KEY")
    if not key:
        return XSearchResult(status="auth_required", detail="XAI_API_KEYが設定されていません。")
    model = os.getenv("XAI_GROK_MODEL", XAI_DEFAULT_MODEL_NAME)
    url = os.getenv("XAI_API_BASE", XAI_DEFAULT_API_BASE).rstrip("/") + "/responses"
    payload = {"model": model, "input": [{"role": "user", "content": grok_search_prompt(query, max_results)}],
               "tools": [build_x_search_tool()]}
    try:
        approved = await check_permission(
            tool_name="grok_x_search", tool_args={"query": query.strip(), "max_results": max_results},
            description=f"X (Twitter) 検索: 「{query.strip()}」",
        )
        if not approved:
            return XSearchResult(status="privacy_blocked", detail="X検索がキャンセルされました。")
        started_at = time.monotonic()
        response, gateway = await _request(config=config, user_id=user_id, provider="grok", url=url,
            payload=payload, headers={"Authorization": "Bearer " + key}, timeout=timeout_seconds, method="post")
        if response.status_code >= 300:
            return _error(response.status_code)
        data = response.json()
        if not isinstance(data, dict) or data.get("error") or data.get("errors"):
            return XSearchResult(status="unavailable", detail="検索APIがエラーを返しました。")
        usage = normalize_xai_response_usage(data)
        if usage:
            try:
                await persist_xai_usage_async(usage, requested_model=model,
                    latency_ms=max(0, int((time.monotonic() - started_at) * 1000)))
            except Exception:
                pass  # Usage persistence must not hide a successful result.
        summary = str(gateway.restore_aliases(extract_text_from_response(data)))
        sources = x_post_sources(_citation_urls(data), max_results)
        return XSearchResult(status="results" if sources else "uncited", summary=summary, sources=sources)
    except httpx.TimeoutException:
        return XSearchResult(status="timeout", detail="検索がタイムアウトしました。")
    except httpx.RequestError:
        return XSearchResult(status="unavailable", detail="検索APIに接続できませんでした。")
    except (ValueError, TypeError, KeyError):
        return XSearchResult(status="unavailable", detail="検索APIの応答を解析できませんでした。")
    except PrivacyError:
        return XSearchResult(status="privacy_blocked", detail="プライバシー設定により検索を停止しました。")
    except Exception:
        return XSearchResult(status="unavailable", detail="検索APIを利用できませんでした。")


async def search_x_api(query, *, max_results, timeout_seconds, config, user_id=None, mode=None):
    key = os.getenv("X_BEARER_TOKEN") or os.getenv("TWITTER_BEARER_TOKEN")
    if not key:
        return XSearchResult(status="auth_required", detail="X_BEARER_TOKENが設定されていません。")
    if mode not in (None, "recent", "all"):
        return XSearchResult(status="unavailable", detail="検索範囲が不正です。")
    url = "https://api.x.com/2/tweets/search/" + (mode or "recent")
    payload = {"query": query, "max_results": max(10, min(int(max_results), 100)),
               "tweet.fields": "created_at,author_id", "expansions": "author_id",
               "user.fields": "name,username"}
    try:
        response, gateway = await _request(config=config, user_id=user_id, provider="x", url=url,
            payload=payload, headers={"Authorization": "Bearer " + key}, timeout=timeout_seconds, method="get")
        if response.status_code >= 300:
            return _error(response.status_code)
        data = response.json()
        if data.get("errors") and not data.get("data"):
            return XSearchResult(status="unavailable", detail="X APIが検索エラーを返しました。")
        users = {str(user.get("id")): user for user in data.get("includes", {}).get("users", [])}
        posts = []
        for item in data.get("data", [])[:max_results]:
            ident = str(item.get("id") or "")
            if not ident.isdigit():
                continue
            author = users.get(str(item.get("author_id")), {})
            handle = str(author.get("username") or "")
            path = handle if re.fullmatch(r"[A-Za-z0-9_]+", handle) else "i/web"
            posts.append(XSearchPost(url=f"https://x.com/{path}/status/{ident}",
                text=str(item.get("text") or ""),
                author_name=str(author.get("name") or ""), author_handle=handle,
                published_at=str(item.get("created_at") or "")))
        return XSearchResult(status="results" if posts else "no_results", sources=posts)
    except httpx.TimeoutException:
        return XSearchResult(status="timeout", detail="検索がタイムアウトしました。")
    except httpx.RequestError:
        return XSearchResult(status="unavailable", detail="検索APIに接続できませんでした。")
    except (ValueError, TypeError, KeyError):
        return XSearchResult(status="unavailable", detail="検索APIの応答を解析できませんでした。")
    except PrivacyError:
        return XSearchResult(status="privacy_blocked", detail="プライバシー設定により検索を停止しました。")
    except Exception:
        return XSearchResult(status="unavailable", detail="検索APIを利用できませんでした。")
