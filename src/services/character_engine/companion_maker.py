"""台詞を裏で増やし、GPU が空いている間に音声を作っておく。

プロセスに一つだけ動き、一度に一つのことをする。モデルは AoiDots の無料枠の経路だけを使う。
部屋をしばらく開いていない人と、自動の追加を切った人の分は作らない。
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Collection, Sequence
from datetime import timedelta
import logging
from time import monotonic
from typing import Any
from uuid import UUID

from ...features import Features
from ...memory.database import get_db_session
from ..mobile_voice_service import MobileVoiceError
from . import companion_lines as lines, companion_voice as voice, companion_words as words
from .companion_words import Scene
from .models import utc_now
from .store import EngineError

logger = logging.getLogger(__name__)

#: 一時間に頼む回数と、頼む間隔。
_HOURLY, _GAP = 40, 20.0
#: 失敗した後に待つ時間。続くと倍になる。
_FIRST_WAIT, _LONGEST_WAIT = 600.0, 6 * 3600.0
#: 新しい台詞がほとんど出なくなった場面を、また頼むまでの時間と、そう見る数。
_QUIET, _FEW = 6 * 3600.0, 3
#: 一度に頼む場面の数。
_TOGETHER = 3
#: GPU が空くのを見に行く間隔と、続けて作る音声の数。
_GPU_LOOK, _VOICES = 180.0, 5
_WHY = {
    "generation_timeout": "無料枠のモデルが時間内に答えませんでした。",
    "automation_invalid_model_output": "使える台詞が返ってきませんでした。",
    "automation_free_model_unavailable": "今使える無料枠のモデルがありません。",
}

Key = tuple[str, UUID]


def together(short: Sequence[Scene]) -> list[Scene]:
    """一度に頼む場面。先頭の場面と、同じ仲間(触れた回数だけが違うなど)の場面を、一覧の順に並べる。"""
    kin = [scene for scene in short if scene.family == short[0].family][:_TOGETHER] if short else []
    order = list(words.scenes())
    return sorted(kin, key=lambda scene: order.index(scene.key))


class Maker:
    def __init__(self, server: Any) -> None:
        self.server = server
        self.making: dict[Key, str] = {}
        self.notes: dict[Key, str] = {}
        self._asked: dict[Key, set[str]] = {}
        self._again = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._calls: deque[float] = deque(maxlen=_HOURLY)
        self._not_before, self._wait = 0.0, _FIRST_WAIT
        self._quiet: dict[tuple[Key, str], float] = {}
        self._voice_not_before = 0.0

    def wake(self, owner: str, character_id: UUID, asked: Collection[str] = ()) -> None:
        """この人の在庫を見直す。``asked`` は本人が頼んだ場面で、失敗した後の待ち時間を待たない。"""
        key = (owner, character_id)
        self._asked.setdefault(key, set()).update(asked)
        if asked:
            self._not_before = 0.0
            for scene in asked:
                self._quiet.pop((key, scene), None)
        self._again.set()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="companion-lines")

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        while self._asked:
            self._again.clear()
            waits = []
            for key in list(self._asked):
                try:
                    wait = await self._look(key)
                except Exception:
                    logger.exception("正面の台詞の在庫を見直せませんでした")
                    wait = _FIRST_WAIT
                if wait is None and not self._asked[key]:
                    del self._asked[key]
                else:
                    waits.append(wait or 0.0)
            if waits and (wait := min(waits)) > 0:
                try:
                    async with asyncio.timeout(wait):
                        await self._again.wait()
                except TimeoutError:
                    pass

    async def _look(self, key: Key) -> float | None:
        """一人分を一つ進める。次に見る時までの秒数。することが無ければ None。"""
        owner, character_id = key
        async with await get_db_session() as db:
            try:
                who = await lines.person(db, ident=character_id)
            except EngineError:
                self._asked[key].clear()
                return None
            settings = await lines.settings_of(db, owner, character_id)
        now, asked = utc_now(), self._asked[key]
        if not settings.generate:
            asked.clear()
        if not asked and (settings.last_seen_at is None or settings.last_seen_at < now - timedelta(days=lines.SEEN_DAYS)):
            return None
        rows, wait = await lines.stocked(owner, who), None
        if settings.generate:
            catalogue = words.scenes()
            asked.intersection_update(name for name, scene in catalogue.items() if not scene.fixed)
            short = [scene for scene in lines.low(rows, catalogue, now)
                     if scene.key not in asked and self._quiet.get((key, scene.key), 0.0) <= monotonic()]
            if group := together([*(catalogue[name] for name in sorted(asked)), *short]):
                if (wait := self._until_call()) <= 0:
                    await self._make(key, who, group, rows)
                    return 0.0
        voiced = await self._speak(owner, who, rows)
        return min((value for value in (wait, voiced) if value is not None), default=None)

    def _until_call(self) -> float:
        now = monotonic()
        ready = self._not_before
        if self._calls:
            ready = max(ready, self._calls[-1] + _GAP)
            if len(self._calls) == _HOURLY:
                ready = max(ready, self._calls[0] + 3600.0)
        return ready - now

    async def _make(self, key: Key, who: lines.Person, group: list[Scene], rows: Sequence[lines.CompanionLine]) -> None:
        from ..aoidots_kanban import find_kanban
        from ..aoidots_skills import _name
        from ..automation_platform.direct import DirectExecutionError, generate_text

        owner, persona = key[0], words.Persona.read(who.system_prompt)
        here = {scene.key: [row for row in rows if row.scene == scene.key] for scene in group}

        def usable(answer: str) -> None:
            kept = sum(len(words.choose(found, scene, persona, own=[row.text_key for row in here[scene.key]], others=()))
                       for found, scene in zip(words.parse(answer, len(group)), group, strict=True))
            if kept < 2 * len(group):
                raise ValueError("使える台詞が足りません")

        self._calls.append(monotonic())
        self.making[key] = group[0].key
        try:
            board = find_kanban()
            if board is None:
                raise DirectExecutionError("automation_free_model_unavailable")
            agent, _revision = await board._assignees.agent(board.config, owner)
            shown = {name: [row.text for row in reversed(found) if row.state != lines.DELETED] for name, found in here.items()}
            answer = await generate_text(board, owner, agent, None, words.INSTRUCTIONS, words.request(who.card(), group, shown),
                                         difficulty="hard", validate_output=usable)
            for found, scene in zip(words.parse(answer["text"], len(group)), group, strict=True):
                if await lines.keep(owner, who, scene, found, _name(answer["model"])) < _FEW:
                    self._quiet[key, scene.key] = monotonic() + _QUIET
            self._not_before, self._wait = 0.0, _FIRST_WAIT
            self.notes.pop(key, None)
        except Exception as exc:
            code = getattr(exc, "code", "")
            if code not in _WHY:
                logger.warning("正面の台詞を作れませんでした", exc_info=True)
            self.notes[key] = _WHY.get(code, "台詞を作れませんでした。")
            self._not_before, self._wait = monotonic() + self._wait, min(self._wait * 2, _LONGEST_WAIT)
        finally:
            self.making.pop(key, None)
            self._asked[key].difference_update(scene.key for scene in group)

    async def _speak(self, owner: str, who: lines.Person, rows: Sequence[lines.CompanionLine]) -> float | None:
        """まだ音声の無い台詞を少し読み上げておく。"""
        runtime = getattr(self.server, "_mobile_voice_service", None)
        if runtime is None or not Features.tts_output():
            return None
        if (wait := self._voice_not_before - monotonic()) > 0:
            return wait
        mark = await voice.settings_mark(self.server.config, who.slug)
        there = await asyncio.to_thread(voice.made, who.id)
        silent = [row for row in rows if row.state == lines.ACTIVE and voice.speakable(row.text)
                  and voice.place(who.id, mark, row.text).name not in there]
        if not silent:
            await self._tidy(who, mark)
            return None
        for row in silent[:_VOICES]:
            if not await voice.gpu_is_free(self.server.config, loaded=runtime.loaded):
                await runtime.make_way()
                self._voice_not_before = monotonic() + _GPU_LOOK
                return _GPU_LOOK
            try:
                await voice.audio(self.server, who.id, who.slug, row.text, background=True, mark=mark)
            except MobileVoiceError as exc:
                logger.info("台詞の音声を先に作れませんでした: %s", exc)
                self._voice_not_before = monotonic() + _FIRST_WAIT
                return _FIRST_WAIT
        return 0.0

    async def _tidy(self, who: lines.Person, mark: str) -> None:
        """全員の台詞のどれにも合わない音声を消す。"""
        from sqlalchemy import select

        async with await get_db_session() as db:
            said = await db.scalars(select(lines.CompanionLine.text).where(
                lines.CompanionLine.character_id == who.id, lines.CompanionLine.state != lines.DELETED).distinct())
            keep = {voice.place(who.id, mark, one).name for one in said}
        await asyncio.to_thread(voice.forget, who.id, keep)
