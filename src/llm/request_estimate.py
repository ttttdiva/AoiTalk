"""送信前に OpenAI への1リクエストの消費トークン上限を見積もる。"""
from __future__ import annotations

import json
from decimal import ROUND_CEILING, Decimal
from typing import Any, Callable, Mapping

from .token_estimation import model_token_count

INPUT_TOKEN_SAFETY_FACTOR = Decimal("1.5")


class UnboundedRequestError(ValueError):
    """送信前に消費の上限を定められないリクエスト。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class UnboundedMediaError(UnboundedRequestError):
    """添付の消費量を送信前に定められない。"""

    def __init__(self) -> None:
        super().__init__("media_unbounded")


def token_count(serialized_payload: str, model: Any) -> int | None:
    """Return the known model tokenizer count, or ``None`` for a safe fallback."""

    return model_token_count(serialized_payload, str(model or ""))


def input_token_bound(
    serialized_payload: str,
    *,
    model: Any,
    framing_item_count: int,
    count_tokens: Callable[[str, Any], int | None] = token_count,
) -> int:
    """Bound one serialized request with the model tokenizer plus slack.

    ``tiktoken`` is already a project dependency. The per-model encoding is
    used when available; the 1.5 multiplier and 64-token framing allowance are
    deliberate safety margins. Always retain a full token per UTF-8 byte
    unless the provider counts the wire prompt itself.
    """

    wire_bytes = len(serialized_payload.encode("utf-8"))
    framing_tokens = 64 * (1 + max(0, int(framing_item_count)))
    counted = count_tokens(serialized_payload, model)
    if counted is None:
        return wire_bytes + framing_tokens

    tokenizer_bound = int(
        (Decimal(counted) * INPUT_TOKEN_SAFETY_FACTOR).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    return max(tokenizer_bound, wire_bytes) + framing_tokens


def without_images(value: Any) -> Any:
    """The request without its images. Only the provider can count what they cost."""
    if isinstance(value, Mapping):
        return {key: without_images(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [without_images(item) for item in value
                if not (isinstance(item, Mapping) and item.get("type") == "input_image")]
    return value


def estimate_request_budget(
    payload: Mapping[str, Any],
    *,
    provider_input_count: int | None = None,
    count_tokens: Callable[[str, Any], int | None] = token_count,
) -> dict[str, Decimal]:
    """Bound every wire field, including instructions/history/tool schemas."""
    from .counted_openai_document_input import counted_document_estimate
    try:
        counted = counted_document_estimate(payload)
    except (ValueError, TypeError) as exc:
        raise UnboundedMediaError() from exc
    if counted is not None:
        return counted
    if payload.get("previous_response_id") or payload.get("conversation") or payload.get("stream"):
        raise UnboundedRequestError("unbounded_request")
    output_keys = [key for key in ("max_output_tokens", "max_completion_tokens", "max_tokens") if key in payload]
    if len(output_keys) > 1 or payload.get("service_tier") not in (None, "default"):
        raise UnboundedRequestError("unbounded_request")
    if output_keys:
        # An explicit wire limit (caller/target setting) is the hard bound.
        output = payload[output_keys[0]]
    else:
        # No limit is injected on the wire.  Reserve the documented model
        # maximum instead, which already includes reasoning tokens.
        from .openai_model_context_registry import openai_model_context_spec
        spec = openai_model_context_spec(payload.get("model"))
        output = spec.max_output_tokens if spec is not None else None
    if type(output) is not int or output <= 0:
        raise UnboundedRequestError("output_limit_required")
    if payload.get("n", 1) != 1:
        raise UnboundedRequestError("unbounded_request")
    from .image_budget import bounded_image_text_tokens, sanitize_image_payload
    if provider_input_count is not None:
        payload = without_images(payload)  # The count holds them already.
    try:
        bounded_payload, image_tokens = sanitize_image_payload(payload, payload.get("model"))
    except ValueError as exc:
        raise UnboundedMediaError() from exc
    # Media URLs/file IDs have remote token cost not bounded by their string
    # length. Only textual payloads and local function schemas are supported.
    def check(value: Any) -> None:
        if isinstance(value, Mapping):
            kind = value.get("type")
            if isinstance(kind, str) and kind in {
                "image_url", "input_image", "input_audio", "input_file", "file", "audio", "video", "item_reference",
            }:
                raise UnboundedMediaError()
            for item in value.values():
                check(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                check(item)
        elif value is not None and type(value) not in {str, int, float, bool}:
            raise UnboundedRequestError("payload_unsupported")
    check(bounded_payload)
    if payload.get("extra_headers") or payload.get("extra_query"):
        raise UnboundedRequestError("credential_override")
    extra_body = payload.get("extra_body") or {}
    if not isinstance(extra_body, dict) or set(extra_body) - {"prompt_cache_key", "prompt_cache_retention"}:
        raise UnboundedRequestError("wire_override")
    tools = payload.get("tools") or []
    if any(not isinstance(tool, dict) or tool.get("type") != "function" for tool in tools):
        raise UnboundedRequestError("billable_tool")
    serialized_payload = json.dumps(bounded_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    # Preserve the existing protocol-framing allowance. The output hard limit
    # already includes reasoning; cached inputs and reasoning are not added twice.
    framing_items = payload.get("messages") or payload.get("input")
    framing_item_count = (
        len(framing_items)
        if isinstance(framing_items, (list, tuple))
        else 1 if framing_items is not None else 0
    )
    # Responses API accepts ``input`` as one string as well as an item list.
    # A string is one framed input item; its character count is already part
    # of the tokenizer and UTF-8 byte estimate above.
    input_bound = image_tokens + (
        bounded_image_text_tokens(bounded_payload) if image_tokens else
        input_token_bound(
            serialized_payload,
            model=payload.get("model"),
            framing_item_count=framing_item_count,
            count_tokens=count_tokens,
        )
    )
    if provider_input_count is not None:
        if image_tokens or type(provider_input_count) is not int or not 0 < provider_input_count <= 1_050_000:
            raise UnboundedRequestError("input_count_invalid")
        # CountTokens includes message framing; keep modest headroom for server changes.
        input_bound = provider_input_count + max(256, (provider_input_count * 3 + 99) // 100)
    return {"input_tokens": Decimal(input_bound), "output_tokens": Decimal(output),
            "total_tokens": Decimal(input_bound + output), "requests": Decimal(1)}
