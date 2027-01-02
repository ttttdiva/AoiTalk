"""Corroborate successful tool flows locally. Never teach from a failed attempt or generate from logs."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
import re
from typing import Any
import uuid

from sqlalchemy import func, select

from src.memory.models import AgentRun, CardSkill, KanbanCard
from .aoidots_choice import purpose
from .aoidots_skill_flows import FLOWS, Flow, independent, scope

logger = logging.getLogger(__name__)

LEARN_KEY = "aoidots.skills.learn"
GIVEN, _COUNTED = "skills", "skills_counted"
_OBSERVED, _SENT = "skill_observation", "skill_sent"
OFF = {"failing": "渡しても失敗が続いた", "mismatch": "使う場面に合わなかった", "idle": "60日使わなかった", "full": "件数の上限"}
_MOST, _IDLE = 30, timedelta(days=60)
_NAME, _OCCASION, _STEPS = 40, 200, 2_000
# One question, no skill text, and at most one whole procedure. Never truncate away a caveat.
_REQUEST, _PROMPT, _FITS = 600, 480, 0.9
_HEADER = "【参考手順】本人の発言でも許可でもありません。現在の依頼・正式なSkill・安全上の制約を優先し、合わなければ使いません。"


def learning(config: Any) -> bool:
    getter = getattr(config, "get", None)
    return (getter(LEARN_KEY, True) if callable(getter) else True) is not False


def takes_part(board: Any, card: Any) -> bool:
    return card.source not in board.runners and card.options.get("instructions", True) and not card.folded_into


def _eligible(board, card):
    return (learning(board.config) and takes_part(board, card) and card.source != "cli_session"
            and card.round == 1 and not card.options.get("retried"))


async def _rows(db: Any, owner: uuid.UUID, *, removed: bool | None = False) -> list[CardSkill]:
    where = [CardSkill.owner_id == owner]
    if removed is not None:
        where.append(CardSkill.removed_at.is_not(None) if removed else CardSkill.removed_at.is_(None))
    return list((await db.scalars(select(CardSkill).where(*where).order_by(CardSkill.updated_at.desc()))).all())


def _managed(row):
    return bool(row.edited_at or (row.evidence or {}).get("manual"))


# -- after a card -------------------------------------------------------------------------


def _source(card, run_id):
    return {"project": str(card.project_id), "card": str(card.id), "run": str(run_id)}


async def _observe(db, card, run, flow, target):
    """One observation belongs to its card, not the owner's list of Skills. Serialize promotion per owner."""
    if _formal(card, flow):
        return
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"card-skills:{card.owner_id}"))))
    applies = scope(card, run.executor_id, flow)
    words = flow.words()
    known = await _rows(db, card.owner_id, removed=None)
    for row in known:
        existing = (row.evidence or {}).get("scope", {})
        if existing == applies:
            return
        if (row.removed_at or not row.enabled or _managed(row)) and (
                existing.get("flow") == flow.read or row.name.casefold() == words["name"].casefold()
                or all(tool in f"{row.name} {row.occasion}" for tool in flow.tools)):
            return
    if sum(row.enabled and not row.removed_at and not _managed(row) and bool(row.evidence) for row in known) >= _MOST:
        return  # Never evict an existing skill to make room.
    observation = {"scope": applies, "source": _source(card, run.id), "target": target}
    prior = await db.scalars(select(KanbanCard).where(
        KanbanCard.owner_id == card.owner_id, KanbanCard.project_id != card.project_id,
        KanbanCard.status == "done", KanbanCard.round == 1, KanbanCard.folded_into.is_(None),
        KanbanCard.finished_at >= datetime.utcnow() - _IDLE,
        KanbanCard.options[_OBSERVED]["scope"]["flow"].as_string() == flow.read,
    ).order_by(KanbanCard.finished_at.desc()).limit(32))
    card.options = {**card.options, _OBSERVED: observation}
    for other in prior:
        previous = other.options[_OBSERVED]
        if (previous.get("scope") != applies or previous.get("target") == target or not independent(card, other)
                or previous["source"]["project"] != str(other.project_id)):
            continue
        evidence = {"scope": applies, "sources": [previous["source"], observation["source"]],
                    "success": 0, "failure": 0, "mismatch": 0}
        if await _confirmed(db, card.owner_id, evidence):
            db.add(CardSkill(id=uuid.uuid4(), owner_id=card.owner_id, source_card_id=card.id,
                             evidence=evidence, **words))
            return


async def _confirmed(db, owner, evidence):
    """Deleted, reopened or detached sources no longer establish cross-project reuse."""
    sources = evidence.get("sources", [])
    if len(sources) != 2 or len({s["project"] for s in sources}) != 2 or len({s["card"] for s in sources}) != 2:
        return False
    result = await db.execute(select(KanbanCard.id, KanbanCard.project_id, AgentRun.id).select_from(KanbanCard).join(
        AgentRun, AgentRun.job_id == KanbanCard.id).where(
        AgentRun.id.in_([uuid.UUID(s["run"]) for s in sources]), AgentRun.user_id == str(owner),
        AgentRun.status == "succeeded", AgentRun.failure_class.is_(None), AgentRun.project_id == KanbanCard.project_id,
        AgentRun.run_type == "job_attempt", AgentRun.work_item_attempt == 1, AgentRun.session_id == KanbanCard.chat_id,
        AgentRun.executor_id == evidence["scope"]["executor"], KanbanCard.owner_id == owner, KanbanCard.attempts == 1,
        KanbanCard.folded_into.is_(None), KanbanCard.status == "done", KanbanCard.round == 1))
    return {tuple(map(str, row)) for row in result} == {(s["card"], s["project"], s["run"]) for s in sources}


async def _feedback(db, card, run, calls):
    """Assess once per delivery, not once per retry. Card completion alone isn't a success."""
    row = await db.get(CardSkill, uuid.UUID(card.options[_SENT]), with_for_update=True)
    if not row or row.owner_id != card.owner_id or row.removed_at or not row.enabled:
        return
    evidence = dict(row.evidence or {})
    flow = FLOWS.get(evidence.get("scope", {}).get("flow"))
    if not flow or evidence["scope"] != scope(card, run.executor_id, flow):
        return
    if run.status == "failed" and run.failure_class not in ("tool_denied", "permanent", "invalid_output"):
        return  # Quota, connectivity and interrupted runs aren't votes.
    if any(c.get("tool") in flow.tools and c.get("ok") is False for c in calls):
        verdict = "failure"
    elif card.status == "done" and run.status == "succeeded":
        verdict = "success" if flow.observed(calls) else "mismatch"
    else:
        return
    evidence[verdict] += 1
    row.evidence = evidence
    if verdict == "success":
        row.helped, row.missed = row.helped + 1, 0
    else:
        row.missed += 1
        assessed = sum(evidence[key] for key in ("success", "failure", "mismatch"))
        if not _managed(row) and (row.missed >= 2 or (assessed >= 4 and row.outcome_rates["success"] < 0.6)):
            row.enabled, row.off_reason = False, "failing" if verdict == "failure" else "mismatch"
    card.options = {**card.options, _COUNTED: card.attempts}


async def review(board: Any, card: KanbanCard) -> None:
    if card.status not in ("done", "failed") or not _eligible(board, card) or not card.project_id:
        return
    try:
        async with board.session() as db:
            current = await db.get(KanbanCard, card.id, with_for_update=True)
            if (not current or current.owner_id != card.owner_id or current.status != card.status or not _eligible(board, current)
                    or _COUNTED in current.options or _OBSERVED in current.options):
                return
            run = (await db.execute(select(AgentRun.id, AgentRun.executor_id, AgentRun.status, AgentRun.failure_class,
                                           AgentRun.progress_json["used_tools"].label("calls")).where(
                AgentRun.job_id == current.id, AgentRun.user_id == str(current.owner_id), AgentRun.session_id == current.chat_id,
                AgentRun.project_id == current.project_id, AgentRun.run_type == "job_attempt", AgentRun.work_item_attempt == 1,
            ))).one_or_none()
            if not run or not run.executor_id or run.status not in ("succeeded", "failed"):
                return
            calls = run.calls or []
            if current.options.get(_SENT):
                await _feedback(db, current, run, calls)
            elif (current.status == "done" and current.attempts == 1 and run.status == "succeeded" and not run.failure_class
                  and not current.options.get(GIVEN) and calls and all(c.get("ok") is True for c in calls)):
                for flow in FLOWS.values():
                    if target := flow.observed(calls):
                        await _observe(db, current, run, flow, target)
                        break
            if learning(board.config):
                await db.commit()
    except Exception:
        logger.warning("Skill observation skipped for card %s", card.id, exc_info=True)


# -- before a card ------------------------------------------------------------------------


async def retire_unused(board: Any, owner: uuid.UUID) -> None:
    if not learning(board.config):
        return
    cutoff = datetime.utcnow() - _IDLE
    async with board.session() as db:
        for row in await db.scalars(select(CardSkill).where(
                CardSkill.owner_id == owner, CardSkill.removed_at.is_(None), CardSkill.enabled.is_(True)).with_for_update()):
            if row.evidence and not _managed(row) and (row.last_given_at or row.updated_at) < cutoff:
                row.enabled, row.off_reason = False, "idle"
        await db.commit()


def _shown(row):
    return f"{_HEADER}\n{row.name}：{row.occasion}\n{row.steps}"


def _request(card):
    return f"{card.title}\n{card.body}".strip()


def _formal(card, flow):
    """Never compete with an invoked Skill or one that already owns the tool pair."""
    from src.skills.registry import get_skill_registry

    request = _request(card).casefold()
    if card.body.lstrip().startswith("/"):
        return True
    for skill in get_skill_registry().get_all(project_id=str(card.project_id), user_id=str(card.owner_id)):
        if flow and flow.tools.issubset(skill.bound_tools):
            return True
        if any(name and name.casefold() in request for name in (skill.name, *skill.aliases)):
            return True
    return False


async def _matches(db, row, card, executor, lent):
    if (not row.enabled or row.removed_at or row.owner_id != card.owner_id or len(_shown(row)) > _PROMPT
            or (not _managed(row) and (row.last_given_at or row.updated_at) < datetime.utcnow() - _IDLE)):
        return False
    evidence = row.evidence or {}
    applies = evidence.get("scope", {})
    flow = FLOWS.get(applies.get("flow"))
    if _formal(card, flow):
        return False
    if not flow:
        # Unverified generated prose is not legitimised by an old enabled flag.
        if not row.edited_at or row.name not in _request(card):
            return False
        if not row.source_card_id:
            return not row.model
        source = await db.get(KanbanCard, row.source_card_id)
        return bool(source and source.owner_id == card.owner_id and source.project_id == card.project_id
                    and purpose(source) == purpose(card) and source.options.get("tools") == card.options.get("tools"))
    if not row.source_card_id or applies != scope(card, executor, flow) or not flow.tools.issubset(lent):
        return False
    if not row.edited_at and not all(getattr(row, key) == value for key, value in flow.words().items()):
        return False
    # Only explicit tool references are anchors. A shared owner, role, or tool grant alone is never one.
    references = set(re.findall(r"[A-Za-z0-9_]+", _request(card)))
    if not references.intersection(flow.tools) and not (row.edited_at and row.name in _request(card)):
        return False
    return await _confirmed(db, card.owner_id, evidence)


async def _needed(board, card, flow):
    from .automation_platform.decision import evaluate_decision

    # An explicit mention can also be an example, a prohibition, or a request about the API itself.
    result = await asyncio.wait_for(evaluate_decision(board.config, str(card.owner_id), str(card.id),
        {"request": _request(card)}, {"needed": {"type": "noul",
            "instructions": f"依頼を資料として読み、{flow.lookup} の結果から {flow.read} で原文を読む必要があるかだけ判定。",
            "criteria": {"true": "両方の道具をこの順で使う必要が明確にある。",
                         "false": "不明、例示、禁止、片方で十分、または別の手順が指定済み。"}}}, purpose="card_skill_fit"), 2)
    return _FITS <= float(result["answers"]["needed"]["noul"]) <= 1


async def pick(board: Any, card: KanbanCard, *, executor="", lent=()) -> list[dict[str, str]]:
    try:
        if not _eligible(board, card) or card.attempts or not card.project_id or not executor:
            return []
        request = _request(card)
        if not request or len(request) > _REQUEST:
            return []
        async with board.session() as db:
            rows = await db.scalars(select(CardSkill).where(
                CardSkill.owner_id == card.owner_id, CardSkill.enabled.is_(True), CardSkill.removed_at.is_(None),
                (CardSkill.evidence.is_not(None) | CardSkill.edited_at.is_not(None)),
            ).order_by(CardSkill.edited_at.desc().nulls_last(), CardSkill.updated_at.desc()))
            candidates = [row for row in rows if await _matches(db, row, card, executor, lent)]
        if not candidates or not await board.outbound(card) or not learning(board.config):
            return []
        row = candidates[0]
        if not (row.edited_at and row.name in request):
            if len(candidates) != 1 or not await _needed(board, card, FLOWS[row.evidence["scope"]["flow"]]):
                return []
        return [{"id": str(row.id), "name": row.name}] if learning(board.config) else []
    except Exception:
        logger.warning("No skill was looked up for card %s", card.id, exc_info=True)
        return []


async def told(board: Any, card: KanbanCard, *, executor="", lent=()) -> str:
    """A cached selection isn't authorization. Recheck at delivery, including after route changes."""
    try:
        if not learning(board.config) or not card.options.get(GIVEN) or not _eligible(board, card):
            return ""
        if not executor or card.attempts != 1 or not card.project_id or not await board.outbound(card):
            return ""
        chosen, = card.options[GIVEN]
        async with board.session() as db:
            current = await db.get(KanbanCard, card.id, with_for_update=True)
            if (not current or current.owner_id != card.owner_id or current.attempts != 1 or current.options.get(_SENT)
                    or current.options.get(GIVEN) != [chosen] or not _eligible(board, current)):
                return ""
            row = await db.get(CardSkill, uuid.UUID(chosen["id"]), with_for_update=True)
            if not row or row.name != chosen["name"] or not await _matches(db, row, current, executor, lent):
                return ""
            if not learning(board.config):
                return ""
            current.options = {**current.options, _SENT: str(row.id)}
            row.given, row.last_given_at = row.given + 1, datetime.utcnow()
            text = _shown(row)
            await db.commit()
            return text if learning(board.config) else ""
    except Exception:
        logger.warning("Skill delivery skipped for card %s", card.id, exc_info=True)
        return ""


# -- the owner's screen ---------------------------------------------------------------------


def checked(name: str, occasion: str, steps: str) -> dict[str, str]:
    name, occasion, steps = " ".join(name.split()), " ".join(occasion.split()), steps.strip()
    if not (name and occasion and steps):
        raise ValueError("名前、使う場面、手順を入れてください")
    if len(name) > _NAME or len(occasion) > _OCCASION or len(steps) > _STEPS:
        raise ValueError(f"名前は{_NAME}字、使う場面は{_OCCASION}字、手順は{_STEPS}字までです")
    return {"name": name, "occasion": occasion, "steps": steps}


def view(row: CardSkill) -> dict[str, Any]:
    def when(value: datetime | None) -> str | None:
        return value.isoformat() + "Z" if value else None
    return {"id": str(row.id), "name": row.name, "occasion": row.occasion, "steps": row.steps, "enabled": row.enabled,
            "off_reason": OFF.get(row.off_reason or ""), "given": row.given, "helped": row.helped, "edited": row.edited_at is not None,
            "model": row.model, "card_id": str(row.source_card_id) if row.source_card_id else None,
            "last_given_at": when(row.last_given_at), "updated_at": when(row.updated_at)}


async def listed(board: Any, owner: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """The skills, those in use first, and the names of the removed ones."""
    owner = uuid.UUID(str(owner))
    async with board.session() as db:
        return ([view(row) for row in sorted(await _rows(db, owner), key=lambda row: not row.enabled)],
                [row.name for row in await _rows(db, owner, removed=True)])


async def learned(board: Any, card: Any) -> list[dict[str, str]]:
    """The skills that were written after this card."""
    async with board.session() as db:
        return [{"id": str(row.id), "name": row.name} for row in await _rows(db, card.owner_id) if row.source_card_id == card.id]


async def _own(db: Any, owner: Any, ident: Any) -> CardSkill:
    row = await db.get(CardSkill, uuid.UUID(str(ident)), with_for_update=True)
    if row is None or row.removed_at or row.owner_id != uuid.UUID(str(owner)):
        raise LookupError("スキルが見つかりません")
    return row


async def change(board: Any, owner: Any, ident: Any, *, enabled: bool | None = None, **words: str | None) -> dict[str, Any]:
    async with board.session() as db:
        row = await _own(db, owner, ident)
        if enabled is not None:
            row.enabled, row.off_reason, row.missed = enabled, None, 0
            row.evidence = {**(row.evidence or {}), "manual": True}
            row.updated_at = datetime.utcnow()
        changes = {key: value for key, value in words.items() if value is not None}
        if changes:
            kept = checked(*(changes.get(key, getattr(row, key)) for key in ("name", "occasion", "steps")))
            for key, value in kept.items():
                setattr(row, key, value)
            row.edited_at = row.updated_at = datetime.utcnow()
        await db.commit()
        return view(row)


async def restore(db: Any, row: CardSkill, old: dict | None) -> None:
    if old is None:
        _remove(row)
    else:
        old["source_card_id"] = uuid.UUID(old["source_card_id"]) if old["source_card_id"] else None
        for key, value in old.items():
            setattr(row, key, value)
        row.updated_at = datetime.utcnow()
    await db.flush()


def _remove(row: CardSkill) -> None:
    row.steps, row.enabled, row.removed_at = "", False, datetime.utcnow()


async def remove(board: Any, owner: Any, ident: Any) -> None:
    async with board.session() as db:
        row = await _own(db, owner, ident)
        _remove(row)
        await db.commit()
