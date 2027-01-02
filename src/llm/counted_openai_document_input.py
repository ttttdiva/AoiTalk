"""Request-local proof for one provider-counted Responses document request.

The count endpoint is free (OpenAI token-counting docs); the subsequent inference
must still reserve and settle the shared complimentary pool. Only the exact
server-built, tool-free, stateless payload that was counted may be sent.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from typing import Any, Mapping

MODEL = "gpt-6.1-sol"
_ALLOWED = {"model", "instructions", "input", "reasoning", "max_output_tokens", "store", "text"}
_proof: ContextVar[tuple[str, int] | None] = ContextVar("counted_document_input", default=None)


def _fingerprint(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def count_arguments(payload: Mapping[str, Any]) -> dict[str, Any]:
    if set(payload) - _ALLOWED or payload.get("model") != MODEL or payload.get("store") is not False:
        raise ValueError("unsupported document request")
    if payload.get("reasoning") != {"effort": "medium"}:
        raise ValueError("unexpected reasoning effort")
    if type(payload.get("max_output_tokens")) is not int or not 0 < payload["max_output_tokens"] <= 4096:
        raise ValueError("document output limit required")
    if not isinstance(payload.get("instructions"), str):
        raise ValueError("document instructions required")
    items = payload.get("input")
    if not isinstance(items, list) or len(items) != 1 or items[0].get("role") != "user":
        raise ValueError("invalid document input")
    content = items[0].get("content")
    if not isinstance(content, list) or not 1 <= len(content) <= 9:
        raise ValueError("invalid document pages")
    images = 0
    for part in content:
        if not isinstance(part, dict):
            raise ValueError("invalid document part")
        if part.get("type") == "input_text" and set(part) == {"type", "text"} and isinstance(part["text"], str):
            continue
        if part.get("type") != "input_image" or set(part) != {"type", "image_url", "detail"}:
            raise ValueError("unsupported document media")
        url = part["image_url"]
        if part["detail"] != "high" or not isinstance(url, str) or not url.startswith("data:image/jpeg;base64,") or len(url) > 8_000_000:
            raise ValueError("invalid document image")
        images += 1
    if not images:
        raise ValueError("document image required")
    return {k: payload[k] for k in ("model", "instructions", "input", "reasoning", "text") if k in payload}


@contextmanager
def counted_document_scope(payload: Mapping[str, Any], *, provider_count: int):
    count_arguments(payload)
    if type(provider_count) is not int or not 0 < provider_count <= 100_000:
        raise ValueError("invalid provider token count")
    # The provider counts the exact request input, including message framing.
    # Reserve a little extra in case the provider changes framing between calls.
    token = _proof.set((_fingerprint(payload), provider_count + 256))
    try:
        yield
    finally:
        _proof.reset(token)


def counted_document_estimate(payload: Mapping[str, Any]) -> dict[str, Decimal] | None:
    proof = _proof.get()
    if proof is None:
        return None
    count_arguments(payload)
    if _fingerprint(payload) != proof[0]:
        raise ValueError("counted document payload changed")
    input_tokens = Decimal(proof[1])
    output_tokens = Decimal(payload["max_output_tokens"])
    return {"input_tokens": input_tokens, "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens, "requests": Decimal(1)}
