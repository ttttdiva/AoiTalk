"""Request-scoped X cookie search, enabled only for authorized operators."""
from __future__ import annotations

import asyncio
import os
import re
import uuid
from contextlib import aclosing
from datetime import datetime

from .x_cookie_service import resolve_x_cookie
from .x_search_types import XSearchPost, XSearchResult


async def _resolve(user_id):
    if user_id is None:
        return await resolve_x_cookie(None, None)
    from ..memory.database import get_db_session
    async with await get_db_session() as session:
        return await resolve_x_cookie(session, uuid.UUID(str(user_id)))


async def _search(cookies, query, limit, mode, validate):
    # The pool is intentionally in-memory and has only this request's account.
    # Subclassing the pinned version keeps its API while avoiding accounts.db.
    from twscrape import API
    from twscrape.account import Account
    from twscrape.accounts_pool import AccountsPool
    from twscrape.queue_client import AbortReqError, XClIdGenStore

    class CredentialAbort(AbortReqError, _CredentialChanged):
        pass

    async def check_credential():
        try:
            valid = await validate()
        except Exception:
            valid = False
        if not valid:
            # AbortReqError is explicitly propagated by the pinned QueueClient.
            raise CredentialAbort()

    class RequestPool(AccountsPool):
        def __init__(self):
            self.state = "available"
            pool = self

            class RequestAccount(Account):
                def make_client(self, proxy=None):
                    client = super().make_client(proxy=proxy)
                    request = client.request

                    async def checked_request(*args, **kwargs):
                        await check_credential()
                        response = await request(*args, **kwargs)
                        if response.status_code == 429 or response.headers.get("x-rate-limit-remaining") == "0":
                            pool.limited = True
                        return response

                    client.request = checked_request
                    return client

            self.limited = False
            self.account = RequestAccount(
                username=uuid.uuid4().hex, password="_", email="_", email_password="_",
                user_agent="Mozilla/5.0", active=True, cookies=dict(cookies),
            )

        async def get_for_queue_or_wait(self, queue):
            if self.state != "available":
                raise _PoolStopped(self.state)
            await check_credential()
            return self.account

        async def unlock(self, username, queue, req_count):
            pass

        async def lock_until(self, username, queue, reset_at, req_count):
            self.state = "rate_limited" if self.limited else "unavailable"

        async def mark_inactive(self, username, msg):
            self.state = "auth_required"

    pool = RequestPool()
    api = API(pool)
    try:
        posts = []
        async with aclosing(api.search(query, limit=limit, kv={"product": mode})) as stream:
            async for tweet in stream:
                user = getattr(tweet, "user", None)
                handle = str(getattr(user, "username", "") or "")
                tweet_id = str(getattr(tweet, "id", "") or "")
                if not re.fullmatch(r"[0-9]+", tweet_id):
                    continue
                url_handle = handle if re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle) else "i/web"
                date = getattr(tweet, "date", None)
                posts.append(XSearchPost(
                    url=f"https://x.com/{url_handle}/status/{tweet_id}",
                    text=str(getattr(tweet, "rawContent", "") or ""),
                    author_name=str(getattr(user, "displayname", "") or ""),
                    author_handle=handle,
                    published_at=date.isoformat() if isinstance(date, datetime) else "",
                ))
        return XSearchResult(status="results" if posts else "no_results", sources=posts)
    finally:
        XClIdGenStore.items.pop(pool.account.username, None)


class _PoolStopped(Exception):
    pass


class _CredentialChanged(Exception):
    pass


async def search_x_cookie(query, *, max_results, timeout_seconds, config, user_id=None, mode=None):
    """Search with the current user's resolved cookie; never falls back to another provider."""
    if os.getenv("AOITALK_X_COOKIE_SEARCH_AUTHORIZED", "").lower() != "true":
        return XSearchResult(status="auth_required", detail="Xの書面許可を確認し、管理者がCookie検索を有効化してください。")
    if os.getenv("TWS_PROXY"):
        return XSearchResult(status="unavailable", detail="Cookie検索ではTWS_PROXYを使用できません。")
    if mode not in (None, "latest", "top"):
        return XSearchResult(status="unavailable", detail="検索順序が不正です。")
    try:
        async def run():
            resolution = await _resolve(user_id)
            if not resolution.configured:
                return XSearchResult(status="unavailable" if resolution.status == "unavailable" else "auth_required", detail="有効なX Cookieを確認してください。")
            async def validate():
                current = await _resolve(user_id)
                return current.configured and current == resolution
            result = await _search(resolution.cookies, query, max(1, min(int(max_results), 100)), "Top" if mode == "top" else "Latest", validate)
            if not await validate():
                return XSearchResult(status="auth_required", detail="検索中にX Cookieが変更または無効化されました。")
            return result
        return await asyncio.wait_for(run(), timeout=max(0.1, float(timeout_seconds)))
    except asyncio.TimeoutError:
        return XSearchResult(status="timeout", detail="Cookie検索がタイムアウトしました。")
    except _CredentialChanged:
        return XSearchResult(status="auth_required", detail="検索中にX Cookieが変更または無効化されました。")
    except _PoolStopped as exc:
        status = str(exc) if str(exc) in ("rate_limited", "auth_required") else "unavailable"
        return XSearchResult(status=status, detail="X Cookieの認証または利用制限を確認してください。")
    except Exception:
        return XSearchResult(status="unavailable", detail="Cookie検索を実行できませんでした。")
