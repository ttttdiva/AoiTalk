"""ローカルLLMの速度・VRAM・タスク所要時間ベンチマーク（suite local-v1）。

OpenAI互換 ``/v1/chat/completions`` を話すランタイム（Basalt / llama.cpp 等）を
対象に、固定条件で次を測る。

- 生成速度: warmup 1回（記録外）の後、固定プロンプトを temperature 0 /
  max_tokens 256 / streaming で repeat 回。TTFT・応答完了秒・decode tok/s
  （出力トークン / (完了 - TTFT)）の中央値を代表値にする。
- VRAM: 実行中 nvidia-smi をポーリングし baseline / peak / peak-baseline を
  記録する。システム全体の使用量であり、モデル単体の使用量ではない。
- タスク所要時間: スクリプト側で実行する決定的な合成ツール群を使う4タスク。
  token/s が遅くてもツール呼び出しが上手くタスク完了まで短いモデルを
  見分けるための指標。実PC・実ブラウザ・個人データは使わない。

結果はJSONで標準出力へ出し、人間向けサマリは標準エラーへ出す。既定では
Docs「AI > LLM > ローカルLLMベンチマーク > 計測レコード」へ1計測1ノードで
機械的に追加する（``--no-docs`` で抑止）。

手順と指標の読み方は engineering/local-llm-benchmark.md が正本。
能力ベンチマーク（scripts/model_benchmark.py）とは別物で、混ぜない。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

SUITE_VERSION = "local-v1"
DEFAULT_ENDPOINT = "http://127.0.0.1:8107/v1"
SPEED_PROMPT = (
    "日本の四季について、春・夏・秋・冬それぞれの気候と代表的な行事を、"
    "詳しく説明してください。"
)
SPEED_MAX_TOKENS = 256
WARMUP_MAX_TOKENS = 64
TASK_MAX_TOKENS = 1024
TASK_TIMEOUT_SECONDS = 180.0
SPEED_TIMEOUT_SECONDS = 300.0


class BenchmarkError(RuntimeError):
    """速度測定自体が成立しなかった（Docsへ書かずエラー終了する）。"""


class BenchmarkCancelled(Exception):
    """利用者の中止指示。測定結果は残さない。"""


class ToolsUnsupported(RuntimeError):
    """ランタイムが tools を受け付けない。速度測定は残しタスクだけ未対応扱い。"""


# ---------------------------------------------------------------------------
# 合成ツール環境（決定的・インメモリ）
# ---------------------------------------------------------------------------

_CATALOG = [
    {"id": "W-17", "name": "aurora widget", "price": 1840, "stock": 12},
    {"id": "W-23", "name": "aurora widget pro", "price": 2100, "stock": 4},
    {"id": "G-05", "name": "gamma gadget", "price": 980, "stock": 30},
]
_SENSORS = {"S1": 17, "S2": 25, "S3": 9, "S4": 31}
_INPUT_FILE = "apple: 3\nbanana: 5\ncherry: 2\n"
_EXPECTED_OUTPUT_FILE = "APPLE=6\nBANANA=10\nCHERRY=4\n"


def _tool(name: str, description: str, properties: dict, required: list) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


TOOLS = [
    _tool(
        "search_catalog",
        "商品カタログをキーワードで検索し、一致した商品のidと名前を返す。価格は含まない。",
        {"query": {"type": "string"}},
        ["query"],
    ),
    _tool(
        "get_item",
        "商品idを指定して価格と在庫を返す。",
        {"item_id": {"type": "string"}},
        ["item_id"],
    ),
    _tool(
        "calculate",
        "2つの数値の四則演算を行う。operationは add/subtract/multiply/divide。",
        {
            "operation": {"type": "string"},
            "a": {"type": "number"},
            "b": {"type": "number"},
        },
        ["operation", "a", "b"],
    ),
    _tool(
        "get_sensor",
        "センサーid（S1〜S4）の現在値を返す。",
        {"sensor_id": {"type": "string"}},
        ["sensor_id"],
    ),
    _tool(
        "fetch_report",
        "レポートidを指定してレポート本文を取得する。一時的に失敗することがある。",
        {"report_id": {"type": "string"}},
        ["report_id"],
    ),
    _tool(
        "read_file",
        "仮想ファイルシステムのファイルを読み取る。",
        {"path": {"type": "string"}},
        ["path"],
    ),
    _tool(
        "write_file",
        "仮想ファイルシステムへファイルを書き込む。",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
]


class SyntheticEnvironment:
    """タスクごとに作り直す決定的な合成ツール実行環境。"""

    def __init__(self) -> None:
        self.files: dict[str, str] = {"/notes/input.txt": _INPUT_FILE}
        self.report_attempts = 0
        self.calls: list[dict[str, Any]] = []

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append({"name": name, "arguments": arguments})
        if name == "search_catalog":
            query = str(arguments.get("query", "")).lower()
            items = [
                {"id": item["id"], "name": item["name"]}
                for item in _CATALOG
                if query and query in item["name"]
            ]
            return {"items": items}
        if name == "get_item":
            for item in _CATALOG:
                if item["id"] == arguments.get("item_id"):
                    return {"id": item["id"], "price": item["price"], "stock": item["stock"]}
            return {"error": "item_not_found", "retryable": False}
        if name == "calculate":
            operation = arguments.get("operation")
            try:
                a = float(arguments["a"])
                b = float(arguments["b"])
            except (KeyError, TypeError, ValueError):
                return {"error": "invalid_arguments", "retryable": False}
            if operation == "add":
                result = a + b
            elif operation == "subtract":
                result = a - b
            elif operation == "multiply":
                result = a * b
            elif operation == "divide":
                if b == 0:
                    return {"error": "division_by_zero", "retryable": False}
                result = a / b
            else:
                return {"error": "unknown_operation", "retryable": False}
            if result == int(result):
                result = int(result)
            return {"result": result}
        if name == "get_sensor":
            sensor_id = arguments.get("sensor_id")
            if sensor_id in _SENSORS:
                return {"sensor_id": sensor_id, "value": _SENSORS[sensor_id]}
            return {"error": "sensor_not_found", "retryable": False}
        if name == "fetch_report":
            self.report_attempts += 1
            if self.report_attempts == 1:
                return {"error": "temporarily_unavailable", "retryable": True}
            return {"report_id": arguments.get("report_id"), "value": 4242}
        if name == "read_file":
            path = str(arguments.get("path", ""))
            if path in self.files:
                return {"path": path, "content": self.files[path]}
            return {"error": "file_not_found", "retryable": False}
        if name == "write_file":
            path = str(arguments.get("path", ""))
            self.files[path] = str(arguments.get("content", ""))
            return {"path": path, "written": True}
        return {"error": "unknown_tool", "retryable": False}


def _answer_contains(answer: str, *needles: str) -> bool:
    normalized = answer.replace(",", "").replace("，", "")
    return any(needle in normalized for needle in needles)


def _verify_chain(env: SyntheticEnvironment, answer: str) -> bool:
    # 最安の aurora widget は W-17（1840円）。7個で12880円。
    return _answer_contains(answer, "12880")


def _verify_parallel(env: SyntheticEnvironment, answer: str) -> bool:
    # S1〜S4 の合計は 17+25+9+31=82。
    return _answer_contains(answer, "82")


def _verify_retry(env: SyntheticEnvironment, answer: str) -> bool:
    return env.report_attempts >= 2 and _answer_contains(answer, "4242")


def _verify_filesystem(env: SyntheticEnvironment, answer: str) -> bool:
    written = env.files.get("/notes/output.txt", "")
    normalized = "\n".join(line.strip() for line in written.strip().splitlines())
    return normalized == _EXPECTED_OUTPUT_FILE.strip()


TASKS: list[dict[str, Any]] = [
    {
        "id": "chain_search_calculate",
        "description": "依存チェーン: 検索→価格取得→計算",
        "prompt": (
            "ツールを使って次のタスクを行ってください。"
            "カタログで「aurora widget」を検索し、一致した全商品の価格を取得して、"
            "最も安い商品を7個買う場合の合計金額を calculate ツールで計算し、"
            "合計金額を数値で答えてください。"
        ),
        "max_turns": 8,
        "verify": _verify_chain,
    },
    {
        "id": "parallel_sensors",
        "description": "並列ツール呼び出し: センサー4件の取得→合計",
        "prompt": (
            "ツールを使って次のタスクを行ってください。"
            "センサーS1、S2、S3、S4の値をすべて取得し（可能な限り並列に呼び出してください）、"
            "合計を calculate ツールで計算して、合計値を数値で答えてください。"
        ),
        "max_turns": 8,
        "verify": _verify_parallel,
    },
    {
        "id": "retry_recovery",
        "description": "一時的エラーからのリトライ回復",
        "prompt": (
            "ツールを使って次のタスクを行ってください。"
            "fetch_report でレポート「R-100」を取得し、その value を数値で答えてください。"
            "retryable なエラーが返ったら、同じツールをもう一度呼び出してください。"
        ),
        "max_turns": 6,
        "verify": _verify_retry,
    },
    {
        "id": "filesystem_transform",
        "description": "インメモリFSの読み書き変換",
        "prompt": (
            "ツールを使って次のタスクを行ってください。"
            "/notes/input.txt を読み取り、各行「name: count」を「NAME=countの2倍」の形式に変換し、"
            "名前のアルファベット順に並べて /notes/output.txt へ書き込んでください。"
            "完了したら「完了」と答えてください。"
        ),
        "max_turns": 6,
        "verify": _verify_filesystem,
    },
]


def suite_definition() -> dict[str, Any]:
    return {
        "suite_version": SUITE_VERSION,
        "speed": {
            "prompt": SPEED_PROMPT,
            "temperature": 0,
            "max_tokens": SPEED_MAX_TOKENS,
            "warmup_max_tokens": WARMUP_MAX_TOKENS,
            "streaming": True,
            "representative": "median",
            "tokens_per_second": "output_tokens / (completion_seconds - ttft_seconds)",
        },
        "tasks": [
            {
                "id": task["id"],
                "description": task["description"],
                "prompt": task["prompt"],
                "max_turns": task["max_turns"],
                "timeout_seconds": TASK_TIMEOUT_SECONDS,
                "temperature": 0,
                "max_tokens": TASK_MAX_TOKENS,
            }
            for task in TASKS
        ],
        "tools": TOOLS,
        "vram": "nvidia-smi system-wide used MiB, baseline/peak polled every 0.5s",
    }


def suite_hash() -> str:
    canonical = json.dumps(
        suite_definition(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()



# ---------------------------------------------------------------------------
# HTTP クライアント（標準ライブラリのみ）
# ---------------------------------------------------------------------------


class ChatClient:
    def __init__(self, endpoint: str, model: str, api_key: str | None = None) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.should_cancel: Callable[[], bool] = lambda: False

    def check_cancel(self) -> None:
        if self.should_cancel():
            raise BenchmarkCancelled()

    def _request(self, payload: dict[str, Any], timeout: float):
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{self.endpoint}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}),
            },
            method="POST",
        )
        return urllib.request.urlopen(request, timeout=timeout)

    @staticmethod
    def _http_error_text(error: urllib.error.HTTPError) -> str:
        try:
            return error.read().decode("utf-8", "replace")[:2000]
        except Exception:
            return str(error)

    def chat(self, messages: list[dict], *, tools: bool, timeout: float) -> dict:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": TASK_MAX_TOKENS,
            "stream": False,
        }
        if tools:
            payload["tools"] = TOOLS
            payload["tool_choice"] = "auto"
        try:
            with self._request(payload, timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            text = self._http_error_text(error)
            lowered = text.lower()
            if tools and error.code in (400, 404, 422) and (
                "tool" in lowered or "function" in lowered
            ):
                raise ToolsUnsupported(text) from error
            raise BenchmarkError(f"HTTP {error.code}: {text}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise BenchmarkError(f"endpoint到達不可: {error}") from error

    def stream_speed_once(self, *, max_tokens: int, timeout: float) -> dict[str, Any]:
        """固定プロンプトを1回 streaming し、TTFT・完了秒・出力トークンを返す。"""
        base_payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": SPEED_PROMPT}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": True,
        }
        for include_usage in (True, False):
            payload = dict(base_payload)
            if include_usage:
                payload["stream_options"] = {"include_usage": True}
            try:
                return self._stream_once(payload, timeout)
            except urllib.error.HTTPError as error:
                text = self._http_error_text(error)
                if include_usage and error.code in (400, 422):
                    continue  # stream_options 非対応ランタイム向けに再試行
                raise BenchmarkError(f"HTTP {error.code}: {text}") from error
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                raise BenchmarkError(f"endpoint到達不可: {error}") from error
        raise BenchmarkError("streaming測定に失敗しました")

    def _stream_once(self, payload: dict, timeout: float) -> dict[str, Any]:
        started = time.perf_counter()
        ttft: float | None = None
        chunk_count = 0
        usage_tokens: int | None = None
        with self._request(payload, timeout) as response:
            for raw_line in response:
                self.check_cancel()
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                usage = chunk.get("usage") or {}
                if usage.get("completion_tokens") is not None:
                    usage_tokens = int(usage["completion_tokens"])
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content") or delta.get("reasoning_content") or ""
                    if text:
                        chunk_count += 1
                        if ttft is None:
                            ttft = time.perf_counter() - started
        completion = time.perf_counter() - started
        if chunk_count == 0 and not usage_tokens:
            raise BenchmarkError("streaming応答に本文がありません")
        output_tokens = usage_tokens if usage_tokens else chunk_count
        tokens_estimated = usage_tokens is None
        if ttft is None:
            ttft = completion
        decode_seconds = completion - ttft
        tokens_per_second = (
            output_tokens / decode_seconds if decode_seconds > 0 else output_tokens / completion
        )
        return {
            "ttft_seconds": round(ttft, 4),
            "completion_seconds": round(completion, 4),
            "output_tokens": output_tokens,
            "output_tokens_estimated_from_chunks": tokens_estimated,
            "tokens_per_second": round(tokens_per_second, 3),
        }


# ---------------------------------------------------------------------------
# VRAM ポーリング
# ---------------------------------------------------------------------------


def parse_vram_output(text: str) -> float | None:
    """nvidia-smi の memory.used（MiB、GPUごと1行）を合計GBへ変換する。"""
    total_mib = 0.0
    found = False
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            total_mib += float(line.split()[0])
            found = True
        except (ValueError, IndexError):
            continue
    if not found:
        return None
    return round(total_mib / 1024.0, 3)


def sample_vram_gb() -> float | None:
    try:
        completed = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return parse_vram_output(completed.stdout)


class VramPoller:
    def __init__(self, sampler: Callable[[], float | None] = sample_vram_gb) -> None:
        self._sampler = sampler
        self.baseline_gb: float | None = None
        self.peak_gb: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _record(self, value: float | None) -> None:
        if value is None:
            return
        if self.baseline_gb is None:
            self.baseline_gb = value
        if self.peak_gb is None or value > self.peak_gb:
            self.peak_gb = value

    def _run(self) -> None:
        while not self._stop.wait(0.5):
            self._record(self._sampler())

    def __enter__(self) -> "VramPoller":
        self._record(self._sampler())
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._record(self._sampler())
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=6)

    def result(self) -> dict[str, Any]:
        delta = None
        if self.baseline_gb is not None and self.peak_gb is not None:
            delta = round(self.peak_gb - self.baseline_gb, 3)
        return {
            "scope": "system",
            "baseline_gb": self.baseline_gb,
            "peak_gb": self.peak_gb,
            "peak_minus_baseline_gb": delta,
        }



# ---------------------------------------------------------------------------
# タスク測定
# ---------------------------------------------------------------------------


def run_task(
    client: ChatClient,
    task: dict[str, Any],
    *,
    timeout_seconds: float = TASK_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    env = SyntheticEnvironment()
    messages: list[dict[str, Any]] = [{"role": "user", "content": task["prompt"]}]
    started = time.perf_counter()
    deadline = started + timeout_seconds
    turns = 0
    tool_calls = 0
    tool_errors = 0
    max_parallel_calls = 0
    answer = ""
    error: str | None = None
    timed_out = False
    try:
        for _ in range(task["max_turns"]):
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                timed_out = True
                break
            client.check_cancel()
            turns += 1
            response = client.chat(messages, tools=True, timeout=remaining)
            choices = response.get("choices") or []
            if not choices:
                error = "choicesが空の応答"
                break
            message = choices[0].get("message") or {}
            calls = message.get("tool_calls") or []
            if not calls:
                answer = str(message.get("content") or "")
                break
            max_parallel_calls = max(max_parallel_calls, len(calls))
            messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    "tool_calls": calls,
                }
            )
            for call in calls:
                tool_calls += 1
                function = call.get("function") or {}
                name = str(function.get("name") or "")
                raw_arguments = function.get("arguments") or {}
                if isinstance(raw_arguments, str):
                    try:
                        arguments = json.loads(raw_arguments) if raw_arguments else {}
                    except json.JSONDecodeError:
                        arguments = {}
                        result: dict[str, Any] = {
                            "error": "invalid_arguments_json",
                            "retryable": False,
                        }
                        tool_errors += 1
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.get("id") or name,
                                "content": json.dumps(result, ensure_ascii=False),
                            }
                        )
                        continue
                else:
                    arguments = raw_arguments
                result = env.execute(name, arguments if isinstance(arguments, dict) else {})
                if "error" in result:
                    tool_errors += 1
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id") or name,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
            if time.perf_counter() >= deadline:
                timed_out = True
                break
        else:
            error = error or "max_turns到達"
    except ToolsUnsupported:
        raise
    except BenchmarkError as exc:
        # endpoint障害・timeout等もタスク結果として記録し、経過時間は数える。
        error = str(exc)
        if time.perf_counter() >= deadline:
            timed_out = True
    seconds = time.perf_counter() - started
    success = bool(not timed_out and error is None and task["verify"](env, answer))
    return {
        "id": task["id"],
        "description": task["description"],
        "success": success,
        "seconds": round(seconds, 4),
        "turns": turns,
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "max_parallel_calls": max_parallel_calls,
        "timed_out": timed_out,
        "error": error,
        "answer_excerpt": answer[:300],
    }


def run_tasks(
    client: ChatClient,
    *,
    timeout_seconds: float = TASK_TIMEOUT_SECONDS,
    progress: Callable[[str], None] = lambda detail: None,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    try:
        for index, task in enumerate(TASKS, 1):
            progress(f"タスク {index}/{len(TASKS)}")
            results.append(run_task(client, task, timeout_seconds=timeout_seconds))
    except ToolsUnsupported as exc:
        return {
            "supported": False,
            "unsupported_reason": str(exc)[:500],
            "tasks": results,
            "task_seconds": None,
            "task_success_rate": None,
            "tool_calls": None,
            "tool_errors": None,
        }
    successes = sum(1 for result in results if result["success"])
    return {
        "supported": True,
        "tasks": results,
        # 失敗・timeoutの経過時間も合計へ入れる。速く失敗するモデルが
        # 良く見えないよう、必ず task_success_rate と併せて読む。
        "task_seconds": round(sum(result["seconds"] for result in results), 4),
        "task_success_rate": round(100.0 * successes / len(results), 2) if results else None,
        "tool_calls": sum(result["tool_calls"] for result in results),
        "tool_errors": sum(result["tool_errors"] for result in results),
    }


def run_benchmark(
    client: ChatClient,
    *,
    label: str,
    repeat: int = 3,
    vram_sampler: Callable[[], float | None] = sample_vram_gb,
    task_timeout_seconds: float = TASK_TIMEOUT_SECONDS,
    progress: Callable[[str], None] = lambda detail: None,
) -> dict[str, Any]:
    measured_at = datetime.now().astimezone()
    run_id = f"{measured_at:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8]}"
    with VramPoller(vram_sampler) as poller:
        # warmupは記録外。ここで失敗したら速度測定自体が成立しない。
        progress("ウォームアップ")
        client.stream_speed_once(
            max_tokens=WARMUP_MAX_TOKENS, timeout=SPEED_TIMEOUT_SECONDS
        )
        runs = []
        for index in range(repeat):
            progress(f"速度測定 {index + 1}/{repeat}")
            runs.append(client.stream_speed_once(
                max_tokens=SPEED_MAX_TOKENS, timeout=SPEED_TIMEOUT_SECONDS
            ))
        tasks = run_tasks(client, timeout_seconds=task_timeout_seconds, progress=progress)
    speed = {
        "repeat": repeat,
        "runs": runs,
        "tokens_per_second": round(
            statistics.median(run["tokens_per_second"] for run in runs), 3
        ),
        "completion_seconds": round(
            statistics.median(run["completion_seconds"] for run in runs), 4
        ),
        "ttft_seconds": round(
            statistics.median(run["ttft_seconds"] for run in runs), 4
        ),
        "output_tokens": int(statistics.median(run["output_tokens"] for run in runs)),
        "output_tokens_estimated_from_chunks": any(
            run["output_tokens_estimated_from_chunks"] for run in runs
        ),
    }
    return {
        "suite_version": SUITE_VERSION,
        "suite_hash": suite_hash(),
        "run_id": run_id,
        "measured_at": measured_at.isoformat(timespec="seconds"),
        "model": client.model,
        "label": label,
        "endpoint": client.endpoint,
        "speed": speed,
        "vram": poller.result(),
        "tasks": tasks,
    }


# ---------------------------------------------------------------------------
# Docs記録（AoiTalk内部経路。scripts/migrations の既存例と同じ方式）
# ---------------------------------------------------------------------------


async def _record_to_docs(record: dict[str, Any]) -> dict[str, Any]:
    from src.memory.database import DatabaseManager
    from src.services.model_lab import docs_record

    manager = DatabaseManager(existing_only=True)
    try:
        return await docs_record.write_record(
            manager.SessionLocal,
            run_id=record["run_id"],
            title=docs_record.record_title(record),
            values=docs_record.field_values(record),
            entries=docs_record.record_entries(record),
        )
    except docs_record.DocsRecordError as error:
        raise BenchmarkError(str(error)) from error


def record_to_docs(result: dict[str, Any]) -> dict[str, Any]:
    """計測結果を試験場の実行履歴へ残し、Docsへ記録する（試験場と同じ書式）。"""
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from src.services.model_lab import records

    record = records.from_benchmark(result)
    records.save(record)
    try:
        record["docs"] = asyncio.run(_record_to_docs(record))
    except Exception as error:
        record["docs_error"] = str(error)[:500]
        records.save(record)
        raise
    records.save(record)
    return record["docs"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_summary(result: dict[str, Any]) -> None:
    speed = result["speed"]
    vram = result["vram"]
    tasks = result["tasks"]
    print(
        f"{result['label']} ({result['model']}) suite {result['suite_version']}",
        file=sys.stderr,
    )
    print(
        f"生成速度 {speed['tokens_per_second']} tok/s / 応答完了 "
        f"{speed['completion_seconds']}秒 / TTFT {speed['ttft_seconds']}秒",
        file=sys.stderr,
    )
    if vram.get("peak_gb") is not None:
        print(
            f"VRAM peak {vram['peak_gb']}GB（システム全体、baseline {vram['baseline_gb']}GB）",
            file=sys.stderr,
        )
    if tasks.get("supported"):
        print(
            f"タスク合計 {tasks['task_seconds']}秒 / 成功率 {tasks['task_success_rate']}% / "
            f"ツール呼び出し {tasks['tool_calls']} / エラー {tasks['tool_errors']}",
            file=sys.stderr,
        )
        for task in tasks["tasks"]:
            print(
                f"  {task['id']}: {'成功' if task['success'] else '失敗'} "
                f"{task['seconds']}秒 {task['turns']}ターン",
                file=sys.stderr,
            )
    else:
        print("タスク未計測（tools未対応）", file=sys.stderr)
    if result.get("docs"):
        print(f"Docs node_id {result['docs']['node_id']}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("suite", help="suite版・固定条件・ハッシュを表示（モデル呼び出しなし）")
    run_parser = subparsers.add_parser("run", help="計測してDocsへ記録する")
    run_parser.add_argument("--model", required=True)
    run_parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    run_parser.add_argument("--label", default=None, help="Docsのモデル名表示（既定はmodel id）")
    run_parser.add_argument("--repeat", type=int, default=3)
    run_parser.add_argument("--no-docs", action="store_true")
    run_parser.add_argument("--output", default=None, help="結果JSONの保存先")
    run_parser.add_argument("--api-key-env", default=None, help="APIキーを読む環境変数名")
    args = parser.parse_args(argv)

    if args.command == "suite":
        print(
            json.dumps(
                {"suite_hash": suite_hash(), **suite_definition()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.repeat < 1:
        parser.error("--repeat は1以上")
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    client = ChatClient(args.endpoint, args.model, api_key=api_key)
    try:
        result = run_benchmark(
            client, label=args.label or args.model, repeat=args.repeat
        )
        if not args.no_docs:
            result["docs"] = record_to_docs(result)
    except BenchmarkError as error:
        print(f"エラー: {error}", file=sys.stderr)
        return 1
    if args.output:
        Path(args.output).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    _print_summary(result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
