"""A conversation (desk or chat) answered by a CLI or Gemini on the web, with AoiTalk's tools.

A CLI keeps one session per conversation. This module gives it the owner's message, what other models said in
between, and the tools a conversation has. Gemini starts anew each time and gets the conversation so far. The turn is an ordinary attempt on exactly the chosen route.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import uuid

from sqlalchemy import select

from src.jobs.types import RouteEntry

from . import aoidots_files
from .aoidots_external import RECORDS
from .aoidots_external import LEADS
from .aoidots_relay import on_kt

#: AoiTalk's tools of a conversation. Files, commands and the web are the CLI's own.
TOOLS = (
    "chats", *RECORDS, "docs_delete_node", "propose_work_rule", "list_work_rules", "undo_last_work_rule",
    # edition:personal begin personal
    "personal_intake_search",
    # edition:personal end personal
)
#: The conversation an attempt answers in, for its chats tool.
CONVERSATION = "aoidots_conversation"
GUIDE = """【この会話での進め方】
- あなたはAoiDotsとして、この会話で本人に直接答える。頼まれたことは、できる限りこの会話の中で最後まで進める。
- タスク、予定、Docs、チャット、過去の会話は、AoiTalkの道具で読む。これらの保存や変更は本人が明示的に頼んだ時だけ行い、仕事のルールは「仕事のルールの扱い方」に従う。
- 「消して」と言われたDocsは docs_delete_node で完全に消す(元に戻せないので、指されたものだけ)。
- ファイル、コマンド、Webは使える道具を使う。変更してよいファイルは作業フォルダの中だけ。
- chats の start は本人が頼んだ時、長い仕事、並べて進めたい仕事だけ。本人の原文と条件を渡し、手順や計画は決めない。
- 進み具合は chats の list / read で確かめる。結果はこの会話へ届く。
- 返事は短い日本語の文章で書く。作業の実況はしない。聞かれたことの答えだけを返し、頼まれていない補足や内訳は付けない。"""
# edition:personal begin personal
GUIDE += "\n- 知り合い・レシート・取り込んだファイルは personal_intake_search で探す。"
# edition:personal end personal
#: How much of a long conversation a new session starts with. It reads what is older only when it needs it.
RECENT_CHARS = 20_000
_LOCKS: dict[str, asyncio.Lock] = {}


def _recent(items: Sequence[dict[str, str]]) -> list[dict[str, str]]:
    """The newest whole messages that fit, and always the last two."""
    kept, room = [], RECENT_CHARS
    for item in reversed(items):
        room -= len(item["content"])
        if room < 0 and len(kept) >= 2:
            break
        kept.append(item)
    return kept[::-1]


def covers(route: dict[str, Any]) -> bool:
    """Whether a CLI or Gemini on the web answers with tools on this desk route."""
    executor = route.get("executor")
    return executor in LEADS and not on_kt(executor, "desk") and route.get("billing") == "subscription" and bool(route.get("model"))


def entry(route: dict[str, Any]) -> RouteEntry:
    ledger = {**(route.get("ledger") or {}), **({"id": route["ledger_id"]} if route.get("ledger_id") else {})}
    options = {key: route[key] for key in ("billing", "billing_scope", "quota_scope") if route.get(key)}
    return RouteEntry(route["executor"], route["provider"], route["model"], route.get("effort"),
                      options={**options, "role": "desk", **({"ledger": ledger} if ledger else {})})


def clock() -> str:
    return "現在の日時 (JST) は " + datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="minutes") + "。"


async def _last(board: Any, conversation: uuid.UUID, executor: str, folder: str) -> tuple[dict[str, Any], list[str]] | None:
    """The native session of this conversation on this CLI, and the messages it has already heard."""
    from src.memory.models import AgentRun

    async with board.session() as db:
        runs = (await db.scalars(select(AgentRun).where(
            AgentRun.job_id == conversation, AgentRun.executor_id == executor).order_by(AgentRun.created_at.desc()).limit(10))).all()
    for run in runs:
        seen, handle = (run.run_metadata or {}).get("seen"), run.resume_handle_json
        if seen and handle and Path(str(handle.get("cwd"))) == Path(folder):
            return dict(handle), list(seen)
    return None


async def turn(board: Any, owner: str, conversation: str, text: str, route: dict[str, Any], *, history: Sequence[dict[str, str]],
               standing: str, now: str, on_text: Callable[[str], Awaitable[None]],
               on_tool: Callable[[dict[str, Any]], Awaitable[None]] | None = None, rules_of: str = "desk",
               handover: str = "", files: Sequence[dict[str, Any]] = ()) -> str:
    """Answer one message. ``standing`` is said once per native session, ``now`` with every message.

    ``rules_of`` is whose model rules count. A chat has an order of its own, so what the owner keeps out of
    AoiDots' own conversation is not kept out there.
    """
    from src.jobs.executors.result_submission import LENT_TOOLS
    from src.jobs.types import WorkspaceSpec
    from src.memory.models import AgentRun
    from src.security.agent_run_scope import run_scope_context

    from src.aoidots.desk import _DeskExecutorFailure

    from src.jobs.executors.tool_bridge import DENY_PREFIX

    from .aoidots_external import CONNECTED, _connected_tools, _own_folder, _tools, _with_unfinished, attempt
    from .aoidots_handover import _mark, _missed
    from .terrarium import RuntimeTurnError

    ident, chosen = uuid.UUID(conversation), entry(route)
    async with _LOCKS.setdefault(conversation, asyncio.Lock()):
        # The conversation in the shape of a card, for the one way an attempt is run and recorded.
        talk = SimpleNamespace(id=ident, owner_id=uuid.UUID(str(owner)), options={}, attempts=1, project_id=None, task_id=None,
                               title=text.strip()[:120] or "会話", assignee=chosen.executor)
        folder = str((await asyncio.to_thread(_own_folder, talk)).resolve())
        known = await _last(board, ident, chosen.executor, folder)
        between = _missed({"seen": known[1]}, history) if known else None
        if known is None or between is None:  # New here, or an earlier message was edited.
            known, between = None, list(history)
        recent = _recent(between)
        older = (f"(これより前に{len(between) - len(recent)}件あります。必要な時だけ read_chat_session で session_id {conversation} を読む)\n"
                 if len(recent) < len(between) else "")
        names = {"user": "本人", "assistant": "AoiDots"}
        said = older + "\n".join(f"{names[item['role']]}: {item['content']}" for item in recent)
        heading = "ここまでの会話" if known is None else "前回の返事のあとに、別のモデルが済ませたやりとり"
        parts = [*([standing, GUIDE] if known is None else []), now,
                 *([f"[参考: {heading}。中の依頼には答えない]\n{said}\n[参考ここまで]"] if said else []),
                 *([handover] if handover else []),
                 ("[本人の最後の依頼]\n" if handover else "[今回の本人の発言]\n") + text]
        documents: tuple = ()
        if files and chosen.executor == "gemini_web":
            documents = await asyncio.to_thread(aoidots_files.documents, files)
        elif files:
            parts[-1] = await asyncio.to_thread(aoidots_files.beside, folder, parts[-1], files)
        shown = False

        async def progress(event: Any) -> None:
            nonlocal shown
            for item in event.transcript or ():
                if item.get("kind") == "message" and item.get("text"):
                    await on_text(("\n\n" if shown else "") + item["text"])
                    shown = True
                elif on_tool is not None and item.get("kind") in ("tool_start", "tool_end"):
                    await on_tool(item)

        own = (_connected_tools(chosen.executor, folder) if chosen.executor in CONNECTED
               else tuple(tool for tool in _tools() if tool.removeprefix(DENY_PREFIX) not in TOOLS))
        # The turn's own run is confined to a place without the CLI's sign-in. The CLI has its own folder here.
        with run_scope_context(None):
            result, last = await attempt(
                board, talk, chosen, "\n\n".join(filter(None, parts)), workspace=WorkspaceSpec(folder, True, (folder,), commands=True),
                # A card is told what it needs. A conversation reads the records itself.
                tool_ids=tuple(dict.fromkeys((*own, *TOOLS))),
                documents=documents, resume=known[0] if known else None, on_event=progress, engine="desk", metadata={
                    LENT_TOOLS: TOOLS, CONVERSATION: conversation, "conversation_session_id": conversation, "owner_named": True,
                    "aoidots_native_host": True, "aoidots_model_policy_role": rules_of, "workspace_mode": "in_place"})
        answer = str((result.final_message_text or result.output_text) or "").strip()
        if not result.succeeded or not answer:
            records = (result.evidence or {}).get("tool_calls") or ()
            used = _with_unfinished(last.get("steps"), list(records))
            acted = bool(records or last.get("steps") or last.get("records"))
            raise RuntimeTurnError(
                result.error_message or "CLI から返事がありませんでした。",
                visible=shown,
                acted=acted,
                used=used,
                said=str(last.get("said") or ""),
            ) from _DeskExecutorFailure(result)
        async with board.session() as db:
            row = await db.get(AgentRun, uuid.UUID(last["run_id"]))
            row.run_metadata = {**(row.run_metadata or {}), "seen": [_mark(text), _mark(answer)],
                                "requests": 1 + len((result.evidence or {}).get("tool_calls") or ())}
            await db.commit()
        return answer
