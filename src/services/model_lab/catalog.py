"""試験場で選べるローカルモデルの一覧。判定はチャットのモデル一覧と同じものを使う。"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def sampling_defaults(model_id: str) -> dict[str, Any]:
    """profileが生成条件を指定するモデルだけ値を返す。"""
    from src.llm.openai_compatible_local_profiles import llama_cpp_model_profile

    profile = llama_cpp_model_profile(model_id) or {}
    if not profile.get("apply_sampling_defaults"):
        return {}
    values = profile.get("sampling_defaults") or {}
    return {key: values[key] for key in ("temperature", "top_p", "top_k") if key in values}


def launchable_models(config: Any) -> list[dict[str, Any]]:
    from src.services import llm_model_catalog as catalog

    return catalog._launchable_llama_cpp_models(
        config, catalog._static_models("openai_compatible_local")
    )


def remote_model_options(config: Any) -> list[dict[str, Any]]:
    """有効な API モデルおよび無料枠モデルを試験場の同じ欄で選べる形式で返す。"""
    from src.jobs.model_ledger import ledger, route_disabled_by

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    try:
        from src.services.chat_free_models import free_chat_model_rows

        for row in free_chat_model_rows(config):
            provider = str(row.get("provider") or "").strip()
            model_id = str(row.get("model") or "").strip()
            if not provider or not model_id or (provider, model_id) in seen:
                continue
            seen.add((provider, model_id))
            items.append({
                "id": f"remote:{provider}:{model_id}",
                "provider": provider,
                "model": model_id,
                "label": str(row.get("label") or model_id),
                "tier": "free",
                "disabled_by": route_disabled_by(config, "chat", provider, model_id),
            })
    except Exception:
        logger.debug("model lab: free chat models unavailable", exc_info=True)

    try:
        for entry in ledger(config):
            if not entry.enabled:
                continue
            route = dict(entry.route or {})
            if route.get("kind") != "llm":
                continue
            provider = str(route.get("provider") or "").strip()
            model_id = str(route.get("model") or "").strip()
            if not provider or not model_id:
                continue
            if provider in {"openai_compatible_local", "ollama", "lmstudio", "sglang", "vllm"}:
                continue
            if provider.endswith("-cli"):
                continue
            if (provider, model_id) in seen:
                continue
            seen.add((provider, model_id))
            cost_tier = str(entry.cost_tier or "").lower()
            tier = "free" if cost_tier in {"free", "complimentary", "free_tier"} else "api"
            items.append({
                "id": f"remote:{provider}:{model_id}",
                "provider": provider,
                "model": model_id,
                "label": str(entry.label or model_id),
                "tier": tier,
                "disabled_by": route_disabled_by(config, "chat", provider, model_id),
            })
    except Exception:
        logger.debug("model lab: ledger API models unavailable", exc_info=True)

    return items


def model_options(config: Any, *, core: Any = None, records_root: Any = None) -> dict[str, Any]:
    """導入済みモデル・API/無料枠モデル・常駐状況・空きVRAM。ファイルを読むだけで何も起動しない。"""
    from src.jobs.model_ledger import route_disabled_by
    from . import records
    from .runtime import LabRuntimeError, _status_rows, estimate_required_vram_gb, query_free_vram_gb, run_config

    if core is None:
        from src import service_manager as core
    resident = {row.get("profile_id") for row in _status_rows()}
    models = []
    registered_paths: list[str] = []
    for option in launchable_models(config):
        model_id = str(option.get("id") or "")
        runtime_name = core.managed_local_runtime_for_model(config, model_id)
        required = None
        try:
            overlay, _ = run_config(config, {"id": model_id}, core)
            if runtime_name == "llama_cpp":
                settings = core._llama_cpp_settings(
                    overlay, model=model_id, is_windows=core._IS_WINDOWS
                )
                resolved_path = str(settings.get("model_path") or "").strip()
                if resolved_path:
                    registered_paths.append(resolved_path)
            if core._IS_WINDOWS or option.get("server") != "basalt":
                required, _ = estimate_required_vram_gb(overlay, model_id, core)
        except LabRuntimeError:
            logger.debug("model lab: VRAM estimate unavailable for %s", model_id, exc_info=True)
        except Exception:
            logger.warning("model lab: VRAM estimate failed for %s", model_id, exc_info=True)
        models.append({
            "id": model_id,
            "disabled_by": route_disabled_by(config, "local_llm", "openai_compatible_local", model_id),
            "label": str(option.get("label") or model_id),
            "runtime": runtime_name,
            "resident": model_id in resident,
            "required_vram_gb": required,
            "sampling_defaults": sampling_defaults(model_id),
        })
    return {
        "disabled_by": route_disabled_by(config, "local_llm", "openai_compatible_local", None),
        "models": models,
        "remote_models": remote_model_options(config),
        "custom_models": records.custom_models(records_root, registered_paths=registered_paths),
        "free_vram_gb": query_free_vram_gb(),
    }
