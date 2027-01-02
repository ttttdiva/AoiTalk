"""Agent execution paths, including work already opened under the old workspace layout."""
from __future__ import annotations

import functools
import os
from pathlib import Path

from src.runtime_paths import HOME_ROOT
from . import app_storage

LEGACY_AGENT_FOLDERS = {
    "jobs": "agent_jobs",
    "inputs": "agent_job_inputs",
    "internal": "agent_job_internal",
    "sessions": "_agent_sessions",
    # edition:personal begin personal-ai
    "muse": "_muse_chat",
    # edition:personal end personal-ai
}


@functools.lru_cache(maxsize=8)
def _data_root_for(configured: str | None) -> Path:
    location = Path((configured or "").strip() or "data").expanduser()
    return Path(os.path.abspath(HOME_ROOT / location))


def data_root() -> Path:
    return _data_root_for(os.environ.get("AOITALK_DATA_DIR"))


def agent_roots_cache_key() -> tuple[str | None, ...]:
    """Relative workspace defaults follow the working directory."""
    return os.environ.get("AOITALK_DATA_DIR"), os.environ.get("AOITALK_WORKSPACES_DIR"), os.getcwd()


@functools.lru_cache(maxsize=32)
def _agent_roots_for(area: str, key: tuple[str | None, ...]) -> tuple[Path, Path]:
    return _data_root_for(key[0]) / "agents" / area, app_storage.get_workspaces_root() / LEGACY_AGENT_FOLDERS[area]


def agent_roots(area: str) -> tuple[Path, Path]:
    return _agent_roots_for(area, agent_roots_cache_key())


def agent_path(area: str, *parts: str, previous: str | None = None) -> Path:
    """Continue an existing item in place. New items use the configured data root."""
    from src.jobs.workspace import assert_path_within_root

    canonical, legacy = agent_roots(area)
    target = canonical.joinpath(*parts)
    old = legacy.joinpath(*parts)
    if old.exists() and (not target.exists() or (previous and Path(previous).absolute() == old.absolute())):
        return assert_path_within_root(old, legacy)
    return assert_path_within_root(target, canonical)


def checkpoint_workspace_matches(saved: object, current: object) -> bool:
    """Match a verified checkpoint against the live workspace after a storage move."""
    if saved == current:
        return True
    if not isinstance(saved, dict) or not isinstance(current, dict):
        return False
    mappings = [agent_roots(area) for area in ("jobs", "inputs", "internal")]
    mappings.append((data_root() / "clients" / "engagements", app_storage.get_workspaces_root() / "_client_engagements"))

    def relocated(value: object) -> object:
        if not isinstance(value, str):
            return value
        path = Path(value)
        if not path.is_absolute() or ".." in path.parts or os.path.lexists(path):
            return value
        for new, old in mappings:
            if path.is_relative_to(old):
                target = new / path.relative_to(old)
                # A retained legacy path, alternate tree, or newly widened grant
                # cannot substitute for the checkpoint's recorded location.
                if target.exists() and target.resolve() == target:
                    return str(target)
        return value

    mapped = dict(saved)
    if "path" in mapped:
        mapped["path"] = relocated(mapped["path"])
    for key in ("allowed_paths", "write_paths"):
        if isinstance(mapped.get(key), list):
            mapped[key] = [relocated(value) for value in mapped[key]]
    return mapped == current
