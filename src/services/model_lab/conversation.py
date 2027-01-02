"""OpenAI互換 endpoint へのストリーミング1ターンと、その計測。"""

from __future__ import annotations

import json
import statistics
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Sequence

TURN_TIMEOUT_SECONDS = 600.0


class RunCancelled(RuntimeError):
    """利用者が実行を取り消した。"""


def build_payload(model: str, messages: list[dict], generation: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    for key in ("temperature", "top_p", "top_k", "max_tokens"):
        value = generation.get(key)
        if value is not None:
            payload[key] = value
    thinking = generation.get("thinking")
    if thinking in ("on", "off"):
        payload["chat_template_kwargs"] = {"enable_thinking": thinking == "on"}
    return payload


def _open(endpoint: str, payload: dict[str, Any], api_key: str, timeout: float):
    request = urllib.request.Request(
        f"{endpoint.rstrip('/')}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {api_key}"} if api_key else {}),
        },
        method="POST",
    )
    return urllib.request.urlopen(request, timeout=timeout)


def stream_turn(
    endpoint: str,
    model: str,
    messages: list[dict],
    generation: dict[str, Any],
    *,
    api_key: str = "",
    cancel: threading.Event | None = None,
    timeout: float = TURN_TIMEOUT_SECONDS,
    opener: Callable = _open,
) -> dict[str, Any]:
    """1ターンを実行する。失敗はターンの ``error`` に残し、例外にしない（取消を除く）。"""
    payload = build_payload(model, messages, generation)
    content: list[str] = []
    reasoning: list[str] = []
    usage_tokens: int | None = None
    finish: str | None = None
    error: str | None = None
    started = time.perf_counter()
    ttft: float | None = None
    try:
        response = None
        for include_usage in (True, False):
            body = dict(payload)
            if include_usage:
                body["stream_options"] = {"include_usage": True}
            try:
                response = opener(endpoint, body, api_key, timeout)
                break
            except urllib.error.HTTPError as exc:
                text = exc.read().decode("utf-8", "replace")[:1000]
                if include_usage and exc.code in (400, 422):
                    continue
                raise RuntimeError(f"HTTP {exc.code}: {text}") from exc
        with response:
            for raw in response:
                if cancel is not None and cancel.is_set():
                    raise RunCancelled()
                if time.perf_counter() - started > timeout:
                    error = f"{timeout:.0f}秒を超えたため打ち切りました"
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    error = str(chunk["error"])[:1000]
                    break
                usage = chunk.get("usage") or {}
                if usage.get("completion_tokens") is not None:
                    usage_tokens = int(usage["completion_tokens"])
                for choice in chunk.get("choices") or []:
                    finish = choice.get("finish_reason") or finish
                    delta = choice.get("delta") or {}
                    text = delta.get("content") or ""
                    thought = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    if (text or thought) and ttft is None:
                        ttft = time.perf_counter() - started
                    content.append(text)
                    reasoning.append(thought)
    except RunCancelled:
        raise
    except Exception as exc:  # 接続断・timeout はターンの結果として残す
        error = f"{type(exc).__name__}: {exc}"[:1000]
    elapsed = time.perf_counter() - started
    if cancel is not None and cancel.is_set():
        raise RunCancelled()
    response_text = "".join(content)
    reasoning_text = "".join(reasoning)
    if not error and not response_text and not reasoning_text:
        error = "応答が空でした"
    tokens = usage_tokens
    estimated = tokens is None
    if tokens is None:
        tokens = sum(1 for piece in content if piece) + sum(1 for piece in reasoning if piece)
    decode = elapsed - ttft if ttft is not None else 0
    return {
        "response": response_text,
        "reasoning_chars": len(reasoning_text),
        "ttft_seconds": round(ttft, 3) if ttft is not None else None,
        "elapsed_seconds": round(elapsed, 3),
        "output_tokens": tokens,
        "output_tokens_estimated": estimated,
        "tokens_per_second": round(tokens / decode, 2) if tokens and decode > 0 else None,
        "finish_reason": finish,
        "error": error,
    }


def summarize_turns(turns: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """成功ターンの中央値と平均返答字数。計測できない値は None（0で埋めない）。"""

    def median(key: str) -> float | None:
        values = [turn[key] for turn in turns if not turn.get("error") and turn.get(key) is not None]
        return round(statistics.median(values), 3) if values else None

    lengths = [len(turn["response"]) for turn in turns if not turn.get("error")]
    return {
        "tokens_per_second": median("tokens_per_second"),
        "ttft_seconds": median("ttft_seconds"),
        "completion_seconds": median("elapsed_seconds"),
        "average_reply_chars": round(sum(lengths) / len(lengths), 1) if lengths else None,
    }
