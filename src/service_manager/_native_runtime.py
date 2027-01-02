"""Select a verified native generation before any listener or worker takeover."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import stat

from src.runtime_paths import HOME_ROOT
from ._gateway_activation import (
    ACTIVATION_ENV,
    BLOB_ENV,
    GATEWAY_ROOT_ENV,
    restore_activation_secret,
)


@dataclass(frozen=True)
class WebRuntime:
    generation: str
    library: Path
    static_dir: Path
    address: str


_selected: WebRuntime | None = None


def current_generation() -> str | None:
    """Report only a successfully verified and loaded generation."""
    return _selected.generation if _selected else None


def _file(path: Path) -> Path:
    if not path.is_absolute() or not path.is_file():
        raise RuntimeError("ネイティブ配布物がありません")
    for item in [*path.parents, path]:
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise RuntimeError("配布物のリンク参照は許可されていません")
    return path.resolve(strict=True)


def _bind(value: str) -> str:
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise RuntimeError("Webポートが不正です")
    addr = ipaddress.ip_address(host.strip("[]").replace("localhost", "127.0.0.1"))
    return f"[{addr}]:{port}" if addr.version == 6 else f"{addr}:{port}"


def select_web_runtime(root: Path = HOME_ROOT) -> WebRuntime:
    """Check ABI, branding and every served file before changing a process."""
    global _selected
    if _selected is not None:
        return _selected
    generation = os.getenv("AOITALK_NATIVE_GENERATION") or None
    supplied_library = os.getenv("AOITALK_NATIVE_LIBRARY")
    supplied_client = os.getenv("AOITALK_NATIVE_STATIC_DIR")
    if os.getenv("AOITALK_DOCKER", "").strip().lower() in {"1", "true", "yes"}:
        # The private, signed OCI build owns both files in this layout.
        library = _file(Path(supplied_library or ""))
        client = _file(Path(supplied_client or "") / "index.html").parent
        if not (client / "assets").is_dir():
            raise RuntimeError("Web配布物にアセットがありません")
        generation = generation or "oci"
    else:
        from scripts.build_native_runtime import resolve_runtime

        selected = resolve_runtime(root=root, generation=generation)
        if (
            supplied_library
            and _file(Path(supplied_library)) != selected.library.resolve()
        ):
            raise RuntimeError("選択されたDLLと実行世代が一致しません")
        if (
            supplied_client
            and _file(Path(supplied_client) / "index.html").parent
            != selected.static_dir.resolve()
        ):
            raise RuntimeError("選択されたクライアントと実行世代が一致しません")
        library = selected.library
        client = selected.static_dir
        generation = selected.generation

    address = os.getenv("AOITALK_NATIVE_WEB_ADDR")
    if not address:
        from . import _frontend_bind_host, _service_port

        port = _service_port(
            None,
            env_names=("AOITALK_NEXT_PORT", "AOITALK_FRONTEND_PORT"),
            config_key="frontend.port",
            default=3002,
        )
        address = f"{_frontend_bind_host()}:{port}"
    runtime = WebRuntime(generation, library, client, _bind(address))
    from . import _build_frontend_env

    for name, value in _build_frontend_env(root).items():
        os.environ.setdefault(name, value)
    os.environ.update(
        {
            "AOITALK_NATIVE_GENERATION": runtime.generation,
            "AOITALK_NATIVE_LIBRARY": str(runtime.library),
            "AOITALK_NATIVE_STATIC_DIR": str(runtime.static_dir),
            "AOITALK_NATIVE_WEB_ADDR": runtime.address,
        }
    )
    from src.native_engine import native

    if Path(native().__file__).resolve() != library.resolve():
        raise RuntimeError("現在読み込んでいるDLLと起動世代が異なります")
    _selected = runtime
    return runtime


def listener_options(root: Path = HOME_ROOT) -> dict:
    """Keep the proxy proof key private to the transport, outside child environments."""
    selected = _selected
    if selected is None:
        return {}
    from src.api.public_base_path import normalize_public_base_path

    source = {
        key: os.environ[key]
        for key in (ACTIVATION_ENV, BLOB_ENV, GATEWAY_ROOT_ENV)
        if key in os.environ
    }
    result = restore_activation_secret(root, source)
    if result == "unavailable" and source.get(BLOB_ENV):
        raise RuntimeError("署名検証用のGateway設定を読み取れません")
    split = selected.static_dir.parent.parent.parent == root / "cache/native-runtime"
    return {
        **({"web_generation": selected.generation} if split else {}),
        "static_dir": selected.static_dir,
        "frontend": selected.address,
        "prefix": normalize_public_base_path() or "/at",
        "secret": source.get(ACTIVATION_ENV),
    }
