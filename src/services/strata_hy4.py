"""Pinned, offline-weights Hy4 integration for Strata Terminal 0.2.28."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any
from urllib.request import urlopen

from src.services.local_llm_paths import resolve_llama_cpp_model_root, validate_managed_child

FILES = {
    "Hy4-Flash-SQ-96.strata": (89577742336, "3b1c5755a220c69892b3d2dbad506b8593a30be24b17a390ecbd1642c0c1e14c"),
    "Hy4-Flash-Engram-Q8.strata": (67584905216, "ab0cf9b3f9c64bd25f6212d4508e7443ab8b9bc133fbccc7bdfb83510a20c2c1"),
    "Hy4-Flash-Vision.strata": (934092800, "ef09bceff8f01b8d226d2dc56aef09cec719b21b45783ee9b5d64e7241b72a09"),
}
TOKENIZER = {
    "tokenizer.json": (9359191, "2e3f3d22065c2be5765ce99ab2410411ae338b32ce809ea20dcdb61d00198e83"),
    "chat_template.jinja": (17235, "11b12531403da5726b7e1f6003f479043b05999e6746d39af949cbcdfd715c35"),
}
# Output of the pinned Control's Hy4 converter for the official inputs above.
RUNTIME_TOKENIZER = {
    "chat_template.jinja": TOKENIZER["chat_template.jinja"],
    "merges.txt": (1528971, "553d6465122ddccc3ce15218515e6ff9606e25b5ca6328e2172d0ecf6f6b3aa5"),
    "token_type.json": (362496, "05d3ec42f0f52dd55d066d9ad88f161be62e66ffac8f514368d0cb36b1a190b7"),
    "tokenizer.json": (268, "79786eda8ac5ed1b998762de3da781a4e331fecef75abbe6397484ac6afd362e"),
    "vocab.json": (2539749, "ad6c0cb94e4ec278a1ad22f3dcca53c5a5a0a07f14ae04002de1c6648bc6d0c6"),
}
ENGINE_SHA = "ab91dc4488421f40ba580c4653f61bb36f4d17f32768fb4d744c5b23ae4aaf67"
SERVER_SHA = "38cc968d15d7cae6b3dc0b4037299a9eb9c3a4b42a1b9cd199760dcf2222b807"
CONVERTER_SHA = "d166cabc1e3e7ad7a6a71bd1909d1348481fc81859216d02f9416efd9db04ac3"
REVISION = "1e3e4005da28b6ef7f53c1298b09c8e00bfc659e"


def settings_for(config: Any, raw: dict, profile: dict, platform_name: str) -> dict:
    from .strata_runtime import (
        _bool, _canonical_model_root, _default_source_root, normalize_strata_settings, strata_external,
    )

    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
    control = local_data / "Strata/components/control/0.1.75.0"
    command = shutil.which("strata")
    default_components = control.parent.parent
    if command and not (default_components / "shapes/hy4").is_dir():
        terminal_components = Path(command).parent.parent.parent.parent / "components"
        if (terminal_components / "shapes/hy4").is_dir():
            default_components = terminal_components
    components = Path(os.environ.get("STRATA_COMPONENTS_DIR") or default_components)
    if not control.is_absolute() or not components.is_absolute():
        raise ValueError("Strata Control と component の絶対パスが必要です")
    model_root = resolve_llama_cpp_model_root(config).path
    data = (
        _canonical_model_root(config, raw["data_dir"], label="data_dir") if raw.get("data_dir")
        else validate_managed_child(model_root, model_root / "hy4-flash", kind="model")
    )
    install = _default_source_root(config, source_revision=profile["id"])
    values = normalize_strata_settings({
        "source_root": str(control), "data_dir": str(data), "gguf_dir": "",
        "host": raw.get("host", "127.0.0.1"), "port": raw.get("port", profile["default_port"]),
        "context_size": raw.get("context_size", profile["default_context_size"]),
        "vision": raw.get("vision", "gpu"), "readiness_timeout": raw.get("readiness_timeout", 3600),
        "auto_start": _bool(os.getenv("STRATA_AUTO_START", raw.get("auto_start")), True),
    })
    values.update(runtime="strata", server_profile="strata", model_alias=profile["id"], runtime_profile=profile,
                  engine_version=profile["engine_version"], platform_supported=platform_name.startswith("win"),
                  python=str(control / "python/python.exe"), qwen_control_root=str(control),
                  config_path=str(install / profile["config_filename"]), tokenizer_dir=str(install / "tokenizer"),
                  executable=str(components / "shapes/hy4/engine/0.1.67-windows-x86_64-cuda-cuda13/strata-hy4.exe"),
                  process_env={"STRATA_COMPONENTS_DIR": str(components), "STRATA_INSTALL_DIR": str(install),
                               "STRATA_CONTROL_INSTALL": "1", "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1", "PYTHONHOME": "", "PYTHONPATH": ""})
    values["auto_start"] = values["auto_start"] and not strata_external(config)
    return values


def _verify(path, size, digest, full):
    from .local_llm_runtime_manager import ManagedLocalRuntimeManager
    if full:
        ManagedLocalRuntimeManager._verify_hf_artifact(path, expected_size=size, expected_sha256=digest)
    elif not ManagedLocalRuntimeManager._cheap_artifact_file(path, expected_size=size):
        raise ValueError(f"Hy4 ファイルが不完全です: {path.name}")


def _verify_runtime(settings):
    if not settings["platform_supported"]:
        raise ValueError("Hy4 管理 runtime は Windows CUDA 用です")
    control = Path(settings["source_root"])
    try:
        bundle = json.loads((control / "BUNDLE.json").read_text(encoding="utf-8-sig"))
        if bundle.get("component") != "strata-control" or bundle.get("version") != "0.1.75.0":
            raise ValueError("Strata Control 0.1.75.0 が必要です")
        if not Path(settings["python"]).is_file() or hashlib.sha256((control / "serve/server.py").read_bytes()).hexdigest() != SERVER_SHA:
            raise ValueError("Strata Control の整合性を確認できません")
        exe = Path(settings["executable"])
        if hashlib.sha256(exe.read_bytes()).hexdigest() != ENGINE_SHA:
            raise ValueError("Hy4 エンジンの整合性を確認できません")
    except OSError as exc:
        raise ValueError("Hy4 の runtime がありません") from exc


def _verify_files(directory, files, *, full):
    for name, (size, digest) in files.items():
        _verify(directory / name, size, digest, full)


def verify_install(settings, *, full=False):
    _verify_runtime(settings)
    try:
        _verify_files(Path(settings["data_dir"]), FILES, full=full)
        _verify_files(Path(settings["tokenizer_dir"]), TOKENIZER, full=full)
        _verify_files(_runtime_tokenizer_dir(settings), RUNTIME_TOKENIZER, full=full)
    except OSError as exc:
        raise ValueError("Hy4 の runtime または必要ファイルがありません") from exc


def verify_engine(settings):
    from .strata_runtime import verify_strata_engine
    exe = Path(settings["executable"])
    command = [settings["python"], "-c", "import sys; from strata_control.engine_component import expand; print(expand(sys.argv[1], {'backend': 'cuda'}, full=False))", "component:strata-hy4"]
    try:
        result = subprocess.run(command, cwd=settings["source_root"], env={**os.environ, **settings["process_env"]}, capture_output=True, text=True, timeout=30, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("署名済み Hy4 component を解決できません") from exc
    if Path(result.stdout.strip()).resolve() != exe.resolve():
        raise ValueError("選択された Hy4 component が固定版と一致しません")
    verify_strata_engine({"exe": str(exe), "cwd": str(exe.parent), "lib_dirs": [str(exe.parent)]}, expected_version="0.1.67", expected_program="strata-hy4")


def _runtime_tokenizer_dir(settings):
    return Path(settings["tokenizer_dir"]).with_name("tokenizer-runtime")


def _prepare_runtime_tokenizer(settings):
    runtime = _runtime_tokenizer_dir(settings)
    try:
        _verify_files(runtime, RUNTIME_TOKENIZER, full=True)
        return
    except (OSError, RuntimeError, ValueError):
        pass

    source = Path(settings["tokenizer_dir"])
    converter = Path(settings["source_root"]) / "tools/hy4_tokenizer.py"
    if hashlib.sha256(converter.read_bytes()).hexdigest() != CONVERTER_SHA:
        raise ValueError("Hy4 tokenizer 変換ツールの整合性を確認できません")
    with tempfile.TemporaryDirectory(dir=source.parent, prefix=".hy4-tokenizer-") as temporary:
        output = Path(temporary)
        command = [
            settings["python"], "-B", str(converter),
            "--hf-json", str(source / "tokenizer.json"), "--template", str(source / "chat_template.jinja"),
            "--out", str(output),
        ]
        try:
            subprocess.run(command, cwd=settings["source_root"], env={**os.environ, **settings["process_env"]},
                           capture_output=True, text=True, timeout=60, check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Hy4 tokenizer の変換に失敗しました") from exc
        _verify_files(output, RUNTIME_TOKENIZER, full=True)
        runtime.mkdir(exist_ok=True)
        for name in RUNTIME_TOKENIZER:
            os.replace(output / name, runtime / name)


def config_payload(settings):
    data = Path(settings["data_dir"])
    args = ["--native", str(data / "Hy4-Flash-SQ-96.strata"), "--engram", str(data / "Hy4-Flash-Engram-Q8.strata"), "--max-context", str(settings["context_size"]), "--session-reuse", "1"]
    if settings["vision"] != "none":
        args += ["--vision", str(data / "Hy4-Flash-Vision.strata")]
    return {
        "exe": "component:strata-hy4", "args": args, "cwd": settings["source_root"],
        "tokenizer": str(_runtime_tokenizer_dir(settings)), "model_name": settings["model_alias"],
        "log": str(Path(settings["config_path"]).with_suffix(".log")),
        "arch": "hy4flash", "lib_dirs": [], "port": settings["port"],
        "drafting": "dfly2", "backend": "cuda",
    }


def prepared(settings):
    verify_install(settings)
    try:
        actual = json.loads(Path(settings["config_path"]).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError("Hy4 の初回セットアップが必要です") from exc
    if actual != config_payload(settings):
        raise ValueError("Hy4 の生成設定が現在の設定と一致しません")
    return actual


def prepare(settings, cancel_event=None):
    from .strata_runtime import _write_strata_config_atomic
    # Never download weights: all three must already be complete and verified.
    _verify_files(Path(settings["data_dir"]), FILES, full=True)
    _verify_runtime(settings)
    target = Path(settings["tokenizer_dir"])
    target.mkdir(parents=True, exist_ok=True)
    for name, (size, digest) in TOKENIZER.items():
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Hy4 setup がキャンセルされました")
        path = target / name
        try:
            _verify(path, size, digest, True)
            continue
        except (OSError, RuntimeError, ValueError):
            pass
        url = f"https://huggingface.co/tencent/Hy4-flash/resolve/{REVISION}/{name}"
        with urlopen(url, timeout=60) as response:
            payload = response.read(size + 1)
        if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError(f"Hy4 tokenizer の整合性エラー: {name}")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target, prefix=f".{name}.", suffix=".tmp", delete=False) as output:
                temporary = Path(output.name)
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    verify_engine(settings)
    _prepare_runtime_tokenizer(settings)
    verify_install(settings, full=True)
    _write_strata_config_atomic(Path(settings["config_path"]), config_payload(settings))
