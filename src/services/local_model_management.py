"""Delete installed local model weights, safely.

Only registered profiles can be deleted, and only files resolved from the
profile's own managed location. Shared runtime executables are never
removed. Every target is re-validated after ``resolve()`` to stay inside
its model root, so a crafted model id or symlink cannot escape.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from src.llm.basalt_profile import basalt_pack, basalt_pack_key, is_basalt_model
from src.llm.openai_compatible_local_profiles import (
    freetoken_model_profile,
    llama_cpp_model_profile,
    strata_model_profile,
)
from src.services.local_llm_runtime_manager import ManagedLocalRuntimeManager

_SHARD_RE = re.compile(r"^(?P<prefix>.+)-(?P<index>\d{5})-of-(?P<count>\d{5})\.gguf$")


class LocalModelInUseError(RuntimeError):
    """The model is running or being prepared; deletion is refused."""


class LocalModelNotInstalledError(RuntimeError):
    """No deletable on-disk artifacts were found for the profile."""


def local_model_profile(model: str) -> tuple[str | None, dict[str, Any] | None]:
    model_id = str(model or "").strip()
    if is_basalt_model(model_id):
        key = basalt_pack_key(model_id)
        return "basalt", dict(basalt_pack(key)) if key else None
    for runtime, lookup in (
        ("strata", strata_model_profile),
        ("freetoken", freetoken_model_profile),
        ("llama_cpp", llama_cpp_model_profile),
    ):
        profile = lookup(model_id)
        if profile is not None:
            return runtime, profile
    return None, None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _check_not_in_use(config: Any, model_id: str, profile: dict[str, Any],
                      manager: ManagedLocalRuntimeManager) -> None:
    # An active prepare/download task owns the artifact tree.
    try:
        status = manager.status_for_poll(model_id)
    except Exception:
        status = {}
    if status and status.get("done") is False:
        raise LocalModelInUseError("インストール処理中のため削除できません")
    if is_basalt_model(model_id):
        try:
            from src.services.llm_engine_switch_service import local_selection_state

            state = local_selection_state(config, model_id, start=False)
        except Exception:
            state = ""
        if state in {"ready", "starting"}:
            raise LocalModelInUseError("起動中のため削除できません。停止してから削除してください")
    aliases = {
        model_id.casefold(),
        str(profile.get("served_alias") or "").casefold(),
    }
    try:
        from src.service_manager import _openai_compatible_local_processes

        processes = list(_openai_compatible_local_processes)
    except Exception:
        processes = []
    for process in processes:
        try:
            if process.poll() is not None:
                continue
        except Exception:
            continue
        alias = str(
            getattr(process, "_aoi_local_model_alias", "")
            or getattr(process, "_aoi_llama_cpp_model_alias", "")
            or ""
        ).strip().casefold()
        if alias and alias in aliases:
            raise LocalModelInUseError("起動中のため削除できません。停止してから削除してください")


def _delete_targets(targets: list[Path], roots: list[Path]) -> list[str]:
    """Delete validated files/dirs, deepest first. Returns removed names."""
    removed: list[str] = []
    unique: list[Path] = []
    seen: set[str] = set()
    for target in targets:
        key = str(target.resolve(strict=False)).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(target)
    for target in sorted(unique, key=lambda p: len(p.parts), reverse=True):
        if not target.exists() and not target.is_symlink():
            continue
        if target.is_symlink():
            raise LocalModelInUseError(f"シンボリックリンクのため削除を中止しました: {target.name}")
        if not any(
            target.resolve(strict=False) != root.resolve(strict=False)
            and _is_within(target, root)
            for root in roots
        ):
            raise LocalModelInUseError(f"モデル配置ディレクトリ外のため削除を中止しました: {target.name}")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        removed.append(target.name)
    return removed


def _basalt_targets(profile: dict[str, Any]) -> tuple[list[Path], list[Path]]:
    from src.llm.basalt_profile import configured_basalt_model_path

    path = configured_basalt_model_path(profile)
    if path.name != profile["filename"]:
        raise LocalModelInUseError("Basaltパックの配置を特定できません")
    marker = path.parent / profile["marker"]
    # Root is the pack directory's parent; only the pack file + receipt go.
    return [path, marker], [path.parent.parent]


def _llama_cpp_targets(
    manager: ManagedLocalRuntimeManager, model_id: str, profile: dict[str, Any]
) -> tuple[list[Path], list[Path]]:
    destination = manager._model_dir("llama_cpp", model_id, profile)
    root = manager._configured_llama_cpp_model_root(profile)
    directories = [destination]
    try:
        discovered = manager._discover_existing_llama_cpp_artifact(
            profile, verify_artifacts=False
        )
    except Exception:
        discovered = None
    if discovered is not None and discovered.parent != destination:
        directories.append(discovered.parent)
    _, filenames, _ = manager._llama_cpp_artifact_contract(profile)
    companions, _required = manager._llama_cpp_mtp_companion_contract(profile)
    auxiliaries = manager._llama_cpp_auxiliary_contract(profile)
    names = [
        *filenames,
        *companions,
        *(str(item["filename"]) for item in auxiliaries),
    ]
    targets: list[Path] = []
    for directory in directories:
        for name in names:
            candidate = directory / name
            if candidate.is_file() and not candidate.is_symlink():
                targets.append(candidate)
    return targets, [root]


def _freetoken_targets(
    manager: ManagedLocalRuntimeManager, model_id: str
) -> tuple[list[Path], list[Path]]:
    destination = manager._model_dir("freetoken", model_id)
    if destination.parent.name != "freetoken":
        raise LocalModelInUseError("FreeTokenモデルの配置を特定できません")
    return [destination], [destination.parent]


def _strata_targets(
    config: Any, model_id: str, profile: dict[str, Any]
) -> tuple[list[Path], list[Path]]:
    from src.services.strata_runtime import strata_prepared_config, strata_settings

    settings = strata_settings(config, model=model_id)
    roots: list[Path] = []
    for key in ("data_dir", "gguf_dir"):
        value = str(settings.get(key) or "").strip()
        if value:
            roots.append(Path(value))
    if not roots:
        raise LocalModelInUseError("Strataモデルの配置を特定できません")
    targets: list[Path] = []
    # Per-model data directory (name carries the model id): whole tree.
    for root in roots:
        if model_id.casefold() in root.name.casefold() and root.is_dir():
            targets.append(root)
            # Validate against the parent so the dir itself may be removed.
            roots.append(root.parent)
    # Artifact paths named by the prepared config, strictly under a root.
    try:
        prepared = strata_prepared_config(settings)
    except Exception:
        prepared = {}

    def walk(value: Any) -> None:
        if isinstance(value, str):
            candidate = Path(value)
            if not candidate.is_absolute():
                return
            if candidate.exists() and any(
                candidate.resolve(strict=False) != root.resolve(strict=False)
                and _is_within(candidate, root)
                for root in roots
            ):
                targets.append(candidate)
                match = _SHARD_RE.match(candidate.name)
                if match:
                    for index in range(1, int(match.group("count")) + 1):
                        shard = candidate.with_name(
                            f"{match.group('prefix')}-{index:05d}"
                            f"-of-{match.group('count')}.gguf"
                        )
                        if shard.is_file():
                            targets.append(shard)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(prepared)
    # The per-model generated config file (shared runtime stays).
    config_path = Path(str(settings.get("config_path") or ""))
    if config_path.is_file() and config_path.name == str(
        profile.get("config_filename") or ""
    ):
        targets.append(config_path)
        roots.append(config_path.parent)
    if not targets:
        raise LocalModelNotInstalledError(
            "削除対象のStrata成果物を特定できませんでした"
        )
    return targets, roots


def delete_local_model(
    config: Any,
    model: str,
    *,
    manager: ManagedLocalRuntimeManager | None = None,
) -> dict[str, Any]:
    """Delete one registered local model's weights. Raises on refusal."""
    model_id = str(model or "").strip()
    runtime, profile = local_model_profile(model_id)
    if runtime is None or profile is None:
        raise ValueError("登録済みローカルモデルではありません")
    canonical = str(profile.get("id") or model_id)
    manager = manager or ManagedLocalRuntimeManager(config)
    _check_not_in_use(config, canonical, profile, manager)
    if runtime == "basalt":
        targets, roots = _basalt_targets(profile)
    elif runtime == "llama_cpp":
        targets, roots = _llama_cpp_targets(manager, canonical, profile)
    elif runtime == "freetoken":
        targets, roots = _freetoken_targets(manager, canonical)
    else:
        targets, roots = _strata_targets(config, canonical, profile)
    existing = [t for t in targets if t.exists()]
    if not existing:
        raise LocalModelNotInstalledError("インストール済みファイルがありません")
    removed = _delete_targets(existing, roots)
    # Best-effort: drop the now-empty per-model llama.cpp directory.
    if runtime == "llama_cpp":
        try:
            manager._model_dir("llama_cpp", canonical, profile).rmdir()
        except OSError:
            pass
    from src.services.llm_model_catalog import remove_model_from_catalog_cache

    cache_removed = False
    try:
        cache_removed = remove_model_from_catalog_cache(canonical)
    except Exception:
        cache_removed = False
    return {
        "success": True,
        "model": canonical,
        "runtime": runtime,
        "removed": removed,
        "cache_removed": cache_removed,
        "installed": False,
    }
