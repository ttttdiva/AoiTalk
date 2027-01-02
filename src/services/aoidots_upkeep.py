"""What the board looks after beside the cards, also while there are none.

Meters and non-sending browser preflight can wake waiting cards. API recovery uses the next eligible
real job after its hold, never a synthetic completion on startup or on a timer.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import logging
from pathlib import Path
import time
from typing import Any

from sqlalchemy import select

from src.jobs import model_ledger, opencode_models, quota_probe, quota_status, routing
from src.jobs.team_composition import paused_harnesses
from src.jobs.types import RouteEntry, StepKind

from . import aoidots_speed, card_programs
from .chats import names

logger = logging.getLogger(__name__)

#: A model that is down is asked again after this long, then after twice as long each time, up to the longest.
_FIRST, _LONGEST = 600, 3600
#: One that came back and failed again within a day is asked later, so that work does not run into it all the time.
_A_DAY = 86400
_ASKED = "動作の確認です。「OK」とだけ返してください。"


def start(board: Any) -> list[asyncio.Task]:
    """Everything that goes on beside the cards. The board ends them."""
    opencode_models.start()
    names.model.cache_clear()
    down = Down(board)
    allowances = Allowances(board)
    jobs = (("allowances", allowances.look, 20, 60), ("models that are down", down.look, 30, 60),
            ("prepaid balances", lambda: quota_status.refresh_balances(board.config), 5, 600),
            ("OpenCode's free models", lambda: _free_models(board), 15, 3600),
            ("old records", lambda: _prune(board), 600, 6 * 3600), ("left checkouts", lambda: _sweep(board), 180, 3600),
            ("left programs", lambda: card_programs.end_left(board), 60, 60), ("GPT dots", lambda: _dots(board), 45, 300),
            ("Claude Duet's allowance", lambda: _duet(board), 30, 60))
    return [asyncio.create_task(_repeat(what, job, first, every), name=f"aoidots-upkeep:{what}")
            for what, job, first, every in jobs]


async def _repeat(what: str, job: Any, first: float, every: float) -> None:
    await asyncio.sleep(first)
    while True:
        try:
            await job()
        except Exception:
            logger.warning("Upkeep of %s failed", what, exc_info=True)
        await asyncio.sleep(every)


async def _free_models(board: Any) -> None:
    if await opencode_models.refresh():
        names.model.cache_clear()
        logger.info("OpenCode's free models: %s", ", ".join(opencode_models.opencode_free.MODELS))
        await board.look_again()


async def _dots(board: Any) -> None:
    from .slack_dm_transport import ask_the_silent

    if "gpt_dots" not in paused_harnesses(board.config) and await ask_the_silent(_ASKED):
        logger.info("GPT dots answers again")
        await board.look_again()


async def _duet(board: Any) -> None:
    """Its allowance counts for five minutes only. Nothing else reads it while no card asks, and then no card can take it."""
    if quota_status._usage_service is not None and "claude_duet" not in paused_harnesses(board.config):
        quota_status._usage_service.cached_observations_for(["claude_duet"])


async def _prune(board: Any) -> None:
    from .database_retention import prune_expired

    async with board.session() as db:
        await prune_expired(db)


async def _sweep(board: Any) -> None:
    """The checkouts of cards that are over. A turn that ends removes them itself, but a card can be ended without one,
    and a stop can come in between. What was not merged stays."""
    from src.memory.models import ChatMember, ChatTurn, KanbanCard

    over = (KanbanCard.status.in_(("done", "cancelled")), KanbanCard.finished_at < datetime.utcnow() - timedelta(minutes=10),
            ~select(ChatTurn.id).where(ChatTurn.chat_id == KanbanCard.chat_id, ChatTurn.state != "settled").exists())
    async with board.session() as db:
        cards = [card.id for card in await db.scalars(select(KanbanCard).where(*over)) if card.worktree]
    for ident in cards:
        # Whoever goes on with the card waits for this, and then gets a new checkout.
        async with board.session() as db:
            card = await db.scalar(select(KanbanCard).where(KanbanCard.id == ident, *over).with_for_update(skip_locked=True))
            if card is None:
                continue
            members = await db.scalars(select(ChatMember).where(ChatMember.chat_id == card.chat_id)) if card.chat_id else ()
            for item in [*members, card]:
                if item.worktree and (Path(item.worktree["path"]) / ".git").exists():
                    kept, _ = await board._finish_checkout(item, None)
                    logger.info("The checkout %s: %s", item.worktree["path"], kept or "removed")


class Allowances:
    """The meters of what is used up."""

    def __init__(self, board: Any):
        self.board, self._out = board, set()

    async def look(self) -> None:
        before = self._out | await asyncio.to_thread(quota_probe.pending)
        await quota_probe.run_due(self.board.session, self.board.config)
        # The screen reads the meters too, so a recovery may have been seen there.
        out = await asyncio.to_thread(quota_probe.pending)
        if back := before - out:
            logger.info("Allowances are back: %s", ", ".join(sorted(back)))
            await self.board.look_again()
        self._out = out


class Down:
    """Only check a browser that can report readiness without sending a prompt."""

    def __init__(self, board: Any):
        self.board = board
        self._next: dict[tuple, tuple[datetime | None, int, float]] = {}  # Its last failure, checks in vain, when to ask.
        self._back: dict[tuple, list[float]] = {}  # When it came back, within a day.

    async def look(self) -> None:
        async with self.board.session() as db:
            history = await routing._route_history(db, self.board.config)
        owners = sorted({key[1] for key in (*history.holds, *history.failures)
                         if key[0] in ("model", "account") and key[1] and key[2] == "gemini_web"})
        if not owners:
            self._next.clear()
            return
        due, seen, shared = [], set(), set()
        for key, (entry, here) in (await asyncio.to_thread(self._entries)).items():
            if model_ledger.disabled_for_new_dispatch(self.board.config, entry):
                continue
            if ill := {owner: hold for owner in owners if (hold := self._ill(entry, history, owner)) is not None}:
                model, account = routing._hold_keys(entry, next(iter(ill)))
                if model not in history.holds and history.failures.get(model, 0) < 2:
                    # Only the allowance it shares with others is out. One of them tells about all.
                    if account in shared:
                        continue
                    shared.add(account)
                seen.add(key)
                if self._due(key, here, max((hold.last_failure_at for hold in ill.values() if hold), default=None)):
                    due.append((key, entry, here, list(ill)))
        self._next = {key: value for key, value in self._next.items() if key in seen}
        if due and any(await asyncio.gather(*(self._ask(*item) for item in due))):
            await self.board.look_again()

    def _entries(self) -> dict[tuple, tuple[RouteEntry, RouteEntry]]:
        """Browser routes admitted by the ledger."""
        from src.jobs.provider_plans import plan_allows_model

        from .aoidots_choice import PURPOSES

        found: dict[tuple, tuple[RouteEntry, RouteEntry]] = {}
        for role, _ in PURPOSES.values():
            plan = routing.resolve_route_plan({}, StepKind.WORK, self.board.config, self.board.executors, difficulty="standard",
                                              quality_use=role, allocation_role="worker", workspace_required=False)
            for entry in plan.entries:
                if entry.executor == "gemini_web":
                    if not plan_allows_model("gemini_web", entry.model):
                        continue
                    here = replace(entry, options={**entry.options, "role": role, "difficulty": "standard"})
                    found.setdefault((entry.executor, entry.provider, entry.model, str(entry.options.get("quota_scope"))), (entry, here))
        return found

    @staticmethod
    def _ill(entry: RouteEntry, history: Any, owner: str) -> Any:
        """The hold of a route that is down, or False without one. None: it is well, or it is known when it comes back."""
        keys = routing._hold_keys(entry, owner)
        holds = [hold for key in keys if (hold := history.holds.get(key))]
        if any(hold.gone or hold.known_reset or hold.budget_window or hold.transient or hold.reason == "quota_exhausted" and _metered(entry)
               for hold in holds):
            return None
        return max(holds, key=lambda hold: hold.last_failure_at) if holds else (
            False if any(history.failures.get(key, 0) > 1 for key in keys) else None)

    def _due(self, key: tuple, here: RouteEntry, failed: datetime | None) -> bool:
        known = self._next.get(key)
        if known is None or failed and known[0] != failed:
            since = (datetime.utcnow() - failed).total_seconds() if failed else _LONGEST
            self._later(key, here, failed, 0, max(0.0, self._pause(key, 0) - since))
        return self._next[key][2] <= time.time()

    def _pause(self, key: tuple, checks: int) -> float:
        lately = [at for at in self._back.get(key, ()) if at > time.time() - _A_DAY]
        return min(_LONGEST, _FIRST * 2 ** min(checks + len(lately), 6))

    def _later(self, key: tuple, here: RouteEntry, failed: datetime | None, checks: int, seconds: float) -> None:
        self._next[key] = failed, checks, time.time() + seconds
        aoidots_speed.rest(here.provider, here.model, seconds)  # No card tries it before.

    async def _ask(self, key: tuple, entry: RouteEntry, here: RouteEntry, owners: list[str]) -> bool:
        failed, checks, _ = self._next[key]
        try:
            async with asyncio.timeout(150):
                from src.jobs.provider_plans import plan_allows_model

                from . import gemini_web_transport

                if not plan_allows_model("gemini_web", entry.model):
                    raise RuntimeError("plan disallowed")
                await gemini_web_transport._preflight(workspace=False, send=False, model=entry.model, automatic=True)
        except Exception as exc:
            logger.info("%s is still down (%s)", entry.model, type(exc).__name__)
            self._later(key, here, failed, checks + 1, self._pause(key, checks + 1))
            return False
        logger.info("%s answers again", entry.model)
        self._back[key] = [*(at for at in self._back.get(key, ()) if at > time.time() - _A_DAY), time.time()]
        del self._next[key]
        aoidots_speed.rested(here.provider, here.model)
        for owner in owners:
            routing.note_answer(entry, owner)
        return True


def _metered(entry: RouteEntry) -> bool:
    scope = {part.strip() for part in str(entry.options.get("quota_scope") or "").removeprefix("free-team:").split(",")}
    return bool(quota_probe._MONITORED & {entry.executor, entry.provider, *scope})
