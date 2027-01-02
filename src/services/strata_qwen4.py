"""Windows CUDA Qwen4 uses Strata's versioned Terminal bundle and signed q4_lite component."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from src.services.local_llm_paths import resolve_llama_cpp_model_root, validate_managed_child

Q4_COMPONENT = "component:strata-q4-lite/strata-q4-lite"
Q4_ARCH = "qwen4exp_q4_lite"
Q4_FILES = {
    "--model": ("Qwen4-35B-A3B-Balanced.strata", 22_636_199_936),
    "--ple-gguf": ("Qwen4-35B-A3B-PLE-Q8_0.gguf", 21_760_423_792),
    "qwen4_mtp": ("Qwen4-35B-A3B-MTP.strata", 375_226_368),
}
Q4_EXECUTABLE_SHA256 = "50aa17af940a5825db019c0718a259eeee3c03649ffbf3e780f7177034dea03f"
Q4_CONTROL_FILES = {
    "setup.py": "0bb7f5737366f63405336dc9338dd453ef2af08167e15bec8330812318ad4586",
    "serve/server.py": "38cc968d15d7cae6b3dc0b4037299a9eb9c3a4b42a1b9cd199760dcf2222b807",
}


def qwen4_settings(config: Any, raw: dict, profile: dict, platform_name: str) -> dict:
    from .strata_runtime import (
        _bool, _canonical_model_root, _canonical_source_root, _default_source_root,
        normalize_strata_settings, strata_external,
    )

    # Bind to the versioned bundle, so a Terminal update cannot replace the
    # interpreter or the server under a running AoiTalk-managed profile.
    command = shutil.which("strata")
    default_terminal = (
        Path(command).parent.parent.parent if command
        else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Strata" / "terminal"
    )
    registered = default_terminal / profile["control_version"]
    control = _canonical_source_root(config, raw.get("source_root") or str(registered))
    if control.resolve() != registered.resolve():
        raise ValueError("Qwen4 は PATH に登録した公式 Strata Terminal の固定版を使用します")
    install = _default_source_root(config, source_revision=profile["id"])
    if raw.get("data_dir"):
        data = _canonical_model_root(config, raw["data_dir"], label="data_dir")
    else:
        default_models = resolve_llama_cpp_model_root(config).path
        data = validate_managed_child(
            default_models, default_models / "qwen4-35b-a3b-strata", kind="model"
        )
    gguf = _canonical_model_root(config, raw["gguf_dir"], label="gguf_dir") if raw.get("gguf_dir") else None
    if gguf is None and all((data / name).is_file() for name, _ in Q4_FILES.values()):
        gguf = data
    components = Path(os.environ.get("STRATA_COMPONENTS_DIR") or control.parent.parent / "components")
    if not components.is_absolute():
        raise ValueError("STRATA_COMPONENTS_DIR は絶対パスで指定してください")
    selected = normalize_strata_settings({
        "source_root": str(control), "data_dir": str(data), "gguf_dir": str(gguf or ""),
        "host": raw.get("host", "127.0.0.1"), "port": raw.get("port", profile["default_port"]),
        "context_size": raw.get("context_size", profile["default_context_size"]),
        "vision": raw.get("vision", "none"),
        "auto_start": _bool(os.getenv("STRATA_AUTO_START", raw.get("auto_start")), True),
        "readiness_timeout": raw.get("readiness_timeout", 600),
    })
    if selected["vision"] != "none":
        raise ValueError("Qwen4 Balanced の Windows エンジンはテキスト入力に対応しています")
    selected["auto_start"] = selected["auto_start"] and not strata_external(config)
    package = components / "shapes" / "q4_lite" / "engine" / (
        f"{profile['engine_version']}-windows-x86_64-cuda-cuda13"
    )
    return {
        **selected,
        "runtime": "strata", "server_profile": "strata", "model_alias": profile["id"],
        "runtime_profile": profile, "engine_version": profile["engine_version"],
        "python": str(control / "python/python.exe"), "qwen_control_root": str(control),
        "config_path": str(install / profile["config_filename"]),
        "executable": str(package / "strata-q4-lite.exe"),
        "platform_supported": platform_name.startswith("win"),
        "process_env": {
            "STRATA_CONTROL_INSTALL": "1", "STRATA_INSTALL_DIR": str(install),
            "STRATA_COMPONENTS_DIR": str(components), "PYTHONUTF8": "1",
            "PYTHONNOUSERSITE": "1", "PYTHONHOME": "", "PYTHONPATH": "",
        },
    }


def verify_qwen4_control(settings: dict, *, verify_files: bool = True) -> None:
    root = Path(settings["source_root"])
    version = settings["runtime_profile"]["control_version"]
    try:
        bundle = json.loads((root / "BUNDLE.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Strata Terminal 0.2.27 (Control {version}) を導入してください") from exc
    if bundle.get("component") != "strata-control" or bundle.get("version") != version or not Path(settings["python"]).is_file():
        raise ValueError(f"Windows 版 Strata Control {version} が必要です")
    if verify_files:
        for name, expected in Q4_CONTROL_FILES.items():
            if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
                raise ValueError(f"Strata Control の固定版と一致しません: {name}")


def verify_qwen4_engine(settings: dict) -> None:
    from .strata_runtime import verify_strata_engine

    exe = Path(settings["executable"])
    if not exe.is_file() or hashlib.sha256(exe.read_bytes()).hexdigest() != Q4_EXECUTABLE_SHA256:
        raise ValueError("Windows CUDA 13 版 strata-q4-lite 0.1.74 の公式コンポーネントが必要です")
    # Use the same signed component resolver as the HTTP server. The server
    # hashes its entire package again when loading; here verify which version
    # it would select, so another installed package cannot silently take over.
    command = [
        settings["python"], "-c",
        "import sys; from strata_control.engine_component import expand; "
        "print(expand(sys.argv[1], {'backend': 'cuda'}, full=False))",
        Q4_COMPONENT,
    ]
    try:
        selected = subprocess.run(
            command, cwd=settings["source_root"], env={**os.environ, **settings["process_env"]},
            capture_output=True, text=True, encoding="utf-8", timeout=30, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Strata の署名済み q4_lite コンポーネントを解決できません") from exc
    if Path(selected.stdout.strip()).resolve() != exe.resolve():
        raise ValueError("Strata が選択する q4_lite のバージョンを確認してください")
    verify_strata_engine(
        {"exe": str(exe), "cwd": str(exe.parent), "lib_dirs": [str(exe.parent)]},
        expected_version=settings["engine_version"], expected_program="strata-q4-lite",
    )


def qwen4_prepared_config(settings: dict) -> dict:
    if not settings["platform_supported"]:
        raise ValueError("Qwen4 Balanced の管理対象は Windows CUDA 13 環境です")
    verify_qwen4_control(settings, verify_files=False)
    root = Path(settings["source_root"])
    exe = Path(settings["executable"])
    if not exe.is_file() or not (root / "serve/server.py").is_file():
        raise ValueError("Qwen4 用の Strata Terminal と strata-q4-lite エンジンが必要です")
    path = Path(settings["config_path"])
    if not path.is_file():
        raise ValueError("Qwen4 Balanced の初回セットアップが必要です")
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(cfg, dict) or cfg.get("model_name") != settings["model_alias"]
            or cfg.get("arch") != Q4_ARCH or cfg.get("exe") != Q4_COMPONENT
            or cfg.get("qwen4_mtp_mode") != "on" or cfg.get("vision")):
        raise ValueError("Qwen4 Balanced の生成設定または MTP が一致しません")
    if Path(str(cfg.get("cwd") or "")).resolve() != root.resolve():
        raise ValueError("Qwen4 の生成設定が別の Strata Control を参照しています")
    args = cfg.get("args")
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("Qwen4 エンジンの引数が不正です")

    def option(name: str) -> str:
        if args.count(name) != 1 or args.index(name) + 1 >= len(args):
            raise ValueError(f"Qwen4 の {name} が不正です")
        return args[args.index(name) + 1]

    if option("--max-ctx") != str(settings["context_size"]):
        raise ValueError("Qwen4 の context 設定を初回セットアップで反映してください")
    data = Path(settings["data_dir"]).resolve()
    models = Path(settings.get("gguf_dir") or data).resolve()
    for key, (name, size) in Q4_FILES.items():
        value = cfg.get(key, "") if key == "qwen4_mtp" else option(key)
        artifact = Path(str(value)).resolve()
        if (artifact.name != name or not artifact.is_relative_to(models)
                or not artifact.is_file() or artifact.stat().st_size != size):
            raise ValueError(f"Qwen4 のファイルを確認してください: {name}")
    tokenizer = Path(str(cfg.get("tokenizer") or "")).resolve()
    if not tokenizer.is_relative_to(data) or not all(
        (tokenizer / name).is_file() for name in ("vocab.json", "merges.txt", "token_type.json")
    ):
        raise ValueError("Qwen4 の生成済み tokenizer が必要です")
    return cfg
