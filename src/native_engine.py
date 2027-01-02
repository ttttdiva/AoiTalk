"""Load the native extension selected for this process, without modifying the shared venv."""

from __future__ import annotations

from functools import cache
from importlib import machinery, util
import os
from pathlib import Path
import sys
from types import ModuleType

from src.runtime_paths import HOME_ROOT


def library_filename() -> str:
    return {"win32": "aoitalk_native.dll", "darwin": "libaoitalk_native.dylib"}.get(
        sys.platform, "libaoitalk_native.so"
    )


@cache
def native() -> ModuleType:
    selected = os.environ.get("AOITALK_NATIVE_LIBRARY")
    if selected:
        path = Path(selected)
        if not path.is_absolute():
            raise ValueError("AOITALK_NATIVE_LIBRARY must be an absolute path")
    else:
        target = Path(os.environ.get("CARGO_TARGET_DIR") or HOME_ROOT / "target")
        profile = os.environ.get("AOITALK_NATIVE_PROFILE", "release")
        if profile not in {"debug", "release"}:
            raise ValueError("unknown native build profile")
        path = target / profile / library_filename()
    if not path.is_file():
        raise RuntimeError("AoiTalk native library is missing.")
    name = "aoitalk_native"
    loader = machinery.ExtensionFileLoader(name, str(path.resolve()))
    spec = util.spec_from_loader(name, loader)
    if spec is None:
        raise RuntimeError("Native library could not be loaded")
    module = util.module_from_spec(spec)
    loader.exec_module(module)
    if not callable(getattr(module, "bind_http", None)):
        raise RuntimeError("Native library has no Axum transport")
    return module
