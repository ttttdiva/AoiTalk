"""Record domain writes in their own transactions, including writes in a service's private session."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
from uuid import UUID

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from src.memory.models import CardSkill, ContextMemory, DayEffect, KnowledgeNode, Project, Task

_current = ContextVar("day_write", default=None)
_FIELDS = {
    Task: ("task", "タスク", ("title", "description", "project_id")),
    Project: ("project", "案件", ("name", "description", "is_completed")),
    KnowledgeNode: ("doc", "Docs", ("title", "description", "body_text", "body_json", "archived_at", "parent_id")),
    ContextMemory: ("memory", "記憶", ("title", "content", "status", "version", "structured_data", "memory_type",
                                    "confidence", "importance", "trust_level", "evidence_refs", "evidence_span",
                                    "source_type", "dedupe_key", "is_pinned")),
    CardSkill: ("skill", "手順", ("name", "occasion", "steps", "enabled", "off_reason", "model", "source_card_id")),
}
_MODELS = {kind: model for model, (kind, _, _) in _FIELDS.items()}
_MODELS["rule"] = ContextMemory


def snapshot(row):
    fields = _FIELDS[type(row)][2]
    return json.dumps({key: getattr(row, key) for key in (*fields, "updated_at")}, ensure_ascii=False, default=str)


@contextmanager
def recording(entry_id, owner):
    token = _current.set((entry_id, owner))
    try:
        yield
    finally:
        _current.reset(token)


@event.listens_for(Session, "before_flush")
def _before(db, context, instances):
    if not _current.get():
        return
    pending = []
    for row in (*db.new, *db.dirty):
        if type(row) not in _FIELDS:
            continue
        old = None
        if row not in db.new:
            mapper = inspect(row).mapper
            columns = [prop.columns[0].label(prop.key) for prop in mapper.column_attrs]
            values = db.execute(select(*columns).where(type(row).id == row.id)).mappings().one()
            old = snapshot(type(row)(**values))
        pending.append((row, old))
    context.day_changes = pending


@event.listens_for(Session, "after_flush_postexec")
def _after(db, context):
    for row, old in getattr(context, "day_changes", ()):
        ident, owner = _current.get()
        if isinstance(row, (CardSkill, Project)) and row.owner_id != owner:
            continue
        if isinstance(row, ContextMemory) and row.user_id and row.user_id != str(owner):
            continue
        if isinstance(row, KnowledgeNode) and (row.system_key or row.day_date):
            continue
        new = snapshot(row)
        if old:
            data, previous = json.loads(new), json.loads(old)
            if all(data[key] == previous[key] for key in _FIELDS[type(row)][2] if key != "version"):
                continue
        kind, noun, fields = _FIELDS[type(row)]
        if isinstance(row, ContextMemory) and row.source_type in ("work_rule", "work_rule_proposal"):
            kind, noun = "rule", "仕事のルール"
        label = f"{noun}「{getattr(row, fields[0]) or noun}」"[:255]
        effect = db.scalar(select(DayEffect).where(DayEffect.entry_id == ident, DayEffect.target == kind,
                                                  DayEffect.target_id == str(row.id)))
        if effect is None:
            effect = DayEffect(entry_id=ident, target=kind, target_id=str(row.id), label=label, before=old)
            db.add(effect)
        elif old is not None and json.loads(effect.after) != json.loads(old):
            # Someone edited the same record between two writes in this entry.
            effect.undo_state = "changed_since"
        effect.after = new


def undo_order(effects):
    # Children must disappear before a newly-created parent can be archived.
    parents = {effect.target_id: json.loads(effect.after).get("parent_id") for effect in effects
               if effect.target == "doc" and not effect.before and effect.after}

    def depth(effect):
        key, seen = effect.target_id, set()
        while key in parents and key not in seen:
            seen.add(key)
            key = parents[key]
        return len(seen)

    return sorted(effects, key=depth, reverse=True)


async def restore_rules(db, owner, effects):
    from src.services.work_rule_service import undo_proposal, WorkRuleError

    rules = {e.target_id: e for e in effects if e.target == "rule" and not e.undo_state}
    for effect in rules.values():
        data = json.loads(effect.after)["structured_data"].get("work_rule_proposal")
        if not data or not data.get("can_undo"):
            continue
        ids = {effect.target_id, data.get("created_memory_id"), data.get("previous_memory_id")} - {None, ""}
        group = [rules[key] for key in sorted(ids) if key in rules]
        result = "changed_since"
        if len(ids) == len(group):
            try:
                async with db.begin_nested():
                    for change in group:
                        row = await db.get(ContextMemory, UUID(change.target_id), with_for_update=True)
                        if not row or row.user_id != str(owner) or json.loads(snapshot(row)) != json.loads(change.after):
                            break
                    else:
                        await undo_proposal(db, str(owner), effect.target_id)
                        result = "undone"
            except WorkRuleError:
                pass
        for member in group:
            member.undo_state = result


async def _memory(server, db, owner, row, old):
    from src.services.chats.day import session
    from src.services.scoped_memory_service import ScopedMemoryService

    service = ScopedMemoryService(session_factory=lambda: session(server), config=server.config)
    args = dict(actor_id=str(owner), expected_version=row.version)
    if old and old["status"] == "candidate" and row.status != "candidate":
        from src.services.memory_maintenance_service import restore_candidate
        return await restore_candidate(service, db, owner, row.id, row.version, old)
    if old is None:
        await service.forget_memory(str(row.id), **args)
    elif old["status"] == "active" and row.status == "forgotten":
        await service.restore_forgotten_memory(str(row.id), **args)
    elif old["status"] == row.status and old["source_type"] == row.source_type and old["dedupe_key"] == row.dedupe_key:
        fields = {k: v for k, v in old.items() if k not in ("version", "updated_at", "status") and getattr(row, k) != v}
        if fields:
            await service.update_memory(str(row.id), changes=fields, **args)
    else:
        return False
    return True


async def _restore(server, db, owner, effect):
    from src.memory.project_repository import ProjectRepository
    from src.services import aoidots_skills
    from src.services.docs_graph_service import DocsGraphService
    from src.services.task_management import TaskManagementService

    model = _MODELS[effect.target]
    ident = UUID(effect.target_id)
    old = json.loads(effect.before) if effect.before else None
    if model is CardSkill:
        row = await aoidots_skills._own(db, owner, ident)
    else:
        if model is KnowledgeNode:
            project = await db.scalar(select(KnowledgeNode.project_id).where(KnowledgeNode.id == ident))
            if project:
                await db.get(Project, project, with_for_update=True)
        row = await db.get(model, ident, with_for_update=model not in (ContextMemory, Task))
    if row is None or json.loads(snapshot(row)) != json.loads(effect.after):
        return False
    if effect.target == "rule":
        return False
    if model is ContextMemory:
        return await _memory(server, db, owner, row, old)
    if old:
        old.pop("updated_at")
    if model is CardSkill:
        await aoidots_skills.restore(db, row, old)
    elif model is Task:
        if not old or row.archived_at or row.deleted_at:
            return False
        project = UUID(old.pop("project_id"))
        if not await ProjectRepository.has_permission(db, project, owner, "write"):
            return False
        await TaskManagementService().update_task(db, user_id=owner, task_id=ident, updates=old,
                                                  expected_updated_at=row.updated_at, commit=False)
        if row.project_id != project:
            from src.jobs import task_placement
            from src.memory.models import KanbanCard
            previous_project = row.project_id
            await task_placement.apply(db, owner, row, {"project_id": str(project)},
                                       allowed_projects={str(project)}, allowed_spaces=set())
            if row.project_id != project:
                raise ValueError("移動先が変更されました")
            for card in await db.scalars(select(KanbanCard).where(
                    KanbanCard.owner_id == owner, KanbanCard.task_id == ident,
                    KanbanCard.project_id == previous_project, KanbanCard.folded_into.is_(None)).with_for_update()):
                if "task_text" in card.options:
                    card.project_id = project
    elif model is Project:
        if not old or row.owner_id != owner or row.deleted_at:
            return False
        await ProjectRepository.update_project(db, ident, commit=False, **old)
    elif model is KnowledgeNode:
        docs = DocsGraphService(db)
        if row.archived_at:
            if old and not old["archived_at"]:
                await docs.restore_subtree(root=row, user_id=owner)
                return True
            return False
        if old is None:
            if await db.scalar(select(KnowledgeNode.id).where(KnowledgeNode.parent_id == ident,
                                                               KnowledgeNode.archived_at.is_(None)).limit(1)):
                return False
            await docs.archive_node(node=row, user_id=owner)
        else:
            old.pop("parent_id")
            old.pop("archived_at")
            await docs.update_node(node=row, user_id=owner, change_summary="日記から元に戻しました", **old)
    return True


async def restore(server, db, owner, effect):
    from src.services.scoped_memory_service import (
        ScopedMemoryConflict, ScopedMemoryNotFound, ScopedMemoryPermissionDenied, ScopedMemoryValidationError,
    )

    try:
        async with db.begin_nested():
            return await _restore(server, db, owner, effect)
    except (LookupError, ValueError, PermissionError, ScopedMemoryConflict, ScopedMemoryNotFound, ScopedMemoryPermissionDenied, ScopedMemoryValidationError):
        return False
    except HTTPException as exc:
        if exc.status_code not in (403, 404, 409):
            raise
        return False
