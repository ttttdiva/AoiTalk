"""Claude Duet via the owner's pinned Edge extension and rendered Web UI."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
import re
import time

from filelock import FileLock, Timeout

from pc_bridge.edge import EdgeBrowserBridge, EdgeBridgeError
from src.jobs.team_composition import setting
from src.jobs.types import FailureClass
from src.services import claude_duet_model, claude_duet_quota as quota
from src.services.remote_agent_channel import RemoteAgentError, RemoteDispatchRejected
from src.services.claude_duet_transport import _CACHE, _REF, _error, _reset, _turn_prompt

_LOG = logging.getLogger(__name__)
_REPEAT_LOG_SECONDS = 600
# What the last check of each step ended with, so that an outage is one line and not one per poll.
_reported: dict[str, tuple[str, float]] = {}
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def _report(stage: str, error: BaseException | str | None) -> None:
    """Log which step of a usage check failed and why; codes and types only, never page content."""
    if error is None:
        if _reported.pop(stage, None):
            _LOG.info("Claude Duet usage check recovered: stage=%s", stage)
        return
    code = error if isinstance(error, str) else getattr(error, "duet_code", None) or type(error).__name__
    failure = getattr(getattr(error, "failure", None), "value", "-")
    now = time.monotonic()
    last = _reported.get(stage)
    if last and last[0] == code and now - last[1] < _REPEAT_LOG_SECONDS:
        return
    _reported[stage] = (code, now)
    # Not "code=": the log masks that name as a sign-in code.
    _LOG.warning("Claude Duet usage check failed: stage=%s reason=%s failure=%s", stage, code, failure)


def _coded(code, message, kind=FailureClass.UNAVAILABLE):
    error = _error(message, kind)
    error.duet_code = code
    return error


def _option(config, name):
    return str(setting(config, "claude_duet." + name, "") or os.getenv("AOITALK_DUET_" + name.upper(), "")).strip()


def configured(config) -> bool:
    # No automatic switch merely because an authenticated browser exists.
    return bool(_UUID.fullmatch(_option(config, "browser_context_id"))
                and 0 < len(_option(config, "browser_account_label")) <= 200)


def available(config) -> bool:
    return configured(config) and EdgeBrowserBridge.available()


def _scope(config, channel_url):
    if not channel_url:
        return ""
    binding = _option(config, "browser_context_id") + ":" + _option(config, "browser_account_label")
    return channel_url + "#" + hashlib.sha256(binding.encode()).hexdigest()


def allowance_ready(config, owner_id, channel_url):
    observation = quota.read_observation(owner_id, _scope(config, channel_url))
    return (observation["source"] == quota._SOURCES["browser_ui"] and observation["status"] == "ok"
            and len(observation["windows"]) == 2 and all(w["remaining"] > 0 for w in observation["windows"]))


@asynccontextmanager
async def verify_channel_rebind(config, owner_id: str, channel_url: str):
    """Hold the existing Duet lock and prove a bound, writable channel without sending."""
    channel = BrowserDuetChannel(channel_url, observation_owner=owner_id, config=config)
    async with channel.session(time.monotonic() + 6):
        async with asyncio.timeout(12):
            info = await channel._call("duet_ready")
        if info.get("ready") is not True:
            raise _error("Duet composer unverified")
        yield claude_duet_model.normalize(info.get("selected_model")) if channel.can_verify_model else None


class BrowserDuetChannel:
    connector_id = "AoiTalk Job Gateway"

    def __init__(self, url, *, observation_owner, config, bridge=None):
        self.target = url
        self.observation_owner = observation_owner
        self.config = config
        self.bridge = bridge if bridge is not None else EdgeBrowserBridge()
        self.account = _option(config, "browser_account_label")
        self.context_id = _option(config, "browser_context_id")
        self.context = None
        self._dispatched = set()
        self.expected_model = None
        self.can_verify_model = False

    @asynccontextmanager
    async def session(self, deadline):
        if not configured(self.config) or not self.observation_owner:
            raise _error("Duet browser configuration or owner binding missing", FailureClass.TOOL_DENIED)
        _CACHE.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(_CACHE / "channel.lock"), thread_local=False)
        while True:
            try:
                lock.acquire(timeout=0)
                break
            except Timeout:
                if time.monotonic() >= deadline:
                    raise _coded("channel_occupied", "Duet channel occupied", FailureClass.RATE_LIMITED)
                await asyncio.sleep(.1)
        try:
            info = await self._request("duet_context")
            ctx = info.get("browser_context")
            if info.get("version") != 1 or info.get("background_policy_version") != 2:
                raise _coded("extension_outdated", "Update the AoiTalk Edge extension before using Duet background mode.",
                             FailureClass.AUTHENTICATION)
            if (not isinstance(ctx, dict)
                    or set(ctx) != {"context_id", "context_epoch"}
                    or ctx["context_id"] != self.context_id
                    or not isinstance(ctx["context_epoch"], str)
                    or not _UUID.fullmatch(ctx["context_epoch"])):
                raise _coded("context_unverified", "Duet browser context unverified", FailureClass.AUTHENTICATION)
            self.can_verify_model = info.get("model_selection_version") == 1
            self.context = dict(ctx)
            yield self
        finally:
            self.can_verify_model = False
            self.context = None
            lock.release()

    async def _request(self, command, **params):
        try:
            return await self.bridge.request(command, **params)
        except EdgeBridgeError as exc:
            code = str(exc)
            if not re.fullmatch(r"(?:duet|edge)_[a-z_]+", code):
                code = "invalid_response"
            # The injected adapter emits these only before editing. Keep the
            # marker fenced, but don't leave a pending turn for a known refusal.
            if command == "duet_send" and code in {
                "duet_form_unverified", "duet_composer_boundary", "duet_composer_ambiguous", "duet_send_unverified",
            }:
                raise RemoteDispatchRejected(FailureClass.UNAVAILABLE, "Duet browser operation failed: " + code) from None
            if code == "duet_channel_archived":
                raise _coded(code, "Duet channel is archived; bind an active project channel. No new message was sent.",
                             FailureClass.TOOL_DENIED) from None
            if code in {"duet_channel_binding_required", "duet_quota_binding_required"}:
                message = ("Duet needs an existing active project channel bound using the Edge extension."
                           if code == "duet_channel_binding_required" else
                           "Duet needs the dedicated Usage tab bound or a ready channel for its background companion.")
                raise _coded(code, message, FailureClass.AUTHENTICATION) from None
            if code in {"duet_account_unverified", "duet_context_changed", "duet_page_changed",
                        "duet_tab_not_bound", "duet_bridge_unavailable", "edge_extension_not_connected"}:
                failure = FailureClass.AUTHENTICATION
            elif code == "duet_promotion_expired":
                failure = FailureClass.QUOTA_EXHAUSTED
            elif code in {"duet_busy", "duet_tab_busy", "duet_tab_active", "duet_tab_active_or_changed"}:
                failure = FailureClass.RATE_LIMITED
            else:
                failure = FailureClass.UNAVAILABLE
            # Never include arbitrary DOM content, prompts or credential material in errors.
            raise _coded(code, "Duet browser operation failed: " + code, failure) from None

    async def _call(self, command, **params):
        if self.context is None:
            raise _error("Duet browser session missing")
        return await self._request(command, channel_url=self.target, account_label=self.account,
                                   expected_browser_context=self.context, **params)

    async def observe_quota(self, *, for_send=False):
        if datetime.now(timezone.utc) >= quota.PROMO_END:
            raise _error("Claude Duet promotional allowance expired", FailureClass.QUOTA_EXHAUSTED)
        value = await self._call("duet_quota", for_send=True) if for_send else await self._call("duet_quota")
        now = datetime.now(timezone.utc)
        windows = []
        if not isinstance(value.get("weekly"), dict):
            raise _coded("weekly_unverified", "Duet weekly allowance unverified")
        for key, duration, item in (("duet_weekly", 604800, value.get("weekly")),
                                     ("duet_daily", 86400, value.get("daily"))):
            if item is None:
                continue
            try:
                used, limit = quota._amount(item["used"]), quota._amount(item["limit"])
                reset = item.get("reset", "")
                if limit <= 0 or not isinstance(reset, str) or len(reset) > 180:
                    raise ValueError("invalid meter")
            except (KeyError, TypeError, ValueError, OverflowError):
                raise _coded("meter_unverified", "Duet allowance unverified") from None
            windows.append({"key": key, "unit": "usd", "used": used, "limit": limit,
                            "remaining": max(0., limit-used), "resets_at": _reset(reset, now, duration)})
        off = value.get("extra_usage_off")
        plan = value.get("plan_usage")
        recorded = await asyncio.to_thread(
            quota.record_browser_observation, self.observation_owner, _scope(self.config, self.target), windows,
            credits="plan" if plan is True else "off" if off is True and plan is False else "on" if off is False else "unknown",
            no_daily_limit=value.get("no_daily_limit") is True,
        )
        _report("record", None if recorded else "observation_rejected")
        return windows, off is True and plan is False

    async def observe_ready_model(self):
        try:
            result = await self._call("duet_ready")
            if result.get("ready") is not True:
                raise _coded("composer_unverified", "Duet composer unverified")
        except RemoteAgentError:
            await asyncio.to_thread(claude_duet_model.record_browser_choice,
                                    self.observation_owner, _scope(self.config, self.target), None)
            raise
        model = claude_duet_model.normalize(result.get("selected_model")) if self.can_verify_model else None
        await asyncio.to_thread(claude_duet_model.record_browser_choice,
                                self.observation_owner, _scope(self.config, self.target), model)
        return model

    async def check_ready(self):
        # A positive local cache, a missing daily cap, or an unknown charge
        # setting never constitutes admission. Recheck the live UI before sends.
        observed_model = await self.observe_ready_model()
        if self.expected_model is not None and observed_model != self.expected_model:
            raise _error("Duet selected model has changed or cannot be verified; no message sent", FailureClass.TOOL_DENIED)
        windows, extra_off = await self.observe_quota(for_send=True)
        if len(windows) != 2 or any(w["remaining"] <= 0 for w in windows):
            raise _error("Claude Duet promotional allowance exhausted or unverified", FailureClass.QUOTA_EXHAUSTED)
        if not extra_off:
            raise _error("Claude Duet plan or credit usage cannot be excluded", FailureClass.TOOL_DENIED)

    async def send(self, prompt, *, attachments=None, use_connector=False):
        if attachments:
            raise RemoteDispatchRejected(FailureClass.TOOL_DENIED, "Duet cannot send this attachment")
        markers = _REF.findall(prompt)
        if len(markers) != 1:
            raise RemoteDispatchRejected(FailureClass.INVALID_OUTPUT, "Duet turn has no unique correlation marker")
        marker = markers[0]
        if marker in self._dispatched:
            raise _error("Duet duplicate dispatch refused")
        try:
            await self.check_ready()
        except RemoteAgentError as exc:
            # No send has been attempted. After dispatch, any error remains
            # ambiguous until the matching reply is recovered.
            raise RemoteDispatchRejected(exc.failure, str(exc), owner_action=exc.owner_action) from exc
        self._dispatched.add(marker)
        # ExternalAgentExecutor persists dispatching before this method.
        expected = {"expected_model": self.expected_model} if self.expected_model else {}
        result = await self._call("duet_send", marker=marker, message=_turn_prompt(prompt, marker), **expected)
        if result.get("dispatched") is not True:
            raise _error("Duet dispatch outcome unknown")

    async def receive(self, marker):
        if not re.fullmatch(r"[a-f0-9]{32}", marker):
            raise _error("Duet correlation marker invalid", FailureClass.INVALID_OUTPUT)
        result = await self._call("duet_receive", marker=marker)
        answer = result.get("answer")
        if result.get("sent") is True and isinstance(answer, str) and 0 < len(answer) <= 240000:
            return answer
        if answer is not None:
            raise _error("Duet reply unverified", FailureClass.INVALID_OUTPUT)
        return None

    async def cancel(self, marker):
        # No verified turn-specific stop; the scoped MCP lease still closes.
        return None


async def fetch_browser_usage(config, owner_id, channel_url):
    scope = _scope(config, channel_url)
    cached = await asyncio.to_thread(quota.read_observation, owner_id, scope)
    if not cached["windows"] and channel_url:
        manual = await asyncio.to_thread(quota.read_observation, owner_id, channel_url)
        if manual["source"] == quota._SOURCES["owner_web"]:
            cached = manual
    connected = available(config)
    missing = [name for name, present in (("owner", owner_id), ("channel", channel_url), ("browser_binding", configured(config)))
               if not present]
    if len(missing) < 3:  # With nothing set at all Duet is simply not in use.
        _report("connection", "missing_" + "_and_".join(missing) if missing
                else None if connected else "edge_bridge_not_running")
    if not connected or not owner_id or not channel_url or datetime.now(timezone.utc) >= quota.PROMO_END:
        if cached["status"] == "ok":
            cached.update(status="stale", detail_message="EdgeのDuet連携が未接続または未設定です。")
        return cached
    if cached["source"] == quota._SOURCES["browser_ui"] and cached["observed_at"]:
        # Avoid a reload storm even if the daily limit or reset is unknown.
        stamp = datetime.fromisoformat(cached["observed_at"])
        now = datetime.now(timezone.utc)
        reset_due = any(w["resets_at"] and datetime.fromisoformat(w["resets_at"]) <= now for w in cached["windows"])
        if not reset_due and now - stamp < quota.REFRESH_AFTER:
            return cached
    channel = BrowserDuetChannel(channel_url, observation_owner=owner_id, config=config)
    stage = "session"
    try:
        async with channel.session(time.monotonic() + .5):
            _report("session", None)
            stage = "model"
            try:
                await channel.observe_ready_model()
                _report("model", None)
            except RemoteAgentError as exc:
                _report("model", exc)  # A missed model observation must not erase verified allowance.
            stage = "quota"
            await channel.observe_quota()
            _report("quota", None)
    except RemoteAgentError as exc:
        _report(stage, exc)
        if exc.failure == FailureClass.AUTHENTICATION:
            cached.update(status="unavailable", detail_message="Edgeの接続、登録プロファイルまたはアカウントを確認できません。")
            return cached
        # The check starts before the last value runs out, so a miss leaves that value standing until it does.
        current = await asyncio.to_thread(quota.read_observation, owner_id, scope)
        if cached["status"] == "ok" and current["status"] != "ok":
            cached.update(status="stale", detail_message="EdgeのDuet使用量を再確認できませんでした。")
        return cached
    except BaseException as exc:
        # The caller's time limit arrives here as a cancellation and says nothing about where it struck.
        _report(stage, "timeout_or_cancelled" if isinstance(exc, asyncio.CancelledError) else exc)
        raise
    return await asyncio.to_thread(quota.read_observation, owner_id, scope)
