"""One ordinary Dola Web thread per Job Attempt in an owner-only Edge profile."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

from src.runtime_paths import HOME_ROOT
from src.jobs.types import FailureClass
from src.services.remote_agent_channel import RemoteAgentError

CHAT = "https://www.dola.com/chat/"
MODELS = ("dola-chat",)
_blocked_until: dict[str, tuple[float, bool]] = {}


def quota_reset_at(base):
    deadline, known = _blocked_until.get(base, (0, False))
    if known and deadline > time.monotonic():
        return (datetime.now(timezone.utc) + timedelta(seconds=deadline - time.monotonic())).isoformat()
    return None


def profile(owner):
    root = Path(os.environ.get("AOITALK_DATA_DIR") or HOME_ROOT / "data").resolve()
    path = root / "browser-profiles" / "dola" / str(UUID(str(owner)))
    if path.resolve() != path:
        raise ValueError("Invalid Dola profile")
    return path


def target(config):
    from src.jobs.team_composition import setting

    try:
        return "dola-web:" + str(UUID(str(setting(config, "dola.owner_user_id"))))
    except ValueError:
        return ""


def proof(owner, name):
    """A copied config or a new empty profile cannot inherit prior verification."""
    try:
        directory = profile(owner)
        receipt = directory / f".aoitalk-{name}"
        if (receipt.resolve() == receipt and (directory / "Local State").is_file()
                and receipt.is_file() and receipt.stat().st_size == 32):
            nonce = receipt.read_text(encoding="ascii")
            if re.fullmatch("[a-f0-9]{32}", nonce):
                return f"dola-web:{owner}:{name}:{nonce}"
    except (OSError, ValueError):
        pass
    return None


def ready(config, model=None, owner=None):
    from src.jobs.team_composition import setting

    key = target(config)
    verified = setting(config, "dola.verified_models", {})
    return bool(key and (owner is None or key == f"dola-web:{owner}")
                and setting(config, "dola.free_only") is True
                and setting(config, "dola.enabled") is True
                and isinstance(verified, dict)
                and time.monotonic() >= _blocked_until.get(key, (0, False))[0]
                and any((model is None or model == name) and verified.get(name)
                        and verified[name] == proof(key.split(":")[1], name)
                        for name in MODELS))


@asynccontextmanager
async def edge(directory, *, headless=False):
    from playwright.async_api import async_playwright, Error

    try:
        async with async_playwright() as pw:
            context = await pw.chromium.launch_persistent_context(
                directory, channel="msedge", headless=headless, accept_downloads=False, chromium_sandbox=True,
                service_workers="block" if headless else "allow",
                args=["--profile-directory=Default", "--disable-background-mode", "--disable-sync"])
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                page.set_default_timeout(15000)
                yield page
            finally:
                await context.close()
    except (Error, OSError, NotImplementedError):
        raise RemoteAgentError(FailureClass.UNAVAILABLE, "Dola Edge session unavailable") from None


async def dismiss_desktop_offer(page):
    """Close only the dedicated install promotion, never a consent or account dialog."""
    if urlsplit(page.url).netloc != "www.dola.com":
        return False
    offer = page.locator('[role=dialog]:visible').filter(
        has=page.get_by_role("button", name="Dolaを入手", exact=True))
    close = offer.get_by_role("button", name="关闭", exact=True)
    if await close.count() != 1 or not await close.is_visible():
        return False
    await close.click(timeout=3000)
    await offer.wait_for(state="hidden", timeout=3000)
    return True


async def free_plan(page):
    """Read only the free plan description, never balance, upgrade or consent controls."""
    await page.get_by_test_id("sidebar_footer_setting_entry").click()
    await page.get_by_text(re.compile(r"^(サブスクリプション|Subscription)$", re.I)).first.click()
    for _ in range(30):
        for frame in page.frames[1:]:
            url = urlsplit(frame.url)
            if (url.scheme, url.netloc) != ("https", "www.dola.com"):
                continue
            tab = frame.get_by_role("tab", name=re.compile(r"^(無料|Free)$", re.I))
            if not await tab.is_visible():
                continue
            await tab.click()
            benefit = frame.get_by_text(re.compile(
                r"基本のチャットとウェブ検索が無制限|unlimited basic chat", re.I))
            await benefit.wait_for(timeout=5000)
            return (await tab.get_attribute("aria-selected") == "true"
                    and await frame.get_by_text(re.compile(r"^(無料のままにする|Stay (?:on )?Free)$", re.I)).is_visible())
        await asyncio.sleep(0.3)
    return False


def unavailable():
    return RemoteAgentError(FailureClass.UNAVAILABLE, "Dola free chat or requested mode unavailable")


class DolaChannel:
    connector_id = ""

    def __init__(self, key, config):
        self.key = key
        self.config = config
        self.thread = None
        self.pending = None
        self.status = None
        self.guard_reason = None

    def _response(self, response):
        url = urlsplit(response.url)
        if (self.pending and url.netloc == "www.dola.com" and response.request.method == "POST"
                and re.search(r"/(?:chat|completion|message)(?:/|$)", url.path)
                and response.status >= 400):
            self.status = response.status, response.headers.get("retry-after", "")

    @asynccontextmanager
    async def session(self, deadline):
        await self.check_ready()
        try:
            directory = profile(self.owner)
        except (ValueError, OSError):
            raise unavailable() from None
        async with edge(directory) as page:
            self.deadline = deadline
            page.on("response", self._response)
            try:
                await self.open_chat(page)
                yield
            finally:
                page.remove_listener("response", self._response)

    async def open_chat(self, page):
        """The basic Chat tab has no model picker. Work has a separate composer."""
        self.page = page
        # Keep the signed-in document across plan verification and the first Job.
        # Only a blank browser or a completed thread needs a new navigation.
        if urlsplit(page.url)[:3] != ("https", "www.dola.com", "/chat/"):
            if page.url != "about:blank":
                self._path()
            if len(page.context.pages) != 1:
                raise unavailable()
            await page.goto(CHAT, wait_until="domcontentloaded")
        await page.get_by_test_id("flow_chat_guidance_page").wait_for()
        await self._guard()
        if self._path() != "/chat/" or await page.get_by_test_id("message_content").count():
            raise unavailable()
        editor = page.get_by_test_id("chat_input_input").locator("[contenteditable=true]")
        await editor.wait_for()
        if (await editor.inner_text()).strip():
            raise unavailable()
        switch = page.get_by_test_id("conversation-mode-switch")
        chat = switch.get_by_role("button", name=re.compile(r"^(チャット|Chat)$"))
        action = page.get_by_test_id("chat_input_action_mode")
        await chat.wait_for()
        if (await action.inner_text()).strip() not in ("チャット", "Chat"):
            # Wait for the Work composer to finish hydrating before changing tabs.
            await page.get_by_test_id("chat_input_action_model").wait_for()
            await self._guard()
            await chat.click()
            await action.filter(has_text=re.compile(r"^(チャット|Chat)$")).wait_for(timeout=5000)
        await self._mode()

    def _path(self):
        url = urlsplit(self.page.url)
        if url.scheme != "https" or url.netloc != "www.dola.com" or not re.fullmatch(r"/chat/[\w-]*", url.path):
            raise unavailable()
        if self.thread and url.path != self.thread:
            raise unavailable()
        return url.path

    async def _guard(self):
        self._path()
        if len(self.page.context.pages) != 1:
            raise unavailable()
        login = self.page.get_by_test_id("to_login_button")
        avatar = self.page.get_by_test_id("chat_header_avatar_button")
        if await login.is_visible():
            # The anonymous header can outlive DOMContentLoaded by several seconds.
            # Wait without clicking, reloading or replaying a pending submission.
            until = min(time.monotonic() + 5, getattr(self, "deadline", float("inf")))
            while await login.is_visible():
                self._path()
                if len(self.page.context.pages) != 1:
                    raise unavailable()
                if time.monotonic() >= until:
                    if await avatar.is_visible():
                        self.guard_reason = "mixed_header"
                        raise unavailable()
                    self.guard_reason = "guest"
                    if self.pending:
                        raise RemoteAgentError(FailureClass.AUTHENTICATION,
                                               "Dola returned to guest after dispatch; delivery unknown")
                    raise RemoteAgentError(FailureClass.AUTHENTICATION, "Dola owner login required")
                await asyncio.sleep(0.2)
            self._path()
            if len(self.page.context.pages) != 1 or not await avatar.is_visible():
                raise unavailable()
        alerts = self.page.locator('[role=dialog]:visible, [role=alertdialog]:visible, [role=alert]:visible, [data-testid=toast]:visible')
        notice = " ".join(await alerts.all_inner_texts())
        if "Dolaを入手" in notice and await dismiss_desktop_offer(self.page):
            notice = " ".join(await alerts.all_inner_texts())
        status, retry = self.status or (0, "")
        if status in (402, 429) or re.search(r"制限に達|上限に達|limit reached|quota exceeded", notice, re.I):
            from src.jobs.routing import ACCOUNT_HOLD_BASE
            known = bool(re.fullmatch(r"[0-9]{1,9}", retry))
            seconds = int(retry) if known else ACCOUNT_HOLD_BASE.total_seconds()
            _blocked_until[self.key] = (time.monotonic() + seconds, known)
            raise RemoteAgentError(FailureClass.QUOTA_EXHAUSTED, "Dola shared free allowance exhausted")
        if status == 403:
            self.guard_reason = "http403"
            raise unavailable()
        if status == 401 or re.search(r"ログイン|年齢|18歳|sign in|log in|verify|captcha", notice, re.I):
            self.guard_reason = "http401" if status == 401 else "challenge"
            raise RemoteAgentError(FailureClass.AUTHENTICATION, "Dola owner confirmation required")
        if status or notice or await alerts.count():
            self.guard_reason = "http_error" if status else "notice"
            raise unavailable()

    async def _mode(self):
        await self._guard()
        box = self.page.get_by_test_id("chat_input")
        action = box.get_by_test_id("chat_input_action_mode")
        if (not await self.page.get_by_test_id("chat_header_avatar_button").is_visible()
                or not await action.is_visible()
                or (await action.inner_text()).strip() not in ("チャット", "Chat")
                or await box.locator('[data-testid*="model"]:visible, [data-testid*="paid"]:visible, '
                                     '[data-testid*="premium"]:visible, [aria-pressed=true]:visible').count()
                or await box.get_by_role("button", name=re.compile(
                    r"^(Fast|Pro|高速|プロ)$|有料|購入|課金|アップグレード|クレジット|upgrade|credits?|subscribe|[$¥￥]", re.I
                )).count()):
            raise unavailable()

    async def check_ready(self):
        if self.key != target(self.config) or not ready(self.config, self.model, self.owner):
            raise unavailable()

    async def send(self, prompt, *, attachments, use_connector):
        await self.check_ready()
        if attachments or use_connector or self.pending:
            raise unavailable()
        await self._mode()
        editor = self.page.get_by_test_id("chat_input_input").locator('[contenteditable=true]')
        if (not self.thread and self._path() != "/chat/") or (await editor.inner_text()).strip():
            raise unavailable()
        await editor.fill(prompt)
        if " ".join((await editor.inner_text()).split()) != " ".join(prompt.split()):
            raise unavailable()
        await self._mode()
        self.messages = self.page.get_by_test_id("message_content")
        self.before = await self.messages.count()
        if not self.thread and self.before:
            raise unavailable()
        self.pending = prompt
        await self.page.get_by_test_id("chat_input_send_button").click()

    async def receive(self, marker):
        if not self.pending:
            raise RemoteAgentError(FailureClass.INTERRUPTED, "No pending Dola response")
        while time.monotonic() < self.deadline:
            await self._guard()
            if await self.messages.count() == self.before + 2:
                question, answer = self.messages.nth(self.before), self.messages.nth(self.before + 1)
                # A completed assistant message owns a copy action. Never accept a stable partial stream.
                row = answer.locator('xpath=ancestor::*[@data-testid="receive_message" or @data-message-id][1]')
                # A code block may expose its own Copy button while streaming.
                actions = row.locator('xpath=.//*[not(ancestor-or-self::*[@data-testid="message_content"])]')
                copy = row.locator('[data-testid*="copy"]:visible').or_(
                    row.get_by_role("button", name=re.compile(r"^(Copy|コピー|复制)$", re.I)))
                if (await copy.and_(actions).count()
                        and not await self.page.locator('[data-testid*="stop"]:visible').count()):
                    await self._mode()
                    if " ".join((await question.inner_text()).split()) != " ".join(self.pending.split()):
                        raise unavailable()
                    path = self._path()
                    if path == "/chat/":
                        raise unavailable()
                    self.thread = path
                    text = (await answer.inner_text()).strip()
                    if not text or text == self.pending.strip():
                        raise unavailable()
                    self.pending = None
                    return self._parse(text)
            await asyncio.sleep(0.25)
        raise RemoteAgentError(FailureClass.TIMEOUT, "Dola response timed out")

    def _parse(self, text):
        if '"file_tool"' in text or '"tool_calls"' in text:
            raise RemoteAgentError(FailureClass.INVALID_OUTPUT, "Malformed Dola tool request")
        return text

    async def cancel(self, marker):
        await self.page.close()
