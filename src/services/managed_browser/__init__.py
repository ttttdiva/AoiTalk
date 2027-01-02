"""Session-bound AoiTalk adapter for the managed Jev Chromium runtime."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

from src.runtime_paths import HOME_ROOT, SOURCE_ROOT
from src.llm.generation_cancellation import (
    GenerationMutationBlocked,
    get_current_generation_cancellation,
    raise_if_generation_mutation_blocked,
)
from src.native_engine import native
from src.services.browser_agent_models import BrowserAgentError, BrowserAgentSettings
from src.services.browser_agent_service import browser_failure_fields
from src.services.dedicated_jev_runtime import needs_final_confirmation
from src.services.jev_decision_service import JevDecisionService, JevError
from src.services.outbound_privacy_service import (
    EgressDescriptor,
    OutboundPrivacyGateway,
    current_effective_privacy_mode,
    redact_secret_for_local_display,
)
from src.services.turn_context import get_turn_context
from src.services.shared_resources.pc_resources import pc_session
from src.services.web_acquisition._transport import resolve_public_address
from src.services.web_acquisition.gateway import validate_url
from src.services.web_acquisition.integration import build_acquisition_context, build_authorizer
from src.services.web_acquisition.policy import revalidate_authority


logger = logging.getLogger(__name__)
_WORKER = SOURCE_ROOT / "apps" / "browser" / "worker.mjs"
_DRAINING = set()
_TERMINAL_ERRORS = {
    "browser_managed_invalid", "browser_managed_busy", "browser_timeout",
    "browser_managed_denied", "browser_managed_worker_failed",
}
_PHASES = {"bootstrap", "validate", "dependencies", "connect", "context", "launch",
           "confine", "page", "navigate", "close"}
_CAUSES = {"timeout", "missing_module", "access", "missing_file", "failed", "protocol",
           "wait_timeout", "wait_failed"}


def _native_failure(exc: Exception) -> tuple[str, dict[str, str]]:
    """Only a complete, typed native reply is evidence of shutdown."""
    raw = str(exc)
    if raw in _TERMINAL_ERRORS or raw in {"browser_managed_exit_unknown", "browser_lease_confirming"}:
        return raw, {}
    code, _, detail = raw.partition(":")
    phase, _, cause = detail.partition(":")
    if (code in {"browser_managed_worker_failed", "browser_managed_exit_unknown"}
            and phase in _PHASES and cause in _CAUSES):
        return code, {"failure_phase": phase, "failure_cause": cause}
    return "", {}


def safe_browser_diagnostic(payload: dict) -> dict[str, str]:
    phase, cause = payload.get("failure_phase"), payload.get("failure_cause")
    if (isinstance(phase, str) and isinstance(cause, str)
            and phase in _PHASES | {"queue", "worker"} and cause in _CAUSES):
        return {"failure_phase": phase, "failure_cause": cause}
    return {}


def _profiles(*, unattended: bool) -> Path:
    root = Path(os.environ.get("AOITALK_DATA_DIR") or HOME_ROOT / "data").resolve()
    # An unattended call is never entitled to use an interactive account's cookies.
    path = root
    for name in ("browser-profiles", "managed", "automation" if unattended else "interactive"):
        path = path / name
        if path.is_symlink() or path.is_junction():
            raise BrowserAgentError("browser_managed_invalid")
        path.mkdir(exist_ok=True, mode=0o700)
        if path.resolve() != path:
            raise BrowserAgentError("browser_managed_invalid")
    return path


def _destination(url: str) -> tuple[str, str, str, int]:
    try:
        parts, (scheme, host, port) = validate_url(url)
        if scheme != "https" or parts.hostname != host or len(url) > 8192:
            raise ValueError()
    except (TypeError, ValueError, UnicodeError):
        raise BrowserAgentError("browser_managed_invalid") from None
    name = f"[{host}]" if ":" in host else host
    origin = "https://" + name + (f":{port}" if port != 443 else "")
    return parts._replace(netloc=origin[8:]).geturl(), origin, host, port


def worker_failure_code(state: str, data: dict) -> str | None:
    """None when the worker produced a usable observation.

    Jev sometimes reaches the target page and then keeps acting until its
    stuck watcher stops the run instead of declaring done. The observed
    text is still real evidence (the worker only returns it for an
    authorized final origin), so a stuck run with text and no failed
    actions is a completed browse, just not a verified goal.
    """
    if state == "cdp_connect_failed":
        return "browser_cdp_connect_failed"
    if data.get("failed_actions") or not data.get("text"):
        pass
    elif state in {"done", "goal_achieved", "stuck"}:
        return None
    return {"blocked": "browser_managed_read_only", "timeout": "browser_timeout",
            "max_steps": "browser_step_budget_exceeded"}.get(state, "browser_agent_failed")


class ManagedRun:
    """One tool invocation. Never retry an uncertain action on either browser."""

    def __init__(self, config: Any, *, client: Any) -> None:
        self.config = config
        self.client = client
        self.turn = get_turn_context()
        self.policy = OutboundPrivacyGateway(
            config, user_id=self.turn.user_id, session_id=self.turn.session_id,
        )
        self.settings = BrowserAgentSettings.from_config(config)
        self.context = build_acquisition_context(
            config=config, tool_name="browser_agent", turn_context=self.turn,
            unattended=bool(self.turn.job_id), timeout_seconds=self.settings.timeout_seconds,
        )
        self.origin = ""
        self.origins: set[str] = set()
        self.login = False
        self.run_id = str(uuid4())
        self.reason = ""
        self.diagnostic: dict[str, str] = {}
        self.jev: JevDecisionService | None = None
        self.started = perf_counter()
        self.calls = 0
        self.stopping = False

    async def _guard(self) -> None:
        if self.stopping:
            raise BrowserAgentError("browser_generation_cancelled")
        raise_if_generation_mutation_blocked()
        current = get_turn_context()
        if any(getattr(current, key) != getattr(self.turn, key)
               for key in ("user_id", "session_id", "project_id", "job_id", "attempt_id")):
            raise BrowserAgentError("browser_managed_denied")
        config = getattr(self.client, "config", None)
        if config is None:
            config = self.config
        now = BrowserAgentSettings.from_config(config)
        if not now.enabled:
            raise BrowserAgentError("browser_agent_disabled")
        if not self.login and (not now.jev_enabled or now.jev_model != self.settings.jev_model):
            raise BrowserAgentError("browser_managed_jev_required")
        if current_effective_privacy_mode(config) == "local_only":
            raise BrowserAgentError("jev_local_only")
        await revalidate_authority(self.context, build_authorizer(config), config=config)

    async def _network(self, input: dict[str, Any]) -> dict[str, str]:
        url, origin, host, port = _destination(input.get("url", ""))
        method = input.get("method")
        navigation = input.get("navigation") is True
        if self.login:
            allowed = origin == self.origin and method in {"GET", "HEAD", "POST"}
        else:
            # Read-only browsing may follow a public link or redirect to a
            # new origin (e.g. example.com -> iana.org). Subresources stay
            # confined to origins already navigated to, and writes never
            # leave the read-only path. _destination + the privacy gateway
            # + pinned public DNS still vet every destination.
            allowed = method in {"GET", "HEAD"} and (
                origin in self.origins or (navigation and len(self.origins) < 8)
            )
        if not allowed:
            logger.warning(
                "managed browser network denied: method=%s navigation=%s known_origin=%s origins=%d login=%s",
                method if method in {"GET", "HEAD", "POST"} else "other",
                navigation, origin in self.origins, len(self.origins), self.login,
            )
            raise BrowserAgentError("browser_managed_denied")
        binding = {"url": url, "method": method}

        async def grant(reviewed: Any) -> dict[str, str]:
            # The browser may not navigate to a destination altered after review.
            if reviewed != binding:
                raise BrowserAgentError("browser_managed_denied")
            address = await resolve_public_address(host, port)
            await self._guard()
            return {"address": address}

        result = await self.policy.execute(
            dict(binding), provider="url_ingest",
            descriptor=EgressDescriptor(
                action="url.http." + method.lower(), transport="managed_chromium",
                destination=origin, provider="url_ingest", tool="browser_agent",
            ),
            sender=grant, base_url=origin, source_kind="url_http_fetch",
        )
        if navigation and not self.login:
            self.origins.add(origin)
            self.origin = origin
        return result

    async def _decide(self, input: dict[str, Any]) -> dict[str, Any]:
        if self.login or self.jev is None or set(input) != {"model", "questions", "state"}:
            raise BrowserAgentError("jev_invalid_request")
        if input["model"] not in {"jev-latest", self.settings.jev_model}:
            raise BrowserAgentError("jev_model_binding_changed")
        decision = await self.jev.evaluate(state=input["state"], questions=input["questions"])
        self.calls += 1
        await self._guard()
        answers = dict(decision.answers)
        action = answers.get("action", {}).get("choice", "")
        label = input["questions"].get("action", {}).get("criteria", {}).get(action, "")
        if action.startswith("fill_password_") or needs_final_confirmation(action, str(label)):
            kind = ("fill_password" if action.startswith("fill_password_")
                    else "submit" if action.startswith("submit_") else "click_final_word")
            logger.warning("managed browser read-only stop: action_kind=%s jev_calls=%d", kind, self.calls)
            raise BrowserAgentError("browser_managed_read_only")
        return {
            "answers": answers, "model": decision.model,
            "usage": {"input_tokens": decision.input_tokens, "output_tokens": decision.output_tokens},
        }

    async def _relay(self, payload: str) -> str:
        try:
            await self._guard()
            data = json.loads(payload)
            if data.get("kind") == "network":
                response = await self._network(data)
            else:
                response = await self._decide(data)
            return json.dumps(response, ensure_ascii=False, allow_nan=False)
        except (JevError, BrowserAgentError) as exc:
            self.reason = exc.code
        except GenerationMutationBlocked:
            self.reason = "browser_generation_cancelled"
        except Exception as exc:
            # Type only: payloads may carry page content or credentials.
            logger.warning("managed browser relay denied: %s", type(exc).__name__)
            self.reason = "browser_managed_denied"
        raise BrowserAgentError(self.reason)

    def _result(self, status: str, reason: str = "", *, data: dict | None = None) -> dict[str, Any]:
        data = data or {}
        usage = data.get("usage") or {}
        success = status in {"steps_completed", "completed"}
        diagnostic = {} if success else safe_browser_diagnostic(self.diagnostic)
        failure = {} if success else browser_failure_fields(reason)
        if diagnostic:
            failure["error"] += f" ({diagnostic['failure_phase']}/{diagnostic['failure_cause']})"
        return {
            "run_id": self.run_id, "status": status, "success": success, "tab_id": None,
            "engine": "managed", "completion_verified": status == "completed",
            "fallback_reason": "", "trace": [], "reason": reason,
            **failure, **diagnostic,
            "observation": {
                "origin": self.origin,
                "url": data.get("final_url") or "",
                "text": redact_secret_for_local_display((data.get("text") or "")[:2000]) if success else "",
            },
            "metrics": {
                "steps": data.get("actions", 0), "planner_calls": 0, "jev_calls": self.calls,
                "input_tokens": self.jev.input_tokens if self.jev else usage.get("input_tokens", 0),
                "output_tokens": self.jev.output_tokens if self.jev else usage.get("output_tokens", 0),
                "degraded": data.get("degraded", False),
                "total_ms": round((perf_counter() - self.started) * 1000),
            },
        }

    def _remaining(self):
        return self.settings.timeout_seconds - (perf_counter() - self.started)

    async def _run_worker(self, paths, owner, request):
        engine = native()
        run_browser = engine.run_managed_browser
        stop = engine.ManagedBrowserStop()
        pending = None
        active_relay = None
        dispatched = False
        recorded = False
        budget = asyncio.timeout(self._remaining())

        async def relay(payload):
            # PyO3 dropping its receiver does not cancel the Python coroutine.
            # The worker protocol permits only one outstanding relay.
            nonlocal active_relay
            if self.stopping or active_relay is not None:
                raise BrowserAgentError("browser_managed_denied")
            active_relay = asyncio.create_task(self._relay(payload))
            try:
                return await active_relay
            finally:
                active_relay = None

        def request_stop():
            self.stopping = True
            stop.request_stop()
            if active_relay is not None and not active_relay.done():
                active_relay.cancel()

        async def invoke():
            nonlocal dispatched
            remaining = self._remaining()
            if self.stopping or remaining <= 0:
                raise RuntimeError("browser_timeout")
            raise_if_generation_mutation_blocked()
            payload = json.dumps({**request, "max_seconds": min(600, math.ceil(remaining))},
                                 ensure_ascii=False)
            dispatched = True
            try:
                result = await run_browser(_WORKER, paths, owner, self.origin, payload, relay, stop)
            except (RuntimeError, ValueError) as exc:
                code, self.diagnostic = _native_failure(exc)
                if code not in _TERMINAL_ERRORS:
                    if not code:
                        self.reason = "browser_managed_exit_unknown"
                    raise
                await record_stop()
                raise
            await record_stop()
            return result

        async def record_stop():
            # Persist inside the shielded original awaiter, BEFORE waking the
            # caller. Cancellation during finish_operation must not lose proof.
            nonlocal recorded
            from src.services.shared_resources.browser import record_worker_stop
            await record_worker_stop(section, self.run_id)
            recorded = True

        def completed(task):
            _DRAINING.discard(task)
            if not task.cancelled():
                task.exception()

        async def drain():
            # Stop authorizing new actions while Rust closes its pipes and
            # waits for the worker. Only explicit terminal replies are proof.
            request_stop()
            if active_relay is not None:
                await asyncio.gather(active_relay, return_exceptions=True)
            if pending is None or not dispatched:
                return
            if budget.expired() and not pending.done():
                # Keep the lease confirming. The shielded worker can still
                # supply a correlated reply after the caller's deadline.
                raise TimeoutError
            try:
                await asyncio.shield(pending)
            except (RuntimeError, ValueError):
                if not recorded:
                    raise

        async def before_start():
            await self._guard()
            raise_if_generation_mutation_blocked()
            if self._remaining() <= 0:
                raise TimeoutError

        loop = asyncio.get_running_loop()
        handle = get_current_generation_cancellation()

        def interrupt():
            if pending is None and not budget.expired() and waiting:
                budget.reschedule(loop.time())
            elif pending is not None and not pending.done():
                request_stop()

        waiting = True
        try:
            async with budget:
                remove = handle.add_cancel_callback(
                    lambda: loop.call_soon_threadsafe(interrupt)
                ) if handle else None
                try:
                    raise_if_generation_mutation_blocked()
                    async with pc_session("browser", "managed_chromium", before_start=before_start,
                                          drain=drain, session_id=self.run_id) as section:
                        waiting = False
                        raise_if_generation_mutation_blocked()
                        pending = asyncio.create_task(invoke())
                        _DRAINING.add(pending)
                        pending.add_done_callback(completed)
                        try:
                            return await asyncio.shield(pending)
                        finally:
                            raise_if_generation_mutation_blocked()
                finally:
                    waiting = False
                    if remove:
                        remove()
        except TimeoutError:
            raise_if_generation_mutation_blocked()
            self.diagnostic = {"failure_phase": "worker" if dispatched else "queue",
                               "failure_cause": "timeout"}
            raise

    async def run(self, goal: str, start_url: str, *, completion_text: str = "",
                  completion_url: str = "", login_only: bool = False,
                  cdp_endpoint: str = "") -> dict[str, Any]:
        try:
            if not self.turn.session_id or not self.turn.user_id:
                raise BrowserAgentError("browser_authenticated_session_required")
            owner = str(UUID(self.turn.user_id))
            if not goal.strip() or len(goal.encode("utf-8")) > 8192:
                raise BrowserAgentError("browser_goal_required")
            url, self.origin, _, _ = _destination(start_url)
            if completion_url:
                # The completion page may sit on an origin reached by
                # following a public link from the start page.
                completion_url, _, _, _ = _destination(completion_url)
            self.origins = {self.origin}
            self.login = login_only
            async with asyncio.timeout(self._remaining()):
                await self._guard()
            if self.login:
                from src.services.local_browser.notify import configured_owner_user_id
                if (self.context.unattended or self.turn.agent_execution_binding is not None
                        or str(self.turn.user_id) != configured_owner_user_id()):
                    raise BrowserAgentError("browser_managed_login_unavailable")
            elif not os.environ.get("JEV_API_KEY", "").strip():
                raise JevError("jev_credential_missing")
            if not _WORKER.is_file() or not (_WORKER.parent / "node_modules" / "@jkudish" / "jev-browser").is_dir():
                self.diagnostic = {"failure_phase": "dependencies", "failure_cause": "missing_module"}
                raise BrowserAgentError("browser_managed_worker_failed")
            request_payload: dict[str, Any] = {
                "goal": goal, "start_url": url, "completion_url": completion_url,
                "login_only": self.login, "allow_search": not self.login,
                "max_steps": self.settings.max_steps,
            }
            # Opt-in CDP handoff (e.g. isolated Moltskin profile via the
            # Home MCP Gateway). Empty keeps the managed persistent profile.
            if cdp_endpoint and not self.login:
                request_payload["cdp_endpoint"] = cdp_endpoint
            paths = _profiles(unattended=self.context.unattended)
            self.jev = JevDecisionService(self.policy, model=self.settings.jev_model, max_retries=0)
            async with self.jev.session():
                raw = await self._run_worker(paths, owner, request_payload)
            data = json.loads(raw)
            state = data["status"]
            if self.login and state == "login_window_closed":
                return self._result("steps_completed", "browser_login_window_closed", data=data)
            if state == "login_required":
                return self._result("failed", "browser_managed_login_required", data=data)
            logger.info(
                "managed browser worker result: status=%s actions=%s failed=%s jev_calls=%d "
                "origins=%d text_len=%d final_origin_known=%s",
                state, data.get("actions"), data.get("failed_actions"), self.calls,
                len(self.origins), len(data.get("text") or ""),
                data.get("final_origin") in self.origins,
            )
            if state == "blocked":
                logger.warning(
                    "managed browser worker blocked: actions=%s failed=%s jev_calls=%d origins=%d",
                    data.get("actions"), data.get("failed_actions"), self.calls, len(self.origins),
                )
            code = worker_failure_code(state, data)
            if code is not None:
                return self._result("failed", code, data=data)
            if (completion_text and completion_text not in data["text"]) or (completion_url and not data["url_matched"]):
                return self._result("failed", "browser_completion_unverified", data=data)
            return self._result("completed" if completion_text or completion_url else "steps_completed", data=data)
        except (JevError, BrowserAgentError) as exc:
            return self._result("failed", exc.code)
        except GenerationMutationBlocked:
            return self._result("failed", "browser_generation_cancelled")
        except TimeoutError:
            return self._result("failed", "browser_timeout")
        except Exception as exc:
            logger.warning("managed browser run denied: %s", type(exc).__name__)
            code, _ = _native_failure(exc)
            return self._result("failed", code if code == "browser_managed_exit_unknown"
                                else self.reason or code or "browser_managed_denied")
