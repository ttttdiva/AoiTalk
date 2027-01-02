"""What did the *user* actually state for a new Task?  Checked against the user's own words.

``create_task`` is called by a model.  A free model routinely fills ``project`` (and
sometimes ``end_at`` / tag arguments) with something it made up, even when the user never
said it.  A learned Task rule must stand down only for a field the user really specified,
so a model-supplied value counts as the user's only when the user's request text backs it.
The model's own ``user_specified_fields`` claim is honoured only when the request text
cannot be read at all (no chat message and no Job goal to compare with).

The request text comes from server-owned records, never from a tool argument: the turn's
persisted user message (and the two before it in the same Chat), or the Job's title/goal for
a delegated run.  ``@`` references the server already validated also count for a Project.
"""

from __future__ import annotations

import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

_PRIOR_USER_MESSAGES = 2
_MIN_TERM_LENGTH = 2

_PROJECT_SUFFIXES = ("プロジェクト", "案件", "project", "pj")
_END_STATED_RE = re.compile(
    r"(?:\d{1,2}(?::\d{2}|時(?:\d{1,2}分?)?)\s*(?:〜|~|-|ー|–|—|―|から|→)\s*\d{1,2}(?::\d{2}|時)"
    r"|まで|終了|期限|締め?切り?|\bdue\b|\bends?\b|\buntil\b|\bby\b"
    r"|\d+(?:\.\d+)?\s*(?:時間半|時間|分|hours?|hrs?|minutes?|mins?)(?!\s*(?:後|あと|前|after|later|ago)))",
    re.IGNORECASE,
)
_TAG_STATED_RE = re.compile(r"(?:タグ|(?<![a-z0-9_])tags?(?![a-z0-9_])|#[^\s#]+)", re.IGNORECASE)
_SPACE_MENTION_RE = re.compile(
    r"(?P<name>[a-z0-9][a-z0-9_\-]{0,29}|[ァ-ヶー一-龥]{1,20})\s*(?:space|スペース)", re.IGNORECASE
)
_SPACE_NAME_STOPWORDS = {
    "この", "その", "あの", "同じ", "別", "別の", "既存", "新しい", "各", "全", "the", "this", "same",
    "a", "any", "my", "your", "other", "another",
}


def _fold(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


@dataclass(frozen=True)
class UserRequest:
    """The user's words behind one ``create_task`` call (empty when unreadable)."""

    texts: tuple[str, ...] = ()
    source: str = "none"  # chat | job | none
    project_ids: frozenset[str] = frozenset()
    # Only what the user said in this very turn (the Chat message / the Job's title and goal); ``texts``
    # also holds the two messages before it.
    current: tuple[str, ...] = ()

    @property
    def readable(self) -> bool:
        return bool(self.texts)

    @property
    def blob(self) -> str:
        return "\n".join(self.texts)

    @property
    def current_blob(self) -> str:
        return "\n".join(self.current or self.texts)


def _uuid(value: Any) -> Optional[uuid.UUID]:
    if value in (None, ""):
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


async def load_user_request(session, *, turn: Any, agent_run_id: Optional[str]) -> UserRequest:
    """Read the user's request behind this tool call; never raises (unreadable -> empty)."""
    project_ids = frozenset(
        str(getattr(ref, "id", "")).casefold()
        for ref in (getattr(turn, "explicit_references", None) or ())
        if str(getattr(ref, "kind", "")).casefold() == "project" and getattr(ref, "id", "")
    )
    try:
        texts, source, current = await _read_request_texts(session, turn=turn, agent_run_id=agent_run_id)
    except Exception:  # noqa: BLE001 - a missing request text must never block Task creation
        logger.warning("Could not read the user's request for Task rule verification", exc_info=True)
        texts, source, current = [], "none", []
    return UserRequest(texts=tuple(texts), source=source, project_ids=project_ids, current=tuple(current))


async def _read_request_texts(
    session, *, turn: Any, agent_run_id: Optional[str]
) -> tuple[list[str], str, list[str]]:
    from sqlalchemy import select

    from ..memory.models import AgentRun, ConversationMessage

    message_id = _uuid(getattr(turn, "message_id", None))
    if message_id is None:
        run_id = _uuid(agent_run_id)
        run = await session.get(AgentRun, run_id) if run_id else None
        message_id = run.trigger_message_id if run is not None else None
    if message_id is not None:
        message = await session.get(ConversationMessage, message_id)
        if message is not None and message.role == "user":
            texts = [str(message.content or "")]
            prior = (
                await session.execute(
                    select(ConversationMessage)
                    .where(
                        ConversationMessage.session_id == message.session_id,
                        ConversationMessage.role == "user",
                        ConversationMessage.id != message.id,
                        ConversationMessage.created_at <= message.created_at,
                    )
                    .order_by(ConversationMessage.created_at.desc())
                    .limit(_PRIOR_USER_MESSAGES)
                )
            ).scalars().all()
            current = [text for text in texts if text.strip()]
            texts += [str(row.content or "") for row in prior]
            return [text for text in texts if text.strip()], "chat", current
    job_id = _uuid(getattr(turn, "job_id", None))
    if job_id is not None:
        from ..memory.models import KanbanCard

        card = await session.get(KanbanCard, job_id)
        if card is not None:
            texts = [text for text in (card.title, card.body) if text.strip()]
            return texts, "job", list(texts)
    return [], "none", []


def _project_terms(project: Any, refs: Iterable[str]) -> set[str]:
    """Every spelling of ``project`` the user could have typed (plus what the model passed)."""
    values: list[Any] = [getattr(project, "name", None), getattr(project, "slug", None), getattr(project, "id", None)]
    metadata = getattr(project, "project_metadata", None)
    if isinstance(metadata, dict) and isinstance(metadata.get("aliases"), list):
        values.extend(metadata["aliases"])
    values.extend(refs)
    terms: set[str] = set()
    for value in values:
        folded = _fold(value)
        if len(folded) < _MIN_TERM_LENGTH:
            continue
        terms.add(folded)
        for suffix in _PROJECT_SUFFIXES:
            if folded.endswith(suffix) and len(folded) - len(suffix) >= _MIN_TERM_LENGTH:
                terms.add(folded[: -len(suffix)].strip())
    return terms


def _term_in_text(term: str, folded: str, compact: str) -> bool:
    if term.isascii():
        pattern = r"\s*".join(re.escape(part) for part in term.split())
        return re.search(rf"(?<![a-z0-9_]){pattern}(?![a-z0-9_])", folded) is not None
    return _compact(term) in compact


def project_named_in(text: str, *, project: Any, refs: Iterable[str] = ()) -> bool:
    folded = _fold(text)
    compact = _compact(folded)
    return any(_term_in_text(term, folded, compact) for term in _project_terms(project, refs))


def text_mentions(text: str, term: str) -> bool:
    """Does ``text`` contain ``term`` (a subject such as 読書会) as the user would have typed it?"""
    folded = _fold(text)
    needle = _fold(term)
    if len(needle) < _MIN_TERM_LENGTH:
        return False
    return _term_in_text(needle, folded, _compact(folded))


def chat_may_target_named_project(turn: Any) -> bool:
    """May a Project the user named in this chat turn be the target even though the chat has no Project?

    Only the user's own chat turn qualifies: no Project selected, not a Job (Jobs and ``strict_project_scope``
    stay on exactly their Project), and no Agent other than the owner's default chat Agent.  A named Project is
    then still checked against the user's access and against their words by the callers.
    """
    from .turn_context import is_owner_chat_turn

    return not getattr(turn, "project_id", None) and is_owner_chat_turn(turn)


async def user_named_project(session, *, turn: Any, agent_run_id: Optional[str], project: Any, refs: Iterable[str] = ()) -> bool:
    """Did the user name ``project`` in their request (words, or a validated ``@`` reference)?"""
    request = await load_user_request(session, turn=turn, agent_run_id=agent_run_id)
    if str(project.id).casefold() in request.project_ids:
        return True
    return request.readable and project_named_in(request.blob, project=project, refs=refs)


async def user_named_project_id(turn: Any, user_id: uuid.UUID, reference: str) -> Optional[str]:
    """The id of the Project ``reference`` (a UUID, slug or name, any case) names, when the user named it too.

    THE one judgement every guard shares (the Agent authority guard and the tool mutation resource guard): only in
    the user's own Project-less chat (``chat_may_target_named_project``), the reference must resolve -- for a read and
    for a write -- to exactly one Project the user can see, and the user's message (or a validated ``@`` reference)
    must name that Project.  A Project the model merely chose never qualifies.  ``None``: it does not.
    """
    if not chat_may_target_named_project(turn):
        return None
    import inspect

    from ..agents.project_management.common import _resolve_project
    from ..memory.database import get_database_manager
    from .agent_run_service import get_current_agent_run_id

    raw_session = get_database_manager().get_session()
    db = await raw_session if inspect.isawaitable(raw_session) else raw_session
    try:
        found = []
        for permission in ("read", "write"):
            try:
                project = await _resolve_project(db, reference, user_id=user_id, permission=permission)
            except (ValueError, PermissionError):
                return None
            if project is None:
                return None
            found.append(project)
        if found[0].id != found[1].id:
            return None
        named = await user_named_project(
            db, turn=turn, agent_run_id=get_current_agent_run_id(), project=found[0], refs=[reference]
        )
        return str(found[0].id) if named else None
    finally:
        await db.close()


def end_stated_in(text: str) -> bool:
    return _END_STATED_RE.search(unicodedata.normalize("NFKC", text or "")) is not None


def tags_stated_in(text: str, names: Iterable[str]) -> bool:
    normalized = unicodedata.normalize("NFKC", text or "")
    if _TAG_STATED_RE.search(normalized):
        return True
    folded = normalized.casefold()
    compact = _compact(folded)
    return any(
        len(_fold(name)) >= _MIN_TERM_LENGTH and _term_in_text(_fold(name), folded, compact)
        for name in names
    )


def names_other_space(text: str, space_name: Optional[str]) -> bool:
    """True when ``text`` names a Space ("Work Space") that is not ``space_name``."""
    if not space_name:
        return False
    target = _fold(space_name)
    for match in _SPACE_MENTION_RE.finditer(unicodedata.normalize("NFKC", text or "")):
        name = _fold(match.group("name"))
        if name and name not in _SPACE_NAME_STOPWORDS and name != target:
            return True
    return False


@dataclass(frozen=True)
class TaskCallClaims:
    """What the model's ``create_task`` call asserts about the user's request."""

    project_refs: tuple[str, ...] = ()
    end_given: bool = False
    tag_names: tuple[str, ...] = ()
    tag_ids_given: bool = False
    declared: frozenset[str] = frozenset()  # the model's own ``user_specified_fields``

    @property
    def project_ref_given(self) -> bool:
        return bool(self.project_refs)


def verified_user_fields(request: UserRequest, *, project: Any, claims: TaskCallClaims) -> set[str]:
    """Fields among project / end_at / tags the user really specified for this Task."""
    fields: set[str] = set()
    blob = request.blob
    if project is not None:
        if str(project.id).casefold() in request.project_ids:
            fields.add("project")
        elif request.readable:
            if project_named_in(blob, project=project, refs=claims.project_refs):
                fields.add("project")
        elif claims.project_ref_given or "project" in claims.declared:
            # Nothing to check against: the model's explicit Project stays the user's (unchanged behaviour).
            fields.add("project")
    names = [name for name in claims.tag_names if name]
    if request.readable:
        if claims.end_given and end_stated_in(blob):
            fields.add("end_at")
        if (names or claims.tag_ids_given) and tags_stated_in(blob, names):
            fields.add("tags")
    else:
        fields |= claims.declared & {"end_at", "tags"}
    return fields
