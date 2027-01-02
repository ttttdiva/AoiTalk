"""秘書（``ops-task-recorder``）: 仕事のチャットで受けた依頼のタスクを、後から読んで分かる形に保つ。

* 受付: 依頼から作ったタスクの題名と説明文を整え、Inbox に仮置きしたものは合う Project へ移す。
* 完了: 説明文の「現状」と「残り」を結果に合わせる。

書き換えるのは依頼と一緒に作ったタスクだけで、本人が編集した後は触らない。前からあるタスクの説明文は本人の
文なので変えず、進み具合だけを記録する。Docs は「司書」の担当。

"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Mapping, Sequence

from sqlalchemy import select

from src.llm.text_records import bounded_lines, log_dropped, split_columns
from src.memory.models.kanban import KanbanCard
from src.services.operations_purpose_teams import owned_team_agents

from . import task_placement
from .task_records import append_progress, clip

logger = logging.getLogger(__name__)

SECRETARY_SLUG = "ops-task-recorder"
SOURCE = "secretary"
#: The capability the secretary's Task writes need (``tool_ids`` of its revision).
TASK_WRITE = "project_write"
#: On a card whose Task was made with it: the Task's text as it was last written here.
WROTE = "task_text"
DESCRIPTION_SECTIONS = (
    ("purpose", "目的"),
    ("requirements", "現在の要件"),
    ("decisions", "決まったこと"),
    ("open_questions", "未決のこと"),
    ("done_criteria", "完了の条件"),
    ("status", "現状"),
    ("remaining", "残り"),
)


def _uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


async def secretary_agent(session: Any, owner_user_id: Any) -> tuple[Any, Any] | None:
    """The owner's active secretary Agent and its latest revision, if it exists."""
    from src.memory.models import AgentRevision

    try:
        owner_id = _uuid(owner_user_id)
    except (TypeError, ValueError):
        return None
    agent = (await owned_team_agents(session, owner_id, (SECRETARY_SLUG,))).get(SECRETARY_SLUG)
    if agent is None:
        return None
    revision = (await session.execute(
        select(AgentRevision).where(AgentRevision.agent_id == agent.id)
        .order_by(AgentRevision.version.desc()).limit(1)
    )).scalar_one_or_none()
    return (agent, revision) if revision is not None else None


INSTRUCTIONS = """秘書として、依頼を日本語で整理して項目ごとに1行ずつ書きます。追加依頼を優先し、変わらない要件・決定やパス・URL・名前を残します。
題名: 40字以内（受付時）
目的: 依頼の目的
現在の要件: 条件
決まったこと: 決定
未決のこと: 未決事項
完了の条件: 完了を判断する基準
現状: 受付済み、または結果に基づく進み具合
残り: 残った作業
"""
PLACEMENT_RULES = """Inboxからの整理先が明らかなら次のどちらかを添えます。repository_match が合えば優先し、迷えば省きます。
所属: 既存の project_id
新規: 新しい案件名 | 説明 | 既存の space_id | 必要なら新しいスペース名
"""
FIELDS = ("題名", "所属", "新規", *(label for _, label in DESCRIPTION_SECTIONS))


def _within_budget(items: Sequence[Any], budget: int) -> list[Any]:
    result = []
    for item in items:
        cost = len(json.dumps(item, ensure_ascii=False)) + 2
        if cost <= budget:
            result.append(item)
            budget -= cost
    return result


async def prepare(board: Any, card: KanbanCard):
    """A card changed: tidy the Task that was made with it, when it arrives and when it is done."""
    trigger = {"queued": "request", "running": "request", "done": "outcome"}.get(card.status)
    if trigger is None or not card.task_id or WROTE not in card.options:
        return
    from src.memory.models import Task

    async with board.session() as session:
        found, task = await secretary_agent(session, card.owner_id), await session.get(Task, card.task_id)
        if (found is None or TASK_WRITE not in (found[1].tool_ids or []) or task is None
                or task_placement.fingerprint(task) != card.options[WROTE]):
            return
        replies = await board.replies(session, card)
        context: dict[str, Any] = {
            "trigger": trigger,
            "task": {"title": task.title, "status": task.status, "description": bounded_lines((task.description or "").splitlines(), 6000)},
            "request": bounded_lines((card.body or "").splitlines(), 6000),
            "additional_requests": _within_budget(replies[::-1], 12_000)[::-1],
        }
        shown: dict[str, Any] = {}
        if trigger == "outcome":
            context["result"] = bounded_lines((card.summary or "").splitlines(), 5000)
        elif card.options.get("place_later"):
            context["placement"] = places = await task_placement.candidates(session, card.owner_id)
            places["projects"] = _within_budget(places["projects"], 16_000)
            places["spaces"] = _within_budget(places["spaces"], 5_000)
            shown = {"projects": [item["project_id"] for item in places["projects"]],
                     "spaces": [item["space_id"] for item in places["spaces"]]}
        return context, {"trigger": trigger, "card_id": str(card.id), "agent_id": str(found[0].id), **shown}


async def apply(session: Any, card: KanbanCard, info: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    found = await secretary_agent(session, card.owner_id)
    if not found or str(found[0].id) != info["agent_id"] or TASK_WRITE not in (found[1].tool_ids or []):
        return ""
    from src.memory.models import Project, Task
    from src.memory.project_repository import ProjectRepository
    from src.services.task_management import TaskManagementService

    source = await session.scalar(select(KanbanCard).where(
        KanbanCard.id == _uuid(info["card_id"]), KanbanCard.owner_id == card.owner_id).with_for_update())
    task = await session.scalar(select(Task).where(
        Task.id == source.task_id, Task.deleted_at.is_(None), Task.archived_at.is_(None)).with_for_update()) if source else None
    if (task is None or task_placement.fingerprint(task) != source.options.get(WROTE)
            or not await ProjectRepository.has_permission(session, task.project_id, card.owner_id, "write")):
        return "タスクはその後変わったので、そのままにしました。"
    if info["trigger"] == "request" and source.status in ("done", "failed", "cancelled"):
        return "作業が先に終わったので、受付の整理はしませんでした。"
    notes = []
    if isinstance(data.get("placement"), Mapping) and "projects" in info:
        # A refused proposal leaves the Task in the Inbox for the person to sort.
        try:
            async with session.begin_nested():
                placed = await task_placement.apply(session, card.owner_id, task, data["placement"],
                                                    allowed_projects=set(info["projects"]), allowed_spaces=set(info["spaces"]))
        except Exception:
            logger.warning("The Task of card %s could not be placed", info["card_id"], exc_info=True)
            placed = "failed"
            await session.refresh(source)
            await session.refresh(task)
        if placed == "moved":
            project = await session.get(Project, task.project_id)
            source.project_id = task.project_id
            notes.append(f"Project「{project.name}」に整理しました。")
    updates: dict[str, Any] = {}
    if isinstance(data.get("description"), Mapping) and data["description"]:
        updates["description"] = render_description(data["description"], previous=task.description)
    if info["trigger"] == "request" and (title := clip(data.get("title"), 255)):
        updates["title"] = title
    if updates:
        await TaskManagementService().update_task(session, user_id=card.owner_id, task_id=task.id, updates=updates, commit=False)
        await session.flush()
        notes.append("依頼を説明文に整えました。" if info["trigger"] == "request" else "結果を説明文に反映しました。")
    await session.refresh(task)
    source.options = {**source.options, WROTE: task_placement.fingerprint(task), "place_later": False}
    if notes:
        await append_progress(session, task.id, kind=SOURCE, message="秘書: " + "".join(notes), detail={"card_id": str(source.id)})
    return "".join(notes)


def from_records(records: Sequence[tuple[str, str]], info: Mapping[str, Any]) -> dict[str, Any]:
    result = {}
    sections = {label: key for key, label in DESCRIPTION_SECTIONS}
    description: dict[str, list[str]] = {}
    dropped = 0
    for key, value in records:
        if key in sections:
            description.setdefault(sections[key], []).append(value)
        elif key == "題名" and info["trigger"] == "request":
            result["title"] = value
        elif key == "所属" and value in info.get("projects", ()):
            result["placement"] = {"project_id": value}
        elif key == "新規" and "projects" in info:
            name, detail, space, new_space = split_columns(value, 4)
            if not name or (space and space not in info["spaces"]):
                dropped += 1
                continue
            result["placement"] = {"new_project": {"name": name, "description": detail,
                                                   "space_id": space, "new_space_name": new_space}}
        elif key in FIELDS:
            dropped += 1
    if description:
        result["description"] = description
    log_dropped(SOURCE, dropped)
    return result


def _lines(value: Any) -> list[str]:
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, Sequence):
        return [" ".join(str(item).split()) for item in value if str(item or "").strip()]
    return []


def render_description(description: Mapping[str, Any] | None, *, previous: str | None = None) -> str:
    """The Task description in the fixed form (目的・現在の要件・決まったこと・未決のこと・完了の条件・現状・残り)."""
    description = description if isinstance(description, Mapping) else {}
    # A partial reply can update one section without clearing the previous ones.
    old = {}
    for block in (previous or "").split("\n\n"):
        heading, _, body = block.partition("\n")
        if heading.startswith("## "):
            old[heading[3:]] = body
    blocks = []
    for key, label in DESCRIPTION_SECTIONS:
        if key not in description and label in old:
            blocks.append(f"## {label}\n{old[label]}")
            continue
        lines = _lines(description.get(key))
        if key in {"purpose", "status"}:
            body = "\n".join(lines) or "（なし）"
        else:
            body = "\n".join(f"- {line}" for line in lines) or "- （なし）"
        blocks.append(f"## {label}\n{body}")
    return "\n\n".join(blocks)
