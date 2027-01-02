"""呼び出し元が持つ role 付きメッセージを、道具無しで1回だけ target へ送る共通処理。"""
from __future__ import annotations

import inspect
from typing import Any, Callable

def disable_target_tools(target: Any) -> None:
    """tool-free候補でtoolが偶発実行されないよう空registryを固定する。"""

    from ..tools.registry import ToolRegistry

    empty_registry = ToolRegistry()
    setter = getattr(target, "set_tool_registry", None)
    if callable(setter):
        setter(empty_registry)
    if hasattr(target, "_native_tools_enabled"):
        target._native_tools_enabled = False
    if hasattr(target, "_tool_registry"):
        target._tool_registry = empty_registry
    recreate_agent = getattr(target, "_create_character_agent", None)
    if bool(getattr(target, "_lightweight_ephemeral_client", False)):
        # Project Overview deliberately constructed this target without any
        # Character state. Tool disabling must never resurrect that state.
        if hasattr(target, "agent"):
            target.agent = None
    elif callable(recreate_agent) and hasattr(target, "agent"):
        target.agent = recreate_agent()


def _resolve_target_method(target: Any, method_name: str) -> Callable[..., Any]:
    """履歴非保存APIの未対応を、provider実行前に判定する。"""
    method = getattr(target, method_name, None)
    if not callable(method):
        if method_name in {
            "generate_plain_text_async",
            "generate_memory_extraction_async",
        }:
            raise AttributeError(
                f"候補clientが履歴非保存APIに対応していません: {method_name}"
            )
        method = getattr(target, "generate_response_async")
    return method


async def _call_target_method(
    target: Any,
    method_name: str,
    prompt: str,
    **kwargs: Any,
) -> Any:
    """候補clientが明示対応する引数だけを渡す。

    旧Gemini/CLI実装は共通stream callbackを持たない。未対応引数による
    TypeErrorを避け、tool副作用を観測できるかも同時に返す。
    """

    method = _resolve_target_method(target, method_name)
    parameters = inspect.signature(method).parameters
    accepts_kwargs = any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    accepted = {
        key: value
        for key, value in kwargs.items()
        if accepts_kwargs or key in parameters
    }
    result = method(prompt, **accepted)
    if inspect.isawaitable(result):
        result = await result
    return result


async def _cleanup_client(client: Any) -> None:
    cleanup = getattr(client, "cleanup", None)
    if not callable(cleanup):
        return
    result = cleanup()
    if inspect.isawaitable(result):
        await result


def _split_role_messages(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, str]]]:
    """Merge system messages into one leading block and keep the turns."""

    system = "\n\n".join(
        str(item.get("content") or "")
        for item in messages
        if item.get("role") == "system" and item.get("content")
    )
    turns = [
        {
            "role": "assistant" if item.get("role") == "assistant" else "user",
            "content": str(item.get("content") or ""),
        }
        for item in messages
        if item.get("role") != "system"
    ] or [{"role": "user", "content": ""}]
    return system, turns


def _resolve_target_messages(target: Any) -> None:
    """Fail before the provider request when a target cannot answer messages."""

    if callable(getattr(target, "_generate_plain_messages_async", None)):
        return
    _resolve_target_method(target, "generate_plain_text_async")


async def _call_target_messages(
    target: Any,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int | None,
) -> Any:
    """Send caller-owned role messages as one tool-free request.

    API targets keep the roles on the wire.  A target without a messages API
    (CLI, Gemini, local engines) receives the merged system block as its
    system prompt and the turns as one plain prompt.
    """

    plain_messages = getattr(target, "_generate_plain_messages_async", None)
    if callable(plain_messages):
        return await plain_messages(
            messages, request_type="chat", max_tokens=max_tokens
        )
    system, turns = _split_role_messages(messages)
    prompt = (
        turns[0]["content"]
        if len(turns) == 1 and turns[0]["role"] == "user"
        else "\n\n".join(f"{item['role']}: {item['content']}" for item in turns)
    )
    return await _call_target_method(
        target,
        "generate_plain_text_async",
        prompt,
        system_prompt=system or None,
        max_tokens=max_tokens,
    )
