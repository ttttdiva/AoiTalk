"""What the Web, the phone and the plugin exchange about chats, asks, made things and the day. See engineering/chat.md.

Times are UTC with a Z. Ids are strings.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..routes.aoidots_routes import AoidotsAttachment
from ...services.chat_attachment_limits import MAX_CHAT_ATTACHMENTS

MAX_WORDS = 100_000
MAX_REFS = 20

ChatStatus = Literal["queued", "running", "blocked", "done", "failed", "cancelled"]
RunState = Literal["running", "done", "failed", "cancelled", "interrupted", "limited"]
MemberState = Literal["resting", "ready", "running", "waiting", "stopped"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkspaceCommand(_In):
    card: UUID
    action: Literal['connect', 'disconnect', 'delete', 'destroy', 'download', 'publish']
    code: bool = Field(False, strict=True)
    repository: str | None = Field(None, max_length=200, pattern=r'^https://github\.com/[\w-]+/[\w.-]+\.git$')
    path: str | None = Field(None, min_length=1, max_length=240)
    sha256: str | None = Field(None, pattern='^[a-f0-9]{64}$')
    confirm: str | None = Field(None, max_length=240)
    seq: int = Field(0, ge=0)

    @model_validator(mode='after')
    def check_target(self):
        target = {'delete': self.path, 'destroy': str(self.card), 'publish': self.sha256}
        if self.action in target and (not self.confirm or self.confirm != target[self.action]):
            raise ValueError('対象を確認してください')
        return self


class WorkspaceActivity(BaseModel):
    action: str
    state: str
    at: str


class WorkspaceChoice(BaseModel):
    card: str
    title: str
    actions: list[str]
    seq: int = 0
    storage: int = 0
    state: str = 'off'
    last: str | None = None
    repository: str | None = None
    code_requested: bool = False
    publish: bool = False
    artifacts: dict[str, str] = Field(default_factory=dict)
    published: dict[str, str] = Field(default_factory=dict)
    history: list[WorkspaceActivity] = Field(default_factory=list)


class WorkspaceOverview(BaseModel):
    configured: bool
    daily: int
    monthly: int
    calls: int
    code_calls: int
    day: str
    rows: list[WorkspaceChoice]


# --- What a message points at -------------------------------------------------------------------------------------------

class _Ref(BaseModel):
    #: Said in the chip: "ClipMenu.tsx:18-20", "今日 › 返事がいる".
    label: str = Field(max_length=300)
    #: What stood there when it was pointed at. It is shown as such, never as the present content.
    quote: str | None = Field(default=None, max_length=8000)


class DiffRef(_Ref):
    kind: Literal["diff"] = "diff"
    made_id: str | None = None
    path: str = Field(max_length=1000)
    side: Literal["old", "new"] = "new"
    line: int = Field(ge=1)
    end: int | None = Field(default=None, ge=1)


class FileRef(_Ref):
    kind: Literal["file"] = "file"
    path: str = Field(max_length=2000)
    line: int | None = Field(default=None, ge=1)
    end: int | None = Field(default=None, ge=1)


class DocRef(_Ref):
    kind: Literal["doc"] = "doc"
    node_id: str


class TaskRef(_Ref):
    kind: Literal["task"] = "task"
    task_id: str


class ImageRef(_Ref):
    """A part of a picture. ``area`` is x, y, width and height from 0 to 1; none is the whole picture."""

    kind: Literal["image"] = "image"
    made_id: str | None = None
    path: str | None = Field(default=None, max_length=2000)
    area: list[Annotated[float, Field(ge=0, le=1)]] | None = Field(default=None, min_length=4, max_length=4)


class ScreenRef(_Ref):
    """A part of a page that was made, or of AoiTalk's own screen (``own``)."""

    kind: Literal["screen"] = "screen"
    own: bool = False
    made_id: str | None = None
    #: The address inside the app, the component's name and where it stands in the source: "apps/web/src/…tsx:120:7".
    route: str | None = Field(default=None, max_length=1000)
    component: str | None = Field(default=None, max_length=300)
    source: str | None = Field(default=None, max_length=1000)
    selector: str | None = Field(default=None, max_length=2000)
    text: str | None = Field(default=None, max_length=2000)
    #: x, y, width, height in pixels, and the size of the window it was seen in.
    box: list[float] | None = Field(default=None, min_length=4, max_length=4)
    window: list[float] | None = Field(default=None, min_length=2, max_length=2)
    #: A picture of it, saved through /api/user/attachments.
    picture: str | None = Field(default=None, max_length=2000)


class MessageRef(_Ref):
    kind: Literal["message"] = "message"
    chat_id: str
    message_id: str


class LinkRef(_Ref):
    kind: Literal["link"] = "link"
    url: str = Field(max_length=4000)


Ref = Annotated[Union[DiffRef, FileRef, DocRef, TaskRef, ImageRef, ScreenRef, MessageRef, LinkRef], Field(discriminator="kind")]


# --- A chat --------------------------------------------------------------------------------------------------------------

class PassedOver(BaseModel):
    name: str
    reason: str


class ChatMember(BaseModel):
    id: str
    handle: str
    kind: Literal["aoidots", "worker", "window"]
    #: Whose picture it has: a key of the provider logos. Empty for AoiDots.
    logo: str = ""
    #: "Codex", and the model of its last turn.
    label: str
    model: str | None = None
    #: Explicit choices may differ from the route used on the last turn.
    assignee: str | None = None
    wanted_model: str | None = None
    lead: bool = False
    purpose: str = ""
    state: MemberState
    doing: str | None = None
    started_at: str | None = None
    run_id: str | None = None
    waits_until: str | None = None
    error: str | None = None
    #: now: words reach it while it works. after: once this turn is over. asks: a window that reads when it looks.
    hears: Literal["now", "after", "asks"] = "after"
    turns: int = 0
    unread: int = 0
    #: Named by somebody, or chosen: by whom or from what, and who was passed over.
    named: bool = False
    chosen_by: str | None = None
    passed_over: list[PassedOver] = Field(default_factory=list)
    folder: str | None = None
    branch: str | None = None


class GraphMember(BaseModel):
    id: str
    name: str


class ChatGraph(BaseModel):
    members: list[GraphMember]
    member_id: str
    editable: bool
    graph: dict[str, Any]
    levels: list[str]
    messages: list[dict[str, Any]]


class GraphAction(_In):
    member_id: UUID
    session_id: str = Field(min_length=1, max_length=256)
    action: str = Field(min_length=1, max_length=64)
    args: dict[str, Any]


class ChatFace(BaseModel):
    """A member in a row of the list."""

    handle: str
    label: str = Field(default_factory=str)
    logo: str = ""
    model: str | None = None
    state: MemberState


class ChatRow(BaseModel):
    paused: bool = Field(default_factory=bool)
    unavailable: bool = Field(default_factory=bool)
    #: Only this PC's own models may take part, and nothing of it goes outside.
    local: bool = False
    id: str
    #: The work's own id. Every older address of it still finds the chat.
    card_id: str
    title: str
    status: ChatStatus
    #: One line below the title: what goes on now, what it waits for, or how it ended.
    line: str = ""
    members: list[ChatFace] = Field(default_factory=list)
    asks: int = 0
    unread: bool = False
    pinned: bool = False
    priority: int = 0
    source: str = ""
    task_id: str | None = None
    project_id: str | None = None
    project_name: str | None = None
    waits_until: str | None = None
    created_at: str
    updated_at: str
    finished_at: str | None = None


class ChatList(BaseModel):
    chats: list[ChatRow]
    more: bool = False


class ReplyTo(BaseModel):
    id: str
    handle: str
    text: str


class Heard(BaseModel):
    member_id: str
    #: now: it starts, or has started, for this. later: with the next thing. heard: it has been read.
    state: Literal["now", "later", "heard"]


class ChatMessage(BaseModel):
    id: str
    at: str
    #: note: AoiTalk's own line, for instance that somebody joined or a turn broke off.
    kind: Literal["say", "note", "decision", "ask", "answer", "made", "record"] = "say"
    #: "owner", "note" or a member's id. The name stands beside it, for a member may be gone.
    by: str
    handle: str = ""
    logo: str = ""
    text: str
    reads: list[Heard] = Field(default_factory=list)
    reply_to: ReplyTo | None = None
    refs: list[Ref] = Field(default_factory=list)
    attachments: list[AoidotsAttachment] = Field(default_factory=list)
    made: list[str] = Field(default_factory=list)
    ask_id: str | None = None
    decision_id: str | None = None
    model: str | None = None
    #: The turn that ended with it: how long it took and how many tools it used.
    run_id: str | None = None
    seconds: float | None = None
    tools: int | None = None
    client_message_id: str | None = None
    #: Nobody has read it yet, so it can still be taken back.
    can_withdraw: bool = False


class ChatMessages(BaseModel):
    messages: list[ChatMessage]
    more_before: bool = False
    more_after: bool = False


class ChatDecision(BaseModel):
    id: str
    text: str
    by: str
    handle: str = ""
    refs: list[Ref] = Field(default_factory=list)
    at: str


class AskChoice(BaseModel):
    id: str
    label: str
    detail: str = ""
    recommended: bool = False


class Ask(BaseModel):
    unavailable: bool = Field(default_factory=bool)
    id: str
    chat_id: str
    chat_title: str
    #: chat: a piece of work. desk: the lasting conversation with AoiDots.
    place: Literal["chat", "desk"] = "chat"
    member_id: str | None = None
    handle: str = ""
    kind: Literal["choice", "text", "login", "permission"]
    question: str
    about: str = ""
    choices: list[AskChoice] = Field(default_factory=list)
    #: A login: where to sign in.
    url: str | None = None
    #: A missing or inaccessible work folder. Answer with its replacement path.
    folder: str | None = None
    refs: list[Ref] = Field(default_factory=list)
    state: Literal["open", "answered", "withdrawn"]
    version: int
    answer: str | None = None
    choice: str | None = None
    can_reopen: bool = False
    at: str
    answered_at: str | None = None


class Landed(BaseModel):
    branch: str
    commit: str
    #: Set once it runs. Until then it waits for a restart; ``error``: why it could not go live.
    live_at: str | None = None
    error: str | None = None


class Made(BaseModel):
    id: str
    chat_id: str
    chat_title: str
    member_id: str | None = None
    handle: str = ""
    message_id: str | None = None
    kind: Literal["diff", "screen", "image", "file", "doc", "link"]
    key: str
    version: int
    versions: int = 1
    title: str
    summary: str = ""
    unsure: str | None = None
    files: int | None = None
    added: int | None = None
    removed: int | None = None
    path: str | None = None
    node_id: str | None = None
    url: str | None = None
    mime: str | None = None
    size: int | None = None
    width: int | None = None
    height: int | None = None
    landed: Landed | None = None
    undo_state: Literal["undoing", "undone", "failed"] | None = None
    undo_error: str | None = None
    can_undo: bool = False
    seen: bool = False
    at: str


class ChatDetail(ChatRow):
    members_full: list[ChatMember] = Field(default_factory=list)
    decisions: list[ChatDecision] = Field(default_factory=list)
    asks_open: list[Ask] = Field(default_factory=list)
    #: The newest version of everything made here.
    made: list[Made] = Field(default_factory=list)
    folder: str | None = None
    branch: str | None = None
    #: The other conversation it was asked in.
    origin_id: str | None = None
    error: str | None = None
    last_message_id: str | None = None


class ChatFolders(BaseModel):
    recent: list[str]
    projects: dict[str, str]


class ChatFolder(_In):
    folder: str = Field(min_length=1, max_length=1000)


class ChatStart(_In):
    """New work in the owner's words, or an existing Task."""

    text: str = Field(default="", max_length=MAX_WORDS)
    client_message_id: str = Field(min_length=1, max_length=200)
    title: str | None = Field(default=None, max_length=255)
    task_id: str | None = None
    project_id: str | None = None
    folder: str | None = Field(default=None, max_length=1000)
    refs: list[Ref] = Field(default_factory=list, max_length=MAX_REFS)
    attachments: list[AoidotsAttachment] = Field(default_factory=list, max_length=MAX_CHAT_ATTACHMENTS)
    #: Who does it, when the owner names somebody. Otherwise AoiTalk chooses, and whether it takes more than one.
    assignee: str | None = Field(default=None, max_length=32)
    model: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def something(self) -> ChatStart:
        if not (self.text.strip() or self.task_id or self.refs or self.attachments):
            raise ValueError("頼むことを入力してください")
        return self


class ChatPatch(_In):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    pinned: bool | None = None
    priority: int | None = Field(default=None, ge=-10, le=10)
    #: The owner has seen everything up to now.
    read: Literal[True] | None = None


class ChatSay(_In):
    text: str = Field(default="", max_length=MAX_WORDS)
    client_message_id: str = Field(min_length=1, max_length=200)
    #: Members chosen beside those the text names.
    to: list[str] = Field(default_factory=list, max_length=20)
    reply_to: str | None = None
    refs: list[Ref] = Field(default_factory=list, max_length=MAX_REFS)
    attachments: list[AoidotsAttachment] = Field(default_factory=list, max_length=MAX_CHAT_ATTACHMENTS)

    @model_validator(mode="after")
    def something(self) -> ChatSay:
        if not (self.text.strip() or self.refs or self.attachments):
            raise ValueError("発言を入力してください")
        return self


class MemberIn(_In):
    assignee: str = Field(min_length=1, max_length=32)
    model: str | None = Field(default=None, max_length=200)
    purpose: str = Field(default="", max_length=1000)


class MemberPatch(_In):
    """``assignee`` "" lets AoiTalk choose again. The conversation goes on with whoever comes next."""

    assignee: str | None = Field(default=None, max_length=32)
    model: str | None = Field(default=None, max_length=200)
    purpose: str | None = Field(default=None, max_length=1000)
    lead: Literal[True] | None = None
    state: Literal["stopped", "resting"] | None = None


class MemberChoice(BaseModel):
    """Somebody who can be named with an @ in any chat, whether it takes part already or not."""

    id: str
    handle: str
    label: str
    logo: str = ""
    hears: Literal["now", "after"] = "after"
    #: When it has room again, or why it cannot be asked at all.
    back_at: str | None = None
    off: str | None = None
    disabled_by: Literal["provider", "model"] | None = None


class ChatChoices(BaseModel):
    members: list[MemberChoice]
    models: list[MemberChoice]


class DecisionIn(_In):
    text: str = Field(min_length=1, max_length=4000)
    refs: list[Ref] = Field(default_factory=list, max_length=MAX_REFS)
    replaces: str | None = None


class DidLine(BaseModel):
    at: str | None = None
    kind: Literal["start", "tool", "say", "end"]
    tool: str = ""
    what: str = ""
    result: str = ""
    ok: bool = True


class DidTurn(BaseModel):
    """What a member did in one turn."""

    run_id: str
    member_id: str | None = None
    handle: str = ""
    model: str | None = None
    state: RunState
    reason: str | None = None
    started_at: str
    ended_at: str | None = None
    usage: list[str] = Field(default_factory=list)
    lines: list[DidLine] = Field(default_factory=list)


class TimelineRun(BaseModel):
    run_id: str
    model: str | None = None
    state: RunState
    #: A failure class, for the runs that failed or went on to somebody else.
    reason: str | None = None
    started_at: str
    #: None while it goes on. For one that broke off, the last time it was heard of.
    ended_at: str | None = None


class TimelineLane(BaseModel):
    """One member of a chat and when it worked, oldest first."""

    member_id: str | None = None
    label: str = ""
    logo: str = ""
    lead: bool = False
    runs: list[TimelineRun]


class TimelineChat(BaseModel):
    chat: ChatRow
    lanes: list[TimelineLane]


class Timeline(BaseModel):
    """Every chat somebody worked on since then, and those that go on or wait for a place."""

    since: str
    chats: list[TimelineChat]


class LogLine(BaseModel):
    kind: Literal["start", "tool", "end"]
    at: str | None = None
    tool: str = ""
    what: str = ""
    ok: bool = True
    #: How the run ended.
    state: RunState | None = None
    reason: str | None = None


class LogGroup(BaseModel):
    """Lines of one member in one chat that follow each other, newest first."""

    id: str
    chat_id: str
    title: str
    label: str = ""
    model: str | None = None
    lines: list[LogLine]


class WorkLog(BaseModel):
    groups: list[LogGroup]
    more: bool = False


class DidSkill(BaseModel):
    id: str
    name: str


class DidMemory(BaseModel):
    id: str
    kind: str
    date: str
    title: str
    text: str


class DidTask(BaseModel):
    id: str
    title: str


class DidList(BaseModel):
    turns: list[DidTurn]
    more: bool = False
    #: Context shared by the whole chat, on the first page of history.
    skills: list[DidSkill] = Field(default_factory=list)
    learned: list[DidSkill] = Field(default_factory=list)
    memories: list[DidMemory] = Field(default_factory=list)
    related_tasks: list[DidTask] = Field(default_factory=list)
    lent_tools: list[str] = Field(default_factory=list)


# --- Made things ---------------------------------------------------------------------------------------------------------

class DiffLine(BaseModel):
    kind: Literal["same", "add", "del"]
    old: int | None = None
    new: int | None = None
    text: str


class DiffHunk(BaseModel):
    head: str
    lines: list[DiffLine]


class DiffFile(BaseModel):
    path: str
    old_path: str | None = None
    change: Literal["added", "changed", "deleted", "renamed"]
    added: int = 0
    removed: int = 0
    binary: bool = False
    #: Too long to send with the others. It comes when the file is asked for by its path.
    cut: bool = False
    #: The member who changed it last in this chat.
    member_id: str | None = None
    handle: str = ""
    hunks: list[DiffHunk] = Field(default_factory=list)


class Diff(BaseModel):
    made_id: str
    base: str
    head: str
    files: list[DiffFile]


class MadeList(BaseModel):
    made: list[Made]
    more: bool = False


# --- Asks ----------------------------------------------------------------------------------------------------------------

class AskAnswer(_In):
    version: int
    choice: str | None = Field(default=None, max_length=64)
    text: str = Field(default="", max_length=20_000)
    attachments: list[AoidotsAttachment] = Field(default_factory=list, max_length=MAX_CHAT_ATTACHMENTS)

    @model_validator(mode="after")
    def something(self) -> AskAnswer:
        if self.choice is None and not self.text.strip() and not self.attachments:
            raise ValueError("選択肢か返事を指定してください")
        return self


# --- Today and the diary ---------------------------------------------------------------------------------------------------

class DiaryRef(BaseModel):
    kind: Literal["chat", "task", "doc", "memory", "rule", "skill", "project"]
    id: str
    label: str


class DiaryEffect(BaseModel):
    label: str
    before: str | None = None
    after: str | None = None
    ref: DiaryRef | None = None
    #: The owner or somebody else changed it since, so it was left as it is.
    changed_since: bool = False


class DiaryEntry(BaseModel):
    id: str
    at: str
    kind: str
    state: Literal["doing", "done", "failed", "undone"]
    text: str
    refs: list[DiaryRef] = Field(default_factory=list)
    can_undo: bool = False
    #: Only when one line is opened.
    effects: list[DiaryEffect] = Field(default_factory=list)
    error: str | None = None


class DiaryList(BaseModel):
    entries: list[DiaryEntry]
    more: bool = False


class Look(BaseModel):
    """Work that is finished and already in use, and not looked at yet."""

    chat_id: str
    title: str
    summary: str
    unsure: str | None = None
    at: str
    made: list[Made]


class Today(BaseModel):
    asks: list[Ask]
    look: list[Look]
    look_more: int = 0
    running: list[ChatRow]
    queued: list[ChatRow]
    failed: list[ChatRow]
    diary: list[DiaryEntry]
    paused: bool = False


ChatEventKind = Literal["chat.changed", "chat.message", "chat.gone", "chat.stream", "chat.member", "chat.ask", "chat.made", "chat.diary"]


class ChatEvent(BaseModel):
    """What the WebSocket and the phone's stream carry, each to every screen of the owner. ``type`` names the filled field.

    chat.changed: the row, for any change of the chat, its members or its asks. chat.message: a new or changed message.
    chat.gone: a message was taken back. chat.stream: words of a member as they come, then the message with that
    ``run_id``. chat.member: a member as it is now. chat.ask, chat.made, chat.diary: one of them, new or changed.
    """

    type: ChatEventKind
    chat_id: str | None = None
    chat: ChatRow | None = None
    message: ChatMessage | None = None
    message_id: str | None = None
    member: ChatMember | None = None
    member_id: str | None = None
    run_id: str | None = None
    delta: str | None = None
    ask: Ask | None = None
    made: Made | None = None
    entry: DiaryEntry | None = None


class Gone(BaseModel):
    ok: Literal[True] = True


def event(kind: ChatEventKind, **values: Any) -> dict[str, Any]:
    return ChatEvent(type=kind, **values).model_dump(mode="json", exclude_none=True)
