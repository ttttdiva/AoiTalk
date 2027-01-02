"""Pinned Basalt OpenAI-compatible endpoints and model distributions.

Each Basalt pack is an independent loopback endpoint with its own
port, so several packs can be prepared side by side. Only one should be served at a
time on a single GPU."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from src.runtime_paths import HOME_ROOT

BASALT_VERSION = "0.10.0"
BASALT_RELEASE = f"basalt-v{BASALT_VERSION}-windows-x64.zip"
BASALT_RELEASE_URL = f"https://github.com/jesdga95/basalt/releases/download/v{BASALT_VERSION}/{BASALT_RELEASE}"
BASALT_RELEASE_SHA256 = "4b73a23ae413702caa71bf60c27fcbc089a5cdb1756b135b4dc9d1ab848a19b6"
BASALT_RELEASE_BYTES = 98286673

# pack key -> distribution. `root_env` names an optional model-root override;
# without it the effective llama.cpp model root (F:\AI\models\Cold_F\llm) is used.
BASALT_PACKS: dict[str, dict[str, Any]] = {
    # edition:personal begin personal
    "qwen4": {
        "id": "qwen4-35b-a3b-sc117-basalt-nvfp4",
        "label": "Basalt / Qwen4-35B-A3B SC117 NVFP4 (Vision)",
        "repository": "SC117/Qwen4-35B-A3B-abliterated-Basalt",
        "revision": "3dc21d5a46327ffbcfd1523203e78be3a3b291d3",
        "filename": "Qwen4-35B-A3B-abliterated-NVFP4.basalt",
        "sha256": "75c5399dafda59944137ffc470882b0e9fb006957697ee32deadefb84ed36edf",
        "bytes": 34384266513,
        "subdir": "SC117-Qwen4-35B-A3B",
        "marker": ".verified-basalt-nvfp4.json",
        "root_env": "AOITALK_BASALT_MODEL_ROOT",
        "port": 8107,
        "engine": {"ple-io": "ram"},
        "kv": "int8",
        "context_length": 32768,
    },
    "glimmer15": {
        # Standard Glimmer slot. The model id is kept stable across pack
        # swaps so saved selections and chat inheritance keep pointing at
        # the standard Glimmer; the label names the actual pack. Since
        # 2026-12-24 this is the mehultex edit of Meta's official NVFP4
        # weights (78 tensors), chosen over the sandpies OpenUncensored
        # GPTQ pack in A/B (speed, character, RP). Rollback pack below.
        "id": "muse-glimmer-1.5-30b-openuncensored-basalt-nvfp4",
        "label": "Basalt / Muse Glimmer 1.5 30B Uncensored mehultex NVFP4 (Vision)",
        "repository": "mehultex/Muse-Glimmer-1.5-30B-Uncensored-Basalt",
        "revision": "01e5f34cd5c4e762292a3bda809156a855ff8e39",
        "filename": "Muse-Glimmer-1.5-30B-Uncensored-NVFP4.basalt",
        "sha256": "af01bf2e46876b82bb15748ad3ed567d9dc2ecad39d65f3cc79190ed3f001917",
        "bytes": 19307681452,
        "subdir": "Muse-Glimmer-1.5-30B-Uncensored-mehultex",
        "marker": ".verified-basalt-glimmer15-mehultex-nvfp4.json",
        "root_env": "AOITALK_BASALT_MODEL_ROOT",
        "port": 8108,
        # DFlash 2 drafter is inside the pack; spec 16 is Basalt's Glimmer
        # default, pinned here so drafting stays on. media-cache keeps
        # encoded images across requests.
        "engine": {"spec": 16, "media-cache": True},
        "kv": "int8",
        "context_length": 262144,
    },
    "glimmer15-sandpies": {
        # Rollback pack: the previous standard (sandpies OpenUncensored
        # GPTQ NVFP4), kept selectable under its own id after the
        # 2026-12-24 swap to mehultex above.
        "id": "muse-glimmer-1.5-30b-openuncensored-sandpies-basalt-nvfp4",
        "label": "Basalt / Muse Glimmer 1.5 30B OpenUncensored sandpies NVFP4 (Vision・旧)",
        "repository": "sandpies/Muse-Glimmer-1.5-30B-OpenUncensored-Calib-NVFP4-Basalt",
        "revision": "740c4f9cbd983df5f76e5a5710fee7693df3fe4d",
        "filename": "Muse-Glimmer-1.5-30B-Uncensored-gptq-NVFP4.basalt",
        "sha256": "918b357ecae672b2aa6f2a18837d2cb80169e91f3d87daff33ae47497a02fec0",
        "bytes": 19307681454,
        "subdir": "Muse-Glimmer-1.5-30B-OpenUncensored",
        "marker": ".verified-basalt-glimmer15-openuncensored-nvfp4.json",
        "root_env": "AOITALK_BASALT_MODEL_ROOT",
        "port": 8109,
        "engine": {"spec": 16, "media-cache": True},
        "kv": "int8",
        "context_length": 262144,
    },
    # edition:personal end personal
}
DEFAULT_PACK = "qwen4"

# Backward-compatible names for the default (Qwen4) pack. A distribution may
# carry no pinned pack at all; the names are then empty.
_DEFAULT = BASALT_PACKS.get(DEFAULT_PACK, {})
BASALT_MODEL_ID = _DEFAULT.get("id", "")
BASALT_MODEL_REPOSITORY = _DEFAULT.get("repository", "")
BASALT_MODEL_REVISION = _DEFAULT.get("revision", "")
BASALT_MODEL_FILENAME = _DEFAULT.get("filename", "")
BASALT_MODEL_SHA256 = _DEFAULT.get("sha256", "")
BASALT_MODEL_BYTES = _DEFAULT.get("bytes", 0)
BASALT_PORT = _DEFAULT.get("port", 8107)
BASALT_BASE_URL = f"http://127.0.0.1:{BASALT_PORT}/v1"

_BY_ID = {pack["id"]: key for key, pack in BASALT_PACKS.items()}


def basalt_pack_key(model: str | None) -> str | None:
    return _BY_ID.get(str(model or "").strip().casefold())


def is_basalt_model(model: str | None) -> bool:
    return basalt_pack_key(model) is not None


def basalt_pack(key: str) -> dict[str, Any]:
    return BASALT_PACKS[key]


def basalt_base_url(model: str | None = None) -> str:
    key = basalt_pack_key(model) or DEFAULT_PACK
    return f"http://127.0.0.1:{BASALT_PACKS.get(key, {}).get('port', BASALT_PORT)}/v1"


def basalt_model_option(platform_name: str | None = None, key: str = DEFAULT_PACK) -> dict[str, Any] | None:
    # The pinned distribution is Windows x64. Do not offer it on other platforms.
    if not str(platform_name or sys.platform).lower().startswith("win"):
        return None
    pack = BASALT_PACKS.get(key)
    if pack is None:
        return None
    return {
        "id": pack["id"],
        "label": pack["label"],
        "description": f"RTX 50 series / Basalt v{BASALT_VERSION}. OpenAI-compatible endpoint; starts on selection.",
        "base_url": basalt_base_url(pack["id"]),
        "server": "basalt",
        "server_label": "Basalt",
        "supports_reasoning": True,
        "supports_tools": True,
        "supports_media": True,
        "media": {"image": True, "audio": False},
        "image": True,
        "context_length": pack["context_length"],
    }


def basalt_model_options(platform_name: str | None = None) -> list[dict[str, Any]]:
    return [option for key in BASALT_PACKS if (option := basalt_model_option(platform_name, key))]


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def verify(path: Path, expected: str, size: int | None = None) -> None:
    if not path.is_file() or (size is not None and path.stat().st_size != size):
        raise RuntimeError(f"Missing or incomplete artifact: {path}")
    if sha256(path) != expected:
        raise RuntimeError(f"SHA-256 mismatch: {path}")


def model_path(root: Path, pack: dict[str, Any]) -> Path:
    return root / "basalt" / pack["subdir"] / pack["filename"]


def configured_basalt_model_path(pack: dict[str, Any], *, create: bool = False) -> Path:
    from src.services.local_llm_paths import resolve_llama_cpp_model_root

    override = os.environ.get(pack["root_env"], "").strip()
    root = resolve_llama_cpp_model_root(None, explicit=override or None, create=create).path
    return model_path(root, pack)


def runtime_path(root: Path) -> Path:
    return root / "basalt" / f"v{BASALT_VERSION}"


def load_storage_environment() -> None:
    # Only read the storage-related settings, not provider credentials.
    from dotenv import dotenv_values

    values = dotenv_values(HOME_ROOT / ".env")
    for key in (
        "LLAMA_CPP_MODEL_ROOT",
        "AOITALK_LLAMA_CPP_MODEL_ROOT",
        "AOITALK_REQUIRE_EXTERNAL_LLM_MODEL_ROOT",
        "AOITALK_LOCAL_LLM_RUNTIME_ROOT",
        "AOITALK_BASALT_MODEL_ROOT",
        "AOITALK_BASALT_DEEPSEEK_MODEL_ROOT",
    ):
        if values.get(key) and key not in os.environ:
            os.environ[key] = str(values[key])


def cuda_environment() -> dict[str, str]:
    env = dict(os.environ)
    root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA GPU Computing Toolkit" / "CUDA"
    candidates = []
    for key, value in env.items():
        if key.startswith("CUDA_PATH_V13_") and value:
            candidates.append(Path(value))
    if root.is_dir():
        candidates.extend(root.glob("v13.*"))
    for path in sorted(set(candidates), key=str, reverse=True):
        for folder in (path / "bin" / "x64", path / "bin"):
            if all((folder / name).is_file() for name in ("cudart64_13.dll", "cublas64_13.dll", "cublasLt64_13.dll")):
                env["PATH"] = str(folder) + os.pathsep + env.get("PATH", "")
                return env
    raise RuntimeError("CUDA 13 x64 runtime and cuBLAS DLLs not found.")


def executable_at(runtime: Path) -> Path:
    paths = list(runtime.glob("bin/basalt.exe")) + list(runtime.glob("*/bin/basalt.exe"))
    if (runtime / "basalt.exe").is_file():
        paths.append(runtime / "basalt.exe")
    if len(paths) != 1:
        raise RuntimeError("Basalt executable not found uniquely. Run runtime preparation.")
    return paths[0]


def server_python(exe: Path) -> Path:
    distribution = exe.parent.parent if exe.parent.name.lower() == "bin" else exe.parent
    return distribution / ".venv" / "Scripts" / "python.exe"


def verify_model(path: Path, pack: dict[str, Any], *, force: bool = False) -> None:
    if not path.is_file() or path.stat().st_size != pack["bytes"]:
        raise RuntimeError(f"Basalt model not fully downloaded: {path}")
    marker = path.parent / pack["marker"]
    expected = {
        "name": path.name,
        "sha256": pack["sha256"],
        "size": path.stat().st_size,
        "mtime_ns": path.stat().st_mtime_ns,
    }
    if not force and marker.is_file():
        try:
            if json.loads(marker.read_text(encoding="utf-8")) == expected:
                return
        except (OSError, ValueError):
            pass
    verify(path, pack["sha256"], pack["bytes"])
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(json.dumps(expected), encoding="utf-8")
    temporary.replace(marker)


def build_config(path: Path, pack: dict[str, Any], context: int = 32768, gpu: int = 0) -> dict[str, Any]:
    if context <= 0 or gpu < 0:
        raise ValueError("Invalid context or GPU index.")
    return {
        "version": 2,
        "models": [
            {
                "model": str(path.resolve()),
                "alias": pack["id"],
                "gpu": gpu,
                "kv": pack["kv"],
                "max-context": context,
                "vision": "dynamic",
            }
        ],
        # Cold_F may be a rotational disk. Qwen4 keeps its PLE table in RAM, not
        # random reads against the model drive. Drafting uses upstream defaults.
        "engine": dict(pack["engine"]),
        "server": {"host": "127.0.0.1", "port": pack["port"]},
    }


def base_url(pack: dict[str, Any]) -> str:
    return f"http://127.0.0.1:{pack['port']}/v1"


def launch_arguments(
    runtime: Path, path: Path, pack: dict[str, Any], context: int, gpu: int
) -> tuple[list[str], Path, dict[str, str]]:
    verify_model(path, pack)
    exe = executable_at(runtime)
    config = runtime / f"aoitalk-basalt-{pack['subdir']}.json"
    config.write_text(json.dumps(build_config(path, pack, context, gpu), indent=2), encoding="utf-8")
    print(f"Basalt endpoint: {base_url(pack)}", flush=True)
    cwd = exe.parent.parent if exe.parent.name.lower() == "bin" else exe.parent
    python = server_python(exe)
    if not python.is_file():
        raise RuntimeError("Basalt server dependencies are not prepared. Run runtime preparation.")
    return [str(exe), "serve", "--config", str(config), "--python", str(python)], cwd, cuda_environment()


def basalt_installation(model: str) -> tuple[Path, Path, dict[str, Any]] | None:
    """Read only the preparation receipt and file metadata, never the weights."""
    key = basalt_pack_key(model)
    if key is None or sys.platform != "win32":
        return None

    # The shared-runtime coordinator may be spawned without the storage
    # roots in its environment; the .env values are the same ones the
    # preparation script uses, so an installed model stays discoverable.
    load_storage_environment()
    from src.services.local_llm_paths import resolve_managed_runtime_root

    pack = BASALT_PACKS[key]
    try:
        path = configured_basalt_model_path(pack)
        stat = path.stat()
        if not path.is_file() or stat.st_size != pack["bytes"]:
            return None
        marker = path.parent / pack["marker"]
        if json.loads(marker.read_text(encoding="utf-8")) != {
            "name": path.name, "sha256": pack["sha256"],
            "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
        }:
            return None
        runtime = runtime_path(resolve_managed_runtime_root(None).path)
        exe = executable_at(runtime)
        if exe.is_file() and server_python(exe).is_file():
            return runtime, path, pack
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def basalt_installed(model: str) -> bool:
    return basalt_installation(model) is not None
