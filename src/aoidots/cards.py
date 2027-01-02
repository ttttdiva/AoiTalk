"""Live Task, Docs and work rule references in the AoiDots conversation."""
from __future__ import annotations

import re
import uuid
from typing import Any, Iterable

MAX_CARDS = 30
_TYPES = frozenset({"task", "doc", "work_rule"})
_DOC_LINK = re.compile(r"/docs/([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def card(kind: str, ident: Any, title: str = "") -> dict | None:
    identity = _uuid(ident)
    if kind not in _TYPES or identity is None:
        return None
    result = {"type": kind, "id": str(identity)}
    if title := " ".join(str(title or "").split())[:200]:
        result["title"] = title
    return result


def merge(*groups: Iterable[dict | None] | None) -> list[dict]:
    """Keep the first occurrence of every (type, id), in order."""
    seen: dict[tuple[str, str], dict] = {}
    for group in groups:
        for item in group or ():
            if not isinstance(item, dict):
                continue
            value = card(str(item.get("type")), item.get("id"), str(item.get("title") or ""))
            if value is None:
                continue
            key = (value["type"], value["id"])
            if key not in seen:
                seen[key] = value
            elif not seen[key].get("title") and value.get("title"):
                seen[key]["title"] = value["title"]
    return list(seen.values())[:MAX_CARDS]


def linked_docs(text: str) -> list[dict]:
    """Docs a text links to. The titles are read from Docs when the message is shown."""
    return merge([card("doc", ident) for ident in _DOC_LINK.findall(str(text or ""))])


async def enrich(session: Any, owner_user_id: str, messages: list[dict]) -> list[dict]:
    """Add the current title and state to the references of every message."""
    from sqlalchemy import select

    from src.memory.models.knowledge import KnowledgeNode
    from src.memory.models.tasks import Task

    drafts = [merge(message.get("cards")) for message in messages]

    def wanted(kind: str) -> set:
        return {_uuid(ref["id"]) for refs in drafts for ref in refs if ref["type"] == kind}

    tasks: dict[str, Any] = {}
    if task_ids := wanted("task"):
        rows = (await session.execute(select(Task.id, Task.title, Task.status, Task.project_id)
                                      .where(Task.id.in_(task_ids)))).all()
        tasks = {str(row.id): row for row in rows}
    nodes: dict[str, str] = {}
    if node_ids := wanted("doc"):
        rows = (await session.execute(select(KnowledgeNode.id, KnowledgeNode.title).where(
            KnowledgeNode.id.in_(node_ids), KnowledgeNode.archived_at.is_(None)))).all()
        nodes = {str(row.id): row.title for row in rows}
    work_rules: dict[str, dict[str, Any]] = {}
    if work_rule_ids := wanted("work_rule"):
        from src.services.work_rule_service import enrich_work_rule_proposals

        for proposal in await enrich_work_rule_proposals(
                session, str(owner_user_id), [{"proposal_id": str(ident)} for ident in work_rule_ids]):
            if proposal.get("proposal_id") and "rule_text" in proposal:
                work_rules[str(proposal["proposal_id"])] = proposal

    result: list[dict] = []
    for message, refs in zip(messages, drafts, strict=True):
        shown = []
        for ref in refs:
            item = {"type": ref["type"], "id": ref["id"], "title": ref.get("title") or ""}
            if ref["type"] == "task":
                if (row := tasks.get(ref["id"])) is not None:
                    item.update(title=row.title or item["title"], status=row.status,
                                project_id=str(row.project_id) if row.project_id else None)
                elif not item["title"]:
                    continue
            elif ref["type"] == "work_rule":
                if (proposal := work_rules.get(ref["id"])) is None:
                    continue
                item.update(title=proposal.get("rule_text") or item["title"] or "仕事のルール提案",
                            status=proposal.get("status"), project_id=proposal.get("project_id"), work_rule=proposal)
            else:
                item["title"] = nodes.get(ref["id"]) or item["title"]
                if not item["title"]:
                    continue
            shown.append(item)
        result.append({**{key: value for key, value in message.items() if key != "cards"}, **({"cards": shown} if shown else {})})
    return result
