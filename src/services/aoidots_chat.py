"""Ordinary chat on the runtime. The client keeps persistence and the screen; the runtime runs the turn.

A CLI with a lasting session of its own answers through ``aoidots_cli_desk``, with the same tools. A turn
neither covers (character mode, images, another CLI) is answered by its own path, and the next turn here
receives what was said in between.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Any
import uuid

from src.jobs.types import RouteEntry

logger = logging.getLogger(__name__)


def _ordinary(client: Any, image: Any) -> bool:
    """Whether this is a plain message of an owner in a saved conversation."""
    from src.persona_slot import current as persona
    from src.services.turn_context import get_turn_context

    turn = get_turn_context()
    # Jobs, Help and image turns stay where they are. So do owners without a personal profile.
    if image or turn.job_id or turn.suppress_automatic_context or not client.current_session_id:
        return False
    try:
        uuid.UUID(str(client._get_session_user_id()))
    except ValueError:
        return False
    if persona().private_window() is not None:
        return False
    # The owner's own chat carries its character and rules in this field too; ``_notes`` says them. Another
    # Agent's prompt is its own.
    if not getattr(turn, "default_chat_agent", False) and str(getattr(client, "_isolated_system_prompt_override", "") or ""):
        return False
    if client.character_name:
        try:
            record = (client.config.get_character_config(client.character_name) or {}).get("_db_character", {})
        except Exception:
            record = {}
        if not persona().custom_instructions_allowed(record):
            return False  # Character mode keeps its own prompt and tools.
    return True


def cli_route(client: Any, *, image: Any = None) -> dict[str, Any] | None:
    """CLI クライアントで選んだモデル。Codex の会話は KT が持つ。"""
    from src.jobs.harness_routes import executor_id_for_provider
    from src.llm.tool_exposure import is_review_generation
    from .aoidots_external import LEADS
    from .aoidots_kanban import find_kanban

    given = getattr(client, "_agent_route", None)
    given = given if isinstance(given, dict) else {}
    config = getattr(client, "config", None)
    config_get = config.get if callable(getattr(config, "get", None)) else (lambda *_a, **_kw: None)
    provider = str(given.get("provider") or config_get("llm_provider") or "").strip().lower()
    route = {"executor": executor_id_for_provider(provider), "provider": provider, "model": getattr(client, "model_name", None),
             "effort": given.get("effort") or config_get(provider.replace("-", "_") + ".reasoning_effort") or None,
             "billing": "subscription", **({"quota_scope": given["quota_scope"]} if given.get("quota_scope") else {})}
    if route["executor"] not in LEADS or not route["model"]:
        return None
    if not _ordinary(client, image) or is_review_generation(client) or find_kanban() is None:
        return None
    return route


def chat_route(client: Any, *, image: Any = None) -> RouteEntry | None:
    """The route the runtime may run for this turn, or None when another path owns it."""
    from src.jobs.harness_routes import executor_id_for_provider
    from src.services.model_roles_service import route_billing_class
    from .aoidots_relay import on_kt

    config = client.config
    if not _ordinary(client, image):
        return None
    provider = str(client.provider_label or "").strip().lower()
    executor = executor_id_for_provider(provider)
    if not on_kt(executor, "chat") or executor not in ("api_llm", "codex"):
        return None
    agent_route = getattr(client, "_agent_route", None)
    raw = {"kind": "llm", "provider": provider, "model": client.model_name}
    if isinstance(agent_route, dict):
        raw.update({key: agent_route[key] for key in ("billing", "campaign") if agent_route.get(key)})
    billing = route_billing_class(config, raw)
    if billing not in ("free", "subscription"):
        return None  # A pay-per-use model is never handed to a loop with auxiliary requests.
    return RouteEntry(executor, provider, client.model_name, client._get_reasoning_effort() or None,
                      options={"billing": billing, "role": "main",
                               **({"campaign": raw["campaign"]} if "campaign" in raw else {})})


async def _notes(client: Any, *, project: bool, context: Any = ()) -> tuple[str, str]:
    """What this AoiTalk conversation adds to the answering model: its rules, and what is known for this turn."""
    from src.persona_slot import current as persona
    from src.services.project_context import get_runtime_project_context
    from src.services.user_settings_service import get_user_custom_instructions_sync

    parts = []
    if client.character_name:
        try:
            character = client.config.get_character_config(client.character_name) or {}
            name = character.get("name", client.character_name)
            intro = persona().intro(character.get("_db_character", {}), name)
            parts.append(intro or f"あなたは「{name}」です。{(character.get('personality') or {}).get('details', '')}".strip())
        except Exception:
            logger.debug("Chat persona is unavailable", exc_info=True)
    parts.append("AoiTalkの会話です。日本語で簡潔に答えてください。構成や流れの図が役立つ場合だけ mermaid のコードブロックを使えます。")
    owner = client._get_session_user_id()

    async def work_rules() -> str:
        try:
            from src.services.work_rule_service import is_character_mode_blocked, load_active_work_rules_prompt_sync

            if is_character_mode_blocked(config=client.config, character_name=client.character_name):
                return ""
            active_proj = (get_runtime_project_context() or {}).get("id") if project else None
            return await asyncio.to_thread(
                load_active_work_rules_prompt_sync, str(owner or ""),
                project_id=str(active_proj) if active_proj else None,
            )
        except Exception:
            logger.debug("Work rules prompt injection skipped", exc_info=True)
            return ""

    # Independent reads use separate sessions. Keep prompt order independent of completion order.
    instructions, work_rules_prompt = await asyncio.gather(
        asyncio.to_thread(get_user_custom_instructions_sync, owner), work_rules(),
    )
    custom = str(instructions or "").strip()
    if custom:
        parts.append("ユーザー別の追加指示:\n" + custom)
    if project and (active := (get_runtime_project_context() or {}).get("id")):
        try:
            from src.services.workspace_agents import load_project_agents_instructions
            rules = str(load_project_agents_instructions(str(active)) or "").strip()
        except Exception:
            rules = ""
            logger.warning("Project instructions could not be read", exc_info=True)
        if rules:
            parts.append("プロジェクト固有の指示 (.agents/AGENTS.md):\n" + rules)
    # The tool hints name the tools of the other runtime.
    known = []
    if work_rules_prompt:
        known.append(work_rules_prompt)
    known.extend(f"{title}:\n{block}" for title, block in context if block and title != "Current tool hints")
    return "\n\n".join(part for part in parts if part), "\n\n".join(known)


def _history(client: Any, user_input: str) -> list[dict[str, str]]:
    history = [{"role": item["role"], "content": str(item["content"])} for item in client.history_manager.get_all()
               if item.get("role") in ("user", "assistant") and item.get("content")]
    if history and history[-1] == {"role": "user", "content": user_input}:
        history.pop()
    return history


class _Screen:
    """The runtime events in the shape the chat already streams and records."""

    def __init__(self, callback: Any):
        self.callback, self.open, self.records = callback, False, []

    async def emit(self, kind: str, data: dict[str, Any]) -> None:
        if self.callback is not None:
            value = self.callback(kind, data)
            if inspect.isawaitable(value):
                await value

    async def text(self, value: str) -> None:
        if value:
            if not self.open:
                self.open = True
                await self.emit("stream_start", {"message": "応答を生成しています"})
            await self.emit("stream_token", {"content": value})

    async def __call__(self, kind: str, data: dict[str, Any]) -> None:
        from src.llm.native_runtime import ToolExecutionRecord

        if kind == "message.delta":
            await self.text(str(data.get("text") or ""))
        elif kind == "tool.start":
            self.open = False
            name, call = str(data.get("name") or ""), str(data.get("tool_call_id") or "")
            await self.emit("tool_start", {"tool": name, "tool_args": data.get("args") or {}, "operation_id": call,
                                           "tool_call_id": call, "message": f"{name} を実行しています"})
        elif kind == "tool.complete":
            name, call = str(data.get("name") or ""), str(data.get("tool_call_id") or "")
            args, failed = data.get("args") or {}, bool(data.get("is_error"))
            result = data.get("result")
            result = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
            self.records.append(ToolExecutionRecord(name, args, result, call, error_code="tool_error" if failed else ""))
            await self.emit("tool_end", {
                "tool": name, "tool_args": args, "operation_id": call, "tool_call_id": call, "executed": True,
                "tool_result": {"tool": name, "arguments": args, "output": result, "success": not failed,
                                "error": result if failed else None, "executed": True, "tool_call_id": call},
                "message": f"{name} が失敗しました" if failed else f"{name} を実行しました"})


async def run_chat_turn(client: Any, route: RouteEntry, user_input: str, *, stream_callback: Any = None,
                        steering_callback: Any = None) -> str | None:
    """Answer one chat message. A failure before any visible output is the provider's own error.

    None means that KT did not start and the direct provider path has to answer.
    """
    from .terrarium import RuntimeUnavailable

    screen = _Screen(stream_callback)
    rules, known = await _notes(client, project=client._project_context_enabled_for_turn(), context=(
        *client._current_prompt_stable_context, *client._current_prompt_dynamic_context))
    try:
        answer = await _kt_answer(client, route, user_input, screen, rules, known, steering_callback)
    except RuntimeUnavailable:
        return None
    await screen.emit("stream_end", {"content": answer})
    return answer


async def _kt_answer(client, route, user_input, screen, rules, known, steering_callback):
    from src.llm.generation_cancellation import GenerationInterrupted, get_current_generation_cancellation
    from . import aoidots_desk, aoidots_handover
    from .agent_route_fallback_policy import RoutePreflightFailure
    from .terrarium import RuntimeTurnError, desk as kt
    from .terrarium.models import record_codex_limit
    from .outbound_privacy_service import effective_privacy_mode

    if route.executor == "codex" and effective_privacy_mode(
            client.config, session_context=getattr(client, "_privacy_session_context", None),
            project_metadata=getattr(client, "_privacy_project_metadata", None),
            user_id=client._get_session_user_id()) != "direct":
        raise RoutePreflightFailure("provider_unavailable")
    handle = get_current_generation_cancellation()

    async def steer():
        # 画面の追記は DB 保存と同時に確定する。保存中の予約も結果を待ってから渡す。
        value = steering_callback() if steering_callback else []
        value = await value if inspect.isawaitable(value) else value
        pending = handle.consume_interrupt_reservations() if handle else []
        return await GenerationInterrupted([value] if isinstance(value, str) else value, pending).resolve_instructions()

    handover = getattr(client, "_aoidots_handover", None) or {}
    retry = handover.get("handed_over") and handover.get("from_native") is False
    if handover.get("from_native") and handover.get("notes"):
        known += "\n\n" + aoidots_desk.continuation_prompt("\n\n---\n\n".join(handover["notes"]))
    from .agent_run_service import get_current_agent_run_id
    from .chat_restart_recovery import resumed_run
    from .turn_context import get_turn_context

    owner, conversation = client._get_session_user_id(), str(client.current_session_id)
    resumed = resumed_run(get_turn_context().client_message_id)
    input_id = (kt.interrupted(owner, conversation, resumed) if resumed else None
                ) or f"{resumed or get_current_agent_run_id() or ''}:{uuid.uuid4().hex}"
    try:
        reply = await kt.turn(owner, conversation, user_input, route,
                              input_id=input_id, on_event=screen, history=_history(client, user_input),
                              prompt=rules, notes=known, retry=bool(retry),
                              steering=steer if steering_callback or handle else None)
    except RuntimeTurnError as exc:
        client._last_turn_tool_records = list(screen.records)
        cause = exc.__cause__
        if record_codex_limit(route, exc):
            cause = RoutePreflightFailure("quota_exhausted")
        elif route.executor == "codex" and getattr(exc, "refusal", None):
            cause = RoutePreflightFailure("provider_unavailable")
        handover_info = {"from_native": False}
        if exc.acted or exc.visible:
            name = "/".join(part for part in (str(route.provider or ""), str(route.model or "")) if part) or "前のモデル"
            ended = str(cause or exc).strip()[:200]
            note = aoidots_handover.note(name, ended, str(getattr(exc, "said", "") or ""), list(getattr(exc, "used", ()) or ()))
            handover_info = {"from_native": False, "note": note}
        if cause is None:
            exc._aoidots_handover = handover_info
            raise
        cause._aoidots_handover = handover_info
        if not (exc.visible or exc.acted):
            # The candidate switch classifies the provider's error, not the runtime's summary of it.
            cause._aoitalk_output_already_emitted = False
        if cause is not exc.__cause__:
            raise cause from exc
        raise cause
    client._last_turn_tool_records = list(screen.records)
    client._agent_run_usage = reply.usage
    client._last_model_transcript = []
    return reply.text


async def run_cli_turn(client: Any, route: dict[str, Any], user_input: str, *, stream_callback: Any = None,
                       steering_callback: Any = None) -> str:
    """CLI クライアントの文脈・履歴・停止を保ち、選んだモデルの会話に接続する。"""
    from src.jobs.types import FailureClass
    from src.llm.generation_cancellation import (GenerationCancelled, GenerationInterrupted,
                                                 get_current_generation_cancellation)
    from src.llm.generation_error import CLIExecutionFailed
    from src.services import aoidots_cli_desk as cli, aoidots_desk, aoidots_handover
    from src.services.agent_route_fallback_policy import RoutePreflightFailure
    from .aoidots_relay import on_kt
    from .terrarium import RuntimeTurnError, RuntimeUnavailable
    from src.services.aoidots_kanban import get_kanban
    from src.services.project_context import reset_runtime_project_context, set_runtime_project_context

    project = client._should_include_cli_project_context(user_input)
    found = await asyncio.to_thread(client._resolve_project_context_sync)
    token = set_runtime_project_context(found)
    try:
        bundle = await asyncio.to_thread(client._build_context_bundle_sync, user_input, found)
        client._current_context_bundle = bundle
        rules, known = await _notes(client, project=project, context=[("参考情報", bundle.render_for_prompt())] if bundle else ())
    finally:
        reset_runtime_project_context(token)
    client.current_assistant_message_id = None
    client._last_tool_calls, client._last_cli_usage, client._agent_run_usage = [], {}, {}
    screen = _Screen(stream_callback)

    async def on_tool(item: dict[str, Any]) -> None:
        call = {"name": item.get("tool"), "tool_call_id": item.get("operation_id"), "args": item.get("args") or {}}
        if item["kind"] == "tool_start":
            await screen("tool.start", call)
        else:
            await screen("tool.complete", {**call, "is_error": not item.get("ok"), "result": item.get("result_head") or item.get("error") or ""})

    handle = get_current_generation_cancellation()
    terrarium = on_kt(route["executor"], "chat")
    if terrarium:
        entry = RouteEntry(route["executor"], route["provider"], route["model"], route.get("effort"),
                           options={"role": "main", "billing": route["billing"], "quota_scope": route.get("quota_scope")})
        work = asyncio.create_task(_kt_answer(client, entry, user_input, screen, rules, known, steering_callback))
    else:
        handover = getattr(client, "_aoidots_handover", None) or {}
        note = aoidots_desk.continuation_prompt("\n\n---\n\n".join(handover.get("notes") or ())) if handover.get("handed_over") else ""
        work = asyncio.create_task(cli.turn(
            get_kanban(), client._get_session_user_id(), str(client.current_session_id), user_input, route,
            history=_history(client, user_input), standing=rules, now="\n\n".join(filter(None, (cli.clock(), known))),
            on_text=screen.text, on_tool=on_tool, rules_of="chat", handover=note))
    try:
        while not (await asyncio.wait({work}, timeout=0.25))[0]:
            if handle is not None and (handle.cancel_requested.is_set() or (not terrarium and handle.interrupt_requested.is_set())):
                break
    finally:
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
    if work.cancelled():
        # An instruction added while it was answering starts the answer again with that instruction.
        interrupted = handle is not None and not handle.cancel_requested.is_set()
        raise GenerationInterrupted() if interrupted else GenerationCancelled("CLI turn cancelled")
    client._last_turn_tool_records = list(screen.records)
    try:
        answer = work.result()
    except RuntimeUnavailable as exc:
        raise RoutePreflightFailure("provider_unavailable") from exc
    except RuntimeTurnError as exc:
        if terrarium:
            raise
        failure = getattr(getattr(exc.__cause__, "reply", None), "failure_class", None)
        code = {FailureClass.QUOTA_EXHAUSTED: "quota_exhausted", FailureClass.RATE_LIMITED: "rate_limited",
                FailureClass.UNAVAILABLE: "provider_unavailable", FailureClass.AUTHENTICATION: "provider_unavailable",
                FailureClass.TIMEOUT_PRE_EFFECT: "provider_unavailable"}.get(failure)
        if code:
            err = RoutePreflightFailure(code)
            if exc.visible or exc.acted:
                name = "/".join(part for part in (str(route.get("provider") or ""), str(route.get("model") or "")) if part) or "前のモデル"
                ended = str(exc.__cause__ or exc).strip()[:200]
                note = aoidots_handover.note(name, ended, str(getattr(exc, "said", "") or ""), list(getattr(exc, "used", ()) or ()))
                err._aoidots_handover = {"from_native": True, "note": note}
            raise err from exc
        raise CLIExecutionFailed(str(exc), provider=route["provider"], model=route["model"],
                                 code="authentication" if failure is FailureClass.AUTHENTICATION else "cli_failed") from exc
    client.history_manager.add_message("user", user_input)
    client.history_manager.add_message("assistant", answer)
    client.check_and_summarize_history()
    client._save_to_memory(user_input, answer)
    await screen.emit("stream_end", {"content": answer})
    return answer
