"""Where the Task of a request belongs (its Project, and through it its Space).

The code decides everything that is structured; the secretary (an LLM) only proposes among candidate IDs it was
shown, or names a new Project / Space, and the code validates the proposal against the owner's current authority
before it writes anything:

1. An explicit Project is never overridden.
2. A work folder that exactly one Project of the owner is bound to or named after places the Task in that Project.
3. Otherwise the Task is created in the owner's Inbox and the secretary's judgement moves it later.

A later move only concerns a Task made with the request that nobody has touched since (the caller compares its
fingerprint; here: no tag, other assignee, dependency or subtask): a user's edit always wins.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from pathlib import PureWindowsPath
from dataclasses import dataclass
from typing import Any, Mapping

from sqlalchemy import select, text

MAX_CANDIDATE_PROJECTS = 40
MAX_CANDIDATE_SPACES = 30


@dataclass(frozen=True)
class Placement:
    project_id: uuid.UUID
    source: str  # project | repository_name | inbox
    pending: bool


def _uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def normalize_name(value: Any) -> str:
    """A name without width, case, spaces and punctuation, so a spelling variant finds the existing record."""
    text_value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s\-_・/\\.,:;'\"“”‘’()（）\[\]【】「」『』]+", "", text_value)


def fingerprint(task: Any) -> str:
    """What a person edits on a Task; a change of any of it means the Task is no longer only ours to move."""
    parts = [task.title, task.description, task.priority,
             task.start_at.isoformat() if task.start_at else None, task.end_at.isoformat() if task.end_at else None,
             bool(task.all_day), task.estimated_hours, str(task.knowledge_node_id) if task.knowledge_node_id else None]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, default=str).encode()).hexdigest()


async def _usable(session: Any, project_id: Any, owner_id: uuid.UUID) -> bool:
    from src.memory.models import Project
    from src.memory.project_repository import ProjectRepository

    project = await session.get(Project, _uuid(project_id))
    if project is None or project.deleted_at is not None:
        return False
    return (await ProjectRepository.has_permission(session, project.id, owner_id, "write")
            and await ProjectRepository.has_permission(session, project.id, owner_id, "read"))


async def resolve(session: Any, owner_id: uuid.UUID, *, project_id: Any = None, folder: str | None = None) -> Placement:
    """The deterministic placement of a request's Task (structured facts only, no model)."""
    from src.memory.models import Project
    from src.memory.project_repository import ProjectRepository

    if project_id:
        return Placement(_uuid(project_id), "project", False)
    if folder:
        name = PureWindowsPath(str(folder)).name.casefold()
        rows = (await session.execute(select(Project).where(Project.owner_id == owner_id,
                    Project.deleted_at.is_(None), Project.is_completed.is_(False)))).scalars().all()
        bound = [project.id for project in rows if (path := (project.project_metadata or {}).get("repo_path"))
                 and PureWindowsPath(str(path)) == PureWindowsPath(str(folder))]
        matches = bound or [project.id for project in rows if name and project.name.casefold() == name]
        if len(matches) == 1 and await _usable(session, matches[0], owner_id):
            return Placement(matches[0], "repository_name", False)
    _, inbox = await ProjectRepository.ensure_user_inbox_setup(session, owner_id)
    return Placement(inbox.id, "inbox", True)


# ---------------------------------------------------------------------------------------------- candidates

async def candidates(session: Any, owner_id: uuid.UUID, *, repository_id: Any = None) -> dict[str, Any]:
    """The owner's Projects and Spaces the secretary may choose from (IDs the code will check again)."""
    from src.memory.models import Project, Space
    from src.memory.project_repository import ProjectRepository
    from src.services.project_information_docs import is_default_inbox_project
    from src.services.space_access import is_inbox_space

    ids = await ProjectRepository.get_participating_project_ids(session, owner_id)
    projects = []
    if ids:
        rows = (await session.execute(select(Project).where(
            Project.id.in_(ids), Project.deleted_at.is_(None), Project.is_completed.is_(False),
        ).order_by(Project.updated_at.desc(), Project.id).limit(MAX_CANDIDATE_PROJECTS * 3))).scalars().all()
        for project in rows:
            if is_default_inbox_project(project) or not await _usable(session, project.id, owner_id):
                continue
            projects.append(project)
            if len(projects) >= MAX_CANDIDATE_PROJECTS:
                break
    spaces = {space.id: space for space in (await session.execute(select(Space).where(
        Space.owner_id == owner_id).order_by(Space.sort_order, Space.name).limit(MAX_CANDIDATE_SPACES * 2))).scalars()
        if not is_inbox_space(space)}
    names = {project.space_id: None for project in projects if project.space_id}
    for space_id in names:
        if space_id not in spaces:
            space = await session.get(Space, space_id)
            if space is not None and not is_inbox_space(space):
                spaces[space_id] = space
    repository = str(repository_id or "")
    return {
        "projects": [{
            "project_id": str(project.id), "name": project.name,
            "space_id": str(project.space_id) if project.space_id in spaces else None,
            "space_name": spaces[project.space_id].name if project.space_id in spaces else None,
            "aliases": [str(alias) for alias in (project.aliases or [])][:8],
            "description": " ".join(str(project.description or "").split())[:160],
            **({"repository_match": True} if repository and str(
                (project.project_metadata or {}).get("repository_id") or "") == repository else {}),
        } for project in projects],
        "spaces": [{"space_id": str(space.id), "name": space.name} for space in list(spaces.values())[:MAX_CANDIDATE_SPACES]],
    }


# ---------------------------------------------------------------------------------------------- applying

async def _lock_name(session: Any, owner_id: uuid.UUID, kind: str, name: str) -> None:
    """Serialize concurrent creations of the same name of one owner (PostgreSQL advisory lock)."""
    if session.get_bind().dialect.name != "postgresql":
        return
    key = int.from_bytes(hashlib.sha256(f"{owner_id}\0{kind}\0{normalize_name(name)}".encode()).digest()[:8],
                         "big", signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


async def _existing_project(session: Any, owner_id: uuid.UUID, name: str, repository_id: Any) -> uuid.UUID | None:
    """An active Project of the owner with the same (normalized) name or the same bound repository."""
    from src.memory.models import Project

    wanted = normalize_name(name)
    rows = (await session.execute(select(Project).where(
        Project.owner_id == owner_id, Project.deleted_at.is_(None)))).scalars().all()
    for project in rows:
        metadata = project.project_metadata or {}
        if metadata.get("isInboxDefault") is True:
            continue
        names = [project.name, *[str(alias) for alias in (project.aliases or [])]]
        if wanted and wanted in {normalize_name(value) for value in names}:
            return project.id
        if repository_id and str(metadata.get("repository_id") or "") == str(repository_id):
            return project.id
    return None


async def _existing_space(session: Any, owner_id: uuid.UUID, name: str) -> Any:
    from src.memory.models import Space

    wanted = normalize_name(name)
    for space in (await session.execute(select(Space).where(Space.owner_id == owner_id))).scalars():
        if wanted and normalize_name(space.name) == wanted:
            return space
    return None


async def _create_space(session: Any, owner_id: uuid.UUID, name: str) -> Any:
    from src.memory.models import Space
    from src.memory.project_repository import generate_slug

    base = generate_slug(name)
    slug, counter = base, 1
    while await session.scalar(select(Space.id).where(Space.owner_id == owner_id, Space.slug == slug)) is not None:
        counter += 1
        slug = f"{base}-{counter}"
    space = Space(name=name[:200], slug=slug[:100], owner_id=owner_id, sort_order=0)
    session.add(space)
    await session.flush()
    return space


async def _create_project(session: Any, owner_id: uuid.UUID, *, name: str, description: str | None, space_id: Any,
                          repository_id: Any) -> uuid.UUID:
    """The same sequence as the Project API: repository binding check, Project + owner member, canonical info Doc."""
    from src.memory.project_repository import ProjectRepository
    from src.services.project_context import update_project_repository_metadata
    from src.services.project_information_docs import ensure_project_information_doc, is_default_inbox_project

    metadata = (await update_project_repository_metadata(session, owner_id, {}, {"repository_id": str(repository_id)})
                if repository_id else {})
    project = await ProjectRepository.create_project(
        session, owner_id=owner_id, name=name[:200], description=description, space_id=space_id,
        project_metadata=metadata, commit=False)
    if not is_default_inbox_project(project):
        await ensure_project_information_doc(session, project=project, user_id=owner_id)
    await session.flush()
    return project.id


async def _movable(session: Any, owner_id: uuid.UUID, task: Any) -> bool:
    """Whether the Task still stands alone, as it was made: assigned to nobody but the person who asked."""
    from src.memory.models import Task, TaskAssignee, TaskDependency, TaskTag

    if task.deleted_at is not None or task.archived_at is not None or task.parent_task_id is not None:
        return False
    for query in (select(Task.id).where(Task.parent_task_id == task.id, Task.deleted_at.is_(None)),
                  select(TaskAssignee.task_id).where(TaskAssignee.task_id == task.id, TaskAssignee.user_id != owner_id),
                  *(select(model.task_id).where(model.task_id == task.id) for model in (TaskTag, TaskDependency))):
        if await session.scalar(query.limit(1)) is not None:
            return False
    return True


async def apply(session: Any, owner_id: uuid.UUID, task: Any, decision: Any, *,
                allowed_projects: set[str], allowed_spaces: set[str], repository_id: Any = None) -> str:
    """Apply the secretary's placement proposal; returns what happened (never raises for a refused proposal).

    ``allowed_projects`` / ``allowed_spaces`` are the candidate IDs the secretary was shown for this request.
    """
    if not isinstance(decision, Mapping):
        return "skipped"
    if not await _movable(session, owner_id, task):
        return "conflict"
    target: uuid.UUID | None = None
    proposed = str(decision.get("project_id") or "").strip()
    new_project = decision.get("new_project") if isinstance(decision.get("new_project"), Mapping) else None
    if proposed:
        try:
            candidate = _uuid(proposed)
        except ValueError:
            return "invalid"
        if str(candidate) not in allowed_projects or not await _usable(session, candidate, owner_id):
            return "invalid"
        target = candidate
    elif new_project is not None:
        name = " ".join(str(new_project.get("name") or "").split())
        if not name or len(name) > 200:
            return "invalid"
        if repository_id:
            await _lock_name(session, owner_id, "repository", str(repository_id))
        await _lock_name(session, owner_id, "project", name)
        existing = await _existing_project(session, owner_id, name, repository_id)
        if existing is not None:
            if not await _usable(session, existing, owner_id):
                return "invalid"
            target = existing
        else:
            space_id = None
            if str(new_project.get("space_id") or "").strip():
                try:
                    space_id = _uuid(str(new_project["space_id"]).strip())
                except ValueError:
                    return "invalid"
                from src.memory.models import Space
                space = await session.get(Space, space_id)
                if str(space_id) not in allowed_spaces or space is None or space.owner_id != owner_id:
                    return "invalid"
            elif str(new_project.get("new_space_name") or "").strip():
                space_name = " ".join(str(new_project["new_space_name"]).split())
                if not normalize_name(space_name) or len(space_name) > 200:
                    return "invalid"
                await _lock_name(session, owner_id, "space", space_name)
                space = await _existing_space(session, owner_id, space_name) or await _create_space(
                    session, owner_id, space_name)
                space_id = space.id
            else:
                return "invalid"
            description = " ".join(str(new_project.get("description") or "").split())[:500] or None
            target = await _create_project(session, owner_id, name=name, description=description, space_id=space_id,
                                           repository_id=repository_id)
    else:
        return "unchanged"
    if target == task.project_id:
        return "unchanged"
    task.project_id = target
    await session.flush()
    return "moved"
