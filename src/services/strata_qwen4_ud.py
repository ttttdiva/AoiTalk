"""Offline SC117 Abliterated Qwen4 UD preparation using the pinned Strata Control tools."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from src.services.local_llm_paths import resolve_llama_cpp_model_root, validate_managed_child

COMPONENT = "component:strata-q4-lite"
ENGINE_PACKAGE = "0.1.74-windows-x86_64-cuda-cuda13"
ENGINE_MANIFEST_SHA256 = "1ab1d4cbf27461095b14be2b67c2f92e7f17ca3905c09524f70d04bba4fc19b4"
ENGINE_SHA256 = "87f86389063049b389366ec0d80b038e5c95ce36265fac364828d2cde94eefe7"
CONTROL_FILES = {
    "serve/server.py": "38cc968d15d7cae6b3dc0b4037299a9eb9c3a4b42a1b9cd199760dcf2222b807",
    "serve/qwen4_kind.py": "c60455dc2849895f2578d3f7dfb47bdf718b5111db40e9c00aefd91740a4b840",
    "strata_control/engine_component.py": "72c7723cb4f5feeaba0023e95a892d702f5528eee7c0affbcad3763872db95e3",
    "strata_control/shape_engine.py": "dc920dd162e712ca66bdb9a1876b19f7b9c4c91ced02ed1151850d6b81b45ace",
    "strata_control/qwen4_family.py": "de29c791eaed05ca1dfd7d4c94b15e0f896c521321ef9bd058a12ca4583c36ba",
    "tools/qwen4_split_gguf.py": "bc6a70dd92accb9ead821f3248762c205fc595f7c9a758777090c32da7984831",
    "tools/iq_pack.py": "b9f9f956aa375f1c1e8c615f2c3abe2d62aa434251e72a13b46358f2d842faf1",
    "tools/mtp_qwen4_rt.py": "6900dd5189de5394df778b5fdf5a581b2921b2ccea1132f9334387181fc35590",
    "tools/_paths.py": "d5b26a047c527de372224715b1b9507f50d69f19e36de88f24d2c81739b1c75e",
    "tools/gguf_reader.py": "9e87f1fc96ddb45cfc4f21b244e552d363ca253f8da90658e3e2674cdbba3f8b",
    "tools/strata_tokenizer.py": "d6718ae30c29242ab73c86e7e33d89370c010b3e39534aad3900bebf703b215c",
    "tools/exit_with_parent.py": "23692e9570d6378146caf7f71dc6364884282d8fe7246df99038e095499bfa7d",
}
BACKBONE_DIR = "prepared-0.1.75.0"
MTP_DIR = "mtp-rt-0.1.75.0"
TRUNK = "trunk40.gguf"
PACK = "pack-UD-Q4_K_XL"
EXPERT_PROFILE = "expert-profile-40x256.bin"
BACKBONE_FILES = (
    TRUNK, EXPERT_PROFILE,
    *(f"{PACK}/{name}" for name in ("dense.bin", "index.txt", "native_experts.txt")),
    *(f"{PACK}/tokenizer/{name}" for name in (
        "vocab.json", "merges.txt", "token_type.json", "tokenizer.json", "chat_template.jinja",
    )),
)
MTP_FILES = ("dense.bin", "dense.txt", "experts.bin", "experts.txt")
RECEIPT = "aoitalk-prepared.json"
MODEL_DIRECTORY = "qwen4-35b-a3b-abliterated-ud"
# SC117 d6cec190754f0c03e18b8e20bb48768f55ab6914 and Unsloth
# 85a51187d937d87d799be9a10fa30732ee31432c (MTP).
SOURCE_FILES = {
    "shard1": ("UD-Q4_K_XL/Qwen4-35B-A3B-abliterated-UD-Q4_K_XL-00001-of-00002.gguf",
               24_719_106_144, "aeb7f031efa5863aca942640c14a20c7d4f3402970ab72c33ddb4b94426cf511"),
    "shard2": ("UD-Q4_K_XL/Qwen4-35B-A3B-abliterated-UD-Q4_K_XL-00002-of-00002.gguf",
               11_520_258_240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"),
    "mmproj": ("mmproj-BF16.gguf", 902_822_144,
               "db3ccef727493272bd338ca87a3e186caaf5fe442118de1c561f7e07ac15a70e"),
    "mtp": ("MTP/mtp-Qwen4-35B-A3B-Q8_0.gguf", 2_006_805_984,
            "397b01d27efe1fc0f3f53bafb33f9d4f065cb1c22d7e4b5d042823e03b571f89"),
}


def control_paths(raw, profile):
    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")
    components = local_data / "Strata/components"
    control = (components / "control" / profile["control_version"]).resolve()
    if raw.get("source_root") and Path(raw["source_root"]).resolve() != control:
        raise ValueError("Qwen4 は公式 Strata Control 0.1.75.0 のインストールを使用します")
    if override := os.environ.get("STRATA_COMPONENTS_DIR"):
        components = Path(override)
    elif not _engine_exe(components).is_file() and (command := shutil.which("strata")):
        terminal_components = Path(command).parent.parent.parent.parent / "components"
        if _engine_exe(terminal_components).is_file():
            components = terminal_components
    if not components.is_absolute():
        raise ValueError("STRATA_COMPONENTS_DIR は絶対パスで指定してください")
    components = components.resolve()
    return control, components


def settings_for(config, raw, profile, platform_name):
    from .strata_runtime import (
        _bool, _canonical_model_root, _default_source_root, normalize_strata_settings,
        strata_external,
    )

    control, components = control_paths(raw, profile)
    model_root = resolve_llama_cpp_model_root(config).path
    if raw.get("gguf_dir"):
        gguf = _canonical_model_root(config, raw["gguf_dir"], label="gguf_dir")
        if gguf.name == "UD-Q4_K_XL":
            gguf = _canonical_model_root(config, gguf.parent, label="gguf_dir")
    else:
        gguf = validate_managed_child(model_root, model_root / MODEL_DIRECTORY, kind="model")
    data = (
        _canonical_model_root(config, raw["data_dir"], label="data_dir") if raw.get("data_dir")
        else validate_managed_child(model_root, model_root / profile["id"], kind="model")
    )
    if data.is_relative_to(gguf):
        raise ValueError("Qwen4 UD の生成先には共有GGUFとは別のフォルダを指定してください")
    values = normalize_strata_settings({
        "source_root": str(control), "data_dir": str(data), "gguf_dir": str(gguf),
        "host": raw.get("host", "127.0.0.1"), "port": raw.get("port", profile["default_port"]),
        "context_size": raw.get("context_size", profile["default_context_size"]),
        "vision": raw.get("vision", profile["default_vision"]),
        "mtp_enabled": raw.get("mtp_enabled", profile["default_mtp_enabled"]),
        "prefill": raw.get("prefill", 4096),
        "expert_cache": raw.get("expert_cache", "auto"),
        "vram_reserve_mib": raw.get("vram_reserve_mib", 512),
        "ple_io": raw.get("ple_io", "direct"),
        "mtp_spec": raw.get("mtp_spec", 3),
        "readiness_timeout": raw.get("readiness_timeout", 600),
        "auto_start": _bool(os.getenv("STRATA_AUTO_START", raw.get("auto_start")), True),
    })
    if values["vision"] not in {"none", "cpu"}:
        raise ValueError("Qwen4 UD の Vision は CPU または OFF を選択してください")
    install = _default_source_root(config, source_revision=profile["id"])
    return {
        **values, "auto_start": values["auto_start"] and not strata_external(config),
        "runtime": "strata", "server_profile": "strata", "model_alias": profile["served_alias"],
        "runtime_profile": profile, "engine_version": profile["engine_version"],
        "platform_supported": platform_name.startswith("win"),
        "python": str(control / "python/python.exe"), "qwen_control_root": str(control),
        "config_path": str(install / profile["config_filename"]),
        "executable": str(_engine_exe(components)),
        "process_env": {
            "STRATA_COMPONENTS_DIR": str(components), "STRATA_INSTALL_DIR": str(install),
            "STRATA_CONTROL_INSTALL": "1", "STRATA_REQUIRE_SIGNED_COMPONENTS": "1",
            "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1", "PYTHONHOME": "", "PYTHONPATH": "",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    }


def _engine_exe(components):
    return components / "shapes/q4_lite/engine" / ENGINE_PACKAGE / "strata.exe"


def _check_digest(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"Qwen4 UD の公式ファイルの SHA-256 が一致しません: {path}")


def verify_install(settings, *, full=False):
    from .strata_runtime import verify_strata_engine

    if not settings["platform_supported"]:
        raise ValueError("Qwen4 UD の Strata 管理 runtime は Windows CUDA 13 用です")
    root = Path(settings["source_root"])
    exe = Path(settings["executable"])
    try:
        bundle = json.loads((root / "BUNDLE.json").read_text(encoding="utf-8-sig"))
        if (not isinstance(bundle, dict) or bundle.get("component") != "strata-control"
                or bundle.get("version") != "0.1.75.0" or bundle.get("target") != "windows-x86_64"
                or not Path(settings["python"]).is_file() or not (root / "serve/server.py").is_file()):
            raise ValueError("Windows 版 Strata Control 0.1.75.0 が必要です")
        if not exe.is_file() or (settings["vision"] == "cpu" and not exe.with_name("strata-vision.exe").is_file()):
            raise ValueError(f"Qwen4 UD の strata-q4-lite 0.1.74 CUDA 13 コンポーネントが必要です: {exe.parent}")
        _check_digest(exe.with_name("engine-component.json"), ENGINE_MANIFEST_SHA256)
        if not full:
            return
        for name, digest in CONTROL_FILES.items():
            _check_digest(root / name, digest)
        _check_digest(exe, ENGINE_SHA256)
        result = subprocess.run(
            [settings["python"], "-B", "-c",
             "from strata_control import engine_component, signing; "
             "assert signing.ensure_component_verifier(); "
             "print(engine_component.expand('component:strata-q4-lite', {'backend': 'cuda'}, full=True))"],
            cwd=root, env={**os.environ, **settings["process_env"]},
            capture_output=True, text=True, encoding="utf-8", timeout=120, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if Path(result.stdout.strip()).resolve() != exe.resolve():
            raise ValueError("Strata が選んだ署名済み q4_lite が固定 CUDA 13 版と一致しません")
        verify_strata_engine(
            {"exe": str(exe), "cwd": str(exe.parent), "lib_dirs": [str(exe.parent)]},
            expected_version=settings["engine_version"],
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Strata Control または署名済み q4_lite の検証に失敗しました: {exc}") from exc


def source_files(settings):
    root = Path(settings["gguf_dir"])
    return {
        role: (validate_managed_child(root, root / name, kind="model"), size, digest)
        for role, (name, size, digest) in SOURCE_FILES.items()
        if (role != "mtp" or settings["mtp_enabled"]) and (role != "mmproj" or settings["vision"] == "cpu")
    }


def _verified_sources(settings, *, full=False, check_cancel=lambda: None):
    from .local_llm_runtime_manager import ManagedLocalRuntimeManager as Manager

    sources = source_files(settings)
    # Check every size before doing any multi-GB hash pass, even if shard 1 is complete.
    for path, size, _ in sources.values():
        if not Manager._cheap_artifact_file(path, expected_size=size):
            raise ValueError(f"Qwen4 UD の共有GGUFが未取得または不完全です: {path}（{size} bytes）")
        with path.open("rb") as stream:
            if stream.read(4) != b"GGUF":
                raise ValueError(f"Qwen4 UD の GGUF ヘッダーが不正です: {path}")
    if full:
        for path, size, digest in sources.values():
            check_cancel()
            try:
                Manager._verify_hf_artifact(path, expected_size=size, expected_sha256=digest)
            except RuntimeError as exc:
                raise ValueError(f"Qwen4 UD の入力の SHA-256 照合に失敗しました: {path}: {exc}") from exc
    return {role: path for role, (path, _, _) in sources.items()}


def _derived_sizes(directory, names):
    from .local_llm_runtime_manager import ManagedLocalRuntimeManager as Manager

    sizes = {}
    for name in names:
        path = directory / name
        if not Manager._cheap_artifact_file(path):
            raise ValueError(f"Qwen4 UD の生成物が未完成です: {path}")
        sizes[name] = path.stat().st_size
    return sizes


def _check_derived(directory, names, inputs):
    sizes = _derived_sizes(directory, names)
    path = directory / RECEIPT
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Qwen4 UD の生成完了記録がありません: {path}") from exc
    if receipt != {"inputs": inputs, "sizes": sizes}:
        raise ValueError(f"Qwen4 UD の生成物が完了記録と一致しません: {directory}")


def _input_digests(settings, *roles):
    sources = source_files(settings)
    return {role: sources[role][2] for role in roles}


def config_payload(settings, sources):
    data = Path(settings["data_dir"])
    backbone = data / BACKBONE_DIR
    trunk, pack = backbone / TRUNK, backbone / PACK
    exe = Path(settings["executable"])
    cfg = {
        "exe": COMPONENT, "cwd": settings["source_root"], "arch": "qwen4exp_q4_lite",
        "model_name": settings["runtime_profile"]["canonical_model"], "aliases": [settings["model_alias"]],
        "backend": "cuda", "drafting": "off", "effort": "high", "thinking": "on",
        "port": settings["port"], "log": str(Path(settings["config_path"]).with_suffix(".log")),
        "tokenizer": str(pack / "tokenizer"), "lib_dirs": [str(exe.parent)],
        "args": ["--pack", str(pack), "--native", str(trunk), "--native-dense-gguf", str(trunk),
                 "--ple-gguf", str(sources["shard2"]), "--expert-profile", str(backbone / EXPERT_PROFILE),
                 "--expert-cache", str(settings.get("expert_cache", "auto")),
                 "--prefill", str(settings.get("prefill", 4096)),
                 "--vram-reserve-mib", str(settings.get("vram_reserve_mib", 512)),
                 "--ple-io", settings.get("ple_io", "direct"),
                 "--kv", "int8", "--spec", "2", "--max-context", str(settings["context_size"])],
    }
    if settings["vision"] == "cpu":
        cfg["args"].append("--vision")
        cfg["vision"] = {"exe": str(exe.with_name("strata-vision.exe")), "mmproj": str(sources["mmproj"]),
                         "model": str(trunk), "gpu": False, "max_tokens": 300,
                         "threads": max(1, min((os.cpu_count() or 8) // 2, 16))}
    if settings["mtp_enabled"]:
        cfg.update(qwen4_mtp=str(data / MTP_DIR), qwen4_mtp_mode="on", qwen4_mtp_spec=settings.get("mtp_spec", 3))
    return cfg


def prepared(settings):
    sources = _verified_sources(settings)
    verify_install(settings)
    path = Path(settings["config_path"])
    if not path.is_file():
        raise ValueError("Qwen4 UD のローカル準備が必要です")
    actual = json.loads(path.read_text(encoding="utf-8-sig"))
    expected = config_payload(settings, sources)
    if actual != expected:
        raise ValueError("Qwen4 UD の生成設定が現在の設定と一致しません。再度準備してください")
    data = Path(settings["data_dir"])
    _check_derived(data / BACKBONE_DIR, BACKBONE_FILES, _input_digests(settings, "shard1", "shard2"))
    if settings["mtp_enabled"]:
        _check_derived(data / MTP_DIR, MTP_FILES, _input_digests(settings, "mtp"))
    return expected


def verify_launch(settings):
    _verified_sources(settings, full=True)
    verify_install(settings, full=True)


def prepare(settings, *, cancel_event=None, on_process_started=None, on_process_finished=None):
    from src.service_manager import _remove_tracked_process, _terminate_process_tree, _track_child_process
    from .local_llm_paths import repository_root
    from .strata_runtime import _write_strata_config_atomic

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Qwen4 UD のローカル準備をキャンセルしました")

    sources = _verified_sources(settings, full=True, check_cancel=check_cancel)
    verify_install(settings, full=True)
    data = Path(settings["data_dir"])
    data.mkdir(parents=True, exist_ok=True)
    root = Path(settings["source_root"])
    log = repository_root() / "logs/models/strata-setup.log"
    log.parent.mkdir(parents=True, exist_ok=True)

    def run(*args):
        check_cancel()
        with log.open("ab") as output:
            proc = subprocess.Popen(
                [settings["python"], "-B", *args], cwd=root,
                env={**os.environ, **settings["process_env"]}, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                _track_child_process(proc)
                if on_process_started is not None:
                    on_process_started(proc)
                check_cancel()
                code = proc.wait(timeout=8 * 60 * 60)
                check_cancel()
                if code != 0:
                    raise RuntimeError(f"Qwen4 UD の変換に失敗しました: {args[0]} (exit {code})。{log} を確認してください")
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"Qwen4 UD の変換がタイムアウトしました: {args[0]}。{log} を確認してください") from exc
            finally:
                try:
                    if proc.poll() is None:
                        _terminate_process_tree(proc)
                        try:
                            proc.wait(timeout=30)
                        except subprocess.TimeoutExpired as exc:
                            raise RuntimeError(f"Qwen4 UD の変換プロセスを停止できません: PID {proc.pid}") from exc
                finally:
                    _remove_tracked_process(proc)
                    if on_process_finished is not None:
                        on_process_finished(proc)

    def backbone(stage):
        trunk = stage / TRUNK
        run(str(root / "tools/qwen4_split_gguf.py"), "--gguf", str(sources["shard1"]), "--out", str(trunk))
        run(str(root / "tools/iq_pack.py"), "--gguf", str(trunk), "--out", str(stage / PACK), "--compat-bf16")
        run("-c", "import sys; from strata_control.qwen4_family import write_uniform_profile; "
            "write_uniform_profile(sys.argv[1])", str(stage / EXPERT_PROFILE))

    def publish(folder, names, inputs, required_bytes, build):
        target = validate_managed_child(data, data / folder, kind="model")
        if target.exists():
            _check_derived(target, names, inputs)
            return
        if shutil.disk_usage(data).free < required_bytes:
            raise ValueError(f"Qwen4 UD の生成先の空き容量不足: {data}（必要 {required_bytes} bytes）")
        with tempfile.TemporaryDirectory(dir=data, prefix=f".{folder}-") as temporary:
            stage = Path(temporary) / folder
            stage.mkdir()
            build(stage)
            check_cancel()
            sizes = _derived_sizes(stage, names)
            _write_strata_config_atomic(stage / RECEIPT, {"inputs": inputs, "sizes": sizes})
            try:
                stage.rename(target)
            except FileExistsError:
                _check_derived(target, names, inputs)

    publish(BACKBONE_DIR, BACKBONE_FILES, _input_digests(settings, "shard1", "shard2"), 25_000_000_000, backbone)
    if settings["mtp_enabled"]:
        publish(MTP_DIR, MTP_FILES, _input_digests(settings, "mtp"), 2_000_000_000,
                lambda stage: run(str(root / "tools/mtp_qwen4_rt.py"), "--gguf", str(sources["mtp"]), "--out", str(stage)))
    check_cancel()
    _verified_sources(settings)
    _write_strata_config_atomic(Path(settings["config_path"]), config_payload(settings, sources))
    prepared(settings)
