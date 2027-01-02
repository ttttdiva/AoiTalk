"""What a card landed in AoiTalk itself goes live: build it, restart AoiTalk, and let the card go on.

A change of the screen alone needs none of this. There is at most one such restart in half an hour.
It waits for no card or run: ``Engine._finish`` lets each turn it broke off go on, in the same
conversation where the worker has one and from the record of what was done where not.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from sqlalchemy import select

from src.memory.models import KanbanCard
from src.runtime_paths import HOME_ROOT, SOURCE_REVISION

from . import card_landing
from .card_worktree import _git
from .managed_admin_restart import ManagedRestart

logger = logging.getLogger(__name__)
_HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_BETWEEN = 1800  # Seconds between two restarts of this kind. Nobody waits for them, and what lands meanwhile shares the next one.


def wish(commit: str) -> dict[str, str]:
    """options[LIVE] of a card whose commit has to go live."""
    return {"commit": commit, "since": datetime.utcnow().isoformat()}


def _restart(root: Path) -> ManagedRestart:
    """The restart outlives this process, so it leaves the Windows job that ends with it."""
    log = root / "logs/maintenance/kanban-restart.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as out:
        process = subprocess.Popen(
            [sys.executable, "-B", "-u", str(root / "scripts/restart_aoitalk.py"), "--update"],
            cwd=root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, close_fds=True,
            creationflags=_HIDDEN | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return ManagedRestart(process, log)


def on_purpose() -> bool:
    """Whether AoiTalk had been restarted on purpose just before this start. A crash leaves no such mark."""
    from scripts.build_native_runtime import STOPPED

    try:
        return time.time() - STOPPED.stat().st_mtime < 1800
    except OSError:
        return False



class Update:
    """The kanban asks at every look whether cards wait for a restart, and whether it is time."""

    def __init__(self, board: Any, *, root: Path = HOME_ROOT, restart: Any = _restart,
                 may: bool = os.name == "nt"):
        self.board, self.root, self._restart, self.may = board, root, restart, may
        self.on_purpose = on_purpose()
        self._live: dict[str, bool] = {}
        self._going: ManagedRestart | None = None
        self._requested: set[str] = set()
        self.waiting = False  # The restart is due, so no direct automation run starts any more.
        self.born = time.monotonic()

    async def live(self, commit: str) -> bool:
        """Whether this process started with the commit."""
        if not SOURCE_REVISION:
            return False
        if commit not in self._live:
            base = await asyncio.to_thread(_git, str(self.root), "merge-base", commit, SOURCE_REVISION, check=False)
            self._live[commit] = base == commit
        return self._live[commit]

    async def settled(self, card: Any) -> bool:
        """Nothing about a restart keeps this card waiting."""
        asked = card.options.get("live")
        return not asked or "error" in asked or await self.live(asked["commit"])

    async def _give_up(self, cards: list[Any], error: str) -> None:
        logger.warning("What the cards landed is not live: %s", error)
        self._going = None
        self.waiting = False
        for card in cards:
            await self.board.save(card.id, expected=None, options={
                **card.options, "live": {**card.options["live"], "error": error[-1800:]}})

    async def step(self) -> bool:
        """Do the next thing for the restart. True: start no card now."""
        if not self.may:
            return False
        await card_landing.settle(self)
        async with self.board.session() as db:
            cards = (await db.scalars(select(KanbanCard).where(
                KanbanCard.folded_into.is_(None), KanbanCard.options["live"].as_string().is_not(None)))).all()
        cards = [card for card in cards if not await self.settled(card)]
        if self._going is not None:
            status = await asyncio.to_thread(self._going.status)
            if (code := status["exit_code"]) is None:
                return status["stage"] not in ("pre", "build")
            # Commits landed during the build belong to the next restart.
            requested = [card for card in cards if card.options["live"]["commit"] in self._requested]
            await self._give_up(requested, f"AoiTalkを再起動できませんでした(終了コード {code})。記録: logs/maintenance/kanban-restart.log")
            return False
        if not cards or time.monotonic() - self.born < _BETWEEN:
            self.waiting = False
            return False
        self.waiting = True
        self.board.engine.updating = True
        if self.board.engine.dispatch:
            return True  # Who is about to start does so first, or sees that nothing starts now.
        logger.info("AoiTalk restarts for what %d cards landed", len(cards))
        try:
            self._requested = {card.options["live"]["commit"] for card in cards}
            self._going = await asyncio.to_thread(self._restart, self.root)
        except OSError as exc:
            await self._give_up(cards, f"AoiTalkを再起動できませんでした。{exc}")
            return False
        return False  # Continue dispatching cards while the operator builds.
