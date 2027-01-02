"""Routing policy and the shared inference queue for AoiDots management calls."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Any, Literal
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ValidationError, field_validator

from src.jobs.team_composition import ALL_EXECUTORS, harness_paused, setting
from src.llm.basalt_profile import BASALT_MODEL_ID
from src.llm.openai_compatible_local_profiles import strata_model_profile, strata_model_profiles

logger = logging.getLogger(__name__)

SETTING_KEY = "aoidots.control_plane"
PROVIDER = "openai_compatible_local"
ControlMode = Literal["cloud", "local"]
ControlRole = Literal["desk"]
RuntimeState = Literal["idle", "starting", "ready", "busy", "unavailable"]
DEFAULT_ROLES: tuple[ControlRole, ...] = ("desk",)


class ControlSettings(BaseModel):
    mode: ControlMode = "cloud"
    model_id: str | None = "hy4-flash-sq-96"
    roles: tuple[ControlRole, ...] = DEFAULT_ROLES
    concurrency: Literal[1] = 1
    keep_warm: bool = True
    cloud_fallback: bool = True
    paused_harnesses: tuple[str, ...] = ()

    @field_validator("roles", mode="before")
    @classmethod
    def known_roles(cls, values: Any) -> Any:
        """Roles that no longer exist may still be saved."""
        return [value for value in values if value in DEFAULT_ROLES] if isinstance(values, (list, tuple)) else values

    @field_validator("paused_harnesses")
    @classmethod
    def validate_paused_harnesses(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values) or any(value not in ALL_EXECUTORS for value in values):
            raise ValueError("Unknown or duplicate AoiDots harness")
        return values


class LocalControlUnavailable(ConnectionError):
    """No local inference result was available to a management caller."""


class ControlRouteChanged(LocalControlUnavailable):
    """A queued request has not started and must resolve the policy again."""


def settings(config: Any) -> ControlSettings:
    try:
        return ControlSettings.model_validate(setting(config, SETTING_KEY, {}) or {})
    except ValidationError:
        logger.warning("Invalid persisted AoiDots control settings")
        return ControlSettings()


def selected_model(config: Any, policy: ControlSettings) -> str | None:
    """Use a saved Strata profile, or discover an already prepared profile."""
    from src.jobs.model_ledger import local_model_enabled, local_harness_visible
    if not local_harness_visible(config):
        return None
    if policy.model_id is not None:
        profile = strata_model_profile(policy.model_id)
        return profile["id"] if profile and local_model_enabled(config, PROVIDER, profile["id"]) else None

    from src.services.strata_runtime import strata_external, strata_settings

    current = setting(config, "llm_model")
    if strata_external(config):
        profile = strata_model_profile(current)
        return profile["id"] if profile and local_model_enabled(config, PROVIDER, profile["id"]) else None

    # Among prepared profiles prefer the existing operator selection, then
    # the largest context and highest-quality quantization within that family.
    profiles = sorted(
        strata_model_profiles(),
        key=lambda profile: (
            profile["id"] == current,
            profile["id"] == BASALT_MODEL_ID,
            profile["default_context_size"],
            profile["download_gb"],
        ),
        reverse=True,
    )
    for profile in profiles:
        if not local_model_enabled(config, PROVIDER, profile["id"]):
            continue
        try:
            runtime = strata_settings(config, model=profile["id"])
            if runtime["platform_supported"] and Path(runtime["config_path"]).is_file():
                return profile["id"]
        except (OSError, ValueError):
            continue
    return None


def keeps_runtime_warm(config: Any, model: str) -> bool:
    policy = settings(config)
    return bool(
        policy.mode == "local" and policy.keep_warm and policy.roles
        and not harness_paused(config, "local_llm", PROVIDER)
        and selected_model(config, policy) == model
    )


@dataclass(eq=False)
class _Waiter:
    model: str
    role: str | None
    ready: asyncio.Future[None]
    queued_at: float = field(default_factory=monotonic)


@dataclass
class _InferenceQueue:
    waiting: list[_Waiter] = field(default_factory=list)
    active: set[_Waiter] = field(default_factory=set)
    failure: tuple[str, str] | None = None

    def dispatch(self, config: Any) -> None:
        if not self.waiting:
            return
        policy = settings(config)
        model = selected_model(config, policy) if policy.mode == "local" else None
        for waiter in self.waiting[:]:
            if waiter.ready.done():
                self.waiting.remove(waiter)
            elif waiter.role is not None and (waiter.role not in policy.roles or waiter.model != model
                                              or harness_paused(config, "local_llm", PROVIDER)):
                self.waiting.remove(waiter)
                waiter.ready.set_exception(ControlRouteChanged("AoiDots control route changed while queued"))

        while self.waiting and len(self.active) < policy.concurrency:
            waiter = self.waiting[0]
            # Finish active requests for the old model before admitting
            # requests for a newly selected one.
            if self.active and any(item.model != waiter.model for item in self.active):
                break
            self.waiting.remove(waiter)
            self.active.add(waiter)
            waiter.ready.set_result(None)

    def release(self, config: Any, waiter: _Waiter) -> None:
        if waiter in self.waiting:
            self.waiting.remove(waiter)
        self.active.discard(waiter)
        self.dispatch(config)


_queues: WeakKeyDictionary[asyncio.AbstractEventLoop, _InferenceQueue] = WeakKeyDictionary()


def _queue() -> _InferenceQueue:
    return _queues.setdefault(asyncio.get_running_loop(), _InferenceQueue())


async def policy_changed(config: Any) -> None:
    from src.jobs import local_runtime_release

    _queue().dispatch(config)
    await local_runtime_release.recheck_idle_strata(config)


def pinned_model_slot(config: Any, provider: str, model: str):
    """役割の設定と別のモデルを使う呼び出しの順番取り。ローカル以外は待たない。"""
    if provider == PROVIDER and strata_model_profile(model) is not None:
        # The ordinary management-role assertion compares against a different configured model.
        return inference_slot(config, model)
    return nullcontext()


@asynccontextmanager
async def inference_slot(
    config: Any,
    model: str,
    *,
    role: str | None = None,
) -> AsyncIterator[None]:
    """Reserve a slot only for the real model call, including runtime readiness."""
    from src.jobs import local_runtime_release

    queue = _queue()
    waiter = _Waiter(model, role, asyncio.get_running_loop().create_future())
    queue.waiting.append(waiter)
    tracked = False
    try:
        queue.dispatch(config)
        await waiter.ready
        tracked = await local_runtime_release.note_attempt_started(config, PROVIDER, model)
        if role is not None:
            policy = settings(config)
            if (policy.mode != "local" or role not in policy.roles or model != selected_model(config, policy)
                    or harness_paused(config, "local_llm", PROVIDER)):
                raise ControlRouteChanged("AoiDots control route changed before generation")
        logger.info("AoiDots inference slot acquired: role=%s model=%s queue_ms=%.0f",
                    role, model, (monotonic() - waiter.queued_at) * 1000)
        yield
        queue.failure = None
    except Exception as exc:
        if waiter in queue.active and not isinstance(exc, ControlRouteChanged):
            from src.services.llm_engine_switch_service import local_selection_failure_reason
            queue.failure = (model, local_selection_failure_reason(exc))
        raise
    finally:
        if tracked:
            await local_runtime_release.note_attempt_finished(config, PROVIDER, model)
        queue.release(config, waiter)


async def run_local_control(
    config: Any,
    messages: list[dict],
    *,
    owner_user_id: str | None = None,
    session_id: str | None = None,
    telemetry_server: Any = None,
) -> str | None:
    """窓口でローカルモデルを使う回だけ順番を待つ。"""
    role = "desk"
    policy = settings(config)
    if policy.mode != "local" or role not in policy.roles:
        return None

    from .desk import RequiredContextTooLarge, _wire_desk_messages
    from src.llm.manager import create_llm_client_for_target
    from src.jobs import model_selection
    from src.services.turn_context import reset_turn_context, set_turn_context

    def blocked(model):
        return model_selection.dispatch_block_reason(model, role, model_selection.settings(config),
                                                     executor="local_llm", provider=PROVIDER)

    while policy.mode == "local" and role in policy.roles:
        if harness_paused(config, "local_llm", PROVIDER):
            if policy.cloud_fallback:
                return None
            raise LocalControlUnavailable("AoiDots のローカル実行手段は一時停止中です")
        model = selected_model(config, policy)
        try:
            if model is None:
                raise LocalControlUnavailable("Strata のセットアップ済みモデルが見つかりません")
            if blocked(model):
                raise LocalControlUnavailable("AoiDots local model is reserved for another role")
            async with inference_slot(config, model, role=role):
                if blocked(model):
                    raise ControlRouteChanged("AoiDots local model scope changed before dispatch")
                from .desk import _context_for_route, _build_messages, _ensure_context_fits, _confirmed_context_rejection
                from .cache_policy import cache_scope

                system, user = messages[0]["content"], messages[-1]["content"]
                context_policy, resolved, history = _context_for_route(
                    config, PROVIDER, model, system, user, messages[1:-1], None)
                active_messages = _build_messages(system, user, history)
                _ensure_context_fits(resolved, active_messages)
                token = set_turn_context(user_id=owner_user_id, session_id=session_id)
                try:
                    client = create_llm_client_for_target(
                        config,
                        provider=PROVIDER,
                        model=model,
                        effort="fast",
                        provider_options={"enable_tools": False, "lightweight_client": True},
                        allow_construction_fallback=False,
                    )
                    try:
                        client.set_session_context(user_id=owner_user_id)
                        client.current_session_id = session_id
                        async def generate():
                            from src.jobs.model_ledger import local_model_enabled

                            def check_ledger():
                                if blocked(model) or not local_model_enabled(config, PROVIDER, model):
                                    raise ControlRouteChanged("AoiDots control model was disabled before dispatch")

                            check_ledger()
                            try:
                                return await client.generate_control_text_async(
                                    _wire_desk_messages(active_messages),
                                    max_tokens=resolved.max_output_tokens,
                                )
                            except Exception as exc:
                                if len(active_messages) <= 2 or not _confirmed_context_rejection(exc):
                                    raise
                                reduced = [active_messages[0], active_messages[-1]]
                                check_ledger()
                                return await client.generate_control_text_async(
                                    _wire_desk_messages(reduced),
                                    max_tokens=resolved.max_output_tokens,
                                )

                        with cache_scope(context_policy, owner=owner_user_id, project=None, session=session_id,
                                         revision="control-v1", role=role):
                            if telemetry_server is None:
                                text = await generate()
                            else:
                                from .inference_telemetry import inference_record
                                async with inference_record(telemetry_server, owner=owner_user_id, session_id=session_id,
                                                            role=role, provider=PROVIDER,
                                                            model=model, effort="fast", harness="local_llm"):
                                    text = await generate()
                                    if not text.strip():
                                        raise LocalControlUnavailable("empty local control completion")
                    finally:
                        await client.cleanup()
                finally:
                    reset_turn_context(token)
                if not text.strip():
                    raise LocalControlUnavailable("Strata から応答を受け取れませんでした")
                logger.info("AoiDots control inference completed: role=%s model=%s", role, model)
                return text
        except ControlRouteChanged:
            policy = settings(config)
            continue
        except Exception as exc:
            from src.services.outbound_privacy_service import PrivacyReviewDenied

            if isinstance(exc, PrivacyReviewDenied):
                raise
            logger.warning("AoiDots local control failed: role=%s model=%s error=%s",
                           role, model, type(exc).__name__)
            current = settings(config)
            if current.mode == "local" and role in current.roles and not current.cloud_fallback:
                if isinstance(exc, RequiredContextTooLarge):
                    raise
                raise LocalControlUnavailable("AoiDots のローカル推論を実行できませんでした") from exc
            return None
    return None


class ControlRuntime(BaseModel):
    state: RuntimeState
    active: int
    queued: int
    error: str | None = None


async def runtime_status(config: Any, model: str | None) -> ControlRuntime:
    from src.jobs.model_ledger import disabled_message, route_disabled_by
    from src.services.llm_engine_switch_service import local_selection_failure_reason
    from src.services.strata_runtime import strata_readiness, strata_settings

    queue = _queue()
    active, queued = len(queue.active), len(queue.waiting)
    failure = queue.failure[1] if queue.failure and queue.failure[0] == model else None
    if model is None:
        policy = settings(config)
        reason = route_disabled_by(config, "local_llm", PROVIDER, policy.model_id) if policy.mode == "local" else None
        return ControlRuntime(state="unavailable", active=active, queued=queued,
                              error=disabled_message(reason) if reason else None)

    def probe() -> RuntimeState:
        status = strata_readiness(config, model=model)
        if status["ready"]:
            return "busy" if active else "ready"
        if active or status["status"] == "loading":
            return "starting"
        runtime = strata_settings(config, model=model)
        if runtime["auto_start"] and Path(runtime["config_path"]).is_file():
            return "unavailable" if failure else "idle"
        return "unavailable"

    try:
        state = await asyncio.to_thread(probe)
    except (OSError, ValueError) as exc:
        return ControlRuntime(state="unavailable", active=active, queued=queued,
                              error=local_selection_failure_reason(exc))
    return ControlRuntime(state=state, active=active, queued=queued,
                          error=failure if state == "unavailable" else None)
