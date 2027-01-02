"""試験の実行。同時に1本だけ、専用スレッドで 起動 → 試験 → 常駐の復元 → 記録 の順に進める。

キャラカードの読込とプロンプト組み立ては受付側（イベントループ上）の ``prepare`` で
済ませる。Docs への書き込みだけはサーバーのイベントループへ戻して実行する。
"""

from __future__ import annotations

import asyncio
import copy
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import records
from .analysis import analyze
from .conversation import TURN_TIMEOUT_SECONDS, RunCancelled, stream_turn, summarize_turns
from .suites import BENCHMARK, Suite, get_suite

logger = logging.getLogger(__name__)

MAX_TURNS = 40
MAX_TURN_CHARS = 4000
MAX_SYSTEM_PROMPT_CHARS = 40000
DOCS_TIMEOUT_SECONDS = 300
_NUMBER_LIMITS = {
    "temperature": (float, 0.0, 2.0),
    "top_p": (float, 0.0, 1.0),
    "top_k": (int, 0, 1000),
    "max_tokens": (int, 1, 16384),
}
THINKING_MODES = ("default", "on", "off")


class RunnerBusy(RuntimeError):
    """別の試験が実行中。"""


@dataclass
class Plan:
    """受付で確定した1回分の試験条件。"""

    run_id: str
    started_at: str
    suite: Suite
    spec: dict[str, Any]
    model_label: str
    character: dict[str, Any] | None = None
    prompt_engine: str | None = None
    system_prompt: str = ""
    turns: list[str] = field(default_factory=list)
    generation: dict[str, Any] = field(default_factory=dict)
    required_vram_gb: float | None = None


def _text(value: Any, limit: int, label: str) -> str:
    text = str(value or "")
    if len(text) > limit:
        raise ValueError(f"{label}は{limit}文字以内にしてください")
    return text


def _generation(suite: Suite, model_id: str, requested: dict[str, Any]) -> dict[str, Any]:
    """指定値 > モデルprofileの推奨値 > suiteの既定値。"""
    from .catalog import sampling_defaults

    merged = {**suite.generation_defaults, **sampling_defaults(model_id)}
    for key, (kind, low, high) in _NUMBER_LIMITS.items():
        value = requested.get(key)
        if value is None or value == "":
            continue
        try:
            number = kind(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} は数値で指定してください") from None
        if not low <= number <= high:
            raise ValueError(f"{key} は {low}〜{high} の範囲で指定してください")
        merged[key] = number
    thinking = str(requested.get("thinking") or "default")
    if thinking not in THINKING_MODES:
        raise ValueError("thinking は default / on / off のいずれかです")
    if thinking != "default":
        merged["thinking"] = thinking
    return merged


def model_label(spec: dict[str, Any]) -> str:
    remote = spec.get("remote")
    if remote:
        return str(remote.get("label") or remote.get("model") or remote.get("provider") or "API")
    hf = spec.get("hf")
    if hf:
        return Path(str(hf.get("filename") or hf.get("repo_id") or "model")).stem
    custom = spec.get("custom")
    if custom:
        return Path(str(custom.get("model_path") or "").strip().strip('"')).stem
    from src.llm.basalt_profile import basalt_model_options
    from src.llm.openai_compatible_local_profiles import (
        freetoken_model_profile,
        llama_cpp_model_profile,
        strata_model_profile,
    )

    model_id = str(spec.get("id") or "").strip()
    profile = (
        llama_cpp_model_profile(model_id)
        or strata_model_profile(model_id)
        or freetoken_model_profile(model_id)
        or next((item for item in basalt_model_options("win32") if item["id"] == model_id), None)
    )
    return str((profile or {}).get("label") or model_id)


async def prepare(payload: dict[str, Any]) -> Plan:
    """入力を検証し、システムプロンプトとターンを確定する。"""
    from . import huggingface, prompting
    from .runtime import validate_custom_gguf

    suite = get_suite(str(payload.get("suite_id") or ""))
    model = payload.get("model") or {}
    custom = model.get("custom")
    hf = model.get("hf")
    remote = model.get("remote")
    if hf:
        repo_id = huggingface.parse_hf_repo_id(str(hf.get("repo_id") or ""))
        filename = str(hf.get("filename") or "").strip()
        files = [str(item).strip() for item in (hf.get("files") or [filename]) if str(item).strip()]
        if not repo_id or not filename or not files:
            raise ValueError("Hugging Face のリポジトリとファイルを選んでください")
        spec: dict[str, Any] = {
            "hf": {
                "repo_id": repo_id,
                "filename": filename,
                "files": files,
                "required_vram_gb": hf.get("required_vram_gb"),
            }
        }
        model_id = ""
    elif remote:
        provider = str(remote.get("provider") or "").strip()
        remote_model = str(remote.get("model") or "").strip()
        if not provider or not remote_model:
            raise ValueError("APIモデルを指定してください")
        spec = {
            "remote": {
                "provider": provider,
                "model": remote_model,
                "label": str(remote.get("label") or remote_model),
                "tier": str(remote.get("tier") or "api"),
            }
        }
        model_id = f"remote:{provider}:{remote_model}"
    elif custom:
        validate_custom_gguf(custom.get("model_path", ""))
        spec = {"custom": dict(custom)}
        model_id = ""
    else:
        model_id = str(model.get("id") or "").strip()
        if not model_id:
            raise ValueError("モデルを選んでください")
        spec = {"id": model_id}

    now = datetime.now().astimezone()
    plan = Plan(
        run_id=records.new_run_id(now),
        started_at=now.isoformat(timespec="seconds"),
        suite=suite,
        spec=spec,
        model_label=model_label(spec),
        required_vram_gb=payload.get("required_vram_gb"),
    )
    if suite.kind == BENCHMARK:
        return plan

    slug = str(payload.get("character_slug") or "").strip()
    if suite.requires_character and not slug:
        raise ValueError("キャラクターを選んでください")
    if slug and (suite.requires_character or suite.allows_character):
        engine = str(payload.get("prompt_engine") or "classic")
        if engine not in prompting.PROMPT_ENGINES:
            raise ValueError(f"未対応のプロンプト組み立てです: {engine}")
        snapshot = await prompting.character_snapshot(slug)
        plan.character = snapshot["record"]
        plan.prompt_engine = engine
        plan.system_prompt = prompting.build_system_prompt(snapshot["card"], engine)
    if suite.allows_system_prompt:
        override = _text(payload.get("system_prompt"), MAX_SYSTEM_PROMPT_CHARS, "システムプロンプト")
        if override.strip():
            plan.system_prompt = override
            plan.prompt_engine = "custom"

    requested = payload.get("turns")
    turns = list(suite.default_turns) if requested is None else list(requested)
    name = ((plan.character or {}).get("name") or "あなた").removesuffix("_U1")
    plan.turns = [
        _text(turn, MAX_TURN_CHARS, "ターン").replace("{name}", name)
        for turn in turns if str(turn or "").strip()
    ]
    if not plan.turns:
        raise ValueError("ターンを1つ以上入力してください")
    if len(plan.turns) > MAX_TURNS:
        raise ValueError(f"ターンは{MAX_TURNS}個までです")
    plan.generation = _generation(suite, model_id, payload.get("generation") or {})
    return plan


def _new_record(plan: Plan) -> dict[str, Any]:
    custom = plan.spec.get("custom") or {}
    model_id = plan.spec.get("id") or ""
    return {
        "run_id": plan.run_id,
        "status": "running",
        "model_choice": plan.spec,
        "required_vram_gb": plan.required_vram_gb,
        "started_at": plan.started_at,
        "finished_at": None,
        "suite": {
            "id": plan.suite.id,
            "label": plan.suite.label,
            "version": plan.suite.version,
            "hash": plan.suite.fingerprint(plan.turns),
        },
        "model": {
            "id": model_id,
            "label": plan.model_label,
            "alias": None,
            "runtime": None,
            "endpoint": None,
            "model_path": custom.get("model_path"),
        },
        "character": plan.character,
        "prompt_engine": plan.prompt_engine,
        "system_prompt": plan.system_prompt,
        "generation": plan.generation,
        "turns": [],
        "metrics": {
            "tokens_per_second": None,
            "ttft_seconds": None,
            "completion_seconds": None,
            "vram_gb": None,
            "load_seconds": None,
            "average_reply_chars": None,
        },
        "benchmark": None,
        "vram": {},
        "judgement": None,
        "warnings": [],
        "error": None,
        "docs": None,
        "docs_error": None,
    }


class LabRunner:
    def __init__(
        self,
        config_getter: Callable[[], Any],
        docs_writer: Callable[[dict[str, Any]], Any],
        *,
        runtime_factory: Callable[[Any], Any] | None = None,
        stream: Callable[..., dict[str, Any]] = stream_turn,
        vram_sampler: Callable[[], float | None] | None = None,
        records_root: Path | None = None,
    ):
        """``docs_writer`` は記録を受け取り ``{"node_id": ...}`` を返すコルーチン関数。"""
        self._config_getter = config_getter
        self._docs_writer = docs_writer
        self._runtime_factory = runtime_factory
        self._stream = stream
        self._vram_sampler = vram_sampler
        self.records_root = records_root
        self._lock = threading.Lock()
        self._state: dict[str, Any] | None = None
        self._cancel = threading.Event()
        self._handle: Any = None
        self._thread: threading.Thread | None = None

    # ── 状態 ─────────────────────────────────

    def state(self) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._state)

    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _update(self, **values: Any) -> None:
        with self._lock:
            if self._state is not None:
                self._state.update(values)

    def _progress(self, stage: str, detail: str = "") -> None:
        self._update(stage=stage, detail=detail)

    # ── 開始・中止 ───────────────────────────

    def start(self, plan: Plan, loop: asyncio.AbstractEventLoop) -> dict[str, Any]:
        from src.llm.generation_cancellation import GenerationCancellationHandle

        with self._lock:
            if self.busy():
                raise RunnerBusy("別の試験を実行中です")
            self._cancel = threading.Event()
            self._handle = GenerationCancellationHandle(run_id=plan.run_id)
            self._state = {
                "run_id": plan.run_id,
                "status": "running",
                "stage": "preparing",
                "detail": "",
                "started_at": plan.started_at,
                "suite_id": plan.suite.id,
                "suite_label": plan.suite.label,
                "model_label": plan.model_label,
                "character_label": (plan.character or {}).get("label"),
                "turn_total": len(plan.turns),
                "turns": [],
                "error": None,
            }
            self._thread = threading.Thread(
                target=self._run, args=(plan, loop), name="model-lab-run", daemon=True
            )
            self._thread.start()
        return self.state()

    def cancel(self) -> bool:
        with self._lock:
            if not self.busy() or not self._state or self._state["stage"] in ("recording", "finished"):
                return False
            self._cancel.set()
            handle = self._handle
        handle.request_cancel()
        self._update(detail="中止しています")
        return True

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    # ── 実行（専用スレッド） ─────────────────

    def _run(self, plan: Plan, loop: asyncio.AbstractEventLoop) -> None:
        from src.llm.generation_cancellation import set_current_generation_cancellation

        set_current_generation_cancellation(self._handle)
        record = _new_record(plan)
        status = "failed"
        try:
            self._execute(plan, record, loop)
            status = "completed"
            if plan.suite.kind != BENCHMARK and all(turn.get("error") for turn in record["turns"]):
                status = "failed"
                record["error"] = f"全ターンが失敗しました: {record['turns'][0]['error']}"
        except RunCancelled:
            status = "cancelled"
        except Exception as exc:
            if self._cancel.is_set():
                status = "cancelled"
            else:
                logger.warning("model lab run failed", exc_info=True)
                record["error"] = str(exc)[:2000] or type(exc).__name__
        with self._lock:
            if self._cancel.is_set() or status == "cancelled":
                self._state.update(status="cancelled", stage="finished", detail="")
                return
            self._state.update(stage="recording", detail="保存中")
        record["status"] = status
        record["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            records.save(record, self.records_root)
            if status == "completed":
                self._progress("recording", "Docsへ記録しています")
                self._record_docs(record, loop)
                records.save(record, self.records_root)
        except Exception as exc:
            logger.warning("model lab result save failed", exc_info=True)
            record["error"] = f"結果を保存できませんでした: {exc}"
            status = "failed"
        self._update(
            status="done" if status == "completed" else status,
            stage="finished",
            detail="",
            error=record["error"],
        )

    def _record_docs(self, record: dict[str, Any], loop: asyncio.AbstractEventLoop) -> None:
        future = None
        try:
            future = asyncio.run_coroutine_threadsafe(self._docs_writer(record), loop)
            record["docs"] = future.result(timeout=DOCS_TIMEOUT_SECONDS)
            record["docs_error"] = None
        except Exception as exc:
            if future is not None:
                future.cancel()
            logger.warning("model lab docs record failed", exc_info=True)
            record["docs_error"] = str(exc)[:1000] or type(exc).__name__

    def _execute(self, plan: Plan, record: dict[str, Any], loop: asyncio.AbstractEventLoop | None = None) -> None:
        from src.service_manager._shared_local_runtime import acquire_progress
        from scripts.local_llm_benchmark import VramPoller, sample_vram_gb

        if plan.spec.get("remote"):
            self._execute_remote(plan, record, loop)
            return

        spec = plan.spec
        if spec.get("hf"):
            from . import huggingface

            hf = spec["hf"]
            self._progress("downloading", Path(hf["filename"]).name)
            downloaded = huggingface.download_gguf(
                hf["repo_id"],
                hf["files"],
                config=self._config_getter(),
                cancel=self._cancel,
                progress=self._progress,
            )
            self._progress("registering", downloaded.stem)
            huggingface.register_downloaded_model(
                downloaded,
                repo_id=hf["repo_id"],
                required_vram_gb=hf.get("required_vram_gb") or plan.required_vram_gb,
                root=self.records_root,
            )
            spec = {"custom": {"model_path": str(downloaded)}}
            record["model_choice"] = spec
            record["model"]["model_path"] = str(downloaded)
            record["model"]["label"] = downloaded.stem

        runtime = self._runtime()
        sampler = self._vram_sampler or sample_vram_gb
        try:
            with VramPoller(sampler) as poller:
                with acquire_progress(
                    lambda info: self._progress("loading", f"読み込み中 {int(info.get('elapsed_s') or 0)}秒")
                ):
                    launched = runtime.launch(
                        spec,
                        cancel=self._cancel,
                        required_vram_gb=plan.required_vram_gb,
                        progress=self._progress,
                    )
                record["model"].update(
                    id=launched["id"],
                    alias=launched["alias"],
                    runtime=launched["runtime"],
                    endpoint=launched["endpoint"],
                    model_path=launched.get("model_path") or record["model"]["model_path"],
                )
                record["metrics"]["load_seconds"] = launched["load_seconds"]
                if launched["was_resident"]:
                    record["warnings"].append("常駐中のモデルを使ったため、ロード時間は未計測です")
                if self._cancel.is_set():
                    raise RunCancelled()
                if plan.suite.kind == BENCHMARK:
                    self._benchmark(plan, record, launched, sampler)
                else:
                    self._conversation(plan, record, launched)
            if plan.suite.kind != BENCHMARK:
                record["vram"] = poller.result()
                record["metrics"]["vram_gb"] = record["vram"].get("peak_gb")
        finally:
            runtime.close(self._progress)
            record["warnings"].extend(runtime.warnings)

    def _build_remote_client(self, remote: dict[str, Any]) -> Any:
        from src.llm.manager import TargetConfig, initialize_llm_client

        config = self._config_getter()
        provider = remote["provider"]
        model_id = remote["model"]
        target = TargetConfig(
            config,
            {
                "llm_provider": provider,
                "llm_model": model_id,
                "runtime.lightweight_ephemeral_client": True,
            },
        )
        return initialize_llm_client(target)

    def _remote_turn(
        self,
        client: Any,
        messages: list[dict[str, str]],
        loop: asyncio.AbstractEventLoop | None,
    ) -> dict[str, Any]:
        import time

        started = time.perf_counter()
        system_prompt = "\n\n".join(m["content"] for m in messages if m["role"] == "system") or None
        prompt_parts = []
        for m in messages:
            if m["role"] == "user":
                prompt_parts.append(f"User: {m['content']}")
            elif m["role"] == "assistant":
                prompt_parts.append(f"Assistant: {m['content']}")
        prompt = messages[-1]["content"] if len([m for m in messages if m["role"] != "system"]) == 1 else "\n\n".join(prompt_parts)
        text = ""
        error = None
        try:
            coro = client.generate_plain_text_async(prompt, system_prompt=system_prompt)
            if loop is not None and loop.is_running():
                future = asyncio.run_coroutine_threadsafe(coro, loop)
                text = str(future.result(timeout=TURN_TIMEOUT_SECONDS) or "")
            else:
                text = str(asyncio.run(coro) or "")
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:1000]
        elapsed = time.perf_counter() - started
        if self._cancel.is_set():
            raise RunCancelled()
        if not error and not text:
            error = "応答が空でした"
        est_tokens = max(1, len(text) // 2) if text else 0
        tps = round(est_tokens / elapsed, 2) if elapsed > 0 and est_tokens > 0 else None
        return {
            "response": text,
            "reasoning_chars": 0,
            "ttft_seconds": round(elapsed, 3) if text else None,
            "elapsed_seconds": round(elapsed, 3),
            "output_tokens": est_tokens if text else 0,
            "output_tokens_estimated": True,
            "tokens_per_second": tps,
            "finish_reason": "stop" if text else None,
            "error": error,
        }

    def _execute_remote(
        self,
        plan: Plan,
        record: dict[str, Any],
        loop: asyncio.AbstractEventLoop | None,
    ) -> None:
        from src.services.session_llm_generation import cleanup_ephemeral_llm_client

        remote = plan.spec["remote"]
        self._progress("preparing", remote["label"])
        client = self._build_remote_client(remote)
        record["model"].update(
            id=f"remote:{remote['provider']}:{remote['model']}",
            alias=remote["model"],
            runtime=remote["tier"],
            endpoint=remote["provider"],
        )
        try:
            if plan.suite.kind == BENCHMARK:
                self._progress("running", "計測しています")
                prompt = "日本の四季の特徴を簡潔に300文字程度で説明してください。"
                reply = self._remote_turn(client, [{"role": "user", "content": prompt}], loop)
                record["metrics"].update(
                    tokens_per_second=reply.get("tokens_per_second"),
                    ttft_seconds=reply.get("ttft_seconds"),
                    completion_seconds=reply.get("elapsed_seconds"),
                    vram_gb=None,
                    load_seconds=None,
                )
                record["benchmark"] = {
                    "run_id": plan.run_id,
                    "measured_at": plan.started_at,
                    "suite_version": plan.suite.version,
                    "suite_hash": plan.suite.fingerprint([]),
                    "speed": {
                        "tokens_per_second": reply.get("tokens_per_second"),
                        "ttft_seconds": reply.get("ttft_seconds"),
                        "completion_seconds": reply.get("elapsed_seconds"),
                    },
                    "vram": {},
                    "tasks": {"supported": False},
                }
                if reply.get("error"):
                    raise RuntimeError(reply["error"])
            else:
                messages: list[dict[str, str]] = []
                if plan.system_prompt:
                    messages.append({"role": "system", "content": plan.system_prompt})
                for index, user in enumerate(plan.turns, 1):
                    if self._cancel.is_set():
                        raise RunCancelled()
                    self._progress("running", f"ターン {index}/{len(plan.turns)}")
                    messages.append({"role": "user", "content": user})
                    reply = self._remote_turn(client, messages, loop)
                    turn = {"index": index, "user": user, "label": None, **reply}
                    record["turns"].append(turn)
                    record["metrics"].update(summarize_turns(record["turns"]))
                    self._update(turns=copy.deepcopy(record["turns"]))
                    if reply.get("response"):
                        messages.append({"role": "assistant", "content": reply["response"]})
                    else:
                        messages.pop()
                try:
                    analyze(record)
                except Exception as exc:
                    logger.warning("model lab judge failed", exc_info=True)
                    record["warnings"].append(f"判定に失敗しました: {exc}")
        finally:
            try:
                if loop is not None and loop.is_running():
                    asyncio.run_coroutine_threadsafe(cleanup_ephemeral_llm_client(client), loop).result(timeout=15)
            except Exception:
                logger.debug("model lab remote client cleanup skipped", exc_info=True)

    def _runtime(self) -> Any:
        if self._runtime_factory is not None:
            return self._runtime_factory(self._config_getter())
        from .runtime import LabRuntime

        return LabRuntime(self._config_getter())

    def _benchmark(self, plan: Plan, record: dict[str, Any], launched: dict[str, Any], sampler) -> None:
        from scripts.local_llm_benchmark import BenchmarkCancelled, ChatClient, run_benchmark

        client = ChatClient(launched["endpoint"], launched["alias"], api_key=launched.get("api_key") or None)
        client.should_cancel = self._cancel.is_set
        self._progress("running", "計測しています")
        try:
            result = run_benchmark(
                client,
                label=plan.model_label,
                vram_sampler=sampler,
                progress=lambda detail: self._progress("running", detail),
            )
        except BenchmarkCancelled:
            raise RunCancelled() from None
        result["run_id"] = plan.run_id
        result["measured_at"] = plan.started_at
        measured = records.from_benchmark(result, record["model"])
        measured["metrics"]["load_seconds"] = record["metrics"]["load_seconds"]
        for key in ("suite", "metrics", "benchmark", "vram"):
            record[key] = measured[key]

    def _conversation(self, plan: Plan, record: dict[str, Any], launched: dict[str, Any]) -> None:
        messages: list[dict[str, str]] = []
        if plan.system_prompt:
            messages.append({"role": "system", "content": plan.system_prompt})
        for index, user in enumerate(plan.turns, 1):
            if self._cancel.is_set():
                raise RunCancelled()
            self._progress("running", f"ターン {index}/{len(plan.turns)}")
            messages.append({"role": "user", "content": user})
            reply = self._stream(
                launched["endpoint"],
                launched["alias"],
                messages,
                plan.generation,
                api_key=launched.get("api_key") or "",
                cancel=self._cancel,
                timeout=TURN_TIMEOUT_SECONDS,
            )
            turn = {"index": index, "user": user, "label": None, **reply}
            record["turns"].append(turn)
            record["metrics"].update(summarize_turns(record["turns"]))
            self._update(turns=copy.deepcopy(record["turns"]))
            if reply.get("response"):
                messages.append({"role": "assistant", "content": reply["response"]})
            else:
                # 返答が無いターンは履歴へ残さない（userが連続するのを避ける）。
                messages.pop()
        try:
            analyze(record)
        except Exception as exc:
            logger.warning("model lab judge failed", exc_info=True)
            record["warnings"].append(f"判定に失敗しました: {exc}")
