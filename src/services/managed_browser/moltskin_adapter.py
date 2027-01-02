"""Opt-in Gateway-mediated Moltskin Browser adapter for AoiTalk.

Disabled by default. The Home MCP Gateway owns isolated Moltskin profile
lifecycle, caller/session authorization and tab ownership. On explicit
``handoff_cdp`` the Gateway returns the validated loopback CDP endpoint for
that session, and the existing Jev worker supplies its ``navigate()`` Page
from it over standard CDP/Playwright. Personal Edge is never touched, and
the fallback to the existing isolated ManagedRun happens only on ordinary
connection failures before any action ran.
"""

from __future__ import annotations

import logging
import re
from time import perf_counter
from typing import Any, Awaitable, Callable
from uuid import uuid4

from src.llm.generation_cancellation import (
    GenerationMutationBlocked,
    raise_if_generation_mutation_blocked,
)
from src.services.browser_agent_models import BrowserAgentError, BrowserAgentSettings
from src.services.browser_agent_service import browser_failure_fields
from src.services.dedicated_jev_runtime import needs_final_confirmation
from src.services.managed_browser import ManagedRun, _destination
from src.services.outbound_privacy_service import (
    EgressDescriptor,
    OutboundPrivacyGateway,
    current_effective_privacy_mode,
    redact_secret_for_local_display,
)
from src.services.turn_context import get_turn_context
from src.services.web_acquisition.integration import build_acquisition_context, build_authorizer
from src.services.web_acquisition.policy import revalidate_authority

logger = logging.getLogger(__name__)

_SAFE_PROFILE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RESERVED_PERSONAL_PROFILES = frozenset({
    "default",
    "default-browser",
    "default_browser",
    "personal",
    "edge",
    "msedge",
    "main",
    "user",
    "system",
})
_CONNECTION_FAILURE_CODES = frozenset({
    "moltskin_unavailable",
    "moltskin_timeout",
})
_SAFE_MOLTSKIN_CODES = frozenset({
    "moltskin_disabled",
    "moltskin_profile_required",
    "moltskin_profile_invalid",
    "moltskin_profile_protected",
    "moltskin_profile_not_found",
    "moltskin_profile_not_running",
    "moltskin_unavailable",
    "moltskin_timeout",
    "moltskin_auth_failed",
    "moltskin_forbidden_route",
    "moltskin_endpoint_invalid",
    "moltskin_api_failed",
    "moltskin_owned_artifact_invalid",
    "moltskin_owned_disabled",
    "moltskin_owned_endpoint_invalid",
    "moltskin_owned_listener_invalid",
    "moltskin_owned_nonloopback",
    "moltskin_owned_observation_failed",
    "moltskin_owned_process_invalid",
    "moltskin_owned_profile_invalid",
    "moltskin_owned_start_failed",
    "moltskin_owned_stop_unconfirmed",
    "moltskin_profile_busy",
    "moltskin_owned_jev_only",
    "moltskin_backend_invalid",
})
_SECRET_PATTERNS = (
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:msk|sk)_[A-Za-z0-9._-]{8,}|\bsk-[A-Za-z0-9._-]{8,}"),
    re.compile(r"\bwss?://[^\s\"'<>]+", re.IGNORECASE),
    re.compile(
        r"\b(token|api[_-]?key|password|passwd|secret|cookie|authorization)\s*([=:])\s*[^\s,;\"'<>]{4,}",
        re.IGNORECASE,
    ),
)

GatewayCaller = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def _redact_observation_text(text: str) -> str:
    clipped = (text or "")[:2000]
    sanitized = redact_secret_for_local_display(clipped)
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            sanitized = pattern.sub(r"\1\2[REDACTED]", sanitized)
        else:
            sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized


_CDP_WS_PATH = re.compile(r"^/devtools/browser(?:/[A-Za-z0-9][A-Za-z0-9._~-]{0,127})?$")


def validate_moltskin_cdp_endpoint(value: Any) -> str:
    """Accept only the validated loopback CDP handoff shape (port 9222 forbidden)."""
    from urllib.parse import urlsplit

    raw = str(value or "").strip()
    if not raw or len(raw) > 512 or any(ord(c) <= 32 for c in raw):
        raise BrowserAgentError("moltskin_endpoint_invalid")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        raise BrowserAgentError("moltskin_endpoint_invalid") from None
    host = (parsed.hostname or "").casefold()
    if (
        host not in {"127.0.0.1", "::1"}
        or port is None
        or port == 9222
        or not 1 <= port <= 65_535
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise BrowserAgentError("moltskin_endpoint_invalid")
    if parsed.scheme == "ws":
        if not _CDP_WS_PATH.fullmatch(parsed.path):
            raise BrowserAgentError("moltskin_endpoint_invalid")
        return raw
    if parsed.scheme == "http" and parsed.path in {"", "/"}:
        return raw
    raise BrowserAgentError("moltskin_endpoint_invalid")


def validate_moltskin_profile_id(value: str) -> str:
    profile_id = (value or "").strip()
    if not profile_id:
        raise BrowserAgentError("moltskin_profile_required")
    if not _SAFE_PROFILE_ID.fullmatch(profile_id):
        raise BrowserAgentError("moltskin_profile_invalid")
    if profile_id.casefold() in _RESERVED_PERSONAL_PROFILES:
        raise BrowserAgentError("moltskin_profile_protected")
    return profile_id



class MoltskinGatewayRun:
    """Opt-in isolated Moltskin run mediated through Home MCP Gateway."""

    def __init__(
        self,
        config: Any,
        *,
        client: Any = None,
        gateway_call: GatewayCaller | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self._gateway_call = gateway_call
        self._gateway_context = None
        self.turn = get_turn_context()
        self.settings = BrowserAgentSettings.from_config(config)
        self.policy = OutboundPrivacyGateway(
            config,
            user_id=self.turn.user_id,
            session_id=self.turn.session_id,
        )
        self.context = build_acquisition_context(
            config=config,
            tool_name="browser_agent",
            turn_context=self.turn,
            unattended=bool(self.turn.job_id),
            timeout_seconds=self.settings.timeout_seconds,
        )
        self.run_id = str(uuid4())
        self.origin = ""
        self.started = perf_counter()

    async def _guard(self) -> None:
        raise_if_generation_mutation_blocked()
        current = get_turn_context()
        if any(
            getattr(current, key) != getattr(self.turn, key)
            for key in ("user_id", "session_id", "project_id", "job_id", "attempt_id")
        ):
            raise BrowserAgentError("browser_managed_denied")
        config = getattr(self.client, "config", None)
        if config is None:
            config = self.config
        now = BrowserAgentSettings.from_config(config)
        if not now.enabled:
            raise BrowserAgentError("browser_agent_disabled")
        if not now.moltskin_enabled:
            raise BrowserAgentError("moltskin_disabled")
        if now.moltskin_launch_backend != self.settings.moltskin_launch_backend:
            raise BrowserAgentError("moltskin_forbidden_route")
        if current_effective_privacy_mode(config) == "local_only":
            raise BrowserAgentError("jev_local_only")
        await revalidate_authority(self.context, build_authorizer(config), config=config)

    def _result(
        self,
        status: str,
        reason: str = "",
        *,
        url: str = "",
        text: str = "",
        profile_id: str = "",
        caller_model: str = "",
        fallback_reason: str = "",
        steps: int = 0,
    ) -> dict[str, Any]:
        success = status in {"steps_completed", "completed"}
        safe_text = _redact_observation_text(text) if success else ""
        return {
            "run_id": self.run_id,
            "status": status,
            "success": success,
            "tab_id": None,
            "engine": "moltskin",
            "profile_id": profile_id,
            "caller_model": caller_model,
            "completion_verified": status == "completed",
            "fallback_reason": fallback_reason,
            "trace": [],
            "reason": reason,
            **({} if success else browser_failure_fields(reason)),
            "observation": {
                "origin": self.origin,
                "url": url if success else "",
                "text": safe_text,
            },
            "metrics": {
                "steps": steps,
                "planner_calls": 0,
                "jev_calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "degraded": False,
                "total_ms": round((perf_counter() - self.started) * 1000),
            },
        }

    async def _call_gateway(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            if self._gateway_call is None:
                from src.services.aoidots_pc_tools import verified_moltskin_gateway
                context = verified_moltskin_gateway()
                self._gateway_call = await context.__aenter__()
                self._gateway_context = context
            return await self._gateway_call(tool_name, arguments)
        except BrowserAgentError:
            raise
        except Exception as exc:
            code = str(exc).strip()
            if code in _SAFE_MOLTSKIN_CODES:
                raise BrowserAgentError(code) from None
            raise BrowserAgentError("moltskin_api_failed") from None

    async def _fallback_to_managed(
        self,
        goal: str,
        start_url: str,
        *,
        completion_text: str,
        completion_url: str,
        reason: str,
    ) -> dict[str, Any]:
        result = await ManagedRun(self.config, client=self.client).run(
            goal,
            start_url,
            completion_text=completion_text,
            completion_url=completion_url,
            login_only=False,
        )
        result["fallback_reason"] = reason
        return result

    async def run(
        self,
        goal: str,
        start_url: str,
        *,
        completion_text: str = "",
        completion_url: str = "",
        profile_id: str = "",
    ) -> dict[str, Any]:
        safe_profile = ""
        caller_model = self.settings.jev_model
        session_id = ""
        try:
            if not self.turn.session_id or not self.turn.user_id:
                raise BrowserAgentError("browser_authenticated_session_required")
            if not goal.strip() or len(goal.encode("utf-8")) > 8192:
                raise BrowserAgentError("browser_goal_required")
            await self._guard()
            # Keep existing approval/read-only safety boundary for final/destructive intents.
            if needs_final_confirmation("click_goal", goal):
                raise BrowserAgentError("browser_managed_read_only")
            safe_profile = validate_moltskin_profile_id(profile_id or self.settings.moltskin_profile_id)
            # Manager isolation is unverified; do not even launch it through Jev.
            if self.settings.moltskin_launch_backend != "verified_portable":
                raise BrowserAgentError("moltskin_forbidden_route")
            url, self.origin, _, _ = _destination(start_url)
            if completion_url:
                completion_url, _, _, _ = _destination(completion_url)

            # Vet destination through OutboundPrivacyGateway before touching browser.
            async def _grant(reviewed: Any) -> dict[str, str]:
                if reviewed != {"url": url, "method": "GET"}:
                    raise BrowserAgentError("browser_managed_denied")
                return {"url": url}

            await self.policy.execute(
                {"url": url, "method": "GET"},
                provider="url_ingest",
                descriptor=EgressDescriptor(
                    action="url.http.get",
                    transport="moltskin_gateway",
                    destination=self.origin,
                    provider="url_ingest",
                    tool="browser_agent",
                ),
                sender=_grant,
                base_url=self.origin,
                source_kind="url_http_fetch",
            )

            try:
                # The Gateway owns profile lifecycle, caller/session checks and
                # tab ownership. With handoff_cdp it also returns the validated
                # loopback endpoint for this authorized session only, so the
                # existing Jev worker can supply its navigate() Page from the
                # isolated Moltskin profile over standard CDP/Playwright.
                attached = await self._call_gateway(
                    "browser_attach_moltskin",
                    {
                        "profile_id": safe_profile,
                        "timeout_sec": 30,
                        "launch_if_stopped": True,
                        "caller_model": caller_model,
                        "fallback_to_isolated_qa": False,
                        "handoff_cdp": True,
                        "launch_backend": self.settings.moltskin_launch_backend,
                    },
                )
            except BrowserAgentError as exc:
                if self.settings.moltskin_fallback_to_managed and exc.code in _CONNECTION_FAILURE_CODES:
                    logger.info("moltskin connection failure (%s); falling back to isolated managed run", exc.code)
                    return await self._fallback_to_managed(
                        goal,
                        start_url,
                        completion_text=completion_text,
                        completion_url=completion_url,
                        reason=exc.code,
                    )
                raise

            session_id = str(attached.get("session_id") or "")
            if not session_id or attached.get("backend") != "moltskin":
                raise BrowserAgentError("moltskin_api_failed")
            cdp_endpoint = validate_moltskin_cdp_endpoint(attached.get("cdp_endpoint"))
            if attached.get("handoff_cdp") is not True:
                raise BrowserAgentError("moltskin_forbidden_route")
            # Manager launch has no equivalent network confinement proof.
            # Only an explicitly selected, Gateway-owned verified portable
            # process with the exact approved Jev transport contract qualifies.
            # This attestation is not OS-wide network isolation.
            if (
                self.settings.moltskin_launch_backend != "verified_portable"
                or attached.get("launch_backend") != "verified_portable"
                or attached.get("profile_id") != safe_profile
                or attached.get("network_isolation_verified") is not True
                or attached.get("network_isolation_scope") != "owned_flags_and_approved_jev_transport"
                or attached.get("os_network_isolation_verified") is not False
                or attached.get("jev_transport_contract_required") is not True
                or type(attached.get("owned_process_id")) is not int
                or attached["owned_process_id"] <= 0
                or attached.get("artifact_sha256") != "f0110115896f669dd00de8e0383b13ca81308668dd3a42272dbb27b82d0eed8b"
            ):
                raise BrowserAgentError("moltskin_forbidden_route")
            await self._guard()

            result = await ManagedRun(self.config, client=self.client).run(
                goal,
                start_url,
                completion_text=completion_text,
                completion_url=completion_url,
                login_only=False,
                cdp_endpoint=cdp_endpoint,
            )
            # Nothing ran when the CDP connection itself failed before any
            # Jev action; only then is the ordinary managed fallback safe.
            no_action = (
                not result.get("success")
                and result.get("reason") == "browser_cdp_connect_failed"
            )
            if no_action and self.settings.moltskin_fallback_to_managed:
                # Release the exclusive Gateway lease before the alternative
                # path; an unconfirmed close must never trigger fallback.
                closed = await self._call_gateway("browser_close", {"session_id": session_id})
                if closed.get("closed") is not True:
                    raise BrowserAgentError("moltskin_api_failed")
                session_id = ""
                logger.info("moltskin CDP connect failed before any action; falling back to isolated managed run")
                return await self._fallback_to_managed(
                    goal,
                    start_url,
                    completion_text=completion_text,
                    completion_url=completion_url,
                    reason="moltskin_unavailable",
                )
            result["engine"] = "moltskin"
            result["profile_id"] = safe_profile
            result["fallback_reason"] = ""
            observation = result.get("observation")
            if result.get("success") and isinstance(observation, dict) and observation.get("text"):
                observation["text"] = _redact_observation_text(str(observation["text"]))
            return result
        except BrowserAgentError as exc:
            return self._result("failed", exc.code, profile_id=safe_profile, caller_model=caller_model)
        except GenerationMutationBlocked:
            return self._result("failed", "browser_generation_cancelled", profile_id=safe_profile, caller_model=caller_model)
        except Exception as exc:
            logger.warning("moltskin gateway run failed: %s", type(exc).__name__)
            return self._result("failed", "browser_agent_failed", profile_id=safe_profile, caller_model=caller_model)
        finally:
            if session_id:
                try:
                    await self._call_gateway("browser_close", {"session_id": session_id})
                except Exception:
                    logger.warning("moltskin Gateway close was not confirmed")
            if self._gateway_context is not None:
                try:
                    await self._gateway_context.__aexit__(None, None, None)
                except Exception:
                    logger.warning("moltskin Gateway disconnection was not confirmed")
                finally:
                    self._gateway_context = None
                    self._gateway_call = None
