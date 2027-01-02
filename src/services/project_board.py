"""Parallel projects of a Space: purpose, next work and where they collide.

``load_board`` reads one snapshot for the viewer, ``build_board`` turns it into
the response without a database session. The rules (``draft_purpose``,
``pick_focus``, ``find_conflicts``) are plain functions of that snapshot.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import subprocess
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased, load_only, selectinload

from ..memory.models import (
    KnowledgeNode,
    ProjectKnowledgeRef,
    ProjectMember,
    Space,
    Task,
    TaskAssignee,
    TaskDependency,
    TaskReference,
    User,
)
from ..memory.project_repository import ProjectRepository, user_inbox_project_slug
from .docs_acl import can_read_node
from .project_permissions import normalize_project_member_permissions
from .space_access import is_inbox_space, member_space_ids
from .task_management.effective_state import effective_states
from .work_intelligence import _CLOSED_TASK_STATUSES

logger = logging.getLogger(__name__)

TOKYO = ZoneInfo("Asia/Tokyo")
WINDOW_DAYS = 14
PURPOSE_LIMIT = 120
#: Longer timed entries are periods, not one sitting of work.
MAX_WORK = timedelta(hours=24)
_CANCELLED = ("cancelled", "canceled")
_WAITING = ("blocked", "on_hold")
_NEXT_TURN = "waiting_next_occurrence"
_STATUS = {"open": "オープン", "todo": "オープン", "in_progress": "進行中", "review": "レビュー中",
           "blocked": "保留要因あり", "on_hold": "保留中", _NEXT_TURN: "次回待ち"}
_PRIORITY = {"urgent": 0, "high": 1, "medium": 2, "low": 3, "none": 4}
_CARD_LABELS = {"queued": "待機中", "running": "実行中", "blocked": "本人の返事待ち",
                "done": "完了・未統合", "failed": "失敗・未統合", "cancelled": "取消・未統合"}
#: How long an ended card's unintegrated work is still shown.
_CARD_HOURS = 72
_KINDS = ("work_time", "dependency", "waiting", "file", "due_day", "linked", "repository", "material")


@dataclass(frozen=True)
class BoardProject:
    id: UUID
    name: str
    space_id: UUID | None = None
    aliases: tuple[str, ...] = ()
    inbox: bool = False
    #: People who can work in the project; a lone one answers for unassigned tasks.
    participants: frozenset[UUID] = frozenset()


@dataclass(frozen=True)
class TaskView:
    id: UUID
    project_id: UUID
    title: str
    status: str = "open"
    priority: str = "medium"
    start: datetime | None = None
    end: datetime | None = None
    all_day: bool = False
    parent_id: UUID | None = None
    sort_order: float = 0.0
    updated_at: datetime = datetime.min
    people: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class CardView:
    id: str
    project_id: UUID
    title: str
    status: str
    repo: str
    repo_name: str
    task_id: UUID | None = None
    #: The viewer's own card. Another person's shows its Task and repository only.
    own: bool = True
    live: bool = True
    #: Its own checkout. Without one the card works in the repository itself.
    path: str | None = None
    branch: str | None = None


@dataclass(frozen=True)
class Reference:
    """One use of a shared material: a Task's reference or a project's related Docs."""

    key: str
    project_id: UUID
    task_id: UUID | None = None
    title: str | None = None


@dataclass(frozen=True)
class Member:
    project_id: UUID
    task_id: UUID | None = None
    title: str = ""
    note: str = ""
    card_id: str | None = None

    def view(self) -> dict[str, Any]:
        return {"project_id": str(self.project_id), "task_id": str(self.task_id) if self.task_id else None,
                "title": self.title, "note": self.note, "card_id": self.card_id}


@dataclass(frozen=True)
class Conflict:
    key: str
    fingerprint: str
    kind: str
    level: str
    summary: str
    members: tuple[Member, ...]
    cross_space: bool = False
    day: date | None = None
    files: tuple[str, ...] = ()
    files_pending: bool = False

    def view(self, dismissed: bool) -> dict[str, Any]:
        return {"key": self.key, "fingerprint": self.fingerprint, "kind": self.kind, "level": self.level,
                "cross_space": self.cross_space, "date": self.day.isoformat() if self.day else None,
                "summary": self.summary, "members": [member.view() for member in self.members],
                "files": list(self.files), "files_pending": self.files_pending, "dismissed": dismissed}


@dataclass
class Snapshot:
    viewer: UUID
    now: datetime
    space_id: UUID | None | str
    spaces: list[Space]
    projects: list[dict[str, Any]]
    active: dict[UUID, BoardProject]
    counts: dict[UUID, dict[str, Any]]
    tasks: list[TaskView] = field(default_factory=list)
    people: dict[UUID, str] = field(default_factory=dict)
    cards: list[CardView] = field(default_factory=list)
    task_cards: dict[UUID, str] = field(default_factory=dict)
    references: list[Reference] = field(default_factory=list)
    edges: list[tuple[UUID, UUID]] = field(default_factory=list)
    dismissed: Mapping[str, Any] = field(default_factory=dict)


def closed(status: str) -> bool:
    return status in _CLOSED_TASK_STATUSES


# --- Purpose and next work ---------------------------------------------------

_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_LEADING = re.compile(r"^\s*(?:>\s*)*(?:(?:[-*+・]|\d+[.)])\s+)?(?:\[[ xX]\]\s*)?")
_SENTENCE = re.compile(r"(?<=[。！？!?])|(?<=\.)\s")


def draft_purpose(description: str | None) -> str | None:
    """The first sentence of a description without its Markdown notation."""
    heading = None
    for line in str(description or "").splitlines():
        title = re.match(r"^\s*#{1,6}\s+(.*)$", line)
        text = _LINK.sub(r"\1", title.group(1) if title else _LEADING.sub("", line, count=1))
        text = re.sub(r"[*_`~]{2,}|`", "", text).strip()
        if not text or re.fullmatch(r"[-=*_|:\s]+|https?://\S+", text) or text.startswith("|"):
            continue
        sentence = next(part for part in _SENTENCE.split(text) if part.strip()).strip().rstrip("。")
        if not sentence:
            continue
        if len(sentence) > PURPOSE_LIMIT:
            sentence = sentence[:PURPOSE_LIMIT - 1] + "…"
        if not title:
            return sentence
        heading = heading or sentence
    return heading


def _focus_order(task: TaskView) -> tuple:
    recent = -(task.updated_at - datetime.min).total_seconds()
    far = datetime.max
    if task.status == "in_progress" and task.end:
        return (0, task.end, recent, str(task.id))
    if task.status in ("in_progress", "review"):
        return (1, far, recent, str(task.id))
    if task.status in _WAITING:
        return (3, far, recent, str(task.id))
    if task.status == _NEXT_TURN:
        return (4, task.start or task.end or far, 0, str(task.id))
    return (2, task.end or far, (_PRIORITY.get(task.priority, 2), task.sort_order), str(task.id))


def pick_focus(tasks: Iterable[TaskView], focus_task_id: Any = None,
               hits: Iterable[UUID] = ()) -> list[TaskView]:
    """The next work of one project: the chosen task first, then up to two more."""
    tasks = [task for task in tasks if not closed(task.status)]
    chosen = next((task for task in tasks if str(task.id) == str(focus_task_id)), None)
    parents = {task.parent_id for task in tasks}
    ranked = sorted((task for task in tasks if task.id not in parents and task is not chosen), key=_focus_order)
    if chosen is None and ranked:
        chosen = ranked.pop(0)
    if chosen is None:
        return []
    hits = set(hits)
    return [chosen, *sorted(ranked, key=lambda task: task.id not in hits)[:2]]


async def check_board_metadata(session: Any, project_id: UUID | None, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the board's own keys of ``project_metadata``; ``None`` returns to automatic. A new project has no id yet."""
    result = dict(changes)
    if result.get("purpose") is not None:
        if not isinstance(result["purpose"], str):
            raise ValueError("目的は文字列で指定してください。")
        result["purpose"] = " ".join(result["purpose"].split()) or None
        if len(result["purpose"] or "") > PURPOSE_LIMIT:
            raise ValueError(f"目的は{PURPOSE_LIMIT}字以内で入力してください。")
    if result.get("focus_task_id") is not None:
        try:
            task_id = UUID(str(result["focus_task_id"]))
        except ValueError as exc:
            raise ValueError("直近のタスクの指定が不正です。") from exc
        if project_id is None or not await session.scalar(select(Task.id).where(
                Task.id == task_id, Task.project_id == project_id, Task.deleted_at.is_(None))):
            raise ValueError("直近には同じプロジェクトのタスクを指定してください。")
        result["focus_task_id"] = str(task_id)
    return result


# --- Conflicts ---------------------------------------------------------------

_UNIT = "%％件個時日月年分"


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _name_patterns(project: BoardProject) -> list[re.Pattern[str]]:
    patterns = []
    for name in {_plain(str(value)).strip() for value in (project.name, *project.aliases)}:
        if name.isdigit():
            patterns.append(re.compile(
                rf"(?<![0-9a-z./#:\-]){name}(?![0-9a-z./#:\-]|\s*[{_plain(_UNIT)}])"))
        elif len(name) >= 4:
            patterns.append(re.compile(re.escape(name)))
    return patterns


def named_projects(title: str, candidates: Iterable[tuple[BoardProject, list[re.Pattern[str]]]]) -> set[UUID]:
    """Projects a title names. A name inside another project's longer name does not count."""
    text = _plain(title)
    spans = [(match.start(), match.end(), project.id)
             for project, patterns in candidates for pattern in patterns for match in pattern.finditer(text)]
    return {project for start, end, project in spans
            if not any(other != project and left <= start and end <= right and right - left > end - start
                       for left, right, other in spans)}


def _day(value: date) -> str:
    return f"{value.month}/{value.day}({'月火水木金土日'[value.weekday()]})"


def _part_of_day(hour: int) -> str:
    return ("朝" if 5 <= hour < 9 else "午前" if 9 <= hour < 12
            else "午後" if 12 <= hour < 18 else "夜")


def _clock(start: datetime, end: datetime) -> str:
    following = "翌" if end.date() > start.date() else ""
    return f"{start.hour}:{start:%M}〜{following}{end.hour}:{end:%M}"


def _digest(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(part) for part in parts).encode()).hexdigest()[:24]


def _make(kind: str, level: str, summary: str, members: Iterable[Member], *, identity: Iterable[Any],
          facts: Iterable[Any] = (), **extra: Any) -> Conflict:
    members = tuple(members)
    # File and repository are two readings of one situation and keep one key.
    family = "repository" if kind == "file" else kind
    return Conflict(
        key=_digest(family, *identity), kind=kind, level=level, summary=summary, members=members,
        fingerprint=_digest(kind, extra.get("day"), *sorted(extra.get("files", ())), *facts,
                            *sorted(f"{m.project_id}:{m.task_id}:{m.card_id}" for m in members)),
        **extra)


class _Finder:
    def __init__(self, projects: Mapping[UUID, BoardProject], tasks: Iterable[TaskView],
                 people: Mapping[UUID, str], now: datetime):
        self.projects = projects
        self.tasks = [task for task in tasks if task.project_id in projects and not closed(task.status)]
        self.by_id = {task.id: task for task in self.tasks}
        self.people = people
        self.now = now
        self.today = now.date()
        self.last = self.today + timedelta(days=WINDOW_DAYS - 1)
        self.found: list[Conflict] = []

    def space(self, *ids: UUID) -> tuple[UUID | None, bool]:
        """(the Space they share, whether they are in different ones)."""
        spaces = {self.projects[project].space_id for project in ids}
        return (next(iter(spaces)), False) if len(spaces) == 1 else (None, True)

    def grouped(self, pairs: Iterable[tuple[Any, Any]]) -> list[tuple[Any, bool, list[Any]]]:
        """Merge colliding pairs per Space; pairs across Spaces form their own group."""
        groups: dict[tuple, dict[Any, None]] = defaultdict(dict)
        for one, other in pairs:
            space = self.space(one.project_id, other.project_id)
            groups[space].update({one: None, other: None})
        return [(space, cross, list(items)) for (space, cross), items in groups.items()]

    def responsible(self, task: TaskView) -> tuple[UUID, ...]:
        if task.people:
            return task.people
        alone = self.projects[task.project_id].participants
        return tuple(alone) if len(alone) == 1 else ()

    def idle(self, task: TaskView) -> int:
        return idle_days(task, self.now)

    def state(self, task: TaskView) -> str:
        days = self.idle(task)
        if task.status in _WAITING and days:
            return f"{days}日動きなし"
        return _STATUS.get(task.status, task.status)

    def member(self, task: TaskView, note: str = "") -> Member:
        return Member(task.project_id, task.id, task.title, note)

    def time(self) -> None:
        work: dict[UUID, list[TaskView]] = defaultdict(list)
        due: dict[tuple[UUID, date], list[TaskView]] = defaultdict(list)
        for task in self.tasks:
            for person in self.responsible(task):
                if (not task.all_day and task.start and task.end
                        and timedelta() < task.end - task.start <= MAX_WORK and task.end > self.now):
                    work[person].append(task)
                if task.end and self.today <= task.end.date() <= self.last:
                    due[person, task.end.date()].append(task)

        overlapping: set[tuple[UUID, UUID, UUID]] = set()
        for person, tasks in work.items():
            tasks.sort(key=lambda task: (task.start, str(task.id)))
            days: dict[date, list[tuple[TaskView, TaskView]]] = defaultdict(list)
            for index, one in enumerate(tasks):
                for other in tasks[index + 1:]:
                    if other.start >= one.end:
                        break
                    day = max(other.start, self.now).date()
                    if one.project_id != other.project_id and day <= self.last:
                        days[day].append((one, other))
                        overlapping |= {(person, one.id, other.id), (person, other.id, one.id)}
            for day, pairs in days.items():
                for space, cross, items in self.grouped(pairs):
                    items.sort(key=lambda task: (task.start, str(task.id)))
                    begins = min(max(one.start, other.start) for one, other in pairs
                                 if one in items and other in items)
                    self.found.append(_make(
                        "work_time", "act",
                        f"{_day(day)} {_part_of_day(begins.hour)}、{self.people.get(person, '担当者')}さんの"
                        f"作業が{len(items)}件重なっています",
                        [self.member(task, _clock(task.start, task.end)) for task in items],
                        identity=(person, day, space, cross),
                        facts=[f"{task.start}{task.end}" for task in items], day=day, cross_space=cross))

        for (person, day), tasks in due.items():
            pairs = [(one, other) for index, one in enumerate(tasks) for other in tasks[index + 1:]
                     if one.project_id != other.project_id and (person, one.id, other.id) not in overlapping]
            for space, cross, items in self.grouped(pairs):
                items.sort(key=lambda task: (task.all_day, task.end, str(task.id)))
                where = "ほかのスペースと合わせて" if cross else ""
                self.found.append(_make(
                    "due_day", "warn",
                    f"{_day(day)} に{self.people.get(person, '担当者')}さんの期限が{where}{len(items)}件あります",
                    [self.member(task, "" if task.all_day else f"{task.end.hour}:{task.end:%M}まで")
                     for task in items],
                    identity=(person, day, space, cross), day=day, cross_space=cross))

    def dependencies(self, edges: Iterable[tuple[UUID, UUID]]) -> set[tuple[UUID, UUID]]:
        """Report registered prerequisites; returns the (task, project) pairs they already explain."""
        explained = set()
        for waiting, before in edges:
            task, prerequisite = self.by_id.get(waiting), self.by_id.get(before)
            if task is None or prerequisite is None or task.project_id == prerequisite.project_id:
                continue
            explained |= {(task.id, prerequisite.project_id), (prerequisite.id, task.project_id)}
            end = prerequisite.end.date() if prerequisite.end else None
            _, cross = self.space(task.project_id, prerequisite.project_id)
            self.found.append(_make(
                "dependency", "act",
                f"「{task.title}」は、{self.projects[prerequisite.project_id].name}の"
                f"「{prerequisite.title}」が終わるまで始められません",
                [self.member(task, self.state(task)), self.member(prerequisite, self.state(prerequisite))],
                identity=(task.id, prerequisite.id), facts=(task.status, prerequisite.status),
                day=end, cross_space=cross))
        return explained

    def names(self, explained: set[tuple[UUID, UUID]]) -> None:
        by_space: dict[UUID | None, list] = defaultdict(list)
        for project in self.projects.values():
            if not project.inbox:
                by_space[project.space_id].append((project, _name_patterns(project)))
        groups: dict[tuple[str, UUID, UUID], list[TaskView]] = defaultdict(list)
        for task in self.tasks:
            kind = "waiting" if task.status in _WAITING else "linked"
            for other in named_projects(task.title, by_space[self.projects[task.project_id].space_id]):
                if other != task.project_id and (task.id, other) not in explained:
                    groups[kind, task.project_id, other].append(task)
        for (kind, source, target), tasks in groups.items():
            tasks.sort(key=_focus_order)
            one, other = self.projects[source].name, self.projects[target].name
            more = f"（{len(tasks)}件）" if len(tasks) > 1 else ""
            summary = (f"{one}が、{other}を待っています{more}" if kind == "waiting"
                       else f"{one}の作業が、{other}に関わっています{more}")
            self.found.append(_make(
                kind, "act" if kind == "waiting" else "warn", summary,
                [*(self.member(task, self.state(task)) for task in tasks), Member(target)],
                identity=(source, target), facts=[task.status for task in tasks]))

    def repositories(self, cards: Iterable[CardView], files: Mapping[str, Mapping[str, set[str]] | None]) -> None:
        by_repo: dict[str, list[CardView]] = defaultdict(list)
        for card in cards:
            if card.project_id in self.projects:
                by_repo[card.repo].append(card)
        for repo, rows in by_repo.items():
            changed = files.get(repo)
            if changed is not None:
                # An ended card with nothing outside the default branch is finished.
                rows = [card for card in rows if card.live or changed.get(card.id)]
            pairs = [(one, other) for index, one in enumerate(rows) for other in rows[index + 1:]
                     if one.project_id != other.project_id]
            held = changed or {}
            for space, cross, items in self.grouped(pairs):
                shared = [(one, other, held.get(one.id, set()) & held.get(other.id, set()))
                          for one, other in pairs if one in items and other in items]
                shared = [row for row in shared if row[2]]
                members: dict[tuple, Member] = {}
                clashing = {card.id for one, other, _ in shared for card in (one, other)}
                for card in sorted(items, key=lambda card: (card.id not in clashing, not card.live, card.id)):
                    task = self.by_id.get(card.task_id) if card.task_id else None
                    title = task.title if task else card.title if card.own else ""
                    members.setdefault((card.project_id, card.task_id or card.id), Member(
                        card.project_id, task.id if task else None, title, _card_label(card.status),
                        card.id if card.own else None))
                names = tuple(sorted(set().union(*(
                    names for one, other, names in shared if one.own and other.own)))) if shared else ()
                name = items[0].repo_name
                count = f"{len(members)}つの作業"
                if shared:
                    more = f" ほか{len(names) - 1}件" if len(names) > 1 else " "
                    where = f"{names[0]}{more}" if names else "同じファイル"
                    summary = f"{name} の {where}を{count}が変更しています"
                else:
                    state = "変更ファイルは確認中" if changed is None else "重なるファイルなし"
                    summary = f"{name} を{count}が変更しています（{state}）"
                self.found.append(_make(
                    "file" if shared else "repository", "act" if shared else "warn", summary, members.values(),
                    identity=(repo, space, cross), files=names, files_pending=changed is None,
                    cross_space=cross))

    def materials(self, references: Iterable[Reference]) -> None:
        by_key: dict[tuple[str, UUID | None], list[Reference]] = defaultdict(list)
        for row in references:
            if row.project_id in self.projects and (row.task_id is None or row.task_id in self.by_id):
                by_key[row.key, self.projects[row.project_id].space_id].append(row)
        for (key, space), rows in by_key.items():
            projects = {row.project_id for row in rows}
            if len(projects) < 2:
                continue
            title = next((row.title for row in rows if row.title), None)
            members = {}
            for row in sorted(rows, key=lambda row: (row.task_id is None, str(row.task_id))):
                task = self.by_id.get(row.task_id) if row.task_id else None
                if task:
                    members[row.project_id, task.id] = self.member(task, self.state(task))
                elif not any(project == row.project_id for project, _ in members):
                    members[row.project_id, None] = Member(row.project_id, note="関連資料")
            self.found.append(_make(
                "material", "warn",
                f"{f'「{title}」' if title else '同じ資料'}を{len(projects)}つのプロジェクトが使っています",
                members.values(), identity=(key, space)))


def _card_label(status: str) -> str:
    return _CARD_LABELS.get(status, "実行中")


def idle_days(task: TaskView, now: datetime) -> int:
    """Whole days since the task changed; ``updated_at`` is UTC, ``now`` the Tokyo wall clock."""
    return max(0, (now - timedelta(hours=9) - task.updated_at).days) if task.updated_at != datetime.min else 0


def find_conflicts(
    projects: Mapping[UUID, BoardProject], tasks: Iterable[TaskView], *, now: datetime,
    people: Mapping[UUID, str] | None = None, cards: Iterable[CardView] = (),
    files: Mapping[str, Mapping[str, set[str]] | None] | None = None,
    references: Iterable[Reference] = (), edges: Iterable[tuple[UUID, UUID]] = (),
) -> list[Conflict]:
    """Collisions between two or more projects, in a stable order.

    ``files`` maps a repository to what each card changed; ``None`` or a missing
    repository means it has not been read yet.
    """
    finder = _Finder(projects, tasks, people or {}, now)
    finder.time()
    finder.names(finder.dependencies(edges))
    finder.repositories(cards, files or {})
    finder.materials(references)
    return sorted(finder.found, key=lambda row: (
        row.level != "act", row.day or date.max, _KINDS.index(row.kind), row.key))


# --- Changed files of running work -------------------------------------------

FILES_HOLD_S = 60.0
FILES_WAIT_S = 1.5
FILES_LIMIT_S = 20.0


@dataclass
class _Reading:
    cards: tuple
    task: asyncio.Task | None = None
    at: float = 0.0
    files: dict[str, set[str]] | None = None


_readings: dict[str, _Reading] = {}


async def _read_files(reading: _Reading, repo: str, cards: list[CardView]) -> None:
    from .card_worktree import changed_files

    try:
        reading.files = await asyncio.wait_for(asyncio.to_thread(changed_files, Path(repo), cards), FILES_LIMIT_S)
        reading.at = asyncio.get_running_loop().time()
    except (OSError, ValueError, subprocess.SubprocessError, TimeoutError):
        logger.warning("changed files unavailable for a repository on the project board", exc_info=True)


async def shared_repository_files(cards: Iterable[CardView]) -> dict[str, dict[str, set[str]] | None]:
    """What the cards changed in each repository two projects share; ``None`` while it is being read."""
    by_repo: dict[str, list[CardView]] = defaultdict(list)
    for card in cards:
        by_repo[card.repo].append(card)
    loop = asyncio.get_running_loop()
    wanted: dict[str, _Reading] = {}
    for repo, rows in by_repo.items():
        if len({card.project_id for card in rows}) < 2:
            continue
        signature = tuple(sorted((card.id, card.status) for card in rows))
        reading = _readings.get(repo)
        running = reading and reading.task and not reading.task.done() and reading.task.get_loop() is loop
        if reading is None or reading.cards != signature or not (
                running or (reading.files is not None and 0 <= loop.time() - reading.at < FILES_HOLD_S)):
            known = reading.files if reading and reading.cards == signature else None
            reading = _readings[repo] = _Reading(signature, files=known)
            reading.task = loop.create_task(_read_files(reading, repo, rows))
        wanted[repo] = reading
    pending = [reading.task for reading in wanted.values()
               if reading.files is None and reading.task and not reading.task.done()]
    if pending:
        await asyncio.wait(pending, timeout=FILES_WAIT_S)
    for repo in set(_readings) - set(by_repo):
        task = _readings[repo].task
        if task is None or task.done():
            _readings.pop(repo)
    return {repo: reading.files for repo, reading in wanted.items()}


# --- Reading -----------------------------------------------------------------

async def _readable_spaces(session: Any, viewer: UUID, is_admin: bool) -> list[Space]:
    query = select(Space).order_by(Space.sort_order.asc(), Space.created_at.asc())
    if not is_admin:
        query = query.where(or_(Space.owner_id == viewer, Space.id.in_(await member_space_ids(session, viewer))))
    return [space for space in (await session.execute(query)).scalars()
            if not is_inbox_space(space) or space.owner_id == viewer]


async def _counts(session: Any, ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    root = Task.parent_task_id.is_(None)
    done = Task.status.in_(_CLOSED_TASK_STATUSES - set(_CANCELLED))
    rows = await session.execute(
        select(Task.project_id, func.count().filter(root), func.count().filter(root, done),
               func.max(Task.updated_at))
        .where(Task.project_id.in_(ids), Task.deleted_at.is_(None), Task.archived_at.is_(None))
        .group_by(Task.project_id))
    return {project: {"total": total, "done": finished, "updated_at": updated}
            for project, total, finished, updated in rows}


async def _tasks(session: Any, ids: list[UUID], now: datetime) -> list[TaskView]:
    rows = (await session.execute(
        select(Task).options(
            load_only(Task.id, Task.project_id, Task.title, Task.status, Task.priority, Task.start_at,
                      Task.end_at, Task.all_day, Task.parent_task_id, Task.sort_order, Task.updated_at),
            selectinload(Task.recurrence_rule))
        .where(Task.project_id.in_(ids), Task.deleted_at.is_(None), Task.archived_at.is_(None),
               Task.status.notin_(_CLOSED_TASK_STATUSES))
    )).scalars().all()
    states = await effective_states(session, rows, now=now)
    assigned: dict[UUID, list[UUID]] = defaultdict(list)
    for task_id, user_id in await session.execute(
            select(TaskAssignee.task_id, TaskAssignee.user_id).join(Task, Task.id == TaskAssignee.task_id)
            .where(Task.project_id.in_(ids), Task.deleted_at.is_(None))
            .order_by(TaskAssignee.is_primary.desc(), TaskAssignee.assigned_at)):
        assigned[task_id].append(user_id)
    result = []
    for task in rows:
        state = states[task.id]
        result.append(TaskView(
            id=task.id, project_id=task.project_id, title=task.title, status=state.status,
            priority=str(task.priority or ""), start=state.display_start or task.start_at,
            end=state.display_end or task.end_at,
            all_day=bool(task.all_day if state.display_all_day is None else state.display_all_day),
            parent_id=task.parent_task_id, sort_order=task.sort_order or 0.0,
            updated_at=task.updated_at, people=tuple(assigned[task.id])))
    return result


async def _cards(session: Any, active: Mapping[UUID, BoardProject], viewer: UUID,
                now: datetime) -> tuple[list[CardView], dict[UUID, str]]:
    """Running or recently ended work of the active projects, and the state shown on each task."""
    from ..memory.models import KanbanCard
    from .card_worktree import same_path

    recent = now - timedelta(hours=9 + _CARD_HOURS)
    rows = (await session.execute(
        select(KanbanCard, Task.project_id)
        .outerjoin(Task, (Task.id == KanbanCard.task_id) & Task.deleted_at.is_(None))
        .where(KanbanCard.folded_into.is_(None), KanbanCard.options["chat"].as_boolean().is_not(True),
               or_(KanbanCard.finished_at.is_(None), KanbanCard.finished_at >= recent),
               or_(KanbanCard.project_id.in_(active), Task.project_id.in_(active)))
        .order_by(KanbanCard.updated_at.desc(), KanbanCard.id))).all()
    cards: list[CardView] = []
    shown: dict[UUID, str] = {}
    for card, task_project in rows:
        tree = card.worktree or {}
        live = card.status in ("queued", "running", "blocked")
        # A finished checkout is removed once its work reached the default branch.
        kept = bool(tree) and await asyncio.to_thread(Path(tree["path"]).exists)
        if not live and not kept:
            continue
        task_id = card.task_id if task_project else None
        if task_id and live:
            shown[task_id] = "running"
        elif task_id:
            shown.setdefault(task_id, "unintegrated")
        project_id = task_project if task_project in active else card.project_id
        repo = tree.get("repository") or card.folder
        if project_id not in active or not repo or card.options.get("read_only"):
            continue
        cards.append(CardView(
            id=str(card.id), project_id=project_id, title=" ".join(card.title.split())[:60], status=card.status,
            repo=same_path(repo), repo_name=Path(repo).name, task_id=task_id if task_project == project_id else None,
            own=card.owner_id == viewer, live=live, path=tree.get("path") if kept else None, branch=tree.get("branch")))
    return cards, shown


async def _references(session: Any, ids: list[UUID], viewer: UUID) -> list[Reference]:
    rows = [Reference(f"{kind}:{target}", project, task, name) for project, task, kind, target, name in (
        await session.execute(
            select(Task.project_id, TaskReference.task_id, TaskReference.reference_type,
                   func.coalesce(TaskReference.target_id, TaskReference.target_url), TaskReference.display_name)
            .join(Task, Task.id == TaskReference.task_id)
            .where(Task.project_id.in_(ids), Task.deleted_at.is_(None), Task.archived_at.is_(None),
                   Task.status.notin_(_CLOSED_TASK_STATUSES),
                   # Workspace file paths are relative to their own project and never meet.
                   TaskReference.reference_type.in_(("docs_node", "url")))
        )) if target]
    rows += [Reference(f"docs_node:{node}", project) for project, node in await session.execute(
        select(ProjectKnowledgeRef.project_id, ProjectKnowledgeRef.knowledge_node_id)
        .where(ProjectKnowledgeRef.project_id.in_(ids)))]
    users: dict[str, set[UUID]] = defaultdict(set)
    for row in rows:
        users[row.key].add(row.project_id)
    result = []
    titles: dict[str, str | None] = {}
    for row in rows:
        if len(users[row.key]) < 2:
            continue
        title = row.title
        if row.key.startswith("docs_node:"):
            if row.key not in titles:
                try:
                    node = await session.get(KnowledgeNode, UUID(row.key.partition(":")[2]))
                except ValueError:
                    node = None
                titles[row.key] = (node.title if node is not None
                                   and await can_read_node(session, node, viewer) else None)
            title = titles[row.key]
        result.append(Reference(row.key, row.project_id, row.task_id, title))
    return result


async def load_board(session: Any, *, viewer: UUID, space_id: UUID | None | str = "",
                     include_reference: bool = False, now: datetime | None = None) -> Snapshot | None:
    """Read what the viewer may see. ``space_id`` is a Space, ``None`` for unassigned or ``""`` for all.

    Returns ``None`` when the viewer cannot read the requested Space.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(TOKYO).replace(tzinfo=None)
    user = await session.get(User, viewer)
    spaces = await _readable_spaces(session, viewer, getattr(user, "role", None) == "admin")
    if space_id and space_id not in {space.id for space in spaces}:
        return None
    # The repository decides what is readable; nothing below widens it.
    projects = [row for row in await ProjectRepository.get_user_projects(session, viewer)
                if row["is_participating"] or include_reference]
    ids = [UUID(row["id"]) for row in projects]
    active_ids = [UUID(row["id"]) for row in projects if row["is_participating"] and not row["is_completed"]]
    open_ids = [UUID(row["id"]) for row in projects if not row["is_completed"]]

    participants: dict[UUID, set[UUID]] = defaultdict(set)
    for row in projects:
        participants[UUID(row["id"])].add(UUID(row["owner_id"]))
    for project, member, permissions in await session.execute(
            select(ProjectMember.project_id, ProjectMember.user_id, ProjectMember.permissions)
            .where(ProjectMember.project_id.in_(active_ids))):
        if normalize_project_member_permissions(permissions).get("read") is True:
            participants[project].add(member)

    active = {}
    for row in projects:
        project = UUID(row["id"])
        if project in active_ids:
            active[project] = BoardProject(
                id=project, name=row["name"], space_id=UUID(row["space_id"]) if row.get("space_id") else None,
                aliases=tuple(row.get("aliases") or ()),
                inbox=row.get("slug") == user_inbox_project_slug(UUID(row["owner_id"])),
                participants=frozenset(participants[project]))

    tasks = await _tasks(session, open_ids, now)
    wanted = {person for task in tasks for person in task.people} | {
        person for project in active.values() for person in project.participants if len(project.participants) == 1}
    people = {person: display or username for person, display, username in await session.execute(
        select(User.id, User.display_name, User.username).where(User.id.in_(wanted)))}
    cards, task_cards = await _cards(session, active, viewer, now)
    after, before = aliased(Task), aliased(Task)
    edges = [tuple(row) for row in await session.execute(
        select(TaskDependency.task_id, TaskDependency.depends_on_task_id)
        .join(after, after.id == TaskDependency.task_id)
        .join(before, before.id == TaskDependency.depends_on_task_id)
        .where(after.project_id.in_(active), before.project_id.in_(active),
               after.project_id != before.project_id))]
    settings = (getattr(user, "user_settings", None) or {}).get("project_board")
    dismissed = settings.get("dismissed") if isinstance(settings, dict) else None
    return Snapshot(
        viewer=viewer, now=now, space_id=space_id, spaces=spaces, projects=projects, active=active,
        counts=await _counts(session, ids), tasks=tasks, people=people, cards=cards, task_cards=task_cards,
        references=await _references(session, active_ids, viewer), edges=edges,
        dismissed=dismissed if isinstance(dismissed, dict) else {})


# --- Response ----------------------------------------------------------------

def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _purpose(metadata: Mapping[str, Any], description: str | None) -> dict[str, Any]:
    written = metadata.get("purpose")
    if isinstance(written, str) and written.strip():
        return {"text": written.strip(), "source": "manual"}
    draft = draft_purpose(description)
    return {"text": draft or "", "source": "description" if draft else "none"}


def _schedule(tasks: list[TaskView], today: date) -> list[dict[str, Any]]:
    days: dict[date, list[TaskView]] = defaultdict(list)
    for task in tasks:
        timed = not task.all_day and task.start and task.end and task.end - task.start <= MAX_WORK
        day = task.start if timed else task.end or task.start
        if day and today <= day.date() < today + timedelta(days=WINDOW_DAYS):
            days[day.date()].append(task)
    return [{"date": day.isoformat(), "task_ids": [str(task.id) for task in rows],
             "timed": any(not task.all_day and task.start and task.end for task in rows)}
            for day, rows in sorted(days.items())]


async def build_board(snapshot: Snapshot, *, read_files: Callable = shared_repository_files) -> dict[str, Any]:
    files = await read_files(snapshot.cards)
    conflicts = find_conflicts(
        snapshot.active, snapshot.tasks, now=snapshot.now, people=snapshot.people, cards=snapshot.cards,
        files=files, references=snapshot.references, edges=snapshot.edges)
    hidden = {row.key for row in conflicts if snapshot.dismissed.get(row.key) == row.fingerprint}
    live = [row for row in conflicts if row.key not in hidden]
    spaces_of = {row.key: {snapshot.active[member.project_id].space_id for member in row.members}
                 for row in conflicts}
    hits = {member.task_id for row in live for member in row.members if member.task_id}
    today = snapshot.now.date()
    soon = today + timedelta(days=7)

    by_project: dict[UUID, list[TaskView]] = defaultdict(list)
    for task in snapshot.tasks:
        by_project[task.project_id].append(task)
    every = snapshot.space_id == ""
    projects = []
    for row in snapshot.projects:
        space = UUID(row["space_id"]) if row.get("space_id") else None
        if not every and space != snapshot.space_id:
            continue
        project = UUID(row["id"])
        # A finished recurring series keeps an open row and counts as done.
        ended = [task for task in by_project[project] if closed(task.status)]
        tasks = [task for task in by_project[project] if not closed(task.status)]
        metadata = row.get("metadata") or {}
        chosen = metadata.get("focus_task_id")
        focus = pick_focus(tasks, chosen, hits)
        counts = snapshot.counts.get(project, {"total": 0, "done": 0, "updated_at": None})
        times = [value for value in (row.get("updated_at"), _iso(counts["updated_at"])) if value]
        projects.append({
            "id": row["id"], "space_id": row.get("space_id"),
            "purpose": _purpose(metadata, row.get("description")),
            "focus_source": "manual" if focus and str(focus[0].id) == str(chosen) else "auto",
            "updated_at": max(times) + "Z" if times else None,
            "progress": {
                "done": counts["done"] + sum(1 for task in ended if task.parent_id is None),
                "total": counts["total"],
                "waiting": sum(1 for task in tasks if task.status in _WAITING),
                "due_7d": sum(1 for task in tasks if task.end and today <= task.end.date() < soon),
            },
            "next": [{
                "task_id": str(task.id), "title": task.title, "status": task.status,
                "start_at": _iso(task.start), "end_at": _iso(task.end), "all_day": task.all_day,
                "idle_days": idle_days(task, snapshot.now), "card": snapshot.task_cards.get(task.id),
            } for task in focus],
            "schedule": _schedule(tasks, today),
        })

    def space_row(space_id: UUID | None, name: str, color: str | None) -> dict[str, Any]:
        return {
            "id": str(space_id) if space_id else "none", "name": name, "color": color,
            "project_count": sum(1 for project in snapshot.active.values() if project.space_id == space_id),
            "conflict_count": sum(1 for row in live if not row.cross_space and spaces_of[row.key] == {space_id}),
        }

    spaces = [space_row(space.id, space.name, space.color) for space in snapshot.spaces]
    if any(not row.get("space_id") for row in snapshot.projects):
        spaces.append(space_row(None, "未所属", None))
    return {
        "generated_at": snapshot.now.replace(tzinfo=TOKYO).isoformat(timespec="seconds"),
        "spaces": spaces, "projects": projects,
        "conflicts": [row.view(row.key in hidden) for row in conflicts
                      if every or snapshot.space_id in spaces_of[row.key]],
    }
