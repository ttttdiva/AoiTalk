"""共有ローカルランタイム（broker）経由の起動・停止と常駐の復元。

手順: 常駐状況を控える → 空いている常駐を止める → 実測の空きVRAMを確認 →
generation lease で起動 → 試験 → lease を返して停止 → 元の常駐を戻す。
生成中のローカルモデルがある間は開始しない。既定モデルの設定は変更しない。
"""

from __future__ import annotations

import copy
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

GIB = 1024 ** 3
# context・KV cache・compute buffer の分。重みのサイズに足す。
VRAM_OVERHEAD_GB = 1.5
# 重みの大きさから必要量を見積れないランタイム（expert をCPUに置く構成など）の下限。
VRAM_FLOOR_GB = 8.0
STOP_WAIT_SECONDS = 90.0
_SECTION = "openai_compatible_local"
_OFFLOAD_FLAGS = ("--override-tensor", "-ot", "--n-cpu-moe", "-ncmoe", "--cpu-moe")
_LLAMA_CPP_MODEL_KEYS = (
    "model_path",
    "model_alias",
    "context_size",
    "extra_args",
    "gpu_layers",
    "reasoning_effort",
    "mtp_enabled",
    "readiness_timeout",
    "executable",
)
_LLAMA_CPP_STALE_KEYS = (*_LLAMA_CPP_MODEL_KEYS, "readiness_timeout_seconds")


class LabRuntimeError(RuntimeError):
    """利用者へそのまま見せられる起動前後の失敗。"""


class ConfigOverlay:
    """``openai_compatible_local`` だけを差し替えた読み取り専用の設定。永続化しない。"""

    def __init__(self, base: Any, section: dict[str, Any], extra: dict[str, Any] | None = None):
        self._base = base
        self._section = section
        self._extra = extra or {}

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._extra:
            return self._extra[key]
        head, _, rest = key.partition(".")
        if head != _SECTION:
            return self._base.get(key, default)
        value: Any = self._section
        for part in rest.split(".") if rest else []:
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return copy.deepcopy(value)


def custom_alias(path: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(path).stem).strip("-.")[:60]
    return f"lab-{stem or 'model'}".lower()


def validate_custom_gguf(path: str) -> Path:
    candidate = Path(str(path or "").strip().strip('"'))
    if not candidate.is_absolute() or candidate.suffix.lower() != ".gguf" or not candidate.is_file():
        raise LabRuntimeError("GGUFは実在する .gguf ファイルを絶対パスで指定してください")
    return candidate


def gguf_total_bytes(path: str | Path) -> int:
    """分割GGUFは全分割の合計。"""
    target = Path(path)
    match = re.fullmatch(r"(.+)-(\d{5})-of-(\d{5})\.gguf", target.name)
    files = [target]
    if match:
        files = [
            target.with_name(f"{match[1]}-{index:05d}-of-{match[3]}.gguf")
            for index in range(1, int(match[3]) + 1)
        ]
    return sum(item.stat().st_size for item in files if item.is_file())


def run_config(base: Any, spec: dict[str, Any], core: Any) -> tuple[Any, str]:
    """選択されたモデルを起動するための一時設定と model id を返す。"""
    section = copy.deepcopy(base.get(_SECTION, {}) or {})
    llama = copy.deepcopy(section.get("llama_cpp") or {})
    custom = spec.get("custom")
    if custom:
        path = validate_custom_gguf(custom.get("model_path", ""))
        model = custom_alias(str(path))
        # 直前に選んでいたプロファイルの path / alias / 引数を持ち込まない。
        for key in ("profile_runtime", "model_root", "model_dir", "reasoning_effort", "mtp_enabled"):
            llama.pop(key, None)
        llama.update(
            model_path=str(path),
            model_alias=model,
            context_size=int(custom.get("context_size") or 16384),
            gpu_layers=int(custom["gpu_layers"]) if custom.get("gpu_layers") is not None else 99,
            extra_args=["--jinja"],
            auto_start=True,
        )
        profile_id = custom.get("runtime_profile_id")
        if profile_id or not str(llama.get("executable") or "").strip():
            from src.llm.openai_compatible_local_profiles import llama_cpp_model_profile
            from src.services.local_llm_runtime_manager import ManagedLocalRuntimeManager

            executable = ManagedLocalRuntimeManager(base).installed_managed_llama_cpp_executable(
                llama_cpp_model_profile(profile_id) if profile_id else None
            )
            if executable:
                llama["executable"] = executable
    else:
        model = str(spec.get("id") or "").strip()
        if not model:
            raise LabRuntimeError("モデルを選んでください")
        selected_runtime = core.managed_local_runtime_for_model(base, model)
        if selected_runtime == "llama_cpp" and hasattr(core, "resolve_llama_cpp_runtime"):
            # 一覧と同じ解決結果を使い、直前に選んでいた別モデルの設定を持ち込まない。
            resolved = core.resolve_llama_cpp_runtime(base, model=model)
            settings = resolved.get("settings") or {}
            for key in _LLAMA_CPP_STALE_KEYS:
                llama.pop(key, None)
            for key in _LLAMA_CPP_MODEL_KEYS:
                if key in settings and settings[key] not in (None, ""):
                    llama[key] = copy.deepcopy(settings[key])
            llama["auto_start"] = True
        else:
            llama["auto_start"] = True
            # 直前に選んでいたプロファイルの readiness_timeout を持ち込まない。
            # cold load が長いプロファイル（Amuse 900秒等）は既定値を使う。
            from src.llm.openai_compatible_local_profiles import llama_cpp_model_profile

            profile = llama_cpp_model_profile(model) or {}
            if profile.get("default_readiness_timeout"):
                llama["readiness_timeout"] = profile["default_readiness_timeout"]
    section["llama_cpp"] = llama
    section["model"] = model
    overlay = ConfigOverlay(
        base, section, {"llm_provider": "openai_compatible_local", "llm_model": model}
    )
    if core.managed_local_runtime_for_model(overlay, model) is None:
        raise LabRuntimeError(f"AoiTalkが起動を管理するローカルモデルではありません: {model}")
    return overlay, model


def query_free_vram_gb() -> float | None:
    try:
        completed = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        values = [float(line.split()[0]) for line in completed.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    if completed.returncode != 0 or not values:
        return None
    return round(sum(values) / 1024.0, 2)


def estimate_required_vram_gb(config: Any, model: str, core: Any) -> tuple[float, str]:
    """起動に必要な空きVRAMの見積りと根拠。"""
    runtime = core.managed_local_runtime_for_model(config, model)
    size = 0
    if runtime == "llama_cpp":
        settings = core._llama_cpp_settings(config, model=model, is_windows=core._IS_WINDOWS)
        args = [str(item) for item in settings.get("extra_args") or []]
        if settings.get("gpu_layers") == 0:
            return 0.0, "CPUのみで実行する設定"
        partial = isinstance(settings.get("gpu_layers"), int) and 0 < settings["gpu_layers"] < 99
        if not partial and not any(flag in args for flag in _OFFLOAD_FLAGS):
            path = str(settings.get("model_path") or "")
            if not path or not Path(path).is_file():
                logger.warning("model lab: model file missing for %s: %s", model, path)
                from src.llm.openai_compatible_local_profiles import llama_cpp_model_profile

                profile = llama_cpp_model_profile(model) or {}
                short_name = str(profile.get("label") or (Path(path).name if path else model))
                raise LabRuntimeError(f"モデルファイルが見つかりません: {short_name}")
            size = gguf_total_bytes(path)
    elif runtime == "basalt":
        from src.llm.basalt_profile import basalt_installation

        installation = basalt_installation(model)
        if installation is None:
            raise LabRuntimeError("Basalt のモデルまたはランタイムが未準備です")
        size = installation[2]["bytes"]
    if size:
        return round(size / GIB + VRAM_OVERHEAD_GB, 2), "重みのサイズ + 1.5GB"
    return VRAM_FLOOR_GB, "一部をCPUに置く構成のため下限値"


def _status_rows() -> list[dict[str, Any]]:
    from src.service_manager import _shared_local_runtime as shared

    try:
        # status は broker を起動しない読み取り。
        return [row for row in shared.client().status()["runtimes"] if row.get("running")]
    except shared.SharedRuntimeError:
        return []


class LabRuntime:
    """1回の試験の間のランタイム所有。``launch`` 後は必ず ``close`` する。"""

    def __init__(
        self,
        base_config: Any,
        *,
        core: Any = None,
        status_rows: Callable[[], list[dict[str, Any]]] = _status_rows,
        free_vram: Callable[[], float | None] = query_free_vram_gb,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if core is None:
            from src import service_manager as core
        self.core = core
        self.base_config = base_config
        self._status_rows = status_rows
        self._free_vram = free_vram
        self._sleep = sleep
        self._residents: list[dict[str, Any]] = []
        self._tickets: list[Any] = []
        self._model = ""
        self._touched = False
        self.warnings: list[str] = []

    def _stop(self, row: dict[str, Any]) -> None:
        # 他の利用者が lease を持つ runtime は broker が停止を拒否する（defer）。
        self.core.stop_owned_openai_compatible_local_servers_respecting_generation_leases(
            runtime=row.get("runtime"), model=row.get("profile_id"),
            endpoint=row.get("base_url"), timeout_seconds=0, defer_on_timeout=True,
        )

    def _wait_stopped(self, profile_ids: set[str], cancel: threading.Event) -> None:
        deadline = time.monotonic() + STOP_WAIT_SECONDS
        while not cancel.is_set() and time.monotonic() < deadline:
            busy = [
                row for row in self._status_rows()
                if row.get("profile_id") in profile_ids
                and not row.get("consumers") and not row.get("generations")
            ]
            if not busy:
                return
            self._sleep(0.5)

    def launch(
        self,
        spec: dict[str, Any],
        *,
        cancel: threading.Event,
        required_vram_gb: float | None = None,
        progress: Callable[[str, str], None] = lambda stage, detail: None,
    ) -> dict[str, Any]:
        config, model = run_config(self.base_config, spec, self.core)
        from src.shared_local_runtime.backend import is_managed

        if not is_managed(config, model, self.core):
            raise LabRuntimeError(
                "このモデルはAoiTalkの起動管理の対象外です（外部endpointまたは自動起動が無効）"
            )
        self._model = model
        rows = self._status_rows()
        if any(row.get("generations") for row in rows):
            raise LabRuntimeError("ローカルモデルが生成中です。終了してから実行してください")
        self._residents = [dict(row) for row in rows]
        resident = any(row.get("profile_id") == model for row in rows)

        required = None
        if not resident:
            required, basis = estimate_required_vram_gb(config, model, self.core)
            if required_vram_gb is not None:
                required, basis = float(required_vram_gb), "指定値"
            if rows:
                progress("preparing", "常駐中のローカルモデルを停止しています")
                self._touched = True
                for row in rows:
                    self._stop(row)
                self._wait_stopped({row.get("profile_id") for row in rows}, cancel)
            free = self._free_vram()
            if free is None:
                self.warnings.append("空きVRAMを取得できず、事前確認をしていません")
            elif free < required:
                raise LabRuntimeError(
                    f"VRAM不足です。必要 {required}GB（{basis}）に対して空き {free}GB。"
                    "GPUを使っている処理を止めるか、必要VRAMを指定してください"
                )
        if cancel.is_set():
            from .conversation import RunCancelled

            raise RunCancelled()

        progress("loading", "モデルを読み込んでいます")
        self._touched = True
        started = time.perf_counter()
        self.core.ensure_openai_compatible_local_server(
            config, model=model, raise_on_launch_error=True,
            acquire_generation_lease=True, lease_tickets=self._tickets,
        )
        load_seconds = None if resident else round(time.perf_counter() - started, 1)
        if not self._tickets:
            raise LabRuntimeError("モデルの準備が完了しませんでした")
        ticket = self._tickets[0]
        from src.llm.openai_compatible_local_profiles import local_api_key_for_url

        runtime = self.core.managed_local_runtime_for_model(config, model)
        model_path = None
        if runtime == "llama_cpp":
            settings = self.core._llama_cpp_settings(config, model=model, is_windows=self.core._IS_WINDOWS)
            model_path = str(settings.get("model_path") or "") or None
        return {
            "id": model,
            "runtime": runtime,
            "model_path": model_path,
            "alias": ticket.alias,
            "endpoint": ticket.endpoint,
            "api_key": local_api_key_for_url(config, ticket.endpoint),
            "load_seconds": load_seconds,
            "was_resident": resident,
            "required_vram_gb": required,
        }

    def close(self, progress: Callable[[str, str], None] = lambda stage, detail: None) -> None:
        """lease を返し、試験で起動したモデルを止め、元の常駐を戻す。失敗は警告に残す。"""
        while self._tickets:
            try:
                self._tickets.pop().release()
            except Exception as exc:
                logger.warning("model lab lease release failed", exc_info=True)
                self.warnings.append(f"lease の返却に失敗しました: {exc}")
        if not self._touched:
            return
        self._touched = False
        progress("restoring", "試験前の常駐状態へ戻しています")
        before = {row.get("profile_id") for row in self._residents}
        never = threading.Event()
        if self._model and self._model not in before:
            try:
                rows = [row for row in self._status_rows() if row.get("profile_id") == self._model]
                for row in rows:
                    self._stop(row)
                self._wait_stopped({self._model}, never)
            except Exception as exc:
                logger.warning("model lab runtime stop failed", exc_info=True)
                self.warnings.append(f"試験用モデルの停止に失敗しました: {exc}")
        running = {row.get("profile_id") for row in self._status_rows()}
        for row in self._residents:
            profile_id = row.get("profile_id")
            if profile_id in running or profile_id == self._model:
                continue
            try:
                self.core.ensure_openai_compatible_local_server(
                    self.base_config, model=profile_id, raise_on_launch_error=True
                )
            except Exception as exc:
                logger.warning("model lab resident restore failed", exc_info=True)
                self.warnings.append(f"常駐モデル {profile_id} を戻せませんでした: {exc}")
