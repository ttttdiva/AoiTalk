"""One recorded attempt on the selected route, including work done on the owner’s runtime."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from typing import Any
import uuid

from src.jobs.types import FailureClass, RouteEntry
from src.jobs.model_ledger import disabled_message, switched_off_by

from . import aoidots_handover, aoidots_pc_tools

logger = logging.getLogger(__name__)

#: In a result: the owner switched this route off while it worked, and what was switched off.
SWITCHED_OFF = "route_disabled_by_settings"
#: They tell the start and the end of every command under one number, so it is known when none is running.
#: The others tell only ends, or nothing: their turn goes on to its end, as with the model on this PC. Relayed API models stop at their next request.
_TELLS_COMMANDS = frozenset({"codex", "claude_code", "antigravity", "grok"})


class _SwitchedOff(Exception):
    """Leaves the runtime's turn between two commands."""


class _Commands:
    """The commands of one attempt that are still running, as its worker tells them."""

    def __init__(self) -> None:
        self.running: set[str] = set()

    def ended(self, events: Any) -> bool:
        """Whether a command has just ended and no other is running."""
        ended = False
        for item in events or ():
            key = str(item.get("operation_id") or "")
            if item.get("kind") == "tool_start":
                self.running.add(key)
            elif item.get("kind") == "tool_end" and key and key in self.running:
                # What went to the background still runs, and would end with its worker.
                args = item.get("args")
                if not (isinstance(args, dict) and args.get("run_in_background")):
                    self.running.remove(key)
                    ended = True
        return ended and not self.running


LABELS = {"codex": "Codex CLI", "claude_code": "Claude Code", "antigravity": "Antigravity CLI",
          "grok": "Grok Build", "muse": "Muse", "gemini_web": "Gemini (Web版)", "sakana_web": "Sakana (Web版)",
          "sakana_code": "Sakana Code", "gpt_dots": "GPT dots", "grok_bot": "Grok (Web版)", "claude_duet": "Claude Duet",
          "cue": "Cue", "pickle": "Pickle", "mistral_vibe": "Mistral Vibe", "opencode_free": "OpenCode (無料)",
          "pool": "Gemini API（無料枠）", "local_llm": "ローカル"}
ASSIGNEES = frozenset(LABELS)
#: They work in their own place, or only answer, and get no folder of this PC.
DIRECTORYLESS = ASSIGNEES - {"codex", "claude_code", "antigravity", "grok", "sakana_code", "mistral_vibe", "opencode_free"}
#: Of those, the ones that reach this PC through a connection of their own. A card with files gives them its folder.
CONNECTED = frozenset({"gemini_web", "muse", "grok_bot", "gpt_dots", "claude_duet"})
#: They use this PC's own tools there, and get none of AoiTalk's. They write their steps into what they tell us.
_OWN_TOOLS = frozenset({"grok_bot", "gpt_dots"})
NO_CHAT = _OWN_TOOLS | {"muse"}
#: Their own PC tools cannot be limited to reading.
UNRESTRICTED = _OWN_TOOLS | {"antigravity"}
#: What they read besides the web, which they have themselves.
READERS = (*aoidots_pc_tools.READ, "docs_search", "docs_read", "list_tasks", "get_task", "list_calendar",
           "search_past_chats", "read_chat_session")
#: Their use cannot be measured, so nobody can promise a limit for them.
UNMEASURED = frozenset({"gemini_web", "muse", "sakana_web", "gpt_dots", "grok_bot", "claude_duet", "cue", "pickle"})
LEADS = frozenset({"codex", "claude_code", "antigravity", "gemini_web"})
REJOINS = frozenset({"gpt_dots", "gemini_web"})
_RESULT_LIMIT = 24_000
_USED_LIMIT = 100


def named_route(config: Any, registry: Any, assignee: str, model: str = "", *, owner_named: bool = True) -> RouteEntry:
    """The owner's first usable route of exactly this assignee. Never another one.

    A reservation for planning does not stop what the owner names. A lead that names one for a part does not pass it.
    """
    from types import SimpleNamespace

    from src.jobs import model_selection
    from src.jobs.aoidots_preferences import explicit_plan

    if assignee not in ASSIGNEES:
        raise ValueError(f"assignee must be one of: {', '.join(sorted(ASSIGNEES))}")
    preference = {"harness": assignee, **({"model": model} if model else {})}
    release = model_selection.NOMINATED if owner_named else None
    plan = explicit_plan(preference, SimpleNamespace(tool_ids=(), model_overrides={}), "work", config,
                         registry, delegated=True, release=release)
    policy = model_selection.settings(config)
    # The owner's rules can keep an allowance for light or for hard work; the dispatch checks the same rules again.
    entry = next((replace(entry, options={**entry.options, "difficulty": tier})
                  for entry in plan.entries if entry.executor == assignee
                  for tier in (None, "light", "hard")
                  if not model_selection.dispatch_block_reason(
                      entry.model, "worker", policy, executor=entry.executor, provider=entry.provider,
                      difficulty=tier or "standard", config=config, release=release)), None)
    if entry is None:
        raise LookupError(f"{LABELS[assignee]} は今使えません(未接続、停止中、利用枠切れ、または指定モデルなし)。"
                          "本人が名指しした担当でなければ、担当を指定せずに出し直してください。使える担当が自動で選ばれ、空きが無ければ待ちます。")
    return entry


#: AoiTalk's records: Tasks, the calendar, Docs and past conversations.
RECORDS = ("list_tasks", "get_task", "create_task", "update_task", "list_calendar", "docs_search", "docs_read", "docs_create_nodes",
           "docs_mutate", "search_past_chats", "read_chat_session")


def _tools() -> tuple[str, ...]:
    """The CLI's own files, shell and web. AoiTalk's own tools are lent by name to whoever leads."""
    from src.jobs.executors import tool_bridge as bridge

    own = {*bridge.NATIVE_READ_TOOLS, *bridge.NATIVE_RECORD_READ_TOOLS}
    return ("workspace_read", "workspace_write", "command_execute", "web_read", *(bridge.DENY_PREFIX + name for name in sorted(own)))


def _connected_tools(worker: str, folder: str | None) -> tuple[str, ...]:
    """What the gateway lends to one who works elsewhere: the files and commands of its folder, and reading."""
    files = ("workspace_read", "workspace_write", "command_execute") if folder else ()
    return (*files, *(READERS if worker not in _OWN_TOOLS else ()))


def read_only(card: Any, member: Any) -> bool:
    """Only a shared, non-Git folder needs executor-enforced read access."""
    return bool(card.folder and not member.writes and not (member.worktree or {}).get("review"))


def member_tools(card: Any, member: Any, worker: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A test checkout grants file and command access, not edits to the owner’s records."""
    from src.jobs.executors.tool_bridge import DENY_PREFIX
    from .aoidots_relay import on_kt

    kt = on_kt(worker, card.source)
    folder, reader = member.folder, not member.writes
    restricted = read_only(card, member)
    lent = () if card.source == "cli_session" else (
        "chat", *(name for name in RECORDS if member.lead and (not reader or name in READERS)),
        *(aoidots_pc_tools.READ if kt else ()),
        *(("read_file", "list_directory", "search_files") if restricted and not kt else ()),
        *aoidots_pc_tools.named(card.options.get("tools") or (), read_only=reader))
    if kt:
        # ファイル・コマンド・Web は KT の道具。MCP にはこの回で貸す道具だけを出す。
        lent = tuple(dict.fromkeys(lent))
        return lent, lent
    if restricted:
        own = ("workspace_read",)
        if worker not in CONNECTED:
            own += ("web_read",)
        if worker in CONNECTED and worker not in _OWN_TOOLS:
            own += READERS
    else:
        own = _connected_tools(worker, folder) if worker in CONNECTED else (_tools() if folder else ())
    tools = tuple(dict.fromkeys([*(t for t in own if t.removeprefix(DENY_PREFIX) not in lent), *lent]))
    return tools, lent


class Assignees:
    """The executors of this process, and whose name they run under."""

    def __init__(self, registry: Any, *, route: Any = named_route, agent: Any = None):
        self.registry, self.route, self._agent = registry, route, agent

    async def agent(self, config: Any, owner: str) -> tuple[str, str]:
        if self._agent is not None:
            return await self._agent(owner)
        from src.services.agent_private_provisioning import AgentPrivateProvisioningService

        found = await AgentPrivateProvisioningService(config=config).ensure_default_chat_agent(owner)
        return str(found["agent"]["id"]), str(found["revision"]["id"])


def _route_json(route: RouteEntry) -> dict[str, Any]:
    """The route as the statistics read it."""
    return json.loads(json.dumps({**asdict(route), "options": dict(route.options or {})}, default=str))


def _unopened(result: Any, worker: str) -> bool:
    """Whether a session could not even be opened again. The next start then does without it."""
    if worker in ("gpt_dots", "grok_bot", "muse"):
        return False
    if worker == "gemini_web" and not result.evidence.get("gemini_conversation_missing"):
        return False
    return not result.resume_handle and result.side_effects.value == "none" and result.failure_class in (
        FailureClass.UNAVAILABLE, FailureClass.PERMANENT, FailureClass.INVALID_OUTPUT)


def _child(pid: int) -> dict[str, Any] | None:
    """Capture only a direct child of this server. A PID alone is never proof of ownership."""
    import os
    import psutil

    try:
        child = psutil.Process(pid)
        if child.ppid() == os.getpid():
            return {"pid": child.pid, "created": child.create_time()}
    except psutil.NoSuchProcess:
        pass
    return None


def stop_child(identity: dict[str, Any]) -> None:
    """After a restart the executor no longer has its in-memory process handle."""
    import psutil

    try:
        process = psutil.Process(identity["pid"])
        if process.create_time() != identity["created"]:
            return
        group = [*reversed(process.children(recursive=True)), process]
    except psutil.NoSuchProcess:
        return
    for child in group:
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(group, timeout=5)
    if alive:
        raise RuntimeError("前の回の終了を確認できません")


async def attempt(kanban: Any, card: Any, route: RouteEntry, instruction: str, *, workspace: Any = None, tool_ids: tuple = (),
                  documents: tuple = (), resume: dict | None = None,
                  metadata: dict[str, Any] | None = None, on_event: Any = None,
                  engine: str = "kanban", turn_id: Any = None, rejoin: Any = None, retry: bool = False,
                  gives_way: bool = False) -> tuple[Any, dict[str, Any]]:
    """One request to one executor on exactly this route, in the record the allowance statistics read.

    ``gives_way``: once the owner switches the route off, the turn ends between two commands and another model goes on.
    """
    from src.jobs.types import AttemptBudget, AttemptInput, StepKind
    from src.jobs.routing import clear_route_assignment
    from src.memory.models import AgentRun, ChatInput, ChatTurn
    from sqlalchemy import select
    from .aoidots_relay import on_kt
    from .terrarium import ReceiptPending

    team, config, owner = kanban._assignees, kanban.config, str(card.owner_id)
    ident, member_id, input_id = uuid.uuid4(), None, None
    images = ()
    if rejoin is not None:
        ident, agent, revision = rejoin.id, str(rejoin.agent_id), str(rejoin.agent_revision_id)
        instruction, resume = rejoin.objective, rejoin.resume_handle_json
        retry = bool((rejoin.run_metadata or {}).get("kt_retry"))
    else:
        agent, revision = card.options.get("agent") or await team.agent(config, owner)
    if getattr(card, "chat_id", None):
        async with kanban.session() as db:
            turn = await db.scalar(select(ChatTurn).where(ChatTurn.chat_id == card.chat_id,
                ChatTurn.state.in_(("starting", "running")), ChatTurn.stop_at.is_(None),
                ChatTurn.id == (turn_id or kanban.engine.current_turn())))
            if turn is None or rejoin is not None and turn.run_id != rejoin.id:
                raise asyncio.CancelledError
            turn_id, member_id = turn.id, turn.member_id
            input_id = await db.scalar(select(ChatInput.id).where(ChatInput.turn_id == turn.id, ChatInput.kind == "start"))
            if rejoin is not None and (rejoin.user_id != owner or rejoin.session_id != card.chat_id
                    or rejoin.job_id != card.id or rejoin.chat_member_id != member_id
                    or not input_id or (await db.get(ChatInput, input_id)).run_id != ident
                    or rejoin.ended_at or rejoin.status != "running"):
                raise ReceiptPending("再接続する実行と入力が一致しません。")
            if on_kt(route.executor, card.source) and not retry:
                from .chats import turns

                images = await turns.images(db, kanban.engine.server, card, input_id, initial=not resume)
        if card.source != "cli_session":
            metadata = {**(metadata or {}), "conversation_session_id": str(card.chat_id),
                        "chat_member_id": str(member_id), "work_name": f"{card.title}（{str(card.id)[:8]}）"}

    async def signal(notice):
        return await kanban.engine.signal(turn_id, executor, notice, run_id=ident)

    if member_id and not (rejoin or resume or retry) and card.source != "cli_session":
        from src.aoidots.role_prompts import with_work_pc

        instruction = with_work_pc(instruction)
    request = AttemptInput(
        input_id=str(input_id) if input_id else None, on_event=signal if turn_id else None,
        attempt_id=str(ident), job_id=str(card.id), step_id=str(card.id), step_kind=StepKind.WORK,
        attempt_number=card.attempts, owner_user_id=owner, agent_id=agent, agent_revision_id=revision,
        project_id=str(card.project_id) if card.project_id else None, route=route, system_prompt="",
        instruction=instruction, documents=documents, tool_ids=tool_ids, workspace=workspace,
        budget=AttemptBudget(), resume_handle=resume,
        metadata={"step_key": "work", "aoidots_model_policy_role": route.options.get("role") or "worker",
                  "aoidots_model_policy_difficulty": route.options.get("difficulty") or "standard", **(metadata or {})})
    terrarium = member_id and on_kt(route.executor, card.source)
    if rejoin is None:
        async with kanban.session() as db:
            if turn_id:
                from .chats import store

                await store.load(db, card.owner_id, card.chat_id, lock=True)
                turn = await db.get(ChatTurn, turn_id, with_for_update=True)
                if turn.stop_at or turn.ended_at:
                    raise asyncio.CancelledError
                turn.run_id = ident
                if card.source == "cli_session":
                    from src.memory.models import KanbanCard
                    (await db.get(KanbanCard, card.id)).run_id = str(ident)
                item = await db.get(ChatInput, input_id)
                item.run_id = ident
            if route.executor == "muse" and (not resume or resume.get("over")):
                from src.jobs.models import AgentJobMuseBinding
                if request.metadata.get("chat_member_id"):
                    if not await db.get(AgentJobMuseBinding, member_id):
                        db.add(AgentJobMuseBinding(binding_key=member_id, job_id=card.id))
                elif not request.metadata.get("conversation_session_id"):
                    db.add(AgentJobMuseBinding(binding_key=ident, job_id=card.id))
            # /input の応答前に切れても、この実行と同じ会話・入力番号に戻れる。
            native = (resume or {"kt": True, "conversation": str(ident)}) if terrarium else None
            db.add(AgentRun(id=ident, job_id=card.id, session_id=getattr(card, "chat_id", None),
                            chat_member_id=member_id, resume_handle_json=native,
                            agent_id=uuid.UUID(str(agent)), agent_revision_id=uuid.UUID(str(revision)), work_item_attempt=card.attempts, task_id=card.task_id,
                            project_id=card.project_id, user_id=owner, run_type="job_attempt", status="running",
                            title=card.title, objective=instruction, executor_id=route.executor, provider=route.provider,
                            model=route.model, route_json=_route_json(route), quota_scope=route.options.get("quota_scope"),
                            started_at=datetime.utcnow(), run_metadata={"engine": engine, "route_key": route.key(),
                                                                       **({"kt_retry": True} if retry else {})}))
            await db.commit()
    clear_route_assignment(str(member_id or card.id))
    if not member_id:
        await kanban.save(card.id, run_id=str(ident))
    last: dict[str, Any] = {"run_id": str(ident)}

    def off() -> Any:
        return switched_off_by(kanban.config, route.executor, route.provider, route.model)

    # A route that was off before the turn was not switched off during it.
    gives_way = gives_way and off() is None
    commands, stopped, stopping = _Commands(), None, None

    async def progress(event: Any) -> None:
        nonlocal stopped, stopping
        if turn_id and handle is not None and (pid := handle.state.get("pid")) and (last.get("child") or {}).get("pid") != pid:
            last["child"] = await asyncio.to_thread(_child, pid)
        if event.resume_handle:
            last["resume"] = dict(event.resume_handle)
        if event.side_effects.value != "none":
            last["side_effects"] = event.side_effects.value
        if event.usage:  # A run that breaks off keeps what it had used.
            last["usage"] = json.loads(json.dumps(asdict(event.usage), default=str))
        if event.partial_output:
            last["output"] = event.partial_output[-4000:]
        if event.tool_records:
            last["records"] = _used(event.tool_records)
        last["steps"] = [*last.get("steps", ()), *_used(event.transcript or (), heard=datetime.utcnow().isoformat(timespec="seconds") + "Z")][-_USED_LIMIT:]
        # A CLI's partial output is its raw event stream. What it wrote stands in the transcript.
        words = (item.get("text") for item in event.transcript or () if item.get("kind") == "message")
        if turn_id:
            from src.api.schemas.chats import MAX_WORDS

            last["said"] = (last.get("said", "") + "".join(filter(None, words)))[-MAX_WORDS:]
        else:
            last["said"] = "\n\n".join(filter(None, (last.get("said"), *words)))[-4000:]
        try:
            await note()
        except Exception:  # A busy database must not end the worker. The next event carries all of this again.
            logger.warning("The progress of card %s could not be recorded", card.id, exc_info=True)
        if on_event is not None:
            await on_event(event)
        # All that the event told is saved by now. Only the end of the last running command is a place to stop.
        if (commands.ended(event.transcript) and gives_way and stopped is None and route.executor in _TELLS_COMMANDS
                and (reason := off())):
            if terrarium:
                if await executor.idle((resume or {}).get("conversation") or str(ident)):
                    stopped = reason
                    raise _SwitchedOff
            elif handle is not None:
                stopped = reason
                # Not awaited here: the executor is still reading the output that this event came from.
                stopping = asyncio.create_task(executor.cancel(handle))

    async def note() -> None:
        async with kanban.session() as db:
            row = await db.get(AgentRun, ident, with_for_update=True)
            if row.status != "running" or row.ended_at:
                return
            row.progress_json = {"child": last.get("child"), "partial_output": last.get("output"), "said": last["said"],
                                 "used_tools": last["steps"] or last.get("records") or [],
                                 **({"usage": last["usage"]} if last.get("usage") else {})}
            row.last_event_at = datetime.utcnow()
            if last.get("resume"):
                row.resume_handle_json = last["resume"]
            await db.commit()

    handle = result = failure = None
    try:
        if terrarium:
            from .terrarium.models import Team

            executor = kanban.host(owner)
            await kanban.engine.running(turn_id, None)
            result = await _runtime(executor, request, progress, retry=retry, team=Team(kanban, card, member_id), images=images)
        elif resume and not resume.get("over"):
            executor = team.registry.get(route.executor)
            from src.jobs.types import AttemptHandle
            handle = AttemptHandle(str(ident), route.executor, dict(resume))
            if turn_id:
                await kanban.engine.running(turn_id, handle)
            result = await executor.resume(handle, request, on_progress=progress)
        else:
            executor = team.registry.get(route.executor)
            handle = await executor.start(request)
            if turn_id:
                await kanban.engine.running(turn_id, handle)
            result = await executor.wait(handle, on_progress=progress)
        if turn_id and card.source != "cli_session" and result.succeeded and not (result.artifacts or result.output_json is not None):
            text = result.output_text if result.final_message_text is None else result.final_message_text
            if not (text or "").strip() and not result.evidence.get("card_stop"):
                result = replace(result, status="failed", failure_class=FailureClass.INVALID_OUTPUT,
                                 error_message="モデルの返事が空でした。",
                                 evidence={**result.evidence, "provider_empty_response": True})
        if stopping is not None:
            with suppress(asyncio.CancelledError):  # A CLI ends its own wait by cancelling this task, perhaps only now.
                await asyncio.wait({stopping})
        # Only what the switch itself ended: the stop asked for above, or a send refused because the route is off.
        # A failure of another kind keeps its own reason, also when the switch came at the same time.
        cause = None
        if gives_way and not result.succeeded:
            if stopped and result.failure_class is FailureClass.CANCELLED:
                cause = stopped
            elif (result.evidence or {}).get("dispatch_block_reason") in ("harness_paused", "model_disabled"):
                cause = off()
        if cause:
            # What it used, changed and called stays as the executor told it.
            result = replace(result, evidence={**(result.evidence or {}), SWITCHED_OFF: cause},
                             error_message=disabled_message(cause) + "。")
    except ReceiptPending:
        failure = "pending"
        raise
    except asyncio.CancelledError:
        failure = "cancelled"
        if handle is not None and not (kanban.closing and route.executor in REJOINS):
            await asyncio.shield(executor.cancel(handle))
        raise
    except Exception as exc:
        if not handle and not terrarium and not resume and turn_id:
            from src.jobs.types import AttemptResult, SideEffects, Usage

            result = AttemptResult("failed", "", None, (), Usage.known_zero(), SideEffects.NONE,
                                   FailureClass.UNAVAILABLE, str(exc), evidence={"card_stop": "unavailable"})
            return result, last
        failure = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        if turn_id:
            kanban.engine.live.pop(turn_id, None)
        try:
            if failure != "pending" and not (terrarium and kanban.closing and failure == "cancelled"):
                expected = (turn_id, input_id, member_id, card.chat_id, card.id, owner) if terrarium else None
                await asyncio.shield(_record(kanban, ident, result, failure, last, expected=expected))
        except ReceiptPending:
            raise
        except Exception as exc:
            if terrarium:
                raise ReceiptPending("KT の結果を保存できませんでした。") from exc
            raise
        finally:
            await asyncio.shield(aoidots_pc_tools.give_back(card.id))
    return result, last


def _with_unfinished(steps: Any, records: list[Any]) -> list[dict[str, Any]]:
    """The steps, and what was still going on when it ended. A step is only told when it is over."""
    if not steps:
        return _used(records)
    known = {item["what"] for item in steps}
    return [*steps, *({**item, "result": "終わったかどうか不明"} for item in _used(filter(aoidots_handover.unfinished, records))
                      if item["what"] not in known)]


def _used(records: Any, *, heard: str | None = None) -> list[dict[str, Any]]:
    """What a worker did with tools, as the card's screen shows it. AoiTalk's own records, or what a CLI told of its tools.

    A CLI tells no time of its own. ``heard`` is when it told of them, a moment after they were over.
    """
    def what(item: Any) -> str:
        said = item.get("command") or item.get("target") or item.get("args") or ""
        if item["tool"] == "command" and isinstance(said, str) and said.startswith("{"):
            try:
                said = json.loads(said)["command"]
            except (ValueError, KeyError):
                pass
        return (said if isinstance(said, str) else json.dumps(said, ensure_ascii=False, default=str))[:300]

    return [{"tool": item["tool"], "what": what(item), "ok": bool(item.get("ok", True)), "at": item.get("at") or heard,
             "result": aoidots_handover.result_text(item.get("result") or item.get("error") or "\n…\n".join(filter(None, (item.get("result_head"), item.get("result_tail")))))}
            for item in records if item.get("tool") and item.get("kind", "tool_end") == "tool_end"][-_USED_LIMIT:]


def _own_folder(card: Any) -> Path:
    from src.runtime_paths import HOME_ROOT

    folder = HOME_ROOT / "data/aoidots" / card.owner_id.hex / "external" / card.id.hex[:12]
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _card_stop(result):
    evidence = result.evidence or {}
    if evidence.get(SWITCHED_OFF) or evidence.get("dispatch_block_reason"):
        return None
    if stop := evidence.get("card_stop"):
        return stop
    if result.succeeded or evidence.get("interrupted") or result.failure_class == FailureClass.INTERRUPTED:
        return None
    if evidence.get("budget_scope") == "attempt_tool_rounds":
        return "step_limit"
    if evidence.get("provider_empty_response"):
        return "empty"
    if evidence.get("response_timeout"):
        return "timeout"
    if result.failure_class in (FailureClass.UNAVAILABLE, FailureClass.TIMEOUT, FailureClass.TIMEOUT_PRE_EFFECT,
                                FailureClass.INVALID_OUTPUT, FailureClass.PERMANENT):
        return result.failure_class.value
    return None


async def _record(kanban: Any, ident: uuid.UUID, result: Any, failure: str | None, last: dict[str, Any], *, expected=None) -> None:
    """The run in the same record the allowance and route statistics read."""
    from src.memory.models import AgentRun, ChatInput, ChatTurn
    from .terrarium import ReceiptPending

    async with kanban.session() as db:
        if expected:
            turn_id, input_id, member_id, chat_id, card_id, owner = expected
            turn = await db.get(ChatTurn, turn_id, with_for_update=True)
            item = await db.get(ChatInput, input_id)
            if (not turn or turn.ended_at or turn.run_id != ident or turn.chat_id != chat_id
                    or turn.member_id != member_id or not item or item.turn_id != turn_id or item.run_id != ident):
                raise ReceiptPending("KT の実行が交代しました。")
        row = await db.get(AgentRun, ident, with_for_update=True)
        if expected:
            saved = row.resume_handle_json or {}
            actual = result.resume_handle if result else None
            if (row.status != "running" or row.ended_at or row.user_id != owner or row.session_id != chat_id
                    or row.job_id != card_id or row.chat_member_id != member_id
                    or actual and any(saved.get(k) and saved[k] != actual.get(k)
                                      for k in ("conversation", "native_session_id", "runtime_id", "input_id"))):
                raise ReceiptPending("KT の実行記録を再照合します。")
        row.ended_at = datetime.utcnow()
        if result is None:
            row.status = "cancelled" if failure == "cancelled" else "failed"
            row.failure_class, row.error = "cancelled" if failure == "cancelled" else "permanent", failure
            row.side_effects = last.get("side_effects", "none")
        else:
            row.status, row.error = result.status, result.error_message
            row.failure_class = result.failure_class.value if result.failure_class else None
            row.side_effects = result.side_effects.value
            if result.resume_handle:
                row.resume_handle_json = dict(result.resume_handle)
            evidence = {key: value for key, value in (result.evidence or {}).items() if key in {
                "kt_refused", "interrupted", "quota_reset_at", "provider_quota_blocked", "provider_empty_response", "retry_after_seconds",
                "remote_turn_unresolved", "dispatch_block_reason", "route_not_found", "quota_limit_scope", "diagnostic", "code", "cli_exit_code", "response_timeout", SWITCHED_OFF}}
            if row.chat_member_id:
                from .aoidots_handover import uncertain

                if uncertain((result.evidence or {}).get("tool_calls", ())):
                    evidence["uncertain"] = True
                if stop := _card_stop(result):
                    evidence["card_stop"] = stop
                    if stop in ("step_limit", "checkpoint"):
                        row.status, row.failure_class, row.error = "interrupted", None, None
                elif evidence.get("interrupted") or result.failure_class == FailureClass.INTERRUPTED:
                    row.failure_class = "interrupted"
            row.result = json.loads(json.dumps({"text": (result.output_text if result.final_message_text is None else result.final_message_text), "usage": asdict(result.usage),
                                                "artifacts": [asdict(a) for a in result.artifacts],
                                                **({"output": result.output_json} if result.output_json is not None else {}), **evidence}, default=str))
        if expected:
            from .agent_run_service import AgentRunService
            await AgentRunService()._append_event(db, row, f"run.{row.status}", status=row.status,
                                                  payload={"turn_id": str(turn_id), "input_id": str(input_id)})
        await db.commit()
    # A success also changes the next allocation: it ends a streak and consumes one real opportunity.
    from src.jobs.routing import invalidate_route_history
    invalidate_route_history()


def _outcome(route: RouteEntry, result: Any, last: dict[str, Any]) -> dict[str, Any]:
    """What the assignee did, as recorded. An unknown value stays unknown."""
    text = result.output_text if result.final_message_text is None else result.final_message_text
    facts = {"actual_route": {"executor": route.executor, "provider": route.provider, "model": route.model, "effort": route.effort},
             "usage": json.loads(json.dumps(asdict(result.usage), default=str)),
             "artifacts": json.loads(json.dumps([asdict(item) for item in result.artifacts][:50], default=str)),
             **{key: value for key, value in (result.evidence or {}).items() if key in ("muse_reconcile_receipt", "remote_turn_unresolved", "dispatch_block_reason", SWITCHED_OFF)},
             **({"output": result.output_json} if result.output_json is not None else {})}
    if stop := _card_stop(result):
        facts["card_stop"] = stop
        if stop in ("step_limit", "checkpoint"):
            return {"status": "interrupted", "summary": text, "result": facts}
    if result.succeeded:
        return {"status": "done", "summary": text, "result": facts}
    text = last.get("said") or text  # The output of a CLI that broke off is its raw event stream.
    facts["failure_class"] = result.failure_class.value if result.failure_class else None
    error = f"{LABELS.get(route.executor, route.executor)}: {result.error_message or '失敗しました'}"[:2000]
    if result.side_effects.value != "none":
        facts["side_effects"] = result.side_effects.value
        error += "\n途中まで実行された可能性があります。作業先を確認してから、やり直すか決めてください。"
    return {"status": "failed", "summary": text[:_RESULT_LIMIT] or None, "error": error, "result": facts}

async def _runtime(host: Any, request: Any, progress: Any, *, retry: bool = False, team=None, images=()) -> Any:
    """仕事のチャットの入力、作業記録、使用量を KT の会話と結び付ける。"""
    from src.jobs.types import AttemptProgress, AttemptResult, SideEffects, Usage
    from .aoidots_desk import doing
    from .terrarium import ReceiptPending, RuntimeTurnError
    from .turn_context import reset_turn_context, set_turn_context

    spent: dict[str, Any] = {}
    running: dict[Any, str] = {}
    writing = ""

    def since_then(words: str, at: Any) -> str:
        # KT の記録の時刻を使う。再起動後に履歴を読み直しても、読み直した時刻にはならない。
        jst = timezone(timedelta(hours=9))
        return f"{words}（{datetime.fromtimestamp(at, jst) if at else datetime.now(jst):%H:%M}から）"

    async def event(kind: str, data: dict[str, Any]) -> None:
        nonlocal writing
        if kind == "session.usage":
            spent.update(data)  # Told after each answer of the model. It is saved with the tool the answer calls.
        elif kind == "message.delta":
            writing = writing or since_then("返事を書いています", data.get("at"))
            await progress(AttemptProgress(writing, transcript=({"kind": "message", "text": data["text"]},)))
        elif kind in ("tool.start", "tool.complete"):
            writing, call = "", data.get("tool_call_id")
            if kind == "tool.start":
                running[call] = since_then(doing(str(data.get("name") or "")), data.get("at"))
            else:
                running.pop(call, None)
            # 並べて動かした道具が残っていれば、それを出す。無ければモデルか別の担当の応答を待っている。
            now = next(reversed(running.values()), None) or since_then("応答を待っています", data.get("at"))
            await progress(AttemptProgress(now, usage=Usage.from_persisted(spent) if spent else None, transcript=({
                "kind": "tool_start" if kind == "tool.start" else "tool_end", "tool": data.get("name"),
                "operation_id": data.get("tool_call_id"), "args": data.get("args"), "result": data.get("result"), "ok": not data.get("is_error")},)))

    cwd = request.workspace.path if request.workspace else None
    conversation = (request.resume_handle or {}).get("conversation") or request.attempt_id
    token = set_turn_context(user_id=request.owner_user_id, card_id=request.job_id, attempt_id=request.attempt_id,
                             session_id=request.metadata.get("conversation_session_id"), project_id=request.project_id)
    since = datetime.utcnow()
    native = {**(request.resume_handle or {}), "kt": True, "conversation": conversation, "cwd": cwd}
    try:
        answer = await host.turn(conversation, request.instruction, request.route, input_id=request.input_id,
                                 on_event=event, on_input=request.on_event, cwd=cwd,
                                 tools=request.tool_ids, retry=retry, team=team, images=images, binding=native,
                                 read_only=bool(request.workspace and not request.workspace.write))
        native["native_session_id"] = answer.session
        if answer.status == "missing":
            return AttemptResult("failed", "", None, (), Usage.from_persisted(answer.usage), SideEffects.STARTED,
                                 FailureClass.INVALID_OUTPUT, "KT の処理は終了しましたが、最後の返事を取得できませんでした。",
                                 resume_handle=native, evidence={"card_stop": "missing_reply"})
        if answer.status == "interrupted":
            return AttemptResult("failed", answer.text, None, (), Usage.from_persisted(answer.usage), SideEffects.NONE,
                                 FailureClass.UNAVAILABLE, "会話が中断しました。", resume_handle=native,
                                 evidence={"interrupted": True})
        return AttemptResult("succeeded", answer.text, None, (), Usage.from_persisted(answer.usage), SideEffects.NONE,
                             resume_handle=native)
    except ReceiptPending:
        raise
    except _SwitchedOff:
        # The same interruption as the owner's stop. The conversation stays, and the next model goes on in it.
        await asyncio.shield(host.cancel_conversation(conversation))
        native["native_session_id"] = host.session_of(conversation)
        return AttemptResult("failed", "", None, (), Usage.from_persisted(spent), SideEffects.STARTED,
                             FailureClass.CANCELLED, resume_handle=native)
    except Exception as exc:
        if not isinstance(exc, RuntimeTurnError) and request.input_id and native.get("input_id") == request.input_id:
            # The request is already in KT. A failed history/detail read is not a provider failure.
            raise ReceiptPending("KT の結果を取得できませんでした。") from exc
        refused = host.refusal(request.route, since) or {}
        if request.route.executor == "codex" and (getattr(exc, "refusal", None) or {}).get("kind") == "limit":
            from .terrarium.models import codex_limit

            refused = codex_limit(exc.refusal, getattr(exc, "returns_at", None))
        if isinstance(exc, RuntimeTurnError):
            native["native_session_id"] = host.session_of(conversation)
        else:
            native = None
        evidence = dict(refused.get("result") or {})
        if native and (refused or getattr(exc, "refusal", None)):
            evidence["kt_refused"] = True
        return AttemptResult("failed", getattr(exc, "said", ""), None, (), Usage.from_persisted(getattr(exc, "usage", {})), SideEffects.NONE,
                             FailureClass(refused.get("failure_class") or "unavailable"), refused.get("error") or str(exc),
                             resume_handle=native, evidence=evidence)
    finally:
        reset_turn_context(token)
