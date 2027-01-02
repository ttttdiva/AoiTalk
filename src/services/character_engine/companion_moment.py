"""部屋を開いた時に、キャラクターが話題にできる「今」。天気、今日の予定、終わった仕事、前に会ってからの時間。

予定と仕事の題名は本人の画面にだけ返し、モデルには渡さない。どれか一つが取れなくても、残りを返す。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import datetime, time, timedelta
import logging
from time import monotonic
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import func, select

from ...memory.conversation_repository import chat_surface_condition
from ...memory.database import get_db_session
from ...memory.models import ConversationSession, KanbanCard
from . import companion_lines as lines, service
from .models import utc_now

logger = logging.getLogger(__name__)

#: 一つの項目を待つ秒数。間に合わない物は null で返す。
_PATIENCE = 1.2
_WEATHER = "https://api.open-meteo.com/v1/forecast"
_WEATHER_KEPT = 30 * 60.0
_CLOSED = {"closed", "done", "cancelled", "completed"}
_FINISHED = 5


async def _soft(what: str, work: Awaitable[Any]) -> Any:
    try:
        async with asyncio.timeout(_PATIENCE):
            return await work
    except TimeoutError:
        logger.info("正面の「今」: %sが間に合いませんでした", what)
    except Exception:
        logger.warning("正面の「今」: %sを読めませんでした", what, exc_info=True)
    return None


def _kind(code: int) -> str:
    """WMO の天気番号を、画面が描き分ける四つにする。"""
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code >= 51:
        return "rain"
    return "clear" if code <= 1 else "cloudy"


async def _ask_weather(config: Any, owner: str, latitude: float, longitude: float) -> dict[str, Any]:
    from ..outbound_privacy_service import EgressDescriptor, OutboundPrivacyGateway

    async def send(place: Any) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            answer = await client.get(_WEATHER, params={**place, "current": "temperature_2m,weather_code"})
        return answer.raise_for_status().json()["current"]

    current = await OutboundPrivacyGateway(config, user_id=owner).execute(
        {"latitude": f"{latitude:.1f}", "longitude": f"{longitude:.1f}"}, provider="open-meteo",
        descriptor=EgressDescriptor(action="weather_query", transport="httpx", destination=_WEATHER, provider="open-meteo",
                                    tool="companion_moment", model=""),
        sender=send, base_url=_WEATHER, source_kind="weather_query")
    degrees = current.get("temperature_2m")
    return {"kind": _kind(int(current["weather_code"])), "temp": None if degrees is None else float(degrees)}


#: 場所ごとの、取った時刻と取得。間に合わなかった取得も最後まで続け、次に開いた時に使う。
_SKY: dict[tuple[float, float], tuple[float, asyncio.Task[dict[str, Any]]]] = {}


async def weather(config: Any, owner: str, latitude: float, longitude: float) -> dict[str, Any]:
    """端末が送った、およそ 10 km に丸めた場所の今の天気。"""
    spot, now = (round(latitude, 1), round(longitude, 1)), monotonic()
    for old in [key for key, (at, task) in _SKY.items() if now - at > _WEATHER_KEPT or (task.done() and (task.cancelled() or task.exception()))]:
        del _SKY[old]
    if spot not in _SKY:
        _SKY[spot] = now, asyncio.create_task(_ask_weather(config, owner, *spot))
    return await asyncio.shield(_SKY[spot][1])


def today(entries: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """今日の残りの予定の数と、時刻の決まった次の予定。"""
    left, coming, known = 0, [], set()
    for item in entries:
        start = datetime.fromisoformat(item["start_at"]) if item.get("start_at") else None
        if start is None or start.date() != now.date() or item.get("status") in _CLOSED:
            continue
        mark = (item["task_id"], start)
        if mark in known or (not item.get("all_day") and start < now):
            continue
        known.add(mark)
        left += 1
        if not item.get("all_day"):
            coming.append((start, item["title"]))
    start, title = min(coming, default=(None, ""))
    return {"next": {"title": title, "minutes": int((start - now).total_seconds() // 60)} if start else None, "left_today": left}


async def schedule(owner: str) -> dict[str, Any]:
    from ..task_management.due_completion import _auto_close_now
    from ..task_management_service import TaskManagementService

    tasks, now = TaskManagementService(), _auto_close_now()
    async with await get_db_session() as db:
        single = await tasks.list_today_summary(db, user_id=UUID(owner))
        repeated = await tasks.list_occurrences_with_generated(
            db, user_id=UUID(owner), start_from=datetime.combine(now, time.min), end_to=datetime.combine(now, time.max))
    return today([*({**row, "task_id": row["id"]} for row in single), *repeated["occurrences"]], now)


async def work(owner: str, since: datetime | None) -> dict[str, Any]:
    """本人が頼んだ仕事の、``since`` より後に終わった物と、進んでいる数。"""
    from ..aoidots_kanban import work as shown

    own = shown(owner)
    async with await get_db_session() as db:
        running = await db.scalar(select(func.count()).select_from(KanbanCard).where(*own, KanbanCard.status == "running"))
        ended = [] if since is None else (await db.scalars(select(KanbanCard).where(
            *own, KanbanCard.status.in_(("done", "failed")), KanbanCard.finished_at > since
        ).order_by(KanbanCard.finished_at.desc()).limit(_FINISHED))).all()
    return {"finished": [{"id": str(card.id), "title": card.title, "ok": card.status == "done", "at": card.finished_at.isoformat() + "Z"}
                         for card in ended], "running": running or 0}


async def last_talk(owner: str, who: lines.Person) -> dict[str, Any] | None:
    """このキャラクターと最後に話した時刻と、その会話での長期の気分。"""
    async with await get_db_session() as db:
        found = (await db.execute(select(ConversationSession.id, ConversationSession.last_activity).where(
            ConversationSession.user_id == owner, ConversationSession.character_name == who.slug,
            ConversationSession.deleted_at.is_(None), ConversationSession.is_group_chat.is_not(True),
            ConversationSession.message_count > 0, chat_surface_condition(),
        ).order_by(ConversationSession.last_activity.desc()).limit(1))).first()
    if found is None or found.last_activity is None:
        return None
    try:
        async with asyncio.timeout(_PATIENCE * 0.6):
            mood = (await service.companion(owner, found.id, who.id))["mood"]
    except Exception:  # 記録していない会話には気分が無い。
        mood = None
    return {"at": found.last_activity.isoformat() + "Z", "mood": mood}


async def moment(config: Any, owner: str, who: lines.Person, place: tuple[float, float] | None) -> dict[str, Any]:
    async def before() -> datetime | None:
        async with await get_db_session() as db:
            return (await lines.settings_of(db, owner, who.id)).last_seen_at

    async def sky() -> dict[str, Any] | None:
        return await weather(config, owner, *place) if place else None

    async def seen_and_work() -> tuple[datetime | None, Any]:
        seen = await before()
        return seen, await _soft("仕事", work(owner, seen))

    weather_now, plans, seen_work, talk = await asyncio.gather(
        _soft("天気", sky()), _soft("予定", schedule(owner)), _soft("前に開いた時刻", seen_and_work()), _soft("会話", last_talk(owner, who)))
    seen, done = seen_work or (None, None)
    return {
        "weather": weather_now,
        "schedule": plans or {"next": None, "left_today": 0},
        "work": done or {"finished": [], "running": 0},
        "away_seconds": None if seen is None else max(0, int((utc_now() - seen) / timedelta(seconds=1))),
        "last_talk": talk,
    }
