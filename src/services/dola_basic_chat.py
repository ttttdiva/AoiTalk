"""Explicit, single-turn Dola Basic Chat. Not a Job executor or Desk decision model."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import sys
import time

from src.jobs.team_composition import harness_paused, setting
from src.jobs.types import FailureClass
from src.services.dola_transport import (
    DolaChannel, edge, free_plan, profile, target, unavailable, _blocked_until,
)
from src.services.outbound_privacy_service import OutboundPrivacyGateway
from src.services.remote_agent_channel import RemoteAgentError

ROUTE_ID = "dola-basic-chat"
ENABLED_KEY = "dola.basic_chat_enabled"
REQUEST_PREFIX = "dola-basic:"
MAX_PROMPT = 2000
TIMEOUT_SECONDS = 75
_active: set[str] = set()


def owner_matches(config, owner: str) -> bool:
    return bool(owner) and setting(config, "agent_jobs.native_windows_owner_user_id") == owner


def saved_enabled(config, owner: str) -> bool | None:
    value = setting(config, ENABLED_KEY) if owner_matches(config, owner) else None
    return value if isinstance(value, bool) else None


def available(config, owner: str) -> bool:
    """No launch/HTTP. A candidate still needs a fresh live Free plan check."""
    from src.aoidots.control_plane import settings as control_settings
    policy = control_settings(config)
    if policy.mode == "local" and "desk" in policy.roles and not policy.cloud_fallback:
        return False
    key = target(config)
    return (sys.platform == "win32" and bool(key) and key == f"dola-web:{owner}"
            and saved_enabled(config, owner) is True
            and setting(config, "dola.free_only") is True
            and time.monotonic() >= _blocked_until.get(key, (0, False))[0])


class BasicChannel(DolaChannel):
    sent_once = False

    def __init__(self, key, config, owner):
        super().__init__(key, config)
        self.owner = owner

    async def check_ready(self):
        if self.key != target(self.config) or not available(self.config, self.owner):
            raise unavailable()

    @asynccontextmanager
    async def session(self, deadline):
        await self.check_ready()
        try:
            directory = profile(self.owner)
            if not (directory / "Local State").is_file():
                raise unavailable()
        except (ValueError, OSError):
            raise unavailable() from None
        async with edge(directory, headless=True) as page:
            self.deadline = deadline
            page.on("response", self._response)
            try:
                await self.open_chat(page)
                if not await free_plan(page):
                    raise unavailable()
                await page.keyboard.press("Escape")
                await page.locator('[role=dialog]:visible').first.wait_for(state="hidden", timeout=5000)
                await self._mode()
                yield
            finally:
                page.remove_listener("response", self._response)

    async def send(self, prompt, *, attachments=None, use_connector=False):
        if self.sent_once or attachments is not None or use_connector:
            raise RemoteAgentError(FailureClass.TOOL_DENIED, "Dola Basic Chat permits a single text message")
        self.sent_once = True
        await super().send(prompt, attachments=None, use_connector=False)

    def _parse(self, text):
        if '"file_tool"' in text or '"tool_calls"' in text:
            raise RemoteAgentError(FailureClass.TOOL_DENIED, "Dola Basic Chat cannot request local tools")
        return text


async def reply(config, *, owner: str, session_id: str, text: str) -> str:
    """Consent selects this one route; never fall back, reuse history, or interpret its output as instructions."""
    if type(text) is not str or not text.strip() or len(text) > MAX_PROMPT or not available(config, owner):
        raise unavailable()
    key = target(config)
    if key in _active:
        raise RemoteAgentError(FailureClass.RATE_LIMITED, "Dola Basic Chat already in use")
    _active.add(key)
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            gateway = OutboundPrivacyGateway(config, user_id=owner, session_id=session_id)
            protected = await gateway.protect({"prompt": text}, provider="dola", source_kind="aoidots_dola_basic_chat")
            payload = protected.payload
            if (not isinstance(payload, dict) or set(payload) != {"prompt"} or
                    type(payload["prompt"]) is not str or not payload["prompt"].strip() or
                    len(payload["prompt"]) > MAX_PROMPT):
                raise unavailable()
            channel = BasicChannel(key, config, owner)
            async with channel.session(time.monotonic() + TIMEOUT_SECONDS):
                await channel.send(
                    "Answer briefly in plain text. Do not use tools or perform actions.\n\n" + payload["prompt"])
                return await channel.receive("basic-chat")
    finally:
        _active.discard(key)
