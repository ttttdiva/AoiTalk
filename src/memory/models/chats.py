"""A chat about one piece of work: who takes part, what each of them has still to read, and what came of it.

The words themselves are ``ConversationMessage`` rows of a ``ConversationSession`` whose context["surface"] is "chat".
The work's own state (queued … done) is the ``KanbanCard`` with that ``chat_id``.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID

from .base import Base, _encrypted_text_property


def _id() -> Column:
    return Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _chat() -> Column:
    return Column(UUID(as_uuid=True), ForeignKey("conversation_sessions.id", ondelete="CASCADE"), nullable=False)


def _member(**options) -> Column:
    return Column(UUID(as_uuid=True), ForeignKey("chat_members.id", ondelete="SET NULL"), nullable=True, **options)


def _message(**options) -> Column:
    return Column(UUID(as_uuid=True), ForeignKey("conversation_messages.id", ondelete="CASCADE"), **options)


class ChatRequest(Base):
    """A retry of a start, including another request for a task already open."""

    __tablename__ = "chat_requests"

    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    client_message_id = Column(String(200), primary_key=True)
    fingerprint = Column(String(64), nullable=False)
    chat_id = _chat()


class ChatMember(Base):
    """Someone who works in the chat. The owner is not a row."""

    __tablename__ = "chat_members"

    id = _id()
    chat_id = _chat()
    #: What the others call it: @Codex. Without spaces, and one of a kind in its chat.
    handle = Column(String(64), nullable=False)
    #: aoidots, worker, or window: a CLI the owner opened elsewhere, which reads when it asks.
    kind = Column(String(16), nullable=False, default="worker")
    #: Who answers for the chat as a whole. Exactly one.
    lead = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: What it looks after here, in a few words.
    purpose = Column(Text, nullable=False, default="", server_default=text("''"))
    #: implement, verify, research … and how hard: what the choice of a model is made from.
    role = Column(String(32), nullable=True)
    difficulty = Column(String(16), nullable=True)
    #: Named by somebody: a key of aoidots_external.LABELS and a model. Empty: AoiTalk chooses.
    assignee = Column(String(32), nullable=True)
    wanted_model = Column(String(200), nullable=True)
    #: Who does its turns now, and how that was chosen.
    route = Column(JSON, nullable=True)
    choice = Column(JSON, nullable=True)
    #: Where it works. Several members share one folder unless a member got a checkout of its own.
    folder = Column(Text, nullable=True)
    worktree = Column(JSON, nullable=True)
    #: Whether it changes files there. Only one such member of a folder runs at a time.
    writes = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    #: What its own session is found again by. Only the worker and the folder that made it can go on with it.
    native_session = Column(JSON, nullable=True)
    #: resting, ready (it has something to read), running, waiting (for room at ``waits_until``), stopped (by the owner).
    state = Column(String(16), nullable=False, default="resting", server_default=text("'resting'"))
    waits_until = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    turns = Column(Integer, nullable=False, default=0, server_default=text("0"))
    #: Routes already tried for what it reads now, those that broke off, and other notes of the engine.
    options = Column(JSON, nullable=False, default=dict, server_default=text("'{}'"))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("chat_id", "handle", name="uq_chat_members_handle"),
        Index("uq_chat_members_lead", "chat_id", unique=True, postgresql_where=text("lead")),
        Index("ix_chat_members_state", "state"),
    )


class ChatTurn(Base):
    """One time a member works: from what starts it to what came of it. Another route in between is only another run.

    Everything that has to happen next is read from these columns, never from memory, so a restart goes on by looking
    again. That a turn is over (``ended``) and that its outcome is taken in (``settled``) are two things.
    """

    __tablename__ = "chat_turns"

    id = _id()
    chat_id = _chat()
    member_id = Column(UUID(as_uuid=True), ForeignKey("chat_members.id", ondelete="CASCADE"), nullable=False)
    #: The folder it may change, in one spelling. The database lets only one turn have it until the outcome is taken in.
    place = Column(String(1000), nullable=True)
    #: starting, running, ended, settled; unsure: its process is gone and nobody knows yet how far it came.
    state = Column(String(16), nullable=False, default="starting", server_default=text("'starting'"))
    #: One line: what it does now.
    doing = Column(String(300), nullable=True)
    #: The AgentRun going on, or the last one.
    run_id = Column(UUID(as_uuid=True), nullable=True)
    #: Somebody asked this turn to stop. A later turn of the member is not meant.
    stop_at = Column(DateTime, nullable=True)
    #: done, failed, limited, stopped, interrupted.
    outcome = Column(String(16), nullable=True)
    error = Column(Text, nullable=True)
    #: What ``made.after_turn`` compares with, and the message the turn ended with.
    before = Column(JSON, nullable=True)
    message_id = Column(UUID(as_uuid=True), ForeignKey("conversation_messages.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    settled_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("uq_chat_turns_open", "member_id", unique=True, postgresql_where=text("state <> 'settled'")),
        Index("uq_chat_turns_place", "place", unique=True, postgresql_where=text("state <> 'settled' AND place IS NOT NULL")),
        Index("ix_chat_turns_chat", "chat_id", "created_at"),
        Index("ix_chat_turns_run", "run_id"),
    )


class ChatInput(Base):
    """Words handed to a worker under one id. The id goes with them, so what the worker kept can be compared with it."""

    __tablename__ = "chat_inputs"

    id = _id()
    turn_id = Column(UUID(as_uuid=True), ForeignKey("chat_turns.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id = Column(UUID(as_uuid=True), nullable=True)
    #: start, or steer: handed over while the turn was going on.
    kind = Column(String(8), nullable=False, default="start")
    #: sending, read, unread (it never got there: safe to hand over again), unsure (never handed over again unseen).
    state = Column(String(16), nullable=False, default="sending", server_default=text("'sending'"))
    #: The worker's own name for it: a turn, an admission, a line of its record.
    receipt = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    settled_at = Column(DateTime, nullable=True)


class ChatDelivery(Base):
    """One message for one member. Written in the transaction that writes the message, so that none is lost."""

    __tablename__ = "chat_deliveries"

    id = _id()
    chat_id = _chat()
    message_id = _message(nullable=False)
    member_id = Column(UUID(as_uuid=True), ForeignKey("chat_members.id", ondelete="CASCADE"), nullable=False)
    #: Whether it starts the member. Otherwise it is read with the next thing that does.
    now = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: Read before everything else: something was decided.
    first = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: Kept from an independent member until it has said its own first word.
    held = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: pending, claimed (part of ``input_id``, which has not proved yet that it was read), heard.
    state = Column(String(16), nullable=False, default="pending", server_default=text("'pending'"))
    input_id = Column(UUID(as_uuid=True), ForeignKey("chat_inputs.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    heard_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("message_id", "member_id", name="uq_chat_deliveries_once"),
        Index("ix_chat_deliveries_member", "member_id", "state"),
        Index("ix_chat_deliveries_chat", "chat_id"),
    )


class ChatDecision(Base):
    """Something settled for the rest of the chat. A later one replaces it; the text is never changed in place."""

    __tablename__ = "chat_decisions"

    id = _id()
    chat_id = _chat()
    _text = Column("text", Text, nullable=False)
    text = _encrypted_text_property("_text", "chat_decisions.text")
    refs = Column(JSON, nullable=True)
    #: None: the owner.
    member_id = _member()
    replaced_by = Column(UUID(as_uuid=True), ForeignKey("chat_decisions.id", ondelete="SET NULL"), nullable=True)
    #: Taken back without another in its place.
    withdrawn_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_chat_decisions_chat", "chat_id", "created_at"),)


class ChatAsk(Base):
    """Something only the owner can settle. The work of whoever asked stands still until then."""

    __tablename__ = "chat_asks"

    id = _id()
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    chat_id = _chat()
    member_id = _member()
    #: The same question of the same source is one row: a question asked again after a restart, a login of one site.
    key = Column(String(255), nullable=False)
    #: choice, text, login or permission.
    kind = Column(String(16), nullable=False)
    _question = Column("question", Text, nullable=False)
    question = _encrypted_text_property("_question", "chat_asks.question")
    #: What is already done and what waits for the answer.
    _about = Column("about", Text, nullable=False, default="")
    about = _encrypted_text_property("_about", "chat_asks.about")
    #: [{"id", "label", "detail", "recommended"}]. A login has {"url"} in ``target`` instead.
    choices = Column(JSON, nullable=True)
    target = Column(JSON, nullable=True)
    refs = Column(JSON, nullable=True)
    #: open, answered, withdrawn.
    state = Column(String(16), nullable=False, default="open", server_default=text("'open'"))
    #: Grows with every change. An answer names the one it saw; the first one counts.
    version = Column(Integer, nullable=False, default=1, server_default=text("1"))
    _answer = Column("answer", Text, nullable=True)
    answer = _encrypted_text_property("_answer", "chat_asks.answer")
    choice = Column(String(64), nullable=True)
    #: The message the answer became, once its member has read it the answer can no longer be taken back.
    message_id = _message(nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    answered_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("chat_id", "key", name="uq_chat_asks_key"),
        Index("ix_chat_asks_owner", "owner_id", "state", "created_at"),
    )


class ChatMade(Base):
    """A version of something made in the chat. It can be looked at after its folder is gone."""

    __tablename__ = "chat_made"

    id = _id()
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    chat_id = _chat()
    member_id = _member()
    message_id = _message(nullable=True)
    #: diff, screen (a page or a picture of one), image, file, doc, link.
    kind = Column(String(16), nullable=False)
    #: Versions of one thing share a key: a path, a node, the diff of the chat.
    key = Column(String(512), nullable=False)
    version = Column(Integer, nullable=False, default=1, server_default=text("1"))
    title = Column(String(255), nullable=False)
    #: diff: {repository, base, head, files, added, removed}. The rest: {path|node_id|url, mime, size, width, height}.
    data = Column(JSON, nullable=False, default=dict)
    #: What its maker did not check.
    unsure = Column(Text, nullable=True)
    #: {"branch", "commits": [from, to], "live": when it went live, "error"} once it was brought in.
    landed = Column(JSON, nullable=True)
    #: None, undoing, undone, failed; and what it took.
    undo_state = Column(String(16), nullable=True)
    undo = Column(JSON, nullable=True)
    seen_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("chat_id", "key", "version", name="uq_chat_made_version"),
        Index("ix_chat_made_owner", "owner_id", "created_at"),
    )


class DayEntry(Base):
    """One line of AoiDots' diary: what it did by itself while nobody asked."""

    __tablename__ = "day_entries"

    id = _id()
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    #: The occasion. The same one is never done or written twice.
    key = Column(String(255), nullable=False)
    #: tidy, tasks, docs, skills, projects, quota, unstick, morning.
    kind = Column(String(16), nullable=False)
    #: doing, done, failed, undone.
    state = Column(String(16), nullable=False, default="doing", server_default=text("'doing'"))
    _text = Column("text", Text, nullable=False, default="")
    text = _encrypted_text_property("_text", "day_entries.text")
    #: What the line opens: [{"kind", "id", "label"}].
    refs = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    at = Column(DateTime, nullable=False, default=datetime.utcnow)
    ended_at = Column(DateTime, nullable=True)
    undone_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("owner_id", "key", name="uq_day_entries_key"),
        Index("ix_day_entries_owner_at", "owner_id", "at"),
    )


class DayEffect(Base):
    """One change a diary line stands for, with what it takes to put it back."""

    __tablename__ = "day_effects"

    id = _id()
    entry_id = Column(UUID(as_uuid=True), ForeignKey("day_entries.id", ondelete="CASCADE"), nullable=False)
    #: What was changed: task, doc, memory, rule, skill, conversation, project.
    target = Column(String(16), nullable=False)
    target_id = Column(String(255), nullable=False)
    label = Column(String(255), nullable=False, default="", server_default=text("''"))
    #: Encrypted JSON of the fields as they were and as they became. Later changes by the owner are never overwritten.
    _before = Column("before", Text, nullable=True)
    before = _encrypted_text_property("_before", "day_effects.before")
    _after = Column("after", Text, nullable=True)
    after = _encrypted_text_property("_after", "day_effects.after")
    #: None, undone, changed_since.
    undo_state = Column(String(16), nullable=True)

    __table_args__ = (Index("ix_day_effects_entry", "entry_id"),)


class LibrarianReadMessage(Base):
    """One user utterance the librarian has finished reading for memory extraction.

    The ledger is keyed by message id (with the utterance's updated_at at read
    time), not by a timestamp cursor: a message saved late, or edited after
    being read, is picked up again, and a read message is never read twice.
    No foreign key on purpose: utterances are soft-deleted, and an orphan row
    is harmless because selection always starts from the messages.
    """

    __tablename__ = "librarian_read_messages"

    message_id = Column(UUID(as_uuid=True), primary_key=True)
    session_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    user_id = Column(String(100), nullable=False, index=True)
    #: coalesce(message.updated_at, message.created_at) when last read.
    message_updated_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=False, default=datetime.utcnow)
