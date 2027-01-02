"""Work intake, route selection and delivery of outcomes to the requesting services."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
import hashlib
import inspect
import logging
import ntpath
from pathlib import Path
import re
from typing import Any
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from src.jobs.types import RouteEntry
from src.memory.models import KanbanCard
from . import aoidots_choice, aoidots_local, aoidots_pc_tools, aoidots_skills, aoidots_update, aoidots_upkeep
from .kanban_attempts import launch_id

logger = logging.getLogger(__name__)

LIMIT_KEY = "aoidots.kanban.max_concurrent"
#: While it is on, no card starts or goes on. A turn under way ends. The conversations go on.
PAUSED_KEY = "aoidots.kanban.paused"
DEFAULT_LIMIT, MAX_LIMIT = 3, 10
OPEN = ("queued", "running", "blocked")
#: options: what of the request is left on a card that stopped before its end.
LEFT = "left"
ENDED = ("done", "failed", "cancelled")
_TASK_STATUS = {"queued": "in_progress", "running": "in_progress", "blocked": "blocked", "failed": "blocked",
                "cancelled": "open", "done": "closed"}
_TASK_NOTE = {"queued": "仕事のチャットを作りました。", "running": "AoiDotsが作業を始めました。",
              "blocked": "AoiDotsの作業が止まり、返事を待っています。", "failed": "AoiDotsの作業が失敗しました。",
              "done": "AoiDotsの作業が終わりました。", "cancelled": "AoiDotsの作業を取り消しました。"}

Handler = Callable[[KanbanCard], Awaitable[None]]
#: An app's own procedure for its cards: it returns the values to save, ``status`` among them.
Runner = Callable[["Kanban", KanbanCard], Awaitable[dict[str, Any]]]
#: A turn of a conversation is not shown as work.
CHAT = "chat"
#: options: the subtasks that are in the request of a card, in the order of their numbers.
SUBTASKS = "subtasks"
_FINISHED = re.compile(r"(?m)^[-*#>・ ]*完了したサブタスク[* ]*[:：][*  ]*(すべて|全て|全部|[\d  ,、，・〜~-]+)")


def work(owner: Any) -> list[Any]:
    """The owner's cards that are shown as work."""
    return [KanbanCard.owner_id == uuid.UUID(str(owner)), KanbanCard.chat_id.is_not(None),
            KanbanCard.folded_into.is_(None), KanbanCard.options[CHAT].as_boolean().is_not(True)]


def limit(config: Any) -> int:
    """How many members run at the same time."""
    getter = getattr(config, "get", None)
    value = getter(LIMIT_KEY, DEFAULT_LIMIT) if callable(getter) else DEFAULT_LIMIT
    return min(MAX_LIMIT, max(1, value)) if type(value) is int else DEFAULT_LIMIT


def paused(config: Any) -> bool:
    getter = getattr(config, "get", None)
    return callable(getter) and getter(PAUSED_KEY, False) is True


def view(card: KanbanCard) -> dict[str, Any]:
    from .chats.shape import ident, stamp

    error, back = card.error, _back((card.options.get("choice") or {}).get("back_at"))
    if card.status == "queued" and back and back <= datetime.utcnow():
        error = "ほかの担当が終わるのを待っています。"  # The allowance is back. The text was written before that.
    return {"id": str(card.id), "chat_id": ident(card.chat_id), "title": card.title, "body": card.body,
            "status": card.status, "source": card.source,
            "assignee": card.assignee, "task_id": ident(card.task_id),
            "project_id": ident(card.project_id),
            "conversation_id": ident(card.conversation_id),
            "folder": (card.worktree or {}).get("folder") or card.folder, "branch": (card.worktree or {}).get("branch"),
            "model": (card.route or {}).get("model"), "wanted_model": card.options.get("model"),
            "worker": card.assignee or (card.route or {}).get("executor"), "local": aoidots_local.marked(card), **aoidots_choice.shown(card),
            "supplement": card.options.get("supplement"),
            "lent_tools": [aoidots_pc_tools.label(name) for name in card.options.get("tools") or ()],
            "related_tasks": [{key: task[key] for key in ("id", "title")} for task in card.options.get("related") or ()],
            "skills": card.options.get(aoidots_skills.GIVEN) or [],
            "priority": card.priority, "attempts": card.attempts,
            "summary": card.summary, "error": error,
            # How to go on in the session of its worker is of no use outside, and can be larger than all the rest.
            "result": {key: value for key, value in card.result.items() if key != "resume"} if card.result else card.result,
            "created_at": stamp(card.created_at), "started_at": stamp(card.started_at), "finished_at": stamp(card.finished_at)}


def _entry(route: dict[str, Any]) -> RouteEntry:
    return RouteEntry(route["executor"], route["provider"], route["model"], route.get("effort"),
                      pool=route.get("pool"), connection_ref=route.get("connection_ref"), options=route.get("options") or {})


_SAID = {"routing-profile": "gemini-free", aoidots_local.PROVIDER: aoidots_local.MARK}


def wants(name: str | None, provider: str | None, model: str | None) -> bool:
    """A card can name a model, everything of one provider, or one provider's model."""
    provider, model = str(provider or "").casefold(), str(model or "").casefold()
    provider = _SAID.get(provider, provider)
    return not name or name.strip().casefold() in {model, provider, f"{provider}/{model}"}


def model_choices(config: Any) -> list[dict[str, Any]]:
    """Include switched-off routes so a picker can still identify a saved choice."""
    from src.jobs.harness_routes import executor_id_for_provider
    from src.jobs.model_ledger import ledger, route_disabled_by

    from .aoidots_relay import runnable

    found: dict[str, dict[str, Any]] = {}
    for row in ledger(config):
        provider = str(row.route.get("provider") or "")
        entry = runnable(RouteEntry(executor_id_for_provider(provider), provider, row.route.get("model"),
                                    pool=row.route.get("pool_id") or row.route.get("pool"),
                                    options={"billing": row.route.get("billing")}))
        if entry is not None and not row.effort_unavailable:
            ident = f"{_SAID.get(provider, provider)}/{entry.model}"
            billing = "free" if row.cost_tier.startswith(("free", "promo")) else row.route.get("billing") or ""
            found.setdefault(ident, {"id": ident, "label": row.label, "billing": billing,
                                     "disabled_by": route_disabled_by(config, entry.executor, provider, entry.model)})
    return list(found.values())


def models(config: Any) -> list[dict[str, Any]]:
    """The models a card can name. Remaining allowance is checked when the card starts."""
    return [row for row in model_choices(config) if not row["disabled_by"]]


def _back(at: str | None) -> datetime | None:
    return datetime.fromisoformat(at).replace(tzinfo=None) if at else None


class Kanban:
    """The board of this installation. ``tick`` runs on the server's loop."""

    def __init__(self, db: Any, config: Callable[[], Any], *, host: Callable[[Any, str], Any] | None = None,
                 routes: Callable[..., Any] | None = None, assignees: Any = None, rate: Callable[..., Any] | None = None,
                 interval: float = 3.0, server: Any = None):
        self.db, self._config, self.interval = db, config, interval
        self._host, self._routes, self._assignees, self._rate = host, routes, assignees, rate
        #: What a source does with the outcome of its cards.
        self.handlers: dict[str, Handler] = {}
        self.runners: dict[str, Runner] = {}
        #: Who keeps records of the owner's work: told of every shown card, whatever its source.
        self.followers: list[Runner] = []
        self._tick = asyncio.Lock()
        self._wake = asyncio.Event()
        from .chats.engine import Engine
        self.engine = Engine(server, self)
        self._telling: dict[uuid.UUID, asyncio.Task] = {}
        self._later: dict[uuid.UUID, datetime] = {}
        self._due_next = datetime.min.replace(tzinfo=UTC)
        self._loop_task: asyncio.Task | None = None
        self._upkeep: list[asyncio.Task] = []
        self._tidied = False
        self.closing = False
        self._workers = {}
        self._endpoint = None
        self.update = aoidots_update.Update(self)

    @property
    def config(self) -> Any:
        return self._config()

    @property
    def executors(self) -> Any:
        """The ways to reach a model on this PC."""
        return self._assignees.registry if self._assignees is not None else None

    @asynccontextmanager
    async def session(self):
        session = self.db.get_session()
        if inspect.isawaitable(session):
            session = await session
        try:
            session.info["chat_config"] = self.config
            yield session
        finally:
            await session.close()

    def host(self, owner: Any) -> Any:
        if self._host is not None:
            return self._host(self.config, str(owner))
        from .terrarium import Host

        key = uuid.UUID(str(owner))
        if key not in self._workers:
            self._workers[key] = Host(self.config, key, endpoint=self._endpoint)
            self._endpoint = self._workers[key].endpoint
        host = self._workers[key]
        host.endpoint.settings = self.config
        return host

    # -- putting work on the board --------------------------------------------------

    async def add(self, owner: Any, title: str, body: str, *, key: str, source: str, session: Any = None,
                  start: bool = True, open_chat: bool = True, **fields: Any) -> KanbanCard:
        """One request, one card. ``session`` adds it to the caller's transaction, who then calls ``wake``."""
        if not title.strip():
            raise ValueError("title is required")
        owner, fields = uuid.UUID(str(owner)), await self._assigned(fields)
        key = key if len(key) <= 255 else hashlib.sha256(key.encode()).hexdigest()
        for name in ("task_id", "project_id", "conversation_id"):
            if fields.get(name) is not None:
                fields[name] = uuid.UUID(str(fields[name]))

        async def insert(db: Any) -> KanbanCard:
            known = select(KanbanCard).where(KanbanCard.owner_id == owner, KanbanCard.key == key)
            if (card := await db.scalar(known)) is not None:
                return card
            card = KanbanCard(id=uuid.uuid4(), owner_id=owner, key=key, source=source, title=title.strip()[:255],
                              body=body, status="queued" if start else "blocked", **fields)
            try:
                async with db.begin_nested():
                    db.add(card)
                    if open_chat:
                        await self.engine.open(db, card, start=start)
            except IntegrityError:
                if (card := await db.scalar(known)) is None:
                    raise
            return card

        if session is not None:
            return await insert(session)
        async with self.session() as db:
            card = await insert(db)
            await db.commit()
            await db.refresh(card)
        self.wake()
        return card

    async def _assigned(self, fields: dict[str, Any]) -> dict[str, Any]:
        """The fields of a new card with who may do it: anyone, the one it names, or a local model."""
        options, assignee = dict(fields.get("options") or {}), fields.get("assignee")
        local = options.get(aoidots_local.MARK) or assignee == aoidots_local.EXECUTOR
        if assignee:
            from .aoidots_external import ASSIGNEES, UNRESTRICTED
            if (options.get("read_only") and assignee in UNRESTRICTED and not local
                    and await aoidots_choice.needs_read_guard(fields.get("folder"))):
                raise ValueError("その担当は読み取り専用で作業できません。ほかの担当を選んでください")
            if assignee not in ASSIGNEES:
                raise ValueError(f"assignee must be one of: {', '.join(sorted(ASSIGNEES))}")
        elif name := options.get("model"):
            choices = [item["id"] for item in models(self.config)]
            known = [ident for ident in choices if wants(name, *ident.split("/", 1))]
            if local and not any(ident.startswith(aoidots_local.MARK + "/") for ident in known):
                del options["model"]
            elif not known:
                raise ValueError("そのモデルは仕事のチャットで使えません。選べるモデル: " + ", ".join(choices))
            else:
                local = local or all(ident.startswith(aoidots_local.MARK + "/") for ident in known)
        if local:
            if not aoidots_local.enabled(self.config) and not options.get(aoidots_local.WHEN_ON):
                raise ValueError(aoidots_local.OFF)
            assignee, options[aoidots_local.MARK] = None, True
        return {**fields, "assignee": assignee, "options": options}

    async def add_task(self, owner: Any, task_id: Any, *, source: str = "task", note: str = "", folder: str | None = None,
                       assignee: str | None = None, conversation_id: Any = None, priority: int | None = None,
                       options: dict[str, Any] | None = None, open_chat: bool = True, session: Any = None) -> KanbanCard:
        """Put an existing Task on the board. While its card is open, asking again gives that card."""
        from src.memory.models import Task
        from src.memory.project_repository import ProjectRepository

        owner = uuid.UUID(str(owner))
        async with (nullcontext(session) if session is not None else self.session()) as db:
            task = await db.scalar(select(Task).where(Task.id == uuid.UUID(str(task_id)), Task.deleted_at.is_(None),
                                                      Task.archived_at.is_(None)).with_for_update(key_share=True))
            if task is None or not await ProjectRepository.has_permission(db, task.project_id, owner, "write"):
                raise LookupError("タスクが見つかりません")
            if task.status in ("closed", "cancelled"):
                raise ValueError("終わったタスクからは仕事のチャットを始められません")
            cards = (await db.scalars(select(KanbanCard).where(KanbanCard.task_id == task.id, KanbanCard.folded_into.is_(None)))).all()
            if card := next((card for card in cards if card.status in OPEN), None):
                if assignee == aoidots_local.EXECUTOR and not aoidots_local.marked(card):
                    raise ValueError("このタスクは、ほかの担当が進めています。ローカルに任せる時は、先にそのチャットの作業を止めてください。")
                return card
            if card := await self._held_by_parent(db, owner, task):
                return card
            parts, told = await self._subtasks(db, task)
            body = "\n\n".join(filter(None, [
                str(task.description or "").strip(), told, note.strip(),
                f"期限: {task.end_at.isoformat()}" if task.end_at else "", await self._attached(db, task)]))
            card = await self.add(
                owner, str(task.title or "タスク"), body or str(task.title), session=db, source=source, open_chat=open_chat,
                key=f"task:{task.id}:{len(cards) + 1}", task_id=task.id, project_id=task.project_id,
                conversation_id=conversation_id, folder=folder or await self.project_folder(db, owner, task.project_id),
                assignee=assignee, priority=_priority(task.priority) if priority is None else priority,
                options={**(options or {}), "launch": launch_id(task), **({SUBTASKS: parts} if parts else {})})
            await self._show_on_task(db, card, task)
            card.told_status = "queued"
            if session is not None:
                return card
            await db.commit()
            await db.refresh(card)
        self.wake()
        return card

    async def add_new(self, owner: Any, title: str, body: str, *, key: str, source: str, project_id: Any = None,
                      folder: str | None = None, session: Any = None, **fields: Any) -> KanbanCard:
        """Work that has no Task yet: record one, then put it on the board."""
        from src.jobs import task_placement
        from .task_management_service import TaskManagementService

        owner = uuid.UUID(str(owner))
        key = key if len(key) <= 255 else hashlib.sha256(key.encode()).hexdigest()
        async with (nullcontext(session) if session is not None else self.session()) as db:
            known = await db.scalar(select(KanbanCard).where(KanbanCard.owner_id == owner, KanbanCard.key == key))
            if known is not None:
                return known
            async with db.begin_nested() as creation:
                place = await task_placement.resolve(db, owner, project_id=project_id, folder=folder)
                created = await TaskManagementService().create_task(
                    db, user_id=owner, title=title.strip()[:255], description=body, project_id=place.project_id, commit=False)
                task_id = uuid.UUID(str(created["id"]))
                from src.memory.models import Task
                task = await db.get(Task, task_id)
                fields["options"] = {**(fields.get("options") or {}), "place_later": place.pending, "launch": launch_id(task),
                                     "task_text": task_placement.fingerprint(task)}
                card = await self.add(
                    owner, title, body, key=key, source=source, session=db, task_id=task_id, project_id=place.project_id,
                    folder=folder or await self.project_folder(db, owner, place.project_id), **fields)
                if card.task_id != task_id:
                    # A concurrent writer committed the same request while this Task was being made.
                    await creation.rollback()
                    return card
            await self._show_on_task(db, card, task)
            card.told_status = "queued"
            if session is not None:
                return card
            await db.commit()
            await db.refresh(card)
        self.wake()
        return card

    async def _held_by_parent(self, db: Any, owner: uuid.UUID, task: Any) -> KanbanCard | None:
        """The open card of a Task above this one that has it in its request."""
        ident = str(task.id)
        for above in await self._above(db, task):
            for card in await db.scalars(select(KanbanCard).where(
                    KanbanCard.owner_id == owner, KanbanCard.task_id == above, KanbanCard.status.in_(OPEN), KanbanCard.folded_into.is_(None))):
                if ident in card.options.get(SUBTASKS, ()):
                    return card
        return None

    @staticmethod
    async def _above(db: Any, task: Any) -> list[uuid.UUID]:
        """The Tasks above this one, the nearest first."""
        from src.memory.models import Task

        found, above = [], task.parent_task_id
        while above and above not in found:
            found.append(above)
            above = await db.scalar(select(Task.parent_task_id).where(Task.id == above))
        return found

    async def _subtasks(self, db: Any, task: Any) -> tuple[list[str], str]:
        """The open subtasks, all in this one request. One that has a card of its own already stays there."""
        from src.memory.models import Task

        found, texts, above, seen = [], [], [(task.id, "")], {task.id}
        while above:
            parent, inside = above.pop(0)
            for part in (await db.scalars(select(Task).where(
                    Task.parent_task_id == parent, Task.deleted_at.is_(None), Task.archived_at.is_(None),
                    Task.status != "cancelled").order_by(Task.sort_order, Task.created_at, Task.id))).all():
                if part.id in seen:
                    continue
                seen.add(part.id)
                if part.status == "closed":  # Something under it can still be open.
                    above.append((part.id, f"{inside}{part.title} > "))
                    continue
                if await db.scalar(select(KanbanCard.id).where(
                        KanbanCard.task_id == part.id, KanbanCard.status.in_(OPEN), KanbanCard.folded_into.is_(None)).limit(1)):
                    continue
                found.append(str(part.id))
                texts.append("\n".join(filter(None, [
                    f"{len(found)}. {inside}{part.title}", str(part.description or "").strip(), await self._attached(db, part)])))
                above.append((part.id, f"{inside}{part.title} > "))
        if not found:
            return [], ""
        return found, "\n\n".join([
            "サブタスク（この1つの仕事の中で、まとめて進めてください）:", *texts,
            "最後の報告に、終えたサブタスクの番号を「完了したサブタスク: 1, 2」の形の1行で書いてください。書かれた物だけが完了になります。"
            "終わらなかった物は、番号と理由も書いてください。"])

    @staticmethod
    async def _attached(db: Any, task: Any) -> str:
        """Where the Task's files are, so whoever does the card can open the picture the person sent."""
        from src.memory.models import TaskAttachment
        from src.memory.project_repository import ProjectRepository
        from .app_storage import get_workspaces_root

        rows = (await db.scalars(select(TaskAttachment).where(TaskAttachment.task_id == task.id)
                                 .order_by(TaskAttachment.created_at))).all()
        if not rows:
            return ""
        root = get_workspaces_root() / await ProjectRepository.get_storage_path(task.project_id)
        return "\n".join(["タスクに添付されたファイル（読むだけ。画像は開いて見る）:", *(f"- {root / row.file_path}" for row in rows)])

    @staticmethod
    async def named_folders(db: Any, owner: uuid.UUID) -> dict[str, str | None]:
        """A Project name identifies a registered folder only when it is unique."""
        from src.memory.models import AppRepository

        paths = await db.scalars(select(AppRepository.path).where(
            AppRepository.owner_user_id == owner, AppRepository.archived.is_(False)))
        names = {}
        for path in paths:
            name = ntpath.basename(ntpath.normpath(path)).casefold()
            names[name] = None if name in names else path
        return names

    @staticmethod
    async def project_folder(db: Any, owner: uuid.UUID, project_id: Any, *,
                             names: dict[str, str | None] | None = None) -> str | None:
        """The owner's folder of a Project. Another member's binding is not trusted."""
        from src.memory.models import Project
        from src.services.app_repository_service import RepositoryError, RepositoryRegistry

        project = await db.get(Project, uuid.UUID(str(project_id))) if project_id else None
        if project is None or project.owner_id != owner:
            return None
        metadata = project.project_metadata or {}
        if metadata.get("repository_id"):
            try:
                return str(await RepositoryRegistry(db, owner).resolve(uuid.UUID(str(metadata["repository_id"]))))
            except (RepositoryError, ValueError, OSError):
                logger.warning("The repository of project %s is unavailable", project_id)
                return None
        path = metadata.get("repo_path")
        if not path:
            if names is None:
                names = await Kanban.named_folders(db, owner)
            path = names.get(project.name.casefold())
            if not path and project.name.casefold() not in names:
                path = await Kanban._folder_beside(db, owner, project.name)
        return str(path) if path and await asyncio.to_thread(Path(str(path)).is_dir) else None

    @staticmethod
    async def _folder_beside(db: Any, owner: uuid.UUID, name: str) -> str | None:
        """A repository of this PC with exactly the Project's name, for the person this PC belongs to."""
        from .chats import folders

        try:
            await folders.require_owner(db, owner)
            return await asyncio.to_thread(folders.beside, str(folders.AROUND / name)) if name and ntpath.basename(name) == name else None
        except (KeyError, ValueError, OSError, RuntimeError):
            return None

    # -- reading and steering ---------------------------------------------------------

    @staticmethod
    async def replies(db: Any, card: KanbanCard) -> list[str]:
        """Owner follow-ups, excluding the opening request and withdrawn messages."""
        from src.memory.models import ConversationMessage as Message
        from .chats.rules import OWNER

        rows = await db.scalars(select(Message).where(
            Message.session_id == card.chat_id, Message.sender_id == OWNER,
            Message.message_metadata["kind"].as_string().in_(("say", "answer")),
        ).order_by(Message.created_at, Message.id).offset(1))
        return [row.content for row in rows if not row.deleted_at and row.content]

    async def get(self, owner: Any, card_id: Any) -> KanbanCard:
        async with self.session() as db:
            card = await db.scalar(select(KanbanCard).where(
                KanbanCard.id == uuid.UUID(str(card_id)), KanbanCard.owner_id == uuid.UUID(str(owner)),
                KanbanCard.folded_into.is_(None)))
        if card is None:
            raise LookupError("仕事が見つかりません")
        return card

    async def wait(self, owner: Any, card_id: Any, seconds: float) -> KanbanCard:
        end = asyncio.get_running_loop().time() + seconds
        while (card := await self.get(owner, card_id)).status in ("queued", "running"):
            if asyncio.get_running_loop().time() >= end:
                break
            await asyncio.sleep(min(self.interval, 2))
        return card

    async def again(self, owner: Any, card_id: Any, reply: str = "") -> KanbanCard:
        """Resume the same work, including an app procedure waiting for its input."""
        return await self.engine.again(owner, card_id, reply)

    async def cancel(self, owner: Any, card_id: Any) -> KanbanCard:
        from .chats import owner as actions
        await actions.stop(self.engine.server, uuid.UUID(str(owner)), uuid.UUID(str(card_id)))
        return await self.get(owner, card_id)

    @staticmethod
    async def _locked(db: Any, owner: Any, card_id: Any) -> KanbanCard:
        card = await db.scalar(select(KanbanCard).where(
            KanbanCard.id == uuid.UUID(str(card_id)), KanbanCard.owner_id == uuid.UUID(str(owner))).with_for_update())
        if card is None:
            raise LookupError("仕事が見つかりません")
        return card

    # -- running ------------------------------------------------------------------------

    def wake(self) -> None:
        self._wake.set()

    async def reconnect(self) -> None:
        """実行中の KT に、同じポートで中継を戻す。"""
        from .terrarium import Endpoint, server

        if not self._endpoint and (server.HOME / "endpoint.json").exists():
            self._endpoint = Endpoint(server.HOME, self.config)
            async with self._endpoint.lock:
                await self._endpoint.start()

    def start(self) -> None:
        self._loop_task = asyncio.create_task(self._run(), name="aoidots-kanban")
        self._upkeep = aoidots_upkeep.start(self)

    async def look_again(self) -> None:
        """Somebody is back: whoever found no worker chooses now, not when it had been told to look again."""
        from src.memory.models import ChatMember

        async with self.session() as db:
            for member in await db.scalars(select(ChatMember).where(ChatMember.state == "waiting", ChatMember.waits_until.is_not(None))):
                if (member.choice or {}).get("waits"):
                    member.waits_until = None
            await db.commit()
        self.wake()

    async def close(self) -> None:
        """Stop looking. External assignees end with this process, so their cards say so at the next start.

        Who works on elsewhere is not told to stop: its card goes back to it.
        """
        self.closing = True
        if self.executors is not None and (web := self.executors.get("gemini_web")) is not None:
            web.leaving = True
        tasks = [task for task in (self._loop_task, *self._upkeep, *self.engine.tasks.values(), *self.engine.steering.values(), *self.engine.dispatch.values(),
                                             getattr(self, "_tidying", None), *self._telling.values()) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for host in self._workers.values():
            if host.client:
                await host.client.aclose()
        if self._endpoint:
            await self._endpoint.close()

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self._add_due()
            except Exception:
                logger.exception("Due Tasks could not be put on the kanban")
            try:
                await self.tick()
            except Exception:
                logger.exception("The kanban could not be advanced")
            try:
                delay = self.interval
                if self.engine.deadline:
                    delay = min(delay, (self.engine.deadline - datetime.utcnow()).total_seconds())
                await asyncio.wait_for(self._wake.wait(), delay)
            except TimeoutError:
                pass

    async def tick(self) -> None:
        async with self._tick:
            if not self._tidied:
                self._tidied = True
                await self._close_old_tabs()
                await self.engine.resume_amendments()
            waits = await self.update.step()
            scheduled = await self.engine.tick(paused=paused(self.config), updating=waits)
        # A single manual step also waits for its dispatches. The service loop stays responsive.
        if not self._loop_task and scheduled:
            await asyncio.gather(*scheduled)
        async with self._tick:
            await self._tell()

    async def _close_old_tabs(self) -> None:
        """The browser of Gemini outlives AoiTalk. Of the turns in it, only those a card listens to again stay open."""
        if self.executors is None or getattr(self.executors.get("gemini_web"), "close_old_tabs", None) is None:
            return
        known = await self.engine.tabs()
        self._tidying = asyncio.create_task(self.executors.get("gemini_web").close_old_tabs(known), name="gemini-old-tabs")

    async def _add_due(self) -> None:
        """An assigned Task whose date has come goes on the board, once for each date and content."""
        from src.memory.models import Task
        from .task_work_source import DueTaskSource, launch_order
        from .task_management.due_completion import _auto_close_now, _local_wall_clock

        now = datetime.now(UTC)
        local = _auto_close_now(now)
        if self._due_next > now:
            return
        self._due_next = now + timedelta(seconds=30)
        if paused(self.config):
            return
        async with self.session() as db:
            found = sorted(await DueTaskSource().discover(db, now=now), key=lambda item: launch_order(item, local))
            due = []
            for item in found:
                task = await db.get(Task, uuid.UUID(item.task_id))
                dates = [_local_wall_clock(date) for date in (task.start_at, task.end_at) if date is not None]
                if task.status in ("open", "todo") and dates and min(dates) <= local:
                    launch = launch_id(task)
                    cards = (await db.scalars(select(KanbanCard).where(KanbanCard.task_id == task.id, KanbanCard.folded_into.is_(None)))).all()
                    if not any(card.status in OPEN or card.options.get("launch") == launch for card in cards):
                        due.append(item)
        for item in due:
            try:
                await self.add_task(item.owner_user_id, item.task_id, source="due", options={aoidots_local.WHEN_ON: True})
            except (LookupError, ValueError) as exc:
                logger.info("Task %s was not put on the kanban: %s", item.task_id, exc)

    @staticmethod
    async def _finish_checkout(card: KanbanCard, report: str | None) -> tuple[str | None, str]:
        """Remove the card's checkout, or say what keeps it. And the report with where its files are now."""
        from .card_worktree import finish
        try:
            return await asyncio.to_thread(finish, card.worktree, report or "")
        except Exception as exc:
            logger.warning("The checkout of card %s was kept", card.id, exc_info=True)
            return f"作業フォルダを片付けられませんでした: {card.worktree['path']}({exc})", report or ""

    async def save(self, card_id: uuid.UUID, *, expected: str | None = "running", **values: Any) -> bool:
        """Change a card that is still in the expected state. A person's cancel is never overwritten."""
        async with self.session() as db:
            card = await db.scalar(select(KanbanCard).where(KanbanCard.id == card_id).with_for_update())
            if card is None or card.folded_into or expected is not None and card.status != expected:
                return False
            for name, value in values.items():
                setattr(card, name, value)
            await db.commit()
        if values.get("status", "running") != "running":
            from src.jobs.routing import clear_route_assignment
            clear_route_assignment(str(card_id))
            await aoidots_pc_tools.give_back(card_id)
        return True

    async def privacy(self, card: KanbanCard) -> dict[str, Any]:
        from src.jobs.card_privacy import card_policy

        async with self.session() as db:
            return await card_policy(db, card)

    async def local(self, card: KanbanCard) -> bool:
        """Whether a model of this PC does this card: the owner chose one, or its conversation or Project keeps to them."""
        return aoidots_local.marked(card) or await self.kept(card)

    async def kept(self, card: KanbanCard) -> bool:
        """Whether the setting of its conversation or Project keeps its text on this PC."""
        from .outbound_privacy_service import effective_privacy_mode

        return effective_privacy_mode(self.config, **await self.privacy(card)) == "local_only"

    def _local_waits(self, choice: dict[str, Any]) -> str:
        if not aoidots_local.enabled(self.config):
            return aoidots_local.OFF
        return (aoidots_local.WAITS if choice.get("waits") else "ローカルのモデルでもう一度始めます。" if choice["passed"] else
                "使えるローカルのモデルがありません。設定の「利用モデル」で有効にしてください。")

    async def outbound(self, card: KanbanCard) -> bool:
        """Whether the text of this card may go to a model beside the one that does it."""
        from .outbound_privacy_service import effective_privacy_mode

        return effective_privacy_mode(self.config, **await self.privacy(card)) == "direct"

    async def _rated(self, card: KanbanCard) -> dict[str, Any]:
        if self._rate is None or not await self.outbound(card):
            return aoidots_choice.settled(card)  # The text of this card does not go out just to be rated.
        return await self._rate(self.config, card)

    async def _route(self, card: KanbanCard) -> tuple[RouteEntry | None, dict[str, Any] | None]:
        """The first model this card has not failed on yet, and how it was chosen."""
        from .aoidots_external import UNRESTRICTED
        from .aoidots_relay import route_key, under_policy
        from .outbound_privacy_service import effective_privacy_mode

        mode = effective_privacy_mode(self.config, **await self.privacy(card))
        local = mode == "local_only" or aoidots_local.marked(card)
        reader = bool(card.options.get("read_only") and card.folder)
        restricted = reader and await aoidots_choice.needs_read_guard(card.folder)
        if card.options.get("route"):
            entry = under_policy(_entry(card.options["route"]), mode)
            if restricted and entry.executor in UNRESTRICTED:
                raise LookupError("その担当は読み取り専用で作業できません。ほかの担当を選んでください")
            return entry if route_key(entry) not in card.options.get("tried", []) and (
                not local or entry.executor == aoidots_local.EXECUTOR) else None, None
        what, how = aoidots_choice.purpose(card), aoidots_choice.difficulty(card)
        makers = frozenset(card.options.get("not_from", ()))
        if self._routes is None:
            raise LookupError("担当を選ぶ経路がありません")
        found = await self._routes(str(card.owner_id), what, how, folder=card.folder, borrows=card.options.get("tools"), not_from=makers,
                                   on_runtime=mode != "direct", named=bool(card.options.get("model")),
                                   review_copy=reader and not restricted,
                                   part=bool(card.options.get("participant") or card.source == "spare"), **({"local": True} if local else {}))
        passed, picked, tried = dict(found.passed), None, card.options.get("tried", [])
        # A card that goes on in its own session stays with the one who has it, unless only nobody better had been free.
        stopgap = (card.options.get("choice") or {}).get("reason") in aoidots_choice.STOPGAPS
        going_on = card.route and not stopgap and card.route["executor"]
        handoff = card.options.get("handoff") and how != "light" and not card.options.get("model")

        def reserve(item):
            return (item.options.get("ledger") or {}).get("stage") == "reserve" and item.executor != "gpt_dots"

        entries = sorted(found.entries, key=lambda item: (
            bool(handoff and reserve(item)),
            bool(item.options.get("balance_trial")),
            bool(going_on and (item.executor, item.model) != (going_on, card.route["model"]))))
        for item in entries:
            if (item.model or item.executor) == card.options.get("skip_model"):
                passed[str(item.options.get("label") or item.model)] = "この仕事で失敗した"
                continue
            if handoff and reserve(item) and (found.back or found.busy):
                passed[str(item.options.get("label") or item.model)] = aoidots_choice._BUSY
                continue
            if not wants(card.options.get("model"), item.provider, item.model):
                continue
            entry = under_policy(item, mode)
            key = route_key(entry)
            taken = local and picked is None and not await aoidots_local.room(item.model)
            if restricted and item.executor in UNRESTRICTED:
                passed[str(item.options.get("label") or item.model)] = "読み取り専用で作業できない"
            elif key in tried or taken:
                passed[str(item.options.get("label") or item.model)] = aoidots_choice.BUSY_GPU if taken else "この仕事で失敗した"
            elif picked is None:
                picked = entry
        if picked is not None:
            passed.pop(str(picked.options.get("label") or picked.model), None)
        reason = "" if picked is None else "名前で指定" if card.options.get("model") else found.why(picked)
        waits = picked is None and aoidots_choice.Choice([], passed).comes_back
        return picked, {"purpose": what, "difficulty": how, "reason": reason, **({"waits": True} if waits else {}),
                        **({"back_at": found.back.isoformat(timespec="seconds") + "Z"} if picked is None and found.back else {}),
                        **({"busy": found.busy} if picked is None and found.busy else {}),
                        **({"resting": found.resting} if picked is None and found.resting else {}),
                        **({"local": True} if local else {}),
                        "passed": [{"name": name, "reason": text} for name, text in passed.items()]}

    # -- outcomes -------------------------------------------------------------------------

    async def _tell(self) -> None:
        now = datetime.utcnow()
        async with self.session() as db:
            cards = (await db.scalars(select(KanbanCard).where(KanbanCard.folded_into.is_(None), or_(
                KanbanCard.told_status.is_(None), KanbanCard.told_status != KanbanCard.status)).limit(200))).all()
        for card in cards:
            if card.id not in self._telling and self._later.get(card.id, now) <= now:
                self._telling[card.id] = asyncio.create_task(self._tell_one(card), name=f"kanban-tell:{card.id}")

    async def _tell_one(self, card: KanbanCard) -> None:
        try:
            async with self.session() as db:
                from src.memory.models import Task

                # add_task locks the Task before the chat and card. A starting turn holds the card while its run refers to the Task.
                task = await db.get(Task, card.task_id, with_for_update={"key_share": True}) if card.task_id else None
                row = await db.scalar(select(KanbanCard).where(KanbanCard.id == card.id).with_for_update())
                if row is None or row.status != card.status or row.told_status == row.status or row.round != card.round:
                    return
                if task and task.id == row.task_id:
                    await self._show_on_task(db, row, task)
                if not card.options.get(CHAT):
                    from .automation_platform.sources import record_card_event
                    await record_card_event(db, row)
                await db.commit()
            if card.task_id and card.chat_id and self.engine.server is not None:
                # The chat status was published before its Task was updated.
                from src.api.schemas.chats import event
                from .chats import store

                await store.publish(self.engine.server, card.owner_id, event("chat.changed", chat_id=str(card.chat_id)))
            if (handler := self.handlers.get(card.source)) is not None:
                await handler(card)
            for follower in () if card.options.get(CHAT) else self.followers:
                try:
                    await follower(self, card)
                except Exception:  # A record less is no reason to hold back the outcome.
                    logger.warning("A record of card %s was not kept", card.id, exc_info=True)
            if card.conversation_id and card.status in (*ENDED, "blocked") and not (
                    card.status == "cancelled" or card.options.get("quiet")):
                from .aoidots_desk import deliver_result

                await deliver_result(self.engine.server, str(card.owner_id), str(card.conversation_id),
                                     _report(card, local=await self.local(card)),
                                     key=f"card:{card.id}:{card.round}:{card.status}")
            async with self.session() as db:
                row = await self._locked(db, card.owner_id, card.id)
                if row.round == card.round and row.status == card.status:
                    row.told_status = card.status
                    await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._later[card.id] = datetime.utcnow() + timedelta(seconds=30)
            logger.exception("The outcome of card %s could not be handed over", card.id)
        finally:
            self._telling.pop(card.id, None)

    async def _show_on_task(self, db: Any, card: KanbanCard, task: Any) -> None:
        """Bring the Task up to its card. A status the person set in the meantime stays."""
        from src.jobs.task_records import append_progress
        from src.memory.models import TaskOccurrence, TaskRecurrenceRule

        if task is None or task.deleted_at is not None or (
                card.options.get("shown") == card.status and card.options.get("shown_round") == card.round):
            return
        detail = card.summary if card.status == "done" or card.options.get(LEFT) and card.status == "blocked" else card.error if card.status in ("blocked", "failed") else None
        rest = card.options.get(LEFT, left_over(card.summary)) if card.status == "done" else card.options.get(LEFT, "") if card.status == "blocked" else ""
        note = f"AoiDotsの作業は、残りがあるまま止まりました。{rest}" if rest else _TASK_NOTE[card.status]
        await append_progress(db, task.id, kind="kanban_card", message="\n".join(filter(None, [note, detail])),
                              detail={"card_id": str(card.id), "card_status": card.status, "round": card.round})
        options = {**card.options, "shown": card.status, "shown_round": card.round}
        newest = await db.scalar(select(func.max(KanbanCard.created_at)).where(KanbanCard.task_id == task.id, KanbanCard.folded_into.is_(None)))
        if (options.get("task_status") in (None, task.status) and task.status not in ("closed", "cancelled")
                and card.created_at in (None, newest)):
            repeats = await db.scalar(select(TaskRecurrenceRule.id).where(TaskRecurrenceRule.task_id == task.id)) is not None
            task.status = _TASK_STATUS[card.status]
            if card.status == "done" and (await self._close_subtasks(db, card) or rest):
                task.status = "open"  # What was not finished is still to do.
            if repeats and task.status == "closed":  # Only this round is over. The Task goes on with the next one.
                task.status = "open"
                this_round = await db.scalar(
                    select(TaskOccurrence).where(TaskOccurrence.task_id == task.id, TaskOccurrence.deleted_at.is_(None),
                                                 TaskOccurrence.source_kind != "recurrence_skip",
                                                 TaskOccurrence.status.not_in(("closed", "cancelled")))
                    .order_by(TaskOccurrence.start_at, TaskOccurrence.id).limit(1))
                if this_round is not None:
                    this_round.status = "closed"
            task.completed_at = datetime.utcnow() if task.status == "closed" else None
            options["task_status"] = task.status
        card.options = options

    async def _close_subtasks(self, db: Any, card: KanbanCard) -> int:
        """Close the subtasks the report names as finished. How many of those in the request are still open."""
        from src.jobs.task_records import append_progress

        finished, left = await self.subtasks(db, card)
        for part in finished:
            part.status, part.completed_at = "closed", datetime.utcnow()
            await append_progress(db, part.id, kind="kanban_card", message=_TASK_NOTE["done"],
                                  detail={"card_id": str(card.id), "card_status": card.status, "round": card.round})
        return len(left)

    async def subtasks(self, db: Any, card: KanbanCard) -> tuple[list[Any], list[int]]:
        """Of the open subtasks in the request: those the report names as finished, and the numbers of the others."""
        from src.memory.models import Task

        parts, finished, left = card.options.get(SUBTASKS) or [], [], []
        done = finished_numbers(card.summary, len(parts))
        for number, ident in enumerate(parts, 1):
            part = await db.get(Task, uuid.UUID(ident))
            if part is None or part.deleted_at is not None or part.status in ("closed", "cancelled"):
                continue
            if card.task_id not in await self._above(db, part):  # Moved elsewhere since.
                continue
            (finished if number in done else left).append(part if number in done else number)
        return finished, left


_NOTHING = r"(?!\s*[*・-]*\s*(?:特に、?)?(?:なし|無し|無い|ない|ゼロ|[0０]\s*件|ありません|ございません)(?:です|でし|[。、（(\s]|$))"
_AFTER = r"[ \t*】]*(?:[（(][^()（）\n]{0,60}[）)])?[ \t*】]*(?:[:：][ \t*]*" + _NOTHING + r"[^\s*]|[:：]?[ \t*]*\r?\n" + _NOTHING + r")"
_BEFORE = r"^[ \t#*【・>\d.)-]*"
#: What the report itself says is still to do: under a heading, or at the end of an item and as a plain statement.
_LEFT = re.compile(
    _BEFORE + r"(?:[^\s・/／。、:：（(]{1,12}[・/／])?(?:残件|残作業|残課題|残タスク|残って(?:い)?る(?:こと|事|物|作業)|残りの作業|未完了|未解決|未実施|未着手|未対応"
    r"|一部(?:のみ)?完了|部分(?:的に)?完了)(?:[・/／][^\s。:：（(]{1,12})?(?:の(?:こと|作業|項目|理由|点))?" + _AFTER, re.MULTILINE)
_UNDONE = re.compile(
    r"^[^\n。]{0,60}[:：—–][ \t*]*(?:未完了|未着手|一部(?:のみ)?完了|部分(?:的に)?完了)[ \t*]*(?:[（(][^()（）\n]{0,60}[）)])?[。 \t*|]*$"
    r"|^[^\n。]{0,40}(?:完結|完了)して(?:い)?(?:ません|ない)[）)。 \t*]*$"
    r"|^[^\n。]{0,40}は[ \t*]*(?:未完了|未実施|未着手)(?:です)?[）)。 \t*]*$", re.MULTILINE)
#: The heading over what only the person can do.
_OWNERS = re.compile(_BEFORE + r"本人に頼むこと" + _AFTER, re.MULTILINE)


def says_left(report: str | None) -> bool:
    return bool(_LEFT.search(report or "") or _UNDONE.search(report or ""))


def left_over(report: str | None) -> str:
    """What is left after the last report, in one line. Empty when nothing is."""
    for pattern, label in (_LEFT, "残りあり"), (_UNDONE, "残りあり"), (_OWNERS, "本人に頼むこと"):
        if found := pattern.search(report or ""):
            lines = [line.strip(" \t#*【】・>-") for line in (report or "")[found.start():].splitlines()]
            lines = [line for line in lines if line]
            below = pattern is not _UNDONE and found.group().endswith("\n") and len(lines) > 1
            return f"{label}：{lines[1] if below else lines[0]}"
    return ""


def finished_numbers(report: str | None, count: int) -> set[int]:
    """The numbers in the line of the report that names the finished subtasks."""
    named = _FINISHED.findall(report or "")
    if not named:
        return set()
    if not re.search(r"\d", named[-1]):
        return set(range(1, count + 1)) if named[-1].strip() in ("すべて", "全て", "全部") else set()
    found: set[int] = set()
    for first, last in re.findall(r"(\d+)(?:\s*[〜~-]\s*(\d+))?", named[-1]):
        found.update(range(int(first), min(int(last or first), count) + 1))
    return found


def _priority(value: Any) -> int:
    return {"urgent": 90, "high": 70, "medium": 50, "normal": 50, "low": 20}.get(str(value or "").casefold(), 40)


def _report(card: KanbanCard, *, local: bool) -> str:
    if local:
        return "このPCだけの仕事の状況が変わりました。チャットで確認できます。"
    return "\n\n".join(filter(None, (_TASK_NOTE[card.status], card.title, card.summary, card.error)))


_BOARD: Kanban | None = None


def set_kanban(board: Kanban | None) -> None:
    global _BOARD
    _BOARD = board


def get_kanban() -> Kanban:
    if _BOARD is None:
        raise RuntimeError("仕事のチャットはまだ起動していません")
    return _BOARD


def find_kanban() -> Kanban | None:
    return _BOARD
