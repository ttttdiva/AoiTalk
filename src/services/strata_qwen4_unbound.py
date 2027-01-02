"""Native Qwen4 Unbound configuration for the pinned Windows Strata components."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .local_llm_paths import resolve_llama_cpp_model_root, validate_managed_child

COMPONENT = "component:strata-q4-lite/strata-q4-lite"
# nokeepai/Qwen4-35B-A3B-Unbound-Strata @ d36ad62ac6d28af967ee28b190e400a02a788554 (v1.3).
# Sizes and SHA-256 come from the revision's SHA256SUMS.txt and Hub metadata.
ARTIFACTS = {
    "model": ("Qwen4-35B-A3B-Unbound-Balanced.strata", 22_636_199_936,
              "fa8d4467645867780f709d166360b10a311aa41466179c22a769d8f2a912743c"),
    "ple": ("Qwen4-35B-A3B-PLE-Q4.gguf", 11_520_226_288,
            "2d98fe1c307fa80497dfc5e10ac47afddee0154a210f420431fe51831cda2c60"),
    "mtp": ("Qwen4-35B-A3B-Unbound-MTP.strata", 375_226_368,
            "21951a1a98dd5e00d15e46862367071a865c236e9dcc92df02184c55c765d8ac"),
    "vision": ("Qwen4-35B-A3B-Vision.strata", 893_190_144,
               "950cf1924f70cc7022d77a8608e2530441c877c4668095571392ded39f2005b0"),
}
TOKENIZER_SOURCES = {
    "chat_template.jinja": (11_897, "33d8fe1cbc49b3320af4afe54b00b9cb14dbf26745e2284fa601bbf46eb958e0"),
    "generation_config.json": (201, "fd7aeda4b1c5c23c80381ab32a06bde66a1da9a0266a3ae75eff7395c83a09fc"),
    "tiktoken.model": (4_827_458, "0962a705e31bbe4a227efd28017240ad97378a5aeb16ea0fa0b818048dda7315"),
    "tokenizer.json": (13_305_274, "acfb8b5f1aefe5b6705cb33f4bd82e0525efcd6c26658f26a15397696983262e"),
    "tokenizer_config.json": (8_645, "316eca8075beddb07a7b31357de252d0a208b9e550d44ec723459e46c8dafda9"),
}
#: Records the artifacts whose SHA-256 matched, keyed by size and mtime, so a
#: repeated preparation does not hash 35 GB again.
VERIFIED_STAMP = "artifact-sha256.json"
TOKENIZER_OUTPUTS = (
    "vocab.json", "merges.txt", "token_type.json", "tokenizer.json", "chat_template.jinja",
)
CONTROL_DIGESTS = {
    "serve/server.py": "934da4aea302800d0c98361641e938f4e107bcfea56a23e6afbc3a355b3a5248",
    "serve/qwen4_kind.py": "6f908d4ae02db5bef1b204ae0e5faa69d487f94f95407f7ab67f7a1cfc8dae63",
    "strata_control/qwen4_family.py": "ecfd817432e3a7a78091edf6167acddb8fe153409af7b83a588e93785e75a7fd",
    "strata_control/engine_component.py": "3334bca8c1fd9e56a63b84321eed257a3344bbf351b24466f7927e90fc441d0a",
    "strata_control/signing.py": "c29105590c2f16cdd67ec689ad6fdf2931c8e79eb47d7437aa897fb806001d3b",
    "strata_control/shape_engine.py": "dc920dd162e712ca66bdb9a1876b19f7b9c4c91ced02ed1151850d6b81b45ace",
    "tools/strata_tokenizer.py": "d6718ae30c29242ab73c86e7e33d89370c010b3e39534aad3900bebf703b215c",
    "tools/exit_with_parent.py": "23692e9570d6378146caf7f71dc6364884282d8fe7246df99038e095499bfa7d",
}


def settings_for(config, raw, profile, platform_name):
    from .strata_runtime import (
        _bool, _canonical_model_root, _default_source_root, normalize_strata_settings, strata_external,
    )

    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
    components = local / "Strata/components"
    control = components / "control" / profile["control_version"]
    if raw.get("source_root") and Path(raw["source_root"]).resolve() != control.resolve():
        raise ValueError("Qwen4 Unbound は公式 Strata Control の固定版を使用します")
    if raw.get("data_dir"):
        data = _canonical_model_root(config, raw["data_dir"], label="data_dir")
    else:
        root = resolve_llama_cpp_model_root(config).path
        data = validate_managed_child(root, root / profile["id"], kind="model")
    install = _default_source_root(config, source_revision=profile["id"])
    package = components / "shapes/q4_lite/engine" / (
        f"{profile['engine_version']}-windows-x86_64-cuda-cuda13"
    )
    values = normalize_strata_settings({
        "source_root": str(control), "data_dir": str(data),
        "host": raw.get("host", "127.0.0.1"), "port": raw.get("port", profile["default_port"]),
        "context_size": raw.get("context_size", profile["default_context_size"]),
        "vision": raw.get("vision", profile["default_vision"]),
        "mtp_enabled": raw.get("mtp_enabled", profile["default_mtp_enabled"]),
        "prefill": raw.get("prefill", 1024),
        "readiness_timeout": raw.get("readiness_timeout", 600),
        "auto_start": _bool(os.getenv("STRATA_AUTO_START", raw.get("auto_start")), True),
    })
    if values["vision"] not in {"none", "cpu", "gpu"}:
        raise ValueError("Qwen4 Unbound の Vision は CPU、GPU、または OFF を選択してください")
    return {
        **values, "auto_start": values["auto_start"] and not strata_external(config),
        "runtime": "strata", "server_profile": "strata", "model_alias": profile["served_alias"],
        "runtime_profile": profile, "engine_version": profile["engine_version"],
        "platform_supported": platform_name.startswith("win"),
        "python": str(control / "python/python.exe"), "qwen_control_root": str(control),
        "config_path": str(install / profile["config_filename"]),
        "executable": str(package / "strata-q4-lite.exe"),
        "process_env": {
            "STRATA_COMPONENTS_DIR": str(components), "STRATA_INSTALL_DIR": str(install),
            "STRATA_CONTROL_INSTALL": "1", "STRATA_REQUIRE_SIGNED_COMPONENTS": "1",
            "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1", "PYTHONHOME": "", "PYTHONPATH": "",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    }


def _verify_install(settings):
    if not settings["platform_supported"]:
        raise ValueError("Qwen4 Unbound の managed runtime は Windows CUDA 13 用です")
    root = Path(settings["source_root"])
    version = settings["runtime_profile"]["control_version"]
    bundle_path = root / "BUNDLE.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8-sig")) if bundle_path.is_file() else {}
    if (bundle.get("component"), bundle.get("version"), bundle.get("target")) != (
        "strata-control", version, "windows-x86_64"
    ) or not all(Path(settings[key]).is_file() for key in ("python", "executable")):
        raise ValueError(f"公式 Windows Strata Control {version} と署名付き CUDA 13 q4_lite が必要です")


def _control_python(settings, source, *args):
    try:
        result = subprocess.run(
            [settings["python"], "-B", "-c", source, *map(str, args)],
            cwd=settings["source_root"], env={**os.environ, **settings["process_env"]},
            capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Qwen4 Unbound の Strata Control による準備・検証に失敗しました: {exc}") from exc
    return result.stdout.strip()


def verify_launch(settings):
    _verify_install(settings)
    root = Path(settings["source_root"])
    for name, expected in CONTROL_DIGESTS.items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Strata Control の固定版と一致しません: {name}")
    selection = _control_python(
        settings,
        "import sys; from strata_control import engine_component, signing; "
        "assert signing.ensure_component_verifier(); "
        "print(engine_component.expand(sys.argv[1], {'backend': 'cuda'}, full=False))",
        COMPONENT,
    )
    if Path(selection).resolve() != Path(settings["executable"]).resolve():
        raise ValueError("Strata が選択する署名済み q4_lite が固定 CUDA 13 版と一致しません")


def _file(root, name, size):
    path = validate_managed_child(root, root / name, kind="model")
    if not path.is_file() or path.stat().st_size != size:
        raise ValueError(f"Qwen4 Unbound の配布ファイルとサイズを確認してください: {path}")
    return path


def _artifacts(settings):
    data = Path(settings["data_dir"])
    return {key: _file(data, name, size) for key, (name, size, _digest) in ARTIFACTS.items()}


def _sha256(path, cancel_event=None):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(16 * 1024 * 1024):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Qwen4 Unbound の準備をキャンセルしました")
            digest.update(chunk)
    return digest.hexdigest()


def _verify_digests(settings, files, cancel_event=None):
    """Check each release file against its pinned SHA-256 once per file state."""
    stamp = Path(settings["config_path"]).parent / VERIFIED_STAMP
    try:
        recorded = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        recorded = {}
    recorded = recorded if isinstance(recorded, dict) else {}
    verified = {}
    for path, expected in files:
        state = path.stat()
        key = str(path.resolve())
        entry = {"size": state.st_size, "mtime_ns": state.st_mtime_ns, "sha256": expected}
        if recorded.get(key) != entry and _sha256(path, cancel_event) != expected:
            raise ValueError(f"Qwen4 Unbound の配布ファイルの SHA-256 が固定版と一致しません: {path}")
        verified[key] = entry
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(json.dumps(verified, ensure_ascii=False, indent=2), encoding="utf-8")


def _tokenizer_ready(path):
    return all((path / name).is_file() and (path / name).stat().st_size for name in TOKENIZER_OUTPUTS)


def _config_payload(settings, sources):
    config = Path(settings["config_path"])
    exe = Path(settings["executable"])
    args = [
        "--model", str(sources["model"]), "--ple-gguf", str(sources["ple"]),
        "--max-ctx", str(settings["context_size"]), "--kv", "int8",
    ]
    if settings["prefill"].isdigit():
        args.extend(["--chunk", settings["prefill"]])
    if settings["vision"] != "none":
        args.extend(["--vision", str(sources["vision"]), "--vision-device", settings["vision"]])
    payload = {
        "exe": COMPONENT, "cwd": settings["source_root"], "arch": "qwen4exp_q4_lite",
        "model_name": settings["runtime_profile"]["canonical_model"], "aliases": [settings["model_alias"]],
        "backend": "cuda", "drafting": "mtp" if settings["mtp_enabled"] else "off", "parallel": 1, "effort": "high", "thinking": "on",
        "port": settings["port"], "log": str(config.with_suffix(".log")),
        "tokenizer": str(config.parent / "tokenizer"), "lib_dirs": [str(exe.parent)],
        "args": args,
    }
    if settings["mtp_enabled"]:
        payload.update(qwen4_mtp=str(sources["mtp"]), qwen4_mtp_mode="on")
    return payload


def prepared(settings):
    _verify_install(settings)
    expected = _config_payload(settings, _artifacts(settings))
    path = Path(settings["config_path"])
    if not path.is_file() or not _tokenizer_ready(Path(expected["tokenizer"])):
        raise ValueError("Qwen4 Unbound のローカル準備が必要です")
    if json.loads(path.read_text(encoding="utf-8-sig")) != expected:
        raise ValueError("Qwen4 Unbound の生成設定が現在の設定と一致しません。再度準備してください")
    return expected


def prepare(settings, *, cancel_event=None):
    from .strata_runtime import _write_strata_config_atomic

    verify_launch(settings)
    sources = _artifacts(settings)
    data = Path(settings["data_dir"])
    pinned = [(sources[key], digest) for key, (_name, _size, digest) in ARTIFACTS.items()]
    for name, (size, digest) in TOKENIZER_SOURCES.items():
        pinned.append((_file(data, f"tokenizer/{name}", size), digest))
    _verify_digests(settings, pinned, cancel_event)
    config = Path(settings["config_path"])
    target = config.parent / "tokenizer"
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("Qwen4 Unbound の準備をキャンセルしました")
    if not _tokenizer_ready(target):
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".tokenizer-") as staging:
            _control_python(
                settings,
                "import sys; sys.path.insert(0, 'tools'); from strata_tokenizer import extract_hf; "
                "extract_hf(sys.argv[1], sys.argv[2], pre='qwen35')",
                data / "tokenizer", staging,
            )
            generated = Path(staging) / "tokenizer"
            if not _tokenizer_ready(generated):
                raise ValueError("Qwen4 Unbound の tokenizer を生成できません")
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Qwen4 Unbound の準備をキャンセルしました")
            try:
                generated.rename(target)
            except OSError:
                if not _tokenizer_ready(target):
                    raise
    _write_strata_config_atomic(config, _config_payload(settings, sources))
    prepared(settings)

