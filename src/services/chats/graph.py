"""Resolve a work chat to the owner's existing KohakuTerrarium session."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import select

from src.api.schemas import chats as shapes
from src.memory.models import AgentRun, ChatTurn
from ..aoidots_relay import on_kt
from . import names, store
from .engine import eligible, engine


@dataclass(frozen=True)
class _Session:
    member_id: UUID
    conversation: str
    saved_name: str
    editable: bool


async def _sessions(db, chat, host):
    # The first live handle is in the run. The member only gets it at settlement.
    # Never fall back to the previous session while a new attempt is starting.
    query = (select(ChatTurn, AgentRun.resume_handle_json, AgentRun.status, AgentRun.executor_id)
             .outerjoin(AgentRun, (AgentRun.id == ChatTurn.run_id) & (AgentRun.session_id == chat.id)
                        & (AgentRun.chat_member_id == ChatTurn.member_id) & (AgentRun.user_id == str(chat.card.owner_id))
                        & (AgentRun.job_id == chat.card.id))
             .where(ChatTurn.chat_id == chat.id, ChatTurn.state != "settled"))
    turns = {row[0].member_id: row for row in await db.execute(query)}
    sessions = {}
    for member in sorted(chat.members, key=lambda m: (m.state == "running", m.updated_at), reverse=True):
        if member.kind == "window" or member.options.get("replaced_by"):
            continue
        turn, handle, status, executor = turns.get(member.id, (None, member.native_session, None, None))
        if not handle or not handle.get("kt"):
            continue
        conversation, saved = handle.get("conversation"), handle.get("native_session_id")
        if not conversation or not saved:
            continue
        editable = bool(turn and turn.state == status == "running" and not turn.stop_at and not turn.ended_at
                        and on_kt(executor, chat.card.source) and member.state == chat.card.status == "running"
                        and eligible(member) and member.writes and not chat.card.options.get("read_only")
                        and conversation in host.live)
        sessions[member.id] = _Session(member.id, conversation, saved, editable)
    return sessions


async def _call(operation):
    # Host.api may reconnect indefinitely. Do not expose KT URLs or diagnostics to the client.
    try:
        async with asyncio.timeout(10):
            return await operation
    except (httpx.HTTPError, OSError) as exc:
        raise ValueError("グラフに接続できませんでした") from exc


async def show(server: Any, owner: UUID, ident: UUID, member_id: UUID | None, *, overview=False) -> shapes.ChatGraph:
    from ..terrarium import graph

    board = engine(server).board
    async with board.session() as db:
        chat = await store.load(db, owner, ident)
        host = board.host(owner)
        sessions = await _sessions(db, chat, host)
        labels = names.labels(chat.members)
        if overview:
            from . import topology
            if member_id:
                raise ValueError("全体表示では担当を指定できません")
            view = await topology.members(db, chat, labels)
    if overview:
        try:
            teams = await _call(graph.teams(host, sessions))
        except ValueError:
            teams = {}
        for key in sessions:
            topology.attach(view, host, str(key), teams.get(key))
        return shapes.ChatGraph(members=[shapes.GraphMember(id=str(k), name=labels[k]) for k in sessions],
                                member_id="", editable=False, graph=view, messages=[], levels=[])
    for key, target in sessions.items():
        if member_id and member_id != key:
            continue
        try:
            data = await _call(graph.snapshot(host, target.conversation, target.saved_name, key))
        except LookupError:
            continue
        return shapes.ChatGraph(members=[shapes.GraphMember(id=str(k), name=labels[k]) for k in sessions],
                                member_id=str(key), editable=target.editable, **data)
    raise LookupError("このチャットで開けるグラフがありません")


async def change(server: Any, owner: UUID, ident: UUID, wish: shapes.GraphAction) -> dict:
    from ..terrarium import graph

    board = engine(server).board
    async with board.session() as db:
        chat = await store.load(db, owner, ident)
        host = board.host(owner)
        target = (await _sessions(db, chat, host)).get(wish.member_id)
        if not target:
            raise LookupError("このチャットに担当のグラフが見つかりません")
        if not target.editable:
            raise ValueError("この担当のグラフは今は変更できません")

    @asynccontextmanager
    async def authorize():
        async with board.session() as db:
            current = await store.load(db, owner, ident, lock=True)
            if (await _sessions(db, current, host)).get(wish.member_id) != target:
                raise ValueError("担当が変わりました")
            yield

    return await _call(graph.mutate(host, target.conversation, target.saved_name, target.member_id,
                                    wish.session_id, wish.action, wish.args, authorize=authorize))
