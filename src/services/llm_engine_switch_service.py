"""Atomic LLM engine switch helper (staged config → client swap → persist)."""

from __future__ import annotations

from contextlib import nullcontext
import copy
import logging
import threading
from typing import Any

from ..services.model_roles_service import resolve_execution_main_route
from ..services.llm_model_catalog import build_llm_mode_state

logger = logging.getLogger(__name__)

_MISSING_CONFIG_VALUE = object()


def _config_value(config: Any, key: str, default: Any = None) -> Any:
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            direct = getter(key, _MISSING_CONFIG_VALUE)
        except TypeError:
            direct = _MISSING_CONFIG_VALUE
        if direct is not _MISSING_CONFIG_VALUE:
            return direct
    cursor = config
    for part in str(key).split("."):
        if isinstance(cursor, dict):
            if part not in cursor:
                return default
            cursor = cursor[part]
            continue
        value = getattr(cursor, part, _MISSING_CONFIG_VALUE)
        if value is _MISSING_CONFIG_VALUE:
            return default
        cursor = value
    return cursor


def _managed_local_runtime_scope(
    config: Any,
    *,
    provider: str,
    model: str,
    resolve_endpoint: bool = True,
) -> dict[str, str] | None:
    """Resolve the exact owned runtime scope for one local route."""

    if str(provider or "").strip().lower() != "openai_compatible_local":
        return None
    model_id = str(model or "").strip()
    if not model_id:
        return None
    from ..llm.openai_compatible_local_profiles import managed_local_runtime_for_model
    from .provider_runtime_ownership import provider_runtime_ownership

    runtime = managed_local_runtime_for_model(config, model_id)
    ownership = provider_runtime_ownership(
        "openai_compatible_local",
        config,
        model=model_id,
    )
    if ownership.endpoint_classification != "trusted_local":
        return None
    if not ownership.managed_runtime:
        # Candidate overlays can contain an explicit ``None`` for a legacy
        # llama setting while the route resolver has already classified the
        # loopback custom target as managed. Preserve that route decision,
        # but keep the explicit external sentinel and auto_start=false safe.
        if model_id.casefold() == "local-model":
            return None
        auto_start = _config_value(
            config,
            "openai_compatible_local.llama_cpp.auto_start",
            _MISSING_CONFIG_VALUE,
        )
        if auto_start is False:
            return None
        if runtime not in (None, "llama_cpp"):
            return None
    # Legacy/custom loopback llama-server selections predate typed profile
    # markers and therefore report ``runtime=None`` while still being
    # AoiTalk-managed. Keep them on the llama.cpp lifecycle boundary; the
    # explicit ``local-model`` external sentinel is already filtered above by
    # provider_runtime_ownership.
    runtime = runtime or "llama_cpp"
    if runtime not in {"llama_cpp", "freetoken", "strata", "basalt"}:
        return None
    scope: dict[str, str] = {"runtime": runtime, "model": model_id}
    if resolve_endpoint:
        try:
            from ..service_manager import _llama_cpp_generation_lease_identity

            identity = _llama_cpp_generation_lease_identity(config, model=model_id)
        except Exception:
            identity = None
        if identity is not None:
            scope["endpoint"] = str(identity[0])
    return scope


def switch_managed_local_runtime(
    config: Any,
    *,
    previous_provider: str,
    previous_model: str,
    next_provider: str,
    next_model: str,
    next_config: Any | None = None,
    force_restart: bool = False,
    timeout_seconds: float | None = None,
    stop_same_scope: bool = False,
    resolve_endpoints: bool = True,
    rollback_on_error: bool = True,
    defer_on_timeout: bool = False,
    wait_for_model_ready: bool = True,
    supersedable: bool = False,
) -> dict[str, Any]:
    """Stop/reuse/start only AoiTalk-owned local runtime processes.

    This is the synchronous worker boundary used by API/worker switch paths.
    It scopes stop operations to the previous endpoint, waits for both
    request and long-lived consumer leases, and never touches an external or
    operator-owned listener.  ``next_config`` is a staged overlay used only
    for resolving/starting the candidate route.

    ``supersedable`` marks the candidate start as a selection warm-up: a
    later selection, or a stop of this scope, cancels it while it is still
    loading.  A cancelled warm-up raises
    ``SharedRuntimeAcquisitionSuperseded`` without restoring the previous
    scope, because the newer selection owns the transition.
    """

    if resolve_endpoints:
        previous_scope = _managed_local_runtime_scope(
            config,
            provider=previous_provider,
            model=previous_model,
        )
    else:
        previous_scope = _managed_local_runtime_scope(
            config,
            provider=previous_provider,
            model=previous_model,
            resolve_endpoint=False,
        )
    candidate_config = next_config if next_config is not None else config
    if resolve_endpoints:
        next_scope = _managed_local_runtime_scope(
            candidate_config,
            provider=next_provider,
            model=next_model,
        )
    else:
        next_scope = _managed_local_runtime_scope(
            candidate_config,
            provider=next_provider,
            model=next_model,
            resolve_endpoint=False,
        )
    same_scope = bool(
        previous_scope
        and next_scope
        and previous_scope.get("runtime") == next_scope.get("runtime")
        and previous_scope.get("model") == next_scope.get("model")
        and previous_scope.get("endpoint") == next_scope.get("endpoint")
    )
    stopped = 0
    started = False
    from .. import service_manager
    from ..service_manager._shared_local_runtime import supersedable_route_warmup
    from ..shared_local_runtime.client import SharedRuntimeAcquisitionSuperseded

    try:
        if previous_scope and (not same_scope or stop_same_scope):
            stop_kwargs = {
                "timeout_seconds": timeout_seconds,
                "defer_on_timeout": defer_on_timeout,
            }
            if previous_scope.get("endpoint"):
                stop_kwargs.update(previous_scope)
            else:
                # Legacy managed selections may not expose a resolved
                # endpoint until launch-plan resolution. In that case use
                # runtime/model scope; consumer leases still protect every
                # active local consumer before termination.
                stop_kwargs.update(
                    {
                        "runtime": previous_scope["runtime"],
                        "model": previous_scope["model"],
                    }
                )
            stopped = service_manager.stop_owned_openai_compatible_local_servers_respecting_generation_leases(
                **stop_kwargs,
            )

        if next_scope:
            # Only an explicit route transition may cancel a previously
            # deferred API-away stop. Generic generation ensure calls never
            # cancel pending cleanup for a still-committed cloud route.
            try:
                from ..service_manager import _cancel_deferred_llama_cpp_stops
                from ..service_manager import _llama_cpp_generation_lease_identity

                next_identity = _llama_cpp_generation_lease_identity(
                    candidate_config,
                    model=str(next_scope["model"]),
                )
                if next_identity is not None:
                    _cancel_deferred_llama_cpp_stops(
                        endpoint=next_identity[0],
                        alias=next_identity[1],
                    )
            except Exception:
                logger.debug("deferred local runtime stop cancellation failed", exc_info=True)
            with supersedable_route_warmup() if supersedable else nullcontext():
                started = bool(
                    service_manager.ensure_openai_compatible_local_server(
                        candidate_config,
                        model=str(next_scope["model"]),
                        raise_on_launch_error=True,
                        force_restart=bool(force_restart),
                        **({"wait_for_model_ready": False}
                           if next_scope["runtime"] == "llama_cpp" and not wait_for_model_ready
                           else {}),
                    )
                )
    except SharedRuntimeAcquisitionSuperseded:
        raise
    except Exception as exc:
        # The transition is a worker-level transaction. If the candidate
        # startup fails after the old owned process was drained, immediately
        # restore that previous scope before surfacing the error to the API.
        restored = False
        if rollback_on_error and (stopped or (same_scope and force_restart)) and previous_scope:
            try:
                service_manager.ensure_openai_compatible_local_server(
                    config,
                    model=str(previous_scope["model"]),
                    raise_on_launch_error=False,
                    force_restart=False,
                )
                restored = True
            except Exception:
                logger.exception("Failed to restore previous managed local runtime")
        if restored:
            try:
                setattr(exc, "_managed_local_runtime_restored", True)
            except Exception:
                pass
        raise

    return {
        "stopped": int(stopped),
        "started": bool(started),
        "reused": bool(next_scope and same_scope and not force_restart),
        "previous_scope": previous_scope,
        "next_scope": next_scope,
    }


def stop_all_managed_local_runtimes(
    config: Any = None,
    *,
    lease_timeout_seconds: float = 5.0,
) -> dict[str, Any]:
    """Stop every running AoiTalk-managed local model server.

    This backs the header server panel's "ローカルLLMを停止" button: the
    operator does not pick a model, whatever managed runtime (Basalt,
    llama.cpp, Strata, freetoken) is currently up goes down.  Only
    AoiTalk-owned processes are tracked/stopped, so operator-owned external
    endpoints are never touched.  Generation leases are respected: a scope
    whose generation or consumer lease is still active is reported as
    ``busy`` instead of being killed, and the remaining idle scopes still
    stop.  Pending selection warm-ups are cancelled by the shared-runtime
    stop.

    Managed runtimes may outlive this backend across a restart, so the
    enumeration also reads the persisted ownership ledger (exact
    PID + create_time, the same restart-safe source the idle-release path
    uses) for processes this generation does not track in memory.
    Nothing running returns ``stopped == 0`` instead of failing, so the
    button is safe to press twice.
    """

    from .. import service_manager

    running: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def note(runtime: object, model: object) -> None:
        key = (str(runtime or "").strip(), str(model or "").strip())
        if not key[0] or key in seen:
            return
        seen.add(key)
        running.append({"runtime": key[0], "model": key[1]})

    try:
        processes = service_manager._owned_processes_for_scope()
    except Exception:
        logger.debug("owned local runtime enumeration failed", exc_info=True)
        processes = []
    for proc in processes or []:
        note(
            getattr(proc, "_aoi_local_runtime", ""),
            getattr(proc, "_aoi_local_model_alias", ""),
        )

    # Restart-inherited ownership: a managed runtime launched by a previous
    # backend generation is invisible to the in-memory list. Without the
    # ledger lookup the button reported "nothing running" while the
    # inherited server still held VRAM.
    live_pids: set[int] = set()
    for proc in processes or []:
        try:
            live_pids.add(int(getattr(proc, "pid", 0) or 0))
        except (TypeError, ValueError):
            continue
    inherited: list[dict[str, object]] = []
    try:
        inherited = [
            row
            for row in service_manager._find_owned_local_runtime_records()
            if int(row.get("pid") or 0) not in live_pids
        ]
    except Exception:
        logger.debug(
            "persisted owned local runtime enumeration failed", exc_info=True
        )
        inherited = []
    for row in inherited:
        note(row.get("runtime"), row.get("model"))

    stopped = 0
    stopped_scopes: list[dict[str, str]] = []
    stopped_keys: set[tuple[str, str]] = set()
    busy: list[dict[str, str]] = []

    def mark_stopped(runtime: str, model: str, count: int) -> None:
        nonlocal stopped
        stopped += int(count)
        key = (runtime, model)
        if key not in stopped_keys:
            stopped_keys.add(key)
            stopped_scopes.append({"runtime": runtime, "model": model})

    # One scoped stop per (runtime, model, endpoint) keeps an active
    # generation from blocking the stop of every other idle server; the
    # scoped path waits only on that scope's leases.
    scoped_seen: set[tuple[str, str, str]] = set()
    for proc in processes or []:
        runtime = str(getattr(proc, "_aoi_local_runtime", "") or "").strip()
        model = str(getattr(proc, "_aoi_local_model_alias", "") or "").strip()
        endpoint = str(
            getattr(proc, "_aoi_local_base_url", None)
            or getattr(proc, "_aoi_llama_cpp_base_url", "")
            or ""
        ).strip()
        scope_key = (runtime, model, endpoint)
        if scope_key in scoped_seen:
            continue
        scoped_seen.add(scope_key)
        scope: dict[str, str] = {}
        if runtime:
            scope["runtime"] = runtime
        if model:
            scope["model"] = model
        if endpoint:
            scope["endpoint"] = endpoint
        try:
            count = int(
                service_manager.stop_owned_openai_compatible_local_servers_respecting_generation_leases(
                    timeout_seconds=lease_timeout_seconds,
                    **scope,
                )
            )
        except service_manager._LlamaCppGenerationLeaseTimeout:
            if (runtime, model) in seen:
                busy.append({"runtime": runtime, "model": model})
            continue
        except Exception:
            logger.exception("owned local runtime stop failed for %s", scope)
            continue
        if count:
            mark_stopped(runtime, model, count)

    # Persisted-only scopes (launched by an earlier generation).
    for row in inherited:
        runtime = str(row.get("runtime") or "").strip()
        model = str(row.get("model") or "").strip()
        endpoint = str(row.get("endpoint") or "").strip()
        key = (runtime, model)
        if key in stopped_keys or any(
            item == {"runtime": runtime, "model": model} for item in busy
        ):
            continue
        leased = False
        try:
            if endpoint:
                leased = (
                    service_manager._peek_llama_cpp_lifecycle_lease(endpoint)[1] > 0
                )
        except Exception:
            logger.debug("lease peek failed for %s", endpoint, exc_info=True)
        if leased:
            busy.append({"runtime": runtime, "model": model})
            continue
        try:
            count = int(
                service_manager._stop_persisted_owned_local_runtime_records(
                    runtime=runtime or None,
                    model=model or None,
                    endpoint=endpoint or None,
                )
            )
        except Exception:
            logger.exception("persisted local runtime stop failed for %s", key)
            continue
        if count:
            mark_stopped(runtime, model, count)

    return {
        "stopped": int(stopped),
        "runtimes": stopped_scopes,
        "busy": busy,
    }


# Only pinned local selections are tracked. The shared runtime owns the
# process and leases, including when another worker performs the launch.
_selection_lock = threading.Lock()
_selection_workers: dict[str, threading.Thread] = {}
_selection_failures: dict[str, str] = {}


def local_selection_failure_reason(exc: Exception) -> str:
    """Keep the launcher's diagnostic without publishing paths or credentials."""
    from ..utils.startup_console import safe_startup_reason
    from .secret_patterns import HIGH_CONFIDENCE_API_TOKEN_RE

    reason = safe_startup_reason(exc).removesuffix(" See logs/models/basalt.log")
    if any(value in reason.casefold() for value in ("/", "\\", "authorization", "bearer ", "cookie")):
        return f"ローカルモデルの処理でエラーが発生しました（{type(exc).__name__}）。"
    return HIGH_CONFIDENCE_API_TOKEN_RE.sub("<redacted>", reason)


def local_selection_error(model: str) -> str:
    with _selection_lock:
        return _selection_failures.get(model, "Basalt の起動に失敗しました。")


def local_selection_state(config: Any, model: str, *, start: bool) -> str:
    from ..service_manager import basalt_runtime_state
    from ..llm.manager import TargetConfig

    with _selection_lock:
        worker = _selection_workers.get(model)
        if worker and worker.is_alive():
            return "starting"
    state = basalt_runtime_state(model)
    if state in {"not_installed", "ready", "starting"}:
        return state
    if not start:
        with _selection_lock:
            return "failed" if model in _selection_failures else state
    provider = "openai_compatible_local"
    target = TargetConfig(config, {
        "llm_provider": provider, "llm_model": model,
        "openai_compatible_local.model": model,
    })
    start_session_route_warmup(
        config, previous_provider="", previous_model="",
        next_provider=provider, next_model=model, next_config=target,
    )
    return "starting"


def start_session_route_warmup(config: Any, **switch_kwargs: Any) -> threading.Thread:
    """Run a session-route selection warm-up without holding the HTTP request.

    The WebUI serializes route saves per session, so a save that waited for a
    cold load kept the user's next selection queued until the obsolete model
    finished loading, and the supersede/stop cancellation could never reach
    it.  Selection may precede persistence. The warm-up continues
    here as a supersedable selection, and the next send keeps its own strict
    ensure path. The next status poll reports the launcher's failure.
    """

    from ..shared_local_runtime.client import SharedRuntimeAcquisitionSuperseded

    from ..llm.basalt_profile import is_basalt_model

    model = switch_kwargs.get("next_model", "")
    tracked = switch_kwargs.get("next_provider") == "openai_compatible_local" and is_basalt_model(model)

    def run() -> None:
        try:
            result = switch_managed_local_runtime(config, supersedable=True, **switch_kwargs)
            if tracked and not result["next_scope"]:
                with _selection_lock:
                    _selection_failures[model] = "このローカルモデルは自動起動の対象ではありません。"
        except SharedRuntimeAcquisitionSuperseded:
            logger.info(
                "Session route warm-up for %s was cancelled by a newer selection",
                switch_kwargs.get("next_model"),
            )
        except Exception as exc:
            if tracked:
                reason = local_selection_failure_reason(exc)
                with _selection_lock:
                    _selection_failures[model] = reason
            logger.warning(
                "Session route warm-up for %s failed; the next send retries it",
                switch_kwargs.get("next_model"),
                exc_info=True,
            )

    thread = threading.Thread(
        target=run,
        name="session-route-warmup",
        daemon=True,
    )
    if tracked:
        with _selection_lock:
            pending = _selection_workers.get(model)
            if pending and pending.is_alive():
                return pending
            _selection_failures.pop(model, None)
            _selection_workers[model] = thread
            thread.start()
    else:
        thread.start()
    return thread


class ConfigOverlay:
    """Read-only config view with staged dotted-key overrides."""

    def __init__(self, base: Any, changes: dict[str, Any]):
        self._base = base
        self._changes = changes

    def get(self, key: str, default: Any = None) -> Any:
        parts = key.split(".")
        value = _MISSING_CONFIG_VALUE
        staged_ancestor_found = False

        for depth in range(len(parts), 0, -1):
            ancestor_key = ".".join(parts[:depth])
            if ancestor_key not in self._changes:
                continue
            staged_ancestor_found = True
            value = copy.deepcopy(self._changes[ancestor_key])
            for part in parts[depth:]:
                if not isinstance(value, dict) or part not in value:
                    value = _MISSING_CONFIG_VALUE
                    break
                value = value[part]
            break

        if value is _MISSING_CONFIG_VALUE and not staged_ancestor_found:
            base_value = self._base.get(key, _MISSING_CONFIG_VALUE)
            if base_value is not _MISSING_CONFIG_VALUE:
                value = copy.deepcopy(base_value)

        child_prefix = f"{key}."
        child_changes = sorted(
            (
                (changed_key[len(child_prefix) :], changed_value)
                for changed_key, changed_value in self._changes.items()
                if changed_key.startswith(child_prefix)
            ),
            key=lambda item: item[0].count("."),
        )
        if child_changes:
            if not isinstance(value, dict):
                value = {}
            for child_key, child_value in child_changes:
                _set_dotted_mapping_value(
                    value,
                    child_key,
                    copy.deepcopy(child_value),
                )

        return default if value is _MISSING_CONFIG_VALUE else value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


def _set_dotted_mapping_value(
    mapping: dict[str, Any],
    key: str,
    value: Any,
) -> None:
    cursor = mapping
    parts = key.split(".")
    for part in parts[:-1]:
        child = cursor.get(part)
        if not isinstance(child, dict):
            child = {}
            cursor[part] = child
        cursor = child
    cursor[parts[-1]] = value


def _delete_dotted_mapping_value(mapping: dict[str, Any], key: str) -> None:
    cursor = mapping
    parts = key.split(".")
    parents: list[tuple[dict[str, Any], str]] = []
    for part in parts[:-1]:
        child = cursor.get(part)
        if not isinstance(child, dict):
            return
        parents.append((cursor, part))
        cursor = child
    cursor.pop(parts[-1], None)
    for parent, part in reversed(parents):
        child = parent.get(part)
        if isinstance(child, dict) and not child:
            parent.pop(part, None)
        else:
            break


def _delete_config_value(config: Any, key: str) -> None:
    for attribute in ("config", "values"):
        mapping = getattr(config, attribute, None)
        if isinstance(mapping, dict):
            _delete_dotted_mapping_value(mapping, key)
            return


def persist_config_changes(config: Any, changes: dict[str, Any]) -> None:
    if not changes:
        return

    live_mapping = getattr(config, "config", None)
    if isinstance(live_mapping, dict):
        from ..app_config_store import update_app_config_keys_sync

        if not update_app_config_keys_sync(changes):
            raise RuntimeError("Failed to persist LLM configuration")
        for key, value in changes.items():
            _set_dotted_mapping_value(live_mapping, key, copy.deepcopy(value))
        return

    previous_values = {
        key: config.get(key, _MISSING_CONFIG_VALUE) for key in changes
    }
    persisted_keys: list[str] = []
    try:
        for key, value in changes.items():
            if hasattr(config, "save_to_file"):
                if not config.save_to_file(key, value):
                    raise RuntimeError(f"Failed to persist {key}")
            else:
                config.set(key, value)
            persisted_keys.append(key)
    except Exception:
        for key in reversed(persisted_keys):
            old_value = previous_values[key]
            if old_value is _MISSING_CONFIG_VALUE:
                _delete_config_value(config, key)
                continue
            if hasattr(config, "save_to_file"):
                config.save_to_file(key, old_value)
            else:
                config.set(key, old_value)
        raise


def restore_llm_client(server: Any, old_client: Any) -> None:
    try:
        server.set_llm_client(old_client)
    except Exception:
        logger.exception("Failed to run hooks while restoring previous LLM client")
        server._llm_client = old_client


def resolve_execution_route_from_changes(
    config: Any,
    changes: dict[str, Any],
) -> dict[str, Any]:
    """Resolve the effective main route against staged config changes."""

    return resolve_execution_main_route(ConfigOverlay(config, changes))


def build_provider_model_config_changes(
    config: Any,
    *,
    provider: str,
    model: str,
    reasoning_effort: str | None = None,
    base_url: str | None = None,
    deployment: Any = None,
    extra_changes: dict[str, Any] | None = None,
    persist_manual_engine: bool = True,
) -> dict[str, Any]:
    """Build staged config changes for a provider/model switch."""

    config_changes: dict[str, Any] = dict(extra_changes or {})

    if not persist_manual_engine:
        return config_changes

    def _apply_config(key: str, next_value: Any) -> None:
        if deployment is not None and getattr(deployment, "fixed", False):
            return
        config_changes[key] = next_value

    _apply_config("llm_provider", provider)
    _apply_config("llm_model", model)
    _apply_config(
        "llm_selection_kind",
        "routing_profile" if provider == "routing-profile" else "static",
    )
    routing_profile_id = ""
    # edition:personal begin free-team
    if provider == "routing-profile":
        routing_profile_id = "free-team"
    # edition:personal end free-team
    _apply_config("routing_profile_id", routing_profile_id)
    provider_model_keys = {
        "sglang": "sglang.model",
        "ollama": "ollama.model",
        "openai_compatible_local": "openai_compatible_local.model",
        "openrouter": "openrouter.model",
        "codex-cli": "codex_cli.model",
        "claude-cli": "claude_cli.model",
        "antigravity-cli": "antigravity_cli.model",
        "grok-cli": "grok_cli.model",
        "gemini": "gemini.model",
        "openai": "openai.model",
        "kimi": "kimi.model",
        "deepseek": "deepseek.model",
        "deepinfra": "deepinfra.model",
    }
    model_key = provider_model_keys.get(provider)
    if model_key:
        _apply_config(model_key, model)

    if isinstance(base_url, str) and base_url.strip():
        if provider in {
            "ollama",
            "openrouter",
            "kimi",
            "deepseek",
            "deepinfra",
            "openai_compatible_local",
        }:
            _apply_config(f"{provider}.base_url", base_url.strip())
        elif provider == "sglang":
            _apply_config("sglang_base_url", base_url.strip())

    effort = str(reasoning_effort or "").strip()
    if effort:
        if provider == "codex-cli":
            _apply_config("codex_cli.reasoning_effort", effort)
        elif provider == "claude-cli":
            _apply_config("claude_cli.reasoning_effort", effort)
        elif provider == "kimi" and effort == "max":
            _apply_config("kimi.reasoning_effort", "max")
        elif provider == "deepseek" and effort in {"none", "high", "max"}:
            _apply_config("deepseek.reasoning_effort", effort)
        elif provider == "deepinfra" and effort in {"none", "low", "medium", "high"}:
            _apply_config("deepinfra.reasoning_effort", effort)

    return config_changes


def build_manual_engine_config_changes(
    config: Any,
    *,
    provider: str,
    model: str,
    reasoning_effort: str | None = None,
    base_url: str | None = None,
    deployment: Any = None,
    extra_changes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build persisted config changes for a manual engine switch."""

    return build_provider_model_config_changes(
        config,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        base_url=base_url,
        deployment=deployment,
        extra_changes=extra_changes,
        persist_manual_engine=True,
    )


async def apply_llm_runtime_switch(
    server: Any,
    *,
    persist_changes: dict[str, Any],
    provider: str,
    model: str,
    reasoning_effort: str | None = None,
    deployment: Any = None,
    compensate_local_server_switch: Any = None,
    broadcast_request: Any = None,
) -> dict[str, Any]:
    """Apply a runtime provider/model switch without persisting llm_provider/model."""

    from ..llm.manager import create_llm_client_for_target

    provider = str(provider or "").strip()
    model = str(model or "").strip()
    if not provider or not model:
        raise ValueError("provider and model are required")

    effort = str(reasoning_effort or "").strip()
    mode_overlay = ConfigOverlay(
        server.config,
        {**persist_changes, "llm_provider": provider, "llm_model": model},
    )
    try:
        from ..llm.route_billing import apply_main_route_billing

        client_config = apply_main_route_billing(mode_overlay, resolve_execution_main_route(mode_overlay))
        new_client = create_llm_client_for_target(
            client_config,
            provider=provider,
            model=model,
            effort=effort,
        )
        next_mode_state = build_llm_mode_state(mode_overlay, client=new_client)
        # Preserve an explicit no-mode state for known profiles that do not
        # advertise a reasoning/thinking contract.  The generic fast fallback
        # remains available for unknown external local-model profiles through
        # build_llm_mode_state itself, but must not be reintroduced here while
        # switching to a known non-reasoning profile.
        next_runtime_mode = str(next_mode_state.get("mode") or "").strip()
        if (
            next_mode_state.get("kind") == "response_mode"
            and hasattr(new_client, "set_llm_mode")
        ):
            new_client.set_llm_mode(next_runtime_mode)

        old_client = server._llm_client
        old_runtime_mode = server._current_llm_mode
        changes_to_persist = dict(persist_changes)
        changes_to_persist["llm_runtime_mode"] = next_runtime_mode

        try:
            server.set_llm_client(new_client)
        except Exception:
            restore_llm_client(server, old_client)
            raise
        try:
            persist_config_changes(server.config, changes_to_persist)
        except Exception:
            restore_llm_client(server, old_client)
            server._current_llm_mode = old_runtime_mode
            raise
    except Exception:
        if callable(compensate_local_server_switch):
            compensate_local_server_switch()
        raise

    server._current_llm_mode = next_runtime_mode

    if broadcast_request is not None:
        from ..api.broadcast_scope import broadcast_llm_state_change

        try:
            await broadcast_llm_state_change(
                server,
                broadcast_request,
                {
                    "type": "llm_engine_change",
                    "data": {"provider": provider, "model": model},
                },
            )
            await broadcast_llm_state_change(
                server,
                broadcast_request,
                {
                    "type": "llm_mode_change",
                    "data": next_mode_state,
                },
            )
        except Exception:
            logger.warning("Failed to broadcast LLM engine change", exc_info=True)

    logger.info("LLM engine switched to %s/%s", provider, model)
    return {
        "success": True,
        "provider": provider,
        "model": model,
        "runtime_mode": next_runtime_mode,
    }


async def apply_llm_engine_switch(
    server: Any,
    *,
    provider: str,
    model: str,
    reasoning_effort: str | None = None,
    config_changes: dict[str, Any] | None = None,
    deployment: Any = None,
    local_switch_in_progress: bool = False,
    compensate_local_server_switch: Any = None,
    broadcast_request: Any = None,
) -> dict[str, Any]:
    """Apply provider/model switch atomically with rollback on failure."""

    provider = str(provider or "").strip()
    model = str(model or "").strip()
    if not provider or not model:
        raise ValueError("provider and model are required")

    persist_changes = config_changes or build_manual_engine_config_changes(
        server.config,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        deployment=deployment,
    )

    return await apply_llm_runtime_switch(
        server,
        persist_changes=persist_changes,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        deployment=deployment,
        compensate_local_server_switch=compensate_local_server_switch,
        broadcast_request=broadcast_request,
    )


__all__ = [
    "ConfigOverlay",
    "apply_llm_engine_switch",
    "apply_llm_runtime_switch",
    "build_manual_engine_config_changes",
    "build_provider_model_config_changes",
    "persist_config_changes",
    "resolve_execution_route_from_changes",
    "restore_llm_client",
    "stop_all_managed_local_runtimes",
    "switch_managed_local_runtime",
]
