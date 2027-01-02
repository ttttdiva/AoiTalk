"""Seal and verify the native Linux application inside the pinned image."""

from __future__ import annotations

import hashlib
from importlib import machinery, util
import json
import os
from pathlib import Path
import platform
import re
import stat
import struct
import sys
import sysconfig


LIBRARY = "libaoitalk_native.so"
NAME = "aoitalk_native"
DEPLOYMENT = Path("/opt/aoitalk-native")
POLICY = re.compile(
    r"/api/(?:personal-|personal/clip-intake(?:/|$)|(?:auth/login/mobile|auth/refresh|mobile|mobile-voice|sync|"
    r"crawler|remote-servers|aoidots|mcp|rig-production|"
    # edition:personal begin sns
    r"operations/media|"
    # edition:personal end sns
    r"characters/manage/[^/]+/(?:voice-assets|rig)|google-calendar|webex|"
    r"tasks/[^/]+/google-calendar-event|"
    r"tts|docs/supertag-apps/music/search)(?![A-Za-z0-9_-]))"
)
POLICIES = [POLICY]
# edition:personal begin voice
POLICIES.append(re.compile(r"/api/(?:voice-sessions|live-voice)(?![A-Za-z0-9_-])"))
# edition:personal end voice
# edition:personal begin media
POLICIES.append(re.compile(r"/api/comfyui(?![A-Za-z0-9_-])"))
# edition:personal end media
# edition:personal begin character
# 任意モジュールを含む木では、その私的経路もクライアントから締め出す。
POLICIES.append(re.compile(r"/api/conversations/[^/]+/character-engine(?![A-Za-z0-9_-])"))
# edition:personal end character


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity() -> dict:
    return {
        "os": sys.platform,
        "machine": platform.machine(),
        "bits": struct.calcsize("P") * 8,
        "python": sys.implementation.cache_tag,
        "abi": sysconfig.get_config_var("SOABI"),
        "profile": "enterprise",
    }


def _regular(path: Path) -> None:
    for component in (path, *path.parents):
        if component.is_symlink():
            raise ValueError("linked native product")
    if not path.is_file():
        raise ValueError("missing native product")


def _files(root: Path) -> dict:
    names = [LIBRARY]
    for file in (root / "client").rglob("*"):
        if file.is_symlink():
            raise ValueError("linked native asset")
        if file.is_dir():
            continue
        name = file.relative_to(root).as_posix()
        if name not in {"client/index.html", "client/aoitalk.svg"} and (
            not name.startswith("client/assets/")
            or file.suffix.lower()
            not in {
                ".js",
                ".css",
                ".png",
                ".svg",
                ".webp",
                ".jpg",
                ".gif",
                ".woff",
                ".woff2",
                ".wasm",
                ".ico",
                ".jpeg",
            }
        ):
            raise ValueError("unexpected client output")
        if file.name.startswith("personal-") or file.name.startswith("characters-"):
            raise ValueError("private UI chunk in Enterprise")
        if file.suffix == ".js":
            text = file.read_text(encoding="utf-8")
            if any(policy.search(text) for policy in POLICIES):
                raise ValueError("excluded HTTP surface in Enterprise")
        names.append(name)
    for name in (*names, "client/index.html", "client/aoitalk.svg"):
        _regular(root / name)
    entry = (root / "client/index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="\./(assets/[^"]+)"', entry)
    if not any(ref.endswith(".js") for ref in refs) or not any(
        ref.endswith(".css") for ref in refs
    ):
        raise ValueError("missing Web entry")
    if any("client/" + ref not in names for ref in refs):
        raise ValueError("missing Web asset")
    return {name: sha(root / name) for name in sorted(names)}


def _sources(root: Path) -> dict:
    files = [
        root / name
        for name in (
            "main.py",
            "pyproject.toml",
            "Cargo.toml",
            "Cargo.lock",
            "rust-toolchain.toml",
            "frontend/src/lib/api-types.gen.ts",
            "deploy/enterprise/native_inputs.py",
            "deploy/enterprise/native_image.py",
        )
    ]
    files.extend((root / "src").rglob("*.py"))
    for name in (
        "crates",
        "apps/server",
        "apps/supervisor",
        "apps/browser",
        "apps/web",
        "resources/chat-background",
    ):
        folder = root / name
        if not folder.is_dir() or folder.is_symlink():
            raise ValueError("missing native image source")
        for directory, children, names in os.walk(folder, followlinks=False):
            parent = Path(directory)
            children[:] = [
                part
                for part in children
                if part not in {"node_modules", "dist", "coverage"}
            ]
            if any((parent / child).is_symlink() for child in children):
                raise ValueError("linked native image source")
            files.extend(parent / child for child in names)
    for file in files:
        _regular(file)
    return {file.relative_to(root).as_posix(): sha(file) for file in files}


def seal(root: Path, source: Path) -> None:
    manifest = {
        "format": 1,
        "runtime": identity(),
        "files": _files(root),
        "source": _sources(source),
    }
    data = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    with (root / "manifest.json").open("xb") as stream:
        stream.write(data)


def verify(root: Path, source: Path) -> None:
    expected = {
        "AOITALK_NATIVE_LIBRARY": str(root / LIBRARY),
        "AOITALK_NATIVE_STATIC_DIR": str(root / "client"),
        "AOITALK_NATIVE_WEB_ADDR": "0.0.0.0:3002",
        "AOITALK_WEB_PORT": "3000",
        "AOITALK_WEB_HOST": "0.0.0.0",
        "AOITALK_PROFILE": "enterprise",
        "AIVTUBER_ENV": "enterprise",
        "AOITALK_DOCKER": "1",
    }
    if any(os.environ.get(k) != v for k, v in expected.items()):
        raise ValueError("invalid runtime selection")
    if os.environ.get("AOITALK_PUBLIC_BASE_PATH", "/") not in {"/", "/at", "/at/"}:
        raise ValueError("invalid Enterprise public mount")
    for item in (root, *root.rglob("*")):
        info = item.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
        ):
            raise ValueError(
                "runtime paths must be immutable to the application account"
            )
    if set(p.name for p in root.iterdir()) != {LIBRARY, "client", "manifest.json"}:
        raise ValueError("unexpected native product")
    if (
        sys.platform != "linux"
        or platform.machine() != "x86_64"
        or struct.calcsize("P") != 8
    ):
        raise ValueError("unsupported architecture")
    metadata = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if metadata != {
        "format": 1,
        "runtime": identity(),
        "files": _files(root),
        "source": _sources(source),
    }:
        raise ValueError("native runtime fingerprint mismatch")
    loader = machinery.ExtensionFileLoader(NAME, str(root / LIBRARY))
    spec = util.spec_from_loader(NAME, loader)
    module = util.module_from_spec(spec)
    loader.exec_module(module)
    for name in (
        "bind_http",
        "project_character",
        "prepare_character_analysis",
        "run_managed_browser",
        "workspace_schema",
    ):
        if not callable(getattr(module, name, None)):
            raise RuntimeError("incomplete native module")


if __name__ == "__main__":
    try:
        verify(DEPLOYMENT, Path("/app"))
    except Exception as error:
        raise SystemExit(
            f"Enterprise native runtime verification failed ({type(error).__name__})"
        ) from None
