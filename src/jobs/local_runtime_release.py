from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from src.jobs.team_composition import setting

logger = logging.getLogger(__name__)
IDLE_SECONDS = 0
RETRY_SECONDS = 0.5
RECHECKS = 60


@dataclass
class _State:
    active: int
    owned: bool
    task: asyncio.Task | None = None


_states: dict[tuple[str, str], _State] = {}
_lock = asyncio.Lock()


def _runtime(config: Any, provider: str, model: str) -> str | None:
    if provider != "openai_compatible_local" or not model:
        return None
    from src.llm.openai_compatible_local_profiles import managed_local_runtime_for_model
    runtime = managed_local_runtime_for_model(config, model)
    if runtime == "strata":
        from src.services.strata_runtime import strata_settings
        return runtime if strata_settings(config, model=model)["auto_start"] else None
    if runtime == "llama_cpp":
        # The release tracker must agree with the central ownership gate:
        # an operator-owned endpoint (auto_start=false in the persisted
        # config) is never ours to stop, even when per-model settings
        # resolution would default auto_start back to True after a switch.
        from src.services.provider_runtime_ownership import provider_runtime_ownership
        if not provider_runtime_ownership(provider, config, model=model).managed_runtime:
            return None
        from src.service_manager import _llama_cpp_settings
        return runtime if _llama_cpp_settings(config, model=model)["auto_start"] else None
    return runtime if runtime == "basalt" else None


def _endpoint(config: Any, runtime: str, model: str) -> str:
    if runtime == "basalt":
        from src.llm.basalt_profile import basalt_base_url
        return basalt_base_url(model)
    from src.service_manager import _llama_cpp_base_url
    return _llama_cpp_base_url(config, model=model)


def _running(config: Any, runtime: str, model: str) -> bool:
    if runtime == "strata":
        from src.services.strata_runtime import strata_readiness
        status = strata_readiness(config, model=model)
        return bool(status.get("running"))
    from src.service_manager import _owned_llama_cpp_process_at, _base_url_host_port, _is_port_open
    endpoint = _endpoint(config, runtime, model)
    host, port = _base_url_host_port(endpoint)
    return bool(_owned_llama_cpp_process_at(endpoint, model) or _is_port_open(host, port, timeout_seconds=0.2))


def _lease_count(config: Any, runtime: str, model: str) -> int:
    if runtime == "strata":
        from src.services.strata_runtime import _strata_lifecycle_lease_count
        return _strata_lifecycle_lease_count(config, model=model)
    from src.service_manager import _peek_llama_cpp_lifecycle_lease
    return _peek_llama_cpp_lifecycle_lease(_endpoint(config, runtime, model))[1]


def _lease_detail(config: Any, runtime: str, model: str) -> str:
    """Who still holds the endpoint (for the log only)."""
    try:
        from src.service_manager import _peek_llama_cpp_generation_lease, _peek_llama_cpp_runtime_consumer_lease
        if runtime == "strata":
            from src.services.strata_runtime import strata_base_url
            endpoint = strata_base_url(config, model=model)
        else:
            endpoint = _endpoint(config, runtime, model)
        return f"endpoint={endpoint} generation={_peek_llama_cpp_generation_lease(endpoint)[1]} consumer={_peek_llama_cpp_runtime_consumer_lease(endpoint)[1]}"
    except Exception as exc:
        return f"detail unavailable: {type(exc).__name__}"


def _owned(config: Any, runtime: str, model: str) -> bool:
    """Whether AoiTalk started this local runtime (in-memory or persisted across restart)."""
    try:
        endpoint = _endpoint(config, runtime, model)
    except Exception:
        endpoint = ""
    try:
        from src.service_manager import (
            _find_owned_local_runtime_records,
            _owned_processes_for_scope,
        )
        if _owned_processes_for_scope(runtime=runtime, model=model, endpoint=endpoint or None):
            return True
        if _find_owned_local_runtime_records(runtime=runtime, model=model, endpoint=endpoint or None):
            return True
    except Exception:
        logger.debug("local runtime ownership check failed", exc_info=True)
    return False


def _stop(config: Any, runtime: str, model: str) -> bool:
    stopped = False
    if runtime == "strata":
        from src.service_manager import stop_strata_server
        stopped = bool(stop_strata_server(config, model=model))
    else:
        from src.service_manager import stop_owned_openai_compatible_local_servers_respecting_generation_leases
        stopped = bool(stop_owned_openai_compatible_local_servers_respecting_generation_leases(
            runtime=runtime, model=model, timeout_seconds=0))
    if stopped:
        return True
    # Restart-persisted ownership: only stop if no lease is active and PID+create_time match.
    if _lease_count(config, runtime, model) > 0:
        raise RuntimeError(f"{runtime} runtime is still leased")
    try:
        endpoint = _endpoint(config, runtime, model)
    except Exception:
        endpoint = ""
    from src.service_manager import _stop_persisted_owned_local_runtime_records
    return bool(_stop_persisted_owned_local_runtime_records(
        runtime=runtime,
        model=model,
        endpoint=endpoint or None,
    ))


async def note_attempt_started(config: Any, provider: str, model: str) -> bool:
    try:
        async with _lock:
            runtime = _runtime(config, provider, model)
            if not runtime:
                return False
            key = (runtime, model)
            state = _states.get(key)
            if state is None:
                is_owned = await asyncio.to_thread(_owned, config, runtime, model)
                if not is_owned:
                    is_owned = not await asyncio.to_thread(_running, config, runtime, model)
                state = _State(0, is_owned)
                _states[key] = state
                logger.info("local runtime used by a job: %s (%s)", model,
                            "owned by AoiTalk" if state.owned else "was already running; it will be left running")
            elif not state.owned and await asyncio.to_thread(_owned, config, runtime, model):
                state.owned = True
            if state.task:
                state.task.cancel()
                state.task = None
            state.active += 1
            return True
    except Exception:
        logger.warning("local runtime start tracking failed", exc_info=True)
        return False


async def request_release(config: Any, provider: str, model: str) -> bool:
    """Trigger immediate release check after chat model switch, conversation close, or delete."""
    try:
        async with _lock:
            runtime = _runtime(config, provider, model)
            if not runtime:
                return False
            key = (runtime, model)
            state = _states.get(key)
            if state is None:
                if not await asyncio.to_thread(_owned, config, runtime, model):
                    return False
                state = _State(0, True)
                _states[key] = state
            elif not state.owned:
                if await asyncio.to_thread(_owned, config, runtime, model):
                    state.owned = True
                else:
                    return False
            if state.active or _kept_by_control(config, runtime, model):
                return False
            if state.task is None or state.task.done():
                state.task = asyncio.create_task(_release_after_idle(config, runtime, model, state))
            return True
    except Exception:
        logger.warning("local runtime release request failed", exc_info=True)
        return False


def _kept_by_control(config: Any, runtime: str, model: str) -> bool:
    if runtime != "strata":
        return False
    from src.aoidots.control_plane import keeps_runtime_warm

    return keeps_runtime_warm(config, model)


async def recheck_idle_strata(config: Any) -> None:
    """Resume ordinary idle release for a previously retained control model."""
    async with _lock:
        for (runtime, model), state in _states.items():
            if (runtime == "strata" and state.owned and not state.active
                    and state.task is None and not _kept_by_control(config, runtime, model)):
                state.task = asyncio.create_task(_release_after_idle(config, runtime, model, state))


async def note_attempt_finished(config: Any, provider: str, model: str) -> None:
    try:
        async with _lock:
            if provider != "openai_compatible_local":
                return
            key = next((key for key in _states if key[1] == model), None)
            state = _states.get(key) if key else None
            if not state:
                return
            runtime = key[0]
            state.active = max(0, state.active - 1)
            if not state.active:
                if not state.owned:
                    _states.pop(key, None)
                elif not _kept_by_control(config, runtime, model):
                    state.task = asyncio.create_task(_release_after_idle(config, runtime, model, state))
    except Exception:
        logger.warning("local runtime finish tracking failed", exc_info=True)


async def _release_after_idle(config: Any, runtime: str, model: str, state: _State) -> None:
    try:
        key = (runtime, model)
        # No fixed wait time: stop immediately once active users reach 0.
        # If an in-flight response/lease is still held, recheck until it finishes.
        for attempt in range(RECHECKS):
            delay = IDLE_SECONDS if (attempt == 0 or IDLE_SECONDS > 0) else RETRY_SECONDS
            if delay > 0:
                await asyncio.sleep(delay)
            async with _lock:
                if _states.get(key) is not state or state.active:
                    return
                if _kept_by_control(config, runtime, model):
                    state.task = None
                    return
                current = (setting(config, "llm_provider", "gpt-4o"), setting(config, "llm_model", "gpt-4o"))
                if current == ("openai_compatible_local", model):
                    logger.info("local runtime kept after job (it is the Chat model): %s", model)
                    break
                if _runtime(config, "openai_compatible_local", model) != runtime:
                    logger.info("local runtime kept after job (no longer managed): %s", model)
                    break
                # The stop function itself refuses while a response is being generated; a separate count taken
                # here disagreed with it in production and kept an idle server loaded.
                try:
                    stopped = await asyncio.to_thread(_stop, config, runtime, model)
                except RuntimeError as exc:
                    logger.info("local runtime still in use after job; checking again: %s (%s; %s)", model, exc,
                                await asyncio.to_thread(_lease_detail, config, runtime, model))
                    continue
                # The stop function's return value was False in production although the server was gone.
                gone = stopped or not await asyncio.to_thread(_running, config, runtime, model)
                logger.info("local runtime released after job: %s" if gone
                            else "local runtime not stopped after job (no process started by AoiTalk): %s", model)
                break
        async with _lock:
            if _states.get(key) is state and not state.active:
                _states.pop(key, None)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("local runtime release failed", exc_info=True)
