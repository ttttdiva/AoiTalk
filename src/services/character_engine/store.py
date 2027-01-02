"""SQL ownership and replay projection for private roleplay observations.

There is one permission check for the inspector, turn builder and helper worker.
Only observations are event-sourced. The existing transcript owns the originals.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select

from ...memory.models import ConversationMessage as Message
from ...memory.models import ConversationSession as Session
from ...memory.project_repository import ProjectRepository
from ...models.ecc_models import Character
from ...native_engine import native
from ..privacy_masking_projection import is_privacy_masking_source
from .models import Binding, Event, utc_now


class EngineError(Exception):
    # The detail is written for the person in the chat (see llm.generation_error).
    user_facing = True

    def __init__(self, status: int, detail: str):
        self.status = status
        super().__init__(detail)


def conflict():
    return EngineError(409, "会話か設定が変更されました。最新の状態を確認してください。")


def encoded(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Subject:
    session_id: UUID
    owner_id: str
    character_id: UUID
    slug: str
    name: str
    group: bool


async def subjects(db, session_id: UUID, actor: str, *, write: bool = False) -> list[Subject]:
    query = select(
        Session.user_id, Session.project_id, Session.character_name,
        Session.is_group_chat, Session.group_character_names,
    ).where(Session.id == session_id, Session.deleted_at.is_(None), Session.user_id == actor)
    row = (await db.execute(query.with_for_update() if write else query)).first()
    if row is None:
        raise EngineError(404, "会話が見つかりません。")
    if row.project_id is not None:
        try:
            user_id = UUID(actor)
        except ValueError:
            raise EngineError(403, "プロジェクトを参照できません。") from None
        if not await ProjectRepository.has_permission(db, row.project_id, user_id, "write" if write else "read"):
            raise EngineError(403, "プロジェクトへのアクセス権を確認してください。")
    slugs = (row.group_character_names or []) if row.is_group_chat else [row.character_name]
    records = await db.execute(select(Character.id, Character.slug, Character.name).where(
        Character.slug.in_(slugs), Character.character_type == "roleplay", Character.is_enabled.is_(True),
    ).order_by(Character.slug))
    return [Subject(session_id, actor, c.id, c.slug, c.name, bool(row.is_group_chat)) for c in records]


async def subject(db, session_id: UUID, actor: str, character_id: UUID, *, write: bool = False) -> Subject:
    for person in await subjects(db, session_id, actor, write=write):
        if person.character_id == character_id:
            return person
    raise EngineError(404, "この会話のキャラクターが見つかりません。")


async def binding_for(db, person: Subject, *, lock: bool = False) -> Binding | None:
    query = select(Binding).where(
        Binding.session_id == person.session_id,
        Binding.character_id == person.character_id,
        Binding.owner_id == person.owner_id,
    )
    binding = (await db.execute(query.with_for_update() if lock else query)).scalar_one_or_none()
    if binding is not None:
        await attach_layers(db, binding)
    return binding


async def attach_layers(db, binding: Binding) -> Binding:
    from .layers import load

    binding.shared_layers = await load(db, binding.owner_id, binding.character_id)
    return binding


def advance(binding: Binding, expected: int, *, status="idle"):
    if binding.generation != expected:
        raise conflict()
    binding.generation += 1
    binding.updated_at = utc_now()
    binding.analysis_status = status


def active_messages(person: Subject):
    return select(Message).where(
        Message.session_id == person.session_id, Message.deleted_at.is_(None),
        or_(Message.is_active_branch.is_(True), Message.is_active_branch.is_(None)),
        Message.role.in_(["user", "assistant"]),
    )


def accepted(row: Message) -> bool:
    meta = row.message_metadata or {}
    return (
        isinstance(meta, dict) and not is_privacy_masking_source(meta)
        and not isinstance(meta.get("aoitalk_help"), dict)
        and meta.get("interrupt_receipt_status") != "pending"
        and meta.get("status") not in {"pending", "failed", "interrupted", "cancelled"}
        and not meta.get("interrupted") and not meta.get("partial")
    )


def revision(row: Message) -> int:
    # Safe to round-trip through JSON numbers. Metadata-only changes (for example,
    # a delivery receipt) do not rewrite content identity.
    text = encoded([str(row.id), str(row.parent_message_id), row.role, row.sender_id, row.content])
    return int(hashlib.sha256(text.encode()).hexdigest()[:13], 16) or 1


def corrected_revision(previous: int, generation: int) -> int:
    """Correcting an observation invalidates derived reflections even if original text did not change."""
    key = f"corrected:{previous}:{generation}"
    return int(hashlib.sha256(key.encode()).hexdigest()[:13], 16) or 1


# Event kinds outside the evidence of attendance (attendance.ts wasPresent, chatOrchestrator ce_eligible).
# LEGACY: this speaker's explicit backfill of a row without recorded attendance. It follows the
# current roster and records no attendance, so the row stays unrecorded for the other speakers.
LEGACY = "legacy"
# PAUSED: a row the speaker heard while the engine was paused (ce_eligible = 0). It stays in the
# speaker's dialogue but never becomes evidence, an analysis input or a backfill candidate.
PAUSED = "paused"


async def unrecorded(db, binding: Binding, *, before: Message | None = None,
                     evidence: bool = False) -> list[Message]:
    """Accepted rows of the active branch without recorded attendance of any speaker.

    The original keeps ce_participants NULL until the engine records a reply; such a
    row follows the current roster (wasPresent). Recorded attendance stays strict.
    evidence (an explicit backfill) also skips rows heard while paused (ce_eligible = 0).
    """
    if not binding.read_policy().present:
        return []
    recorded = select(Event.message_id).where(
        Event.session_id == binding.session_id, Event.message_id == Message.id,
        Event.kind.not_in([LEGACY] if evidence else [LEGACY, PAUSED]))
    mine = select(Event.message_id).where(
        Event.session_id == binding.session_id, Event.character_id == binding.character_id,
        Event.message_id == Message.id)
    query = select(Message).where(
        Message.session_id == binding.session_id, Message.deleted_at.is_(None),
        or_(Message.is_active_branch.is_(True), Message.is_active_branch.is_(None)),
        Message.role.in_(["user", "assistant"]), ~recorded.exists(), ~mine.exists(),
    )
    if before is not None:
        query = query.where(Message.id != before.id, Message.created_at <= before.created_at)
    rows = (await db.scalars(query.order_by(Message.created_at, Message.id))).all()
    return [row for row in rows if accepted(row)]


async def paused(db, binding: Binding, *, before: Message | None = None) -> list[Message]:
    """Accepted rows this speaker heard while paused (PAUSED events of the same revision)."""
    query = select(Event, Message).join(Message, Message.id == Event.message_id).where(
        Event.session_id == binding.session_id, Event.character_id == binding.character_id,
        Event.kind == PAUSED, Message.deleted_at.is_(None),
        or_(Message.is_active_branch.is_(True), Message.is_active_branch.is_(None)),
    )
    if before is not None:
        query = query.where(Message.id != before.id, Message.created_at <= before.created_at)
    rows = (await db.execute(query.order_by(Message.created_at, Message.id))).all()
    return [row for event, row in rows if accepted(row) and event.revision == revision(row)]

# Per-message character tool facts: searches the speaker read ("tools"), a request
# for the owner's agents ("delegation") and the results delivered with a user turn
# ("results"). A later observation of the same message carries them forward.
# "attachments" keeps the text attachments of a user message the speaker witnessed
# (buildPromptContentWithAttachments), so only a present speaker re-reads them.
TOOL_KEYS = ("tools", "delegation", "results", "attachments")


def observe(db, binding: Binding, row: Message, kind: str, analysis: dict | None = None, *, batch=None, reply=None,
            recall=None, extra=None):
    event = Event(
        session_id=binding.session_id, character_id=binding.character_id,
        message_id=row.id, revision=revision(row), generation=binding.generation,
        kind=kind, created_at=utc_now(),
    )
    payload = {"analysis": analysis, "vellium": batch, "reply": reply}
    if recall:
        payload["recall"] = recall
    payload.update({key: value for key, value in (extra or {}).items() if key in TOOL_KEYS and value})
    event.save(binding, payload)
    db.add(event)


@dataclass(frozen=True)
class Member:
    character_id: UUID
    name: str
    present: bool


async def _roster(db, binding: Binding) -> tuple[list[Member], str]:
    """pipeline.ts chatParticipants with the owner's attendance, and the speaker's own card text."""
    room = (await db.execute(select(Session.is_group_chat, Session.group_character_names)
                             .where(Session.id == binding.session_id))).first()
    slugs = (room.group_character_names or []) if room is not None and room.is_group_chat else []
    characters = (await db.execute(select(
        Character.id, Character.name, Character.personality_summary, Character.description,
    ).where(or_(Character.slug.in_(slugs), Character.id == binding.character_id)))).all()
    own = next((row for row in characters if row.id == binding.character_id), None)
    card = (own.personality_summary or own.description or "") if own else ""
    if not slugs:
        return [], card
    others = (await db.scalars(select(Binding).where(
        Binding.session_id == binding.session_id, Binding.owner_id == binding.owner_id,
        Binding.character_id != binding.character_id))).all()
    away = {row.character_id for row in others if not (await attach_layers(db, row)).read_policy().present}
    return [Member(row.id, row.name, row.id not in away) for row in characters], card


@dataclass
class Snapshot:
    request: dict[str, Any]
    originals: dict[str, Message]
    changes: list[dict[str, Any]]
    batches: dict[str, dict]
    replies: dict[str, str]
    recalls: dict[str, dict]
    extras: dict[str, dict] = field(default_factory=dict)
    # Backfilled rows without recorded attendance, visible through the current roster.
    legacy: set[str] = field(default_factory=set)
    # A group chat's characters; empty in a chat with one character.
    roster: list[Member] = field(default_factory=list)
    card: str = ""

    def kind(self, key: str, kind: str) -> str:
        """A write on a legacy row must not become an attendance record of this speaker."""
        return LEGACY if key in self.legacy else kind

    def project(self):
        return json.loads(native().project_character(encoded(self.request)))


async def snapshot(db, binding: Binding, *, query: str = "", before: Message | None = None,
                   path: set[UUID] | None = None) -> Snapshot:
    """Join newest revisions to authorized, visible source rows. Missing attendance is not consent.

    ``path`` replaces the active branch with one explicit ancestry (a fork source).
    """
    policy = binding.read_policy()
    on_path = (Message.id.in_(path) if path is not None
               else or_(Message.is_active_branch.is_(True), Message.is_active_branch.is_(None)))
    latest = select(
        Event.message_id,
        func.max(Event.generation).label("generation"),
        func.count().label("versions"),
    ).where(
        Event.session_id == binding.session_id,
        Event.character_id == binding.character_id,
        Event.kind != PAUSED,
    ).group_by(Event.message_id).subquery()
    records = await db.execute(
        select(Event, Message, latest.c.versions)
        .join(latest, and_(latest.c.message_id == Event.message_id, latest.c.generation == Event.generation))
        .join(Message, Message.id == Event.message_id)
        .where(
            Event.session_id == binding.session_id,
            Event.character_id == binding.character_id,
            Event.kind != PAUSED,
            Message.session_id == binding.session_id,
            Message.deleted_at.is_(None),
            on_path,
            Message.role.in_(["user", "assistant"]),
        )
        .order_by(Message.created_at, Message.id)
    )
    turns = []
    originals = {}
    batches = {}
    replies = {}
    recalls = {}
    extras = {}
    changes = []
    character_id = str(binding.character_id)
    scope = {"owner_id": binding.owner_id, "conversation_id": str(binding.session_id)}
    entries = records.all()
    legacy = set()
    if policy.engine == "vellium" and not policy.present:
        # A backfilled row without recorded attendance follows the current roster.
        entries = [item for item in entries if item[0].kind != LEGACY]
    if policy.engine == "vellium":
        # A witnessed user message becomes evidence only with the speaker's accepted
        # reply. Ignore orphaned requests even when a newer turn follows deletion.
        # Match each group using the original response ID,
        # independently from later corrections to either message.
        paired = set()
        # A regenerated reply variant answers the same user message (replyVariants.ts): the
        # selected variant pairs it even when the latest observation names another variant.
        answered = set()
        for event, row, _ in reversed(entries):
            if before is not None and (row.id == before.id or row.created_at is None
                                       or before.created_at is None or row.created_at > before.created_at):
                continue
            if not accepted(row) or event.revision != revision(row):
                continue
            if row.role == "assistant":
                paired.add(str(row.id))
                answered.add(str(row.parent_message_id))
    for event, row, versions in entries:
        if before is not None and (row.id == before.id or row.created_at is None
                                   or before.created_at is None or row.created_at > before.created_at):
            continue
        if not accepted(row) or event.revision != revision(row):
            continue
        key = str(row.id)
        payload = event.read(binding)
        if event.kind == LEGACY:
            legacy.add(key)
        if (policy.engine == "vellium" and row.role == "user" and payload.get("reply")
                and payload["reply"] not in paired and key not in answered):
            continue
        if payload.get("reply"):
            replies[key] = payload["reply"]
        if row.role == "assistant" and payload.get("recall"):
            recalls[key] = payload["recall"]
        if tool_facts := {name: payload[name] for name in TOOL_KEYS if payload.get(name)}:
            extras[key] = tool_facts
        analysis = payload.get("analysis")
        if payload.get("vellium") is not None:
            batches[key] = payload["vellium"]
        if analysis and analysis["character_id"] != character_id:
            raise conflict()
        # The encrypted observation may carry a later owner-corrected revision.
        # Event.revision independently authenticates the underlying original.
        source_revision = analysis["source_revision"] if analysis else event.revision
        originals[key] = row
        turns.append({
            "scope": scope, "message_id": key, "revision": source_revision, "minute": len(turns),
            "status": "accepted", "present": [character_id], "analyses": [analysis] if analysis else [],
        })
        changes.append({
            # A backfilled row without recorded attendance is a baseline (never auto-analyzed).
            "message_id": key, "revision": source_revision, "generation": event.generation,
            "kind": "baseline" if key in legacy else event.kind, "versions": versions, "role": row.role,
            "created_at": event.created_at.isoformat() + "Z",
            "pinned": bool(analysis and analysis.get("pinned")), "forgotten": bool(analysis and analysis.get("forgotten")),
        })
    # In-place branch changes and forks project only the sources on this path.
    # A changed sequence also invalidates a pending helper's opaque Rust ticket.
    roster, card = await _roster(db, binding) if policy.engine == "vellium" else ([], "")
    branch = encoded([(t["message_id"], t["revision"]) for t in turns])
    scope["branch_id"] = hashlib.sha256(branch.encode()).hexdigest()
    return Snapshot({
        "scope": scope,
        # Character cards (including signed adopted revisions) remain with the existing prompt builder.
        "profile": {
            "character_id": character_id, "persona": "", "traits": policy.traits,
            "locked_traits": policy.locked_traits, "development_enabled": policy.development_enabled,
        },
        "enabled": policy.enabled, "budget_chars": policy.budget_chars, "turns": turns,
        "query": query[:1800],
    }, originals, changes, batches, replies, recalls, extras, legacy, roster, card)
