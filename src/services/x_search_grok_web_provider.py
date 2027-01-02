"""Grok Web search through the owner's dedicated Edge profile.

Use the account already signed in to AoiTalk’s dedicated browser.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from urllib.parse import urlsplit

from .x_search_types import XSearchResult, grok_search_prompt, x_post_sources

_SERVICE_ALERT = '[role="alert"], [data-sonner-toast], [data-testid="error-banner"]'


def _authorized() -> bool:
    return os.environ.get("AOITALK_GROK_WEB_AUTOMATION_AUTHORIZED", "").strip().lower() in {"1", "true", "yes", "on"}


def _search_sync(query: str, max_results: int, timeout_seconds: float, cancelled: threading.Event | None = None) -> XSearchResult:
    from .local_browser.local_bridge import bridge
    from .local_browser.login import LocalBrowserLogin

    cancelled = cancelled or threading.Event()
    lock = bridge().operation_lock
    if not lock.acquire(blocking=False):
        return XSearchResult(status="unavailable", detail="専用ブラウザは使用中です。")
    try:
        deadline = time.monotonic() + min(120.0, max(1.0, timeout_seconds))
        with LocalBrowserLogin().managed_context() as context:
            if cancelled.is_set():
                return XSearchResult(status="unavailable", detail="検索が中止されました。")
            page = context.new_page()
            try:
                page.goto("https://grok.com/", wait_until="domcontentloaded", timeout=max(1000, int((deadline-time.monotonic())*1000)))
                if not _is_grok_origin(page.url):
                    return XSearchResult(status="auth_required", detail="専用Edgeで https://grok.com/ にログインしてから再度検索してください。")
                body = page.locator("body").inner_text(timeout=5000)
                if _verification_required(body):
                    return _verification_result()
                if page.locator('a[href*="/sign-in"], a[href*="/login"]').count():
                    return XSearchResult(status="auth_required", detail="専用Edgeで https://grok.com/ にログインしてから再度検索してください。")
                if _limited(body):
                    return XSearchResult(status="rate_limited", detail="Grokの利用上限に達しました。")
                editor = page.locator('[data-query-bar-editor][role="textbox"]').first
                try:
                    editor.wait_for(state="visible", timeout=max(1000, min(12000, int((deadline-time.monotonic())*1000))))
                except Exception:
                    return XSearchResult(status="unavailable", detail="Grokの入力欄を確認できません。")
                body = page.locator("body").inner_text(timeout=5000)
                if _verification_required(body):
                    return _verification_result()
                if page.locator('a[href*="/sign-in"], a[href*="/login"]').count():
                    return XSearchResult(status="auth_required", detail="専用Edgeで https://grok.com/ にログインしてから再度検索してください。")
                if _limited(body):
                    return XSearchResult(status="rate_limited", detail="Grokの利用上限に達しました。")
                before = page.locator('[data-testid="assistant-message"]').count()
                if not _is_grok_origin(page.url) or cancelled.is_set():
                    return XSearchResult(status="unavailable", detail="検索画面を確認できません。")
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms <= 0:
                    return XSearchResult(status="timeout", detail="送信前の確認が制限時間を超えました。")
                editor.fill(grok_search_prompt(query, max_results), timeout=min(5000, remaining_ms))
                if not _is_grok_origin(page.url) or cancelled.is_set():
                    return XSearchResult(status="unavailable", detail="検索画面を確認できません。")
                notices = "\n".join(page.locator(_SERVICE_ALERT).all_inner_texts())
                if _verification_required(notices):
                    return _verification_result()
                if _limited(notices):
                    return XSearchResult(status="rate_limited", detail="Grokの利用上限に達しました。")
                if not _is_grok_origin(page.url) or cancelled.is_set():
                    return XSearchResult(status="unavailable", detail="検索画面を確認できません。")
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms <= 0:
                    return XSearchResult(status="timeout", detail="送信前の確認が制限時間を超えました。")
                editor.press("Enter", timeout=min(5000, remaining_ms))
                while time.monotonic() < deadline and not cancelled.is_set():
                    page.wait_for_timeout(500)
                    if not _is_grok_origin(page.url):
                        return XSearchResult(status="unavailable", detail="Grokの画面が切り替わりました。")
                    notices = "\n".join(page.locator(_SERVICE_ALERT).all_inner_texts())
                    if _verification_required(notices):
                        return _verification_result()
                    if _limited(notices):
                        return XSearchResult(status="rate_limited", detail="Grokの利用上限に達しました。")
                    messages = page.locator('[data-testid="assistant-message"]')
                    if messages.count() <= before or page.locator('[data-testid="stop-generating"], button[aria-label="生成を停止"], button[aria-label="Stop generating"]').count():
                        continue
                    message = messages.last
                    if not _response_complete(message):
                        continue
                    answer = message.inner_text()
                    urls = message.locator('[data-testid="x-posts-card"] a[href]').evaluate_all('(nodes) => nodes.map(n => n.href)')
                    sources = x_post_sources(urls, max_results)
                    if not sources:
                        return XSearchResult(status="uncited", summary=answer, detail="X投稿の出典を確認できませんでした。")
                    return XSearchResult(status="results", summary=answer, sources=sources)
                return XSearchResult(status="timeout", detail="Grokの回答待ちが時間切れになりました。")
            finally:
                page.close()
    except Exception as exc:
        logging.getLogger(__name__).warning("Grok Web browser operation failed (%s)", type(exc).__name__)
        return XSearchResult(status="unavailable", detail="専用ブラウザまたはGrokに接続できません。")
    finally:
        lock.release()


def _is_grok_origin(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return parsed.scheme == "https" and parsed.hostname == "grok.com" and parsed.port in (None, 443)
    except ValueError:
        return False


def _response_complete(message) -> bool:
    """The response toolbar appears when generation has finished."""
    return bool(message.locator('..').locator('button[aria-label="回答をコピー"], button[aria-label="Copy response"]').count())


def _verification_required(text: str) -> bool:
    return "verification failed. please refresh the page and try again." in text.casefold()


def _verification_result() -> XSearchResult:
    return XSearchResult(
        status="verification_required",
        detail="Grokのセキュリティ検証を完了できません。専用Edgeで確認してください。",
    )


def _limited(text: str) -> bool:
    lower = text.casefold()
    return any(marker in lower for marker in ("rate limit exceeded", "usage limit reached", "message limit reached", "利用上限に達", "使用制限に達"))


async def search_grok_web(query: str, *, max_results: int, timeout_seconds: float, config, user_id=None, mode=None) -> XSearchResult:
    if not _authorized():
        return XSearchResult(status="authorization_required", detail="Grok Webの自動アクセス許可が設定されていません。")
    from .local_browser.notify import configured_owner_user_id
    owner = configured_owner_user_id()
    if not owner or not isinstance(user_id, str) or owner.casefold() != user_id.strip().casefold():
        return XSearchResult(status="unavailable", detail="専用ブラウザの所有者を確認できません。")
    cancelled = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(_search_sync, query, max_results, timeout_seconds, cancelled))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancelled.set()
        await asyncio.shield(task)
        raise
