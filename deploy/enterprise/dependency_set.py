#!/usr/bin/env python3
"""Identity of the Enterprise dependency ZIP, independent of the source revision.

The dependency ZIP is reused while this identity stays the same. It binds only
what decides the ZIP content: the dependency definition files, the immutable
image and NodeSource pins, and the inference backends whose images it carries.
The target recomputes it before Docker runs, so this module is dependency-free
and Python 3.10 compatible.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable

from native_inputs import BOUND_INPUTS


FORMAT = "enterprise-dependency-inputs"
VERSION = 1
DEFAULT_BACKENDS = ("external",)
# Images that only one optional inference backend starts. "external" (the
# operator-owned router) needs none of them.
BACKEND_IMAGE_PINS = {
    "gemma-vllm": "gemma-vllm",
    "sglang-cuda": "sglang",
    "deepseek-llamacpp": "deepseek-llamacpp",
}
SUPPORTED_BACKENDS = ("external", *BACKEND_IMAGE_PINS)

_COMMON_DEFINITIONS = ("Dockerfile", "pyproject.toml", "docker/install-enterprise-system-deps.sh")
_NATIVE_DEFINITIONS = (
    "docker/ensure-https-apt-sources.sh",
    "deploy/enterprise/collect_offline_deps.py",
    *BOUND_INPUTS,
)
_LEGACY_DEFINITIONS = ("frontend/package.json", "frontend/package-lock.json")
# Any one of these marks a Rust/Solid source tree (never the legacy npm layout).
_NATIVE_MARKERS = ("Cargo.lock", "rust-toolchain.toml", "apps/web/package.json")

Reader = Callable[[str], "bytes | None"]


class DependencySetError(ValueError):
    """The source or handoff does not describe a complete dependency set."""


def normalize_backends(backends=None) -> list[str]:
    if backends is not None and not isinstance(backends, (list, tuple, set)):
        raise DependencySetError("inference backends must be a list")
    values = set(backends or DEFAULT_BACKENDS) | {"external"}
    unknown = sorted(str(value) for value in values - set(SUPPORTED_BACKENDS))
    if unknown:
        raise DependencySetError(f"unsupported inference backend: {', '.join(unknown)}")
    return sorted(values)


def select_image_pins(handoff: dict, backends=None) -> list[dict]:
    """Return the dependency/build-base pins that the selected backends need."""
    backends = normalize_backends(backends)
    rows = [
        row for row in handoff.get("image_pins", [])
        if isinstance(row, dict) and row.get("kind") in {"dependency", "build-base"}
    ]
    names = [row.get("name") for row in rows]
    if not rows or not all(isinstance(name, str) and name for name in names) or len(set(names)) != len(names):
        raise DependencySetError("handoff image pin set is missing or ambiguous")
    missing = sorted(
        BACKEND_IMAGE_PINS[backend] for backend in backends
        if backend != "external" and BACKEND_IMAGE_PINS[backend] not in names
    )
    if missing:
        raise DependencySetError(f"handoff has no image pin for the selected backend: {', '.join(missing)}")
    excluded = {pin for backend, pin in BACKEND_IMAGE_PINS.items() if backend not in backends}
    return [row for row in rows if row["name"] not in excluded]


def source_reader(source: Path) -> Reader:
    def read(relative: str) -> bytes | None:
        path = source / relative
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_bytes()

    return read


def definition_files(read: Reader) -> tuple[str, ...]:
    native = any(read(name) is not None for name in _NATIVE_MARKERS)
    return _COMMON_DEFINITIONS + (_NATIVE_DEFINITIONS if native else _LEGACY_DEFINITIONS)


def file_digests(read: Reader) -> dict[str, str]:
    digests = {}
    for relative in definition_files(read):
        data = read(relative)
        if data is None:
            raise DependencySetError(f"dependency definition is missing: {relative}")
        digests[relative] = hashlib.sha256(data).hexdigest()
    return digests


def dependency_inputs(read: Reader, handoff: dict, backends=None) -> dict:
    backends = normalize_backends(backends)
    node = (handoff.get("build_reproducibility") or {}).get("nodesource_setup") or {}
    return {
        "format": FORMAT,
        "version": VERSION,
        "platform": "linux/amd64",
        "backends": backends,
        "files": file_digests(read),
        "image_pins": {row["name"]: str(row.get("ref", "")) for row in select_image_pins(handoff, backends)},
        "nodesource_setup": {"url": str(node.get("url", "")), "sha256": str(node.get("sha256", ""))},
    }


def inputs_for_source(source: Path, handoff: dict, backends=None) -> dict:
    return dependency_inputs(source_reader(source), handoff, backends)


def dependency_key(inputs: dict) -> str:
    payload = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def differences(previous: dict | None, current: dict) -> list[str]:
    """Explain why two dependency identities differ (operator-facing)."""
    if not isinstance(previous, dict):
        return ["no previous dependency set is recorded"]
    result = []
    if previous.get("format") != current.get("format") or previous.get("version") != current.get("version"):
        result.append("dependency identity format changed")
    for label, key in (("dependency definition", "files"), ("image pin", "image_pins"),
                       ("NodeSource setup", "nodesource_setup")):
        before = previous.get(key) if isinstance(previous.get(key), dict) else {}
        after = current.get(key) or {}
        for name in sorted(set(before) | set(after)):
            if name not in before:
                result.append(f"{label} added: {name}")
            elif name not in after:
                result.append(f"{label} removed: {name}")
            elif before[name] != after[name]:
                result.append(f"{label} changed: {name}")
    if previous.get("backends") != current.get("backends"):
        result.append(f"inference backends changed: {previous.get('backends')} -> {current.get('backends')}")
    if previous.get("platform") != current.get("platform"):
        result.append("target platform changed")
    return result
