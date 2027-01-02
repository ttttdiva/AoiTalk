"""The programs a card left running after its turn.

A turn that is cut off, or whose shell lets a program go, leaves it without a parent. Nobody reads its output any more,
but it goes on taking the CPU, the ports and the files of the checkout. A load test kept all cores busy for three hours
that way, and no page of Gemini got ready in that time.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from contextlib import suppress
from datetime import timezone
import json
import math
import logging
from pathlib import Path
import re
import time
from typing import Any

import psutil
from sqlalchemy import select

logger = logging.getLogger(__name__)

# 担当別の作業ツリーにはカード番号の後に担当番号の先頭6桁が付く。
_PLACE = re.compile(r"[\\/](?:(?:temp[\\/]kanban-worktrees|\.local[\\/]worktrees)[\\/](?:review-)?"
                    r"|work[\\/][0-9a-f]{32}[\\/]cards[\\/])([0-9a-f]{12}(?:-[0-9a-f]{6})?)[0-9a-f]*(?![0-9a-z])", re.I)
_EXTERNAL = re.compile(r"[\\/]aoidots[\\/]([0-9a-f]{32})[\\/]external[\\/]([0-9a-f]{12})(?![0-9a-z])", re.I)
_ABSOLUTE = re.compile(r'"?[a-z]:[\\/]', re.I)
#: One for everybody on this PC, whoever started it first.
_SHARED = re.compile(r"(?:^|[\\/\"])adb(?:\.exe)?\"?$|GradleDaemon|KotlinCompileDaemon", re.I)
#: A program may have been let go a moment ago by a shell that is still about to report it.
_FRESH = 120


def _place(path, external):
    if found := _PLACE.search(path):
        return found[1].lower()
    # CLI の通常会話も external を使う。所有者とカードの両方を照合する。
    if found := _EXTERNAL.search(path):
        owner, card = found[1].lower(), found[2].lower()
        if (owner, card) in external:
            return card


def _card(process: Any, external, folders) -> str | None:
    """Whose checkout the program works in. One that was started there but runs something of another place is not of the card."""
    line = process.cmdline()
    if any(_SHARED.search(part) for part in line):
        return None
    if card := _place(" ".join(line[1:]), external):
        return card
    if any(_ABSOLUTE.match(part) for part in line[1:]):
        return None
    cwd = process.cwd()
    if card := _place(cwd, external):
        return card
    # 本人も使う作業場所では、KT の bash から担当番号を継いだものだけ。
    if folders and cwd and (Path(cwd) in folders or folders.intersection(Path(cwd).parents)):
        return process.environ().get("AOITALK_CARD_MEMBER")


def _orphan(process: Any, owners: Mapping[int, str], server_pid: int | None) -> bool:
    """Whether nobody outside the card's own programs waits for it any more."""
    while (parent := process.parent()) is not None:
        if parent.pid == server_pid:
            return True
        if parent.pid not in owners:
            # Windows では web.json の PID の下に HTTP サーバーと実行ノードがいる。
            if parent.cmdline()[1:3] not in (["-m", "kohakuterrarium"], ["-m", "kohakuterrarium.serving.node"]):
                return False
        process = parent
    return True


def left(turns: Mapping[str, float], processes: Iterable[Any] | None = None, *,
         external=(), folders=frozenset(), server_pid=None) -> list[Any]:
    """実行中の担当と、その外で待つ親プロセスがいないものだけを終える。"""
    now, found = time.time(), {}
    for process in psutil.process_iter() if processes is None else processes:
        with suppress(psutil.Error, OSError):
            if process.pid != server_pid and (card := _card(process, external, folders)):
                found[process.pid] = process, card
    owners, ending = {pid: card for pid, (_, card) in found.items()}, []
    for process, card in found.values():
        with suppress(psutil.Error, OSError):
            began = process.create_time()
            if began > now - _FRESH or began >= turns.get(card, now):
                continue
            if _orphan(process, owners, server_pid):
                ending.append(process)
    return ending


async def end_left(board: Any) -> None:
    from src.memory.models import ChatTurn, KanbanCard
    from .terrarium import server

    server_pid = None
    with suppress(FileNotFoundError, json.JSONDecodeError):
        server_pid = json.loads((server.HOME / "run/web.json").read_text("utf8"))["pid"]
    turns: dict[str, float] = {}
    async with board.session() as db:
        places = (await db.execute(select(KanbanCard.owner_id, KanbanCard.id, KanbanCard.folder))).all()
        external = {(owner.hex, card.hex[:12]) for owner, card, _ in places}
        folders = {Path(folder) for _, _, folder in places if folder}
        rows = (await db.execute(select(KanbanCard.id, ChatTurn.member_id, ChatTurn.started_at, ChatTurn.created_at).join(
            ChatTurn, ChatTurn.chat_id == KanbanCard.chat_id).where(ChatTurn.state != "settled"))).all()
    for card, member, started, created in rows:
        began = (started or created).replace(tzinfo=timezone.utc).timestamp()
        for key in (card.hex[:12], member.hex[:12], f"{card.hex[:12]}-{member.hex[:6]}"):
            turns[key] = min(began, turns.get(key, began))
    for process in await asyncio.to_thread(left, turns, external=external, folders=folders, server_pid=server_pid):
        with suppress(psutil.Error, OSError):
            # 子も個別に判定済み。共有デーモンや別の場所のプログラムは巻き込まない。
            process.kill()
            logger.info("担当の作業後に残ったプログラムを終了しました (PID %s)", process.pid)


def _tool_timestamp(event: Mapping[str, Any]) -> float | None:
    value = event.get("ts")
    return float(value) if type(value) in (int, float) and math.isfinite(value) and 0 < value <= time.time() else None


def _is_timeout_or_cancelled(event: Mapping[str, Any]) -> bool:
    # KT's actual structured terminal event, not arbitrary tool stdout.
    if event.get("cancelled") is True or event.get("interrupted") is True:
        return True
    error = event.get("error")
    return isinstance(error, str) and bool(re.match(
        r"^(?:Command timed out after |(?:Command|Tool|Job) (?:was )?cancel(?:l)?ed\b)", error, re.I))


def _owned_orphan(process: Any, folder: Path, member: str, aliases: set[str],
                  external: set[tuple[str, str]], started: float, ended: float) -> bool:
    # Require the actual cwd; a path merely mentioned in an argument is not enough.
    began = process.create_time()
    if not started <= began <= ended:
        return False
    cwd = Path(process.cwd()).resolve()
    if cwd != folder and folder not in cwd.parents:
        return False
    if _card(process, external, {folder}) not in aliases:
        return False
    marker = process.environ().get("AOITALK_CARD_MEMBER")
    if marker and marker != member:
        return False
    # Shared folders need the exact inherited member marker. Private worktrees
    # also may carry the card's member suffix or its dedicated owner identity.
    if not marker and _place(str(cwd), external) not in aliases:
        return False
    # psutil's parent() compares creation times: an unrelated process that reused
    # the former parent's PID is not a parent. Any genuinely live parent protects
    # the child, even if it belongs to a card.
    parent = process.parent()
    if parent is None:
        return True
    # Windows may retain the exited parent in the process table while another
    # handle is open. Waiting with zero timeout is a nonblocking liveness check.
    try:
        parent.wait(timeout=0)
        return True
    except psutil.TimeoutExpired:
        return False
    except psutil.NoSuchProcess:
        return True


async def cleanup_after_tool_timeout(member: str, folder: str | Path, started: float, ended: float,
                                     *, aliases=(), external=(), processes=None) -> int:
    folder = Path(folder).resolve()
    aliases = set(aliases) | {member}
    external = set(external)

    def reap():
        candidates = []
        for process in psutil.process_iter() if processes is None else processes:
            with suppress(psutil.Error, OSError, ValueError):
                if _owned_orphan(process, folder, member, aliases, external, started, ended):
                    candidates.append((process.pid, process.create_time()))
        killed = 0
        for pid, created in candidates:
            with suppress(psutil.Error, OSError, ValueError):
                # Fresh handle + creation-time check protects against PID reuse
                # between enumeration and signaling; psutil.kill checks again.
                process = psutil.Process(pid)
                if process.create_time() == created and _owned_orphan(
                        process, folder, member, aliases, external, started, ended):
                    process.kill()
                    killed += 1
                    logger.info("Card %s timed-out tool orphan ended (PID %s)", member, pid)
        return killed

    return await asyncio.to_thread(reap)


class ToolCleanup:
    """Correlate KT bash start/end by call ID and their actual epoch timestamps."""

    def __init__(self, member: str, folder: str | Path, *, aliases=(), external=()):
        self.member, self.folder = member, folder
        self.aliases, self.external = aliases, external
        self.calls: dict[tuple[str, str], tuple[float, bool]] = {}
        self.forks: dict[tuple[str, str], tuple[float, float | None]] = {}
        self.finished: list[tuple[float, float, str]] = []

    async def event(self, source: str, event: Mapping[str, Any]) -> None:
        job = event.get("call_id") or event.get("job_id")
        if not job or (stamp := _tool_timestamp(event)) is None:
            return
        key = source, str(job)
        kind = event.get("type")
        if kind == "subagent_call":
            self.forks[key] = stamp, None
            for other, (start, _) in list(self.calls.items()):
                self.calls[other] = start, True
            return
        if kind == "subagent_result" and key in self.forks:
            self.forks[key] = self.forks[key][0], stamp
            return
        if kind == "tool_call" and event.get("name") == "bash":
            if key in self.calls:
                return
            # Without a tool-specific inherited identifier, overlapping calls
            # cannot be attributed safely. Preserve both instead of guessing.
            overlap = bool(self.calls)
            for other, (start, _) in list(self.calls.items()):
                self.calls[other] = start, True
            self.calls[key] = stamp, overlap
        elif kind in ("tool_result", "background_result") and key in self.calls:
            began, ambiguous = self.calls.pop(key)
            # Results from different creature histories can arrive out of order.
            # Preserve a call if any other recorded shell overlaps. Root shells
            # are also protected when a fork may have run an unobserved shell;
            # concurrent forks share the parent's member marker.
            forks = sum(1 for first, last in self.forks.values()
                        if first < stamp and (last is None or last > began))
            ambiguous = ambiguous or (forks > (0 if source == "root" else 1))
            ambiguous = ambiguous or any(first < stamp and last > began
                                         for first, last, _ in self.finished)
            self.finished.append((began, stamp, source))
            if not ambiguous and stamp >= began and _is_timeout_or_cancelled(event):
                try:
                    await cleanup_after_tool_timeout(self.member, self.folder, began, stamp,
                        aliases=self.aliases, external=self.external)
                except (OSError, ValueError):
                    logger.exception("Card tool cleanup could not identify its folder")