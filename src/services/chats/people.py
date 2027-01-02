"""Who can take part, who does, and what each of them did."""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, tuple_, update

from src.api.schemas import chats as shapes
from src.memory.models import AgentRun, ChatAsk, ChatDelivery, ChatMember, ChatTurn
from src.security.http_log_redaction import redact_http_diagnostic
from src.security.secret_redactor import SecretRedactor

from ..aoidots_choice import needs_read_guard
from ..aoidots_external import ASSIGNEES, UNRESTRICTED
from ..aoidots_relay import on_kt
from . import asks, names, rules, shape, store
from .engine import after_cancel, engine, name, publish


def catalog(config: Any) -> shapes.ChatChoices:
    """The same names for the picker and for a mention that brings somebody into a chat."""
    from src.jobs import quota_status
    from src.jobs.model_ledger import DisabledBy, disabled_message, route_disabled_by
    from src.services import aoidots_kanban, aoidots_local
    from src.services.aoidots_external import LABELS

    meters = quota_status.cached()
    models = aoidots_kanban.model_choices(config)
    taken: list[str] = []

    def choice(ident: str, label: str, name: str, logo: str, disabled_by: DisabledBy | None = None) -> shapes.MemberChoice:
        provider, _, model = ident.partition("/")
        route = {"gemini-free": "pool", "local": aoidots_local.EXECUTOR}.get(provider, provider)
        handle = rules.handle_for(name, taken)
        taken.append(handle)
        if not model:
            disabled_by = route_disabled_by(config, "api_llm" if route == "hiapi" else route, provider, None)
        item = shapes.MemberChoice(id=ident, handle=handle, label=label, logo=logo, disabled_by=disabled_by,
                                   hears="now" if model or route in ("aoidots", "codex", "claude_code", "pool",
                                                                      aoidots_local.EXECUTOR) else "after")
        meter = quota_status.for_route(meters, route, model or None)
        if item.disabled_by:
            item.off = disabled_message(item.disabled_by)
        elif route == "hiapi" and not any(row["id"].startswith("hiapi/") and not row["disabled_by"] for row in models):
            item.off = "利用できるモデルがありません"
        elif meter and meter.access_issue:
            item.off = "接続を確認してください"
        elif until := quota_status.back_at(meters, route, model or None):
            item.back_at = shape.stamp(until.astimezone(UTC).replace(tzinfo=None))
            item.off = quota_status.format_rest_until(until)
        elif quota_status.exhausted(meters, route, model or None):
            item.off = "利用枠が戻るのを待っています"
        return item

    logos = {"codex": "codex-cli", "claude_code": "claude-cli", "antigravity": "antigravity-cli",
             "grok": "grok-cli", "gpt_dots": "gpt-dots", "grok_bot": "grok-bot", "gemini_web": "gemini",
             "pool": "gemini", "mistral_vibe": "mistral-vibe-cli", "opencode_free": "opencode-free-cli",
             aoidots_local.EXECUTOR: aoidots_local.PROVIDER}
    members = [choice("aoidots", names.LEAD, "AoiDots", "")]
    for ident in (*LABELS, "hiapi"):
        members.append(choice(ident, names.named(ident), name(ident), logos.get(ident, ident)))
    named = []
    for row in models:
        provider, model = row["id"].split("/", 1)
        logo = {"gemini-free": "gemini", "local": aoidots_local.PROVIDER}.get(provider, provider)
        named.append(choice(row["id"], names.named(provider, model, row.get("billing")),
                            model.rsplit("/", 1)[-1], logo, row["disabled_by"]))
    return shapes.ChatChoices(members=members, models=named)


def nomination(choice: shapes.MemberChoice) -> dict[str, Any]:
    """HiAPI names a provider, just as a model names one provider/model pair."""
    if choice.id == "aoidots":
        return {"kind": "aoidots", "assignee": None, "wanted_model": None}
    model = choice.id == "hiapi" or "/" in choice.id
    return {"kind": "worker", "assignee": None if model else choice.id, "wanted_model": choice.id if model else None}


async def choices(server: Any) -> shapes.ChatChoices:
    return await asyncio.to_thread(catalog, server.config)


async def _validate(chat: store.Chat, assignee: str | None, model: str | None, writes: bool) -> None:
    if not writes and assignee in UNRESTRICTED and await needs_read_guard(chat.card.folder):
        raise ValueError("その担当は読み取り専用で作業できません。ほかの担当を選んでください")
    if assignee and assignee not in ASSIGNEES:
        raise ValueError("その担当は選べません。担当を省略すると自動で選びます")
    if chat.card.options.get("local") and (assignee not in (None, "local_llm") or model and not model.startswith("local/")):
        raise ValueError("このPCの中だけで進める仕事に外部の担当は呼べません")


def _handle(chat: store.Chat, assignee: str | None, model: str | None, *, excluding: Any = None) -> str:
    taken = [m.handle for m in chat.members if m.id != excluding]
    return rules.handle_for(name(assignee, model), [*taken, *(n for m in chat.members if m.id != excluding for n in m.options.get("names", ()))])


async def add(db: Any, chat: store.Chat, assignee: str | None, model: str | None, purpose: str, *,
              role: str | None = None, difficulty: str | None = None, shared: bool = False,
              independent: bool = False, writes: bool = True) -> ChatMember:
    writes = writes and not chat.card.options.get("read_only")
    await _validate(chat, assignee, model, writes)
    member = ChatMember(chat_id=chat.id, assignee=assignee, wanted_model=model, purpose=purpose.strip(),
                        handle=_handle(chat, assignee, model), role=role, difficulty=difficulty, writes=writes,
                        options={"own_folder": writes and not shared, "independent": independent})
    db.add(member)
    await db.flush()
    chat.members.append(member)
    return member


async def _promote(db: Any, chat: store.Chat, member: ChatMember) -> None:
    if not member.lead:
        chat.lead.lead = False
        await db.flush()  # The partial unique index is immediate.
        member.lead = True


async def handover(db: Any, chat: store.Chat, member: ChatMember, assignee: str, model: str | None):
    """Under the chat lock, keep an established speaker's identity and transfer only unread work."""
    route = member.route or {}
    previous = route.get("executor") or member.assignee
    if (member.native_session or {}).get("kt") and on_kt(previous, chat.card.source) and on_kt(assignee, chat.card.source):
        # モデルが替わっても KT の会話も発言者も同じ。
        return member, None
    if member.kind == "aoidots" or previous == assignee or not previous or not (member.turns or member.options.get("spoke")):
        if member.kind != "aoidots" and not (member.turns or member.options.get("spoke")):
            before, member.handle = member.handle, _handle(chat, assignee, model, excluding=member.id)
            if before != member.handle:  # Whoever was told that name still calls this member by it.
                member.options = {**member.options, "names": [*member.options.get("names", ()), before]}
        if previous != assignee or route.get("model") != model:
            member.native_session = None
        return member, None

    replacement = ChatMember(chat_id=chat.id, handle=_handle(chat, assignee, model), purpose=member.purpose,
                             role=member.role, difficulty=member.difficulty, writes=member.writes, folder=member.folder,
                             worktree=member.worktree, assignee=member.assignee, wanted_model=member.wanted_model,
                             choice=member.choice,
                             state=member.state,
                             options={**member.options, "spoke": False, "label": None, "logo": None, "handover": f"@{member.handle} の続きです。" + (member.options.get("handover") or "")})
    db.add(replacement)
    await db.flush()
    chat.members.append(replacement)
    if member.lead:
        await _promote(db, chat, replacement)
    member.state, member.waits_until, member.worktree = "resting", None, None
    member.options = {**member.options, "replaced_by": str(replacement.id)}
    await db.execute(update(ChatDelivery).where(ChatDelivery.member_id == member.id,
        ChatDelivery.state == "pending").values(member_id=replacement.id))
    await db.execute(update(ChatAsk).where(ChatAsk.member_id == member.id,
        ChatAsk.state == "open").values(member_id=replacement.id))
    note = await store.write(db, chat, store.NOTE, f"{member.handle} の受け持ちを {replacement.handle} が引き継ぎます。",
                             kind="note", wake=False)
    return replacement, note


async def stop(db: Any, member: ChatMember) -> Any:
    turn = await db.scalar(select(ChatTurn).where(ChatTurn.member_id == member.id,
                           ChatTurn.state.in_(("starting", "running", "unsure"))).with_for_update())
    member.state, member.waits_until = "stopped", None
    if turn:
        turn.stop_at = turn.stop_at or datetime.utcnow()
        return turn.id
    return None


async def invite(server: Any, owner: uuid.UUID, ident: uuid.UUID, wish: shapes.MemberIn) -> shapes.ChatMember:
    runtime = engine(server)
    async with runtime.board.session() as db:
        chat = await store.load(db, owner, ident, lock=True)
        existing = next((m for m in chat.members if m.assignee == wish.assignee and m.wanted_model == wish.model
                         and m.purpose == wish.purpose.strip() and not m.options.get("replaced_by")), None)
        if existing:
            return shape.member(existing, names.labels(chat.members))
        member = await add(db, chat, wish.assignee, wish.model, wish.purpose)
        note = await store.write(db, chat, store.NOTE, f"{member.handle} が参加しました。", kind="note", wake=False)
        result = shape.member(member, names.labels(chat.members))
        await publish(server, db, chat, note)
    runtime.wake()
    return result


async def change(server: Any, owner: uuid.UUID, ident: uuid.UUID, member_id: uuid.UUID, wish: shapes.MemberPatch) -> shapes.ChatMember:
    runtime = engine(server)
    stopped, withdrawn = None, []
    async with runtime.board.session() as db:
        chat = await store.load(db, owner, ident, lock=True)
        member = chat.member(member_id)
        if not member:
            raise LookupError("このチャットに担当が見つかりません")
        if member.options.get("replaced_by"):
            raise ValueError("受け持ちはすでに引き継がれています。交代先の担当を指定してください")
        if member.kind == "window" and (wish.lead or wish.assignee is not None or wish.model is not None):
            raise ValueError("外の窓を責任者にしたり、別の担当に替えたりすることはできません")
        note = None
        if wish.purpose is not None:
            member.purpose = wish.purpose.strip()
        if wish.assignee is not None or wish.model is not None:
            if await db.scalar(select(ChatTurn.id).where(ChatTurn.member_id == member.id, ChatTurn.state != "settled")):
                raise ValueError("今の作業が終わるか、担当を止めてから替えてください")
            assignee = member.assignee if wish.assignee is None else wish.assignee or None
            await _validate(chat, assignee, wish.model, member.writes)
            if assignee:
                member, note = await handover(db, chat, member, assignee, wish.model)
            member.assignee, member.wanted_model = assignee, wish.model or None
            member.choice, member.waits_until, member.error = None, None, None
            member.options = {**member.options, "tried": [], "invited": False}
            if member.state == "waiting":
                member.state = "ready"
        if wish.lead:
            await _promote(db, chat, member)
        if wish.state == "stopped":
            stopped = await stop(db, member)
            withdrawn = await asks.withdraw(db, chat.id, member_id=member.id)
            await after_cancel(db, chat)
        elif wish.state == "resting" and member.state == "stopped":
            member.state = "resting"
        result = shape.member(member, names.labels(chat.members))
        await publish(server, db, chat, note)
    if stopped:
        await runtime.stop_member(member.id, turn_id=stopped)
    runtime.wake()
    for row in withdrawn:
        await asks.told(server, row)
    return result


def _preview(redactor: SecretRedactor):
    def preview(value: Any, limit: int = 800) -> str:
        if not value:
            return ""
        if isinstance(value, str) and value.startswith(("{", "[")):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        if not isinstance(value, str):
            value = json.dumps(redactor.value(value), ensure_ascii=False)
        return redactor.text(redact_http_diagnostic(value), limit)

    return preview


def _steps(used, preview):
    for step in used:
        if not isinstance(step, dict) or not step.get("tool"):
            continue
        yield shapes.DidLine(kind="tool", at=step.get("at"), tool=preview(step["tool"], 200),
                             what=preview(step.get("what"), 400), ok=bool(step.get("ok", True)),
                             result=preview(step.get("result")))


def tool_record(used: list) -> str:
    return "\n\n".join("\n".join(filter(None, (step.tool, step.what, step.result)))
                       for step in _steps(used, _preview(SecretRedactor())))


def _usage(raw: Any) -> list[str]:
    from src.jobs.types import Usage

    if not isinstance(raw, dict):
        return []
    try:
        used = Usage.from_persisted(raw)
    except (ValueError, TypeError, OverflowError):
        return []
    lines = []
    for label, count, exact, estimate in (
        ("入力", used.input_tokens, used.input_known, used.estimated_input_tokens),
        ("出力", used.output_tokens, used.output_known, used.estimated_output_tokens),
        ("キャッシュ", used.cached_input_tokens, used.cached_known, 0),
    ):
        if count:
            lines.append(f"{label} {count:,}トークン" + ("" if exact else "以上"))
        elif not exact and estimate and used.estimate_basis:
            lines.append(f"{label} 約{estimate:,}トークン")
    if used.requests:
        lines.append(f"リクエスト {used.requests:,}回" + ("" if used.requests_known else "以上"))
    return lines


#: What a run used, at its end and while it goes on. One that broke off has only the second.
SPENT = AgentRun.result["usage"].label("usage"), AgentRun.progress_json["usage"].label("so_far")


def usage(row: Any) -> list[str]:
    return _usage(row.usage) or _usage(row.so_far) or _usage((row.run_metadata or {}).get("usage"))


async def _related(db: Any, card: Any) -> list[shapes.DidTask]:
    from src.memory.models import ConversationMessage as Message, Task
    from src.memory.project_repository import ProjectRepository

    # Older cards kept a snapshot. New chats point to tasks from individual messages.
    refs = Message.message_metadata["refs"]
    groups = await db.scalars(select(refs).where(
        Message.session_id == card.chat_id, Message.deleted_at.is_(None), refs.is_not(None),
    ).order_by(Message.created_at, Message.id))
    keys = [item["id"] for item in card.options.get("related") or ()]
    keys.extend(ref["task_id"] for group in groups for ref in group if ref["kind"] == "task")
    ids = {}
    for key in keys:
        try:
            ids[uuid.UUID(key)] = None
        except ValueError:
            continue
    if not ids:
        return []
    projects = await ProjectRepository.get_accessible_project_ids(db, card.owner_id)
    tasks = dict((await db.execute(select(Task.id, Task.title).where(
        Task.id.in_(ids), Task.deleted_at.is_(None), Task.project_id.in_(projects)))).all())
    return [shapes.DidTask(id=str(key), title=tasks[key]) for key in ids if key in tasks]


def outcome(row: Any) -> tuple[str, str | None]:
    """How a run stands or ended, and why. An allowance that ran out is no failure of the work."""
    live = row.turn_state in ("starting", "running") and row.stop_at is None
    state = {"succeeded": "done", "failed": "failed", "cancelled": "cancelled"}.get(row.status, "running" if live else "interrupted")
    stopped = row.run_metadata or {}
    if row.failure_class == "interrupted" or state == "failed" and (stopped.get("reconciled_after_restart") or (
            row.failure_class is None and stopped.get("restart_recovery_state"))):
        state = "interrupted"
    if state == "failed" and row.failure_class in ("quota_exhausted", "rate_limited", "unavailable"):
        state = "limited"
    return state, row.failure_class if state in ("failed", "limited") else None


def _turn(chat: store.Chat, row: Any, redactor: SecretRedactor) -> shapes.DidTurn:
    preview = _preview(redactor)
    member = chat.member(row.chat_member_id)
    state, reason = outcome(row)
    started = shape.stamp(row.started_at)
    lines = [shapes.DidLine(kind="start", at=started)]
    lines.extend(_steps((row.used or [])[-100:], preview))
    if row.said:
        lines.append(shapes.DidLine(kind="say", at=shape.stamp(row.last_event_at), what=preview(row.said, shapes.MAX_WORDS)))
    ended = shape.stamp(row.ended_at or (row.last_event_at if state == "interrupted" else None))
    if state != "running":
        lines.append(shapes.DidLine(kind="end", at=ended, ok=state == "done"))
    return shapes.DidTurn(run_id=str(row.id), member_id=str(member.id) if member else None,
                          handle=member.handle if member else "", model=row.model, state=state,
                          reason=shape.problem(preview(row.error or reason)) or None, started_at=started,
                          ended_at=ended, usage=usage(row), lines=lines)


async def did(server: Any, owner: uuid.UUID, ident: uuid.UUID, *, member_id: Any = None, run_id: Any = None, before: str | None = None,
              limit: int = 20, for_member: bool = False) -> shapes.DidList:
    async with store.session(server) as db:
        chat = await store.load(db, owner, ident)
        # A retry may replace the run of an open turn. Only its current run is live.
        current = ((ChatTurn.chat_id == AgentRun.session_id) & (ChatTurn.member_id == AgentRun.chat_member_id)
                   & (ChatTurn.run_id == AgentRun.id) & (ChatTurn.state != "settled"))
        started = func.coalesce(ChatTurn.started_at, AgentRun.started_at, ChatTurn.created_at)
        scope = [AgentRun.session_id == chat.id, started.is_not(None)]
        if member_id:
            scope.append(AgentRun.chat_member_id == member_id)
        if run_id:
            scope.append(AgentRun.id == run_id)
        if before:
            try:
                cursor = uuid.UUID(before)
            except ValueError:
                try:
                    when = datetime.fromisoformat(before)
                except ValueError as exc:
                    raise ValueError("続きの作業の番号または日時を指定してください") from exc
                if when.tzinfo:
                    when = when.astimezone(UTC).replace(tzinfo=None)
                scope.append(started < when)
            else:
                at = await db.scalar(select(started).select_from(AgentRun).outerjoin(ChatTurn, current)
                                     .where(*scope, AgentRun.id == cursor))
                if at is None:
                    raise LookupError("作業の記録が見つかりません")
                scope.append(tuple_(started, AgentRun.id) < (at, cursor))
        said = AgentRun.progress_json["said"].as_string()
        query = select(
            AgentRun.id, AgentRun.chat_member_id, AgentRun.model, AgentRun.status,
            AgentRun.failure_class, AgentRun.error, started.label("started_at"), AgentRun.ended_at, AgentRun.last_event_at,
            ChatTurn.state.label("turn_state"), ChatTurn.stop_at,
            AgentRun.run_metadata, AgentRun.progress_json["used_tools"].label("used"), *SPENT,
            (said if run_id else func.right(said, 4000)).label("said"),
        ).select_from(AgentRun).outerjoin(ChatTurn, current).where(*scope).order_by(started.desc(), AgentRun.id.desc()).limit(limit + 1)
        rows = (await db.execute(query)).all()
        redactor = SecretRedactor()
        turns = [_turn(chat, row, redactor) for row in rows[:limit]]
        if for_member or before or run_id:
            return shapes.DidList(turns=turns, more=len(rows) > limit)
        card = chat.card
        tasks = await _related(db, card)

    from .. import aoidots_pc_tools, aoidots_recall, aoidots_skills

    board = engine(server).board
    learned, memories = await asyncio.gather(aoidots_skills.learned(board, card), aoidots_recall.memories(board, card))
    return shapes.DidList(turns=turns, more=len(rows) > limit, related_tasks=tasks,
                          skills=card.options.get(aoidots_skills.GIVEN) or [], learned=learned, memories=memories,
                          lent_tools=[aoidots_pc_tools.label(key) for key in card.options.get("tools") or ()])
