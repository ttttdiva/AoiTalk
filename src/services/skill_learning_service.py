"""承認待ちの個人スキルの提案。作成・修正・承認・却下・巻き戻しだけを持つ。

提案は本人専用スキル（``user_skill_scope``）を新しく作るものに限る。ファイルを
書くのは承認した時だけで、共有スキルやプロジェクトのスキルは変えない。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

from sqlalchemy import select

from ..memory.models import SkillProposal
from .skill_target_io import (
    SkillTargetIOError,
    assert_skill_aliases_available,
    async_skill_target_lock,
    atomic_remove,
    atomic_replace_text,
    read_target_text,
    skill_namespace_lock_key,
)
from .user_skill_scope import skill_owner_key, user_skill_root

_SKILL_NAME_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,127}$")
_MAX_PROMPT_CHARS = 131_072
# 組み込みコマンドと、/api/skills の固定パスと重なる名前は使わせない。
_RESERVED_NAMES = frozenset({
    "masking", "help", "document", "template", "app", "macro", "goal", "plan",
    "proposals", "suggestions",
})


class SkillLearningError(Exception):
    pass


class SkillLearningValidationError(SkillLearningError):
    pass


class SkillLearningNotFound(SkillLearningError):
    pass


class SkillLearningConflict(SkillLearningError):
    pass


class SkillLearningStale(SkillLearningConflict):
    """スキルのファイルが先に変わったので、何も書かずに終えた。"""

    def __init__(self, message: str, proposal: dict[str, Any]):
        super().__init__(message)
        self.proposal = proposal


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _identity(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def _normalize(name: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """保存する形にそろえる。"""
    if not _SKILL_NAME_RE.fullmatch(name):
        raise SkillLearningValidationError("invalid skill name")
    prompt = str(payload.get("prompt_template") or "")
    if not prompt.strip():
        raise SkillLearningValidationError("prompt_template is required")
    if len(prompt) > _MAX_PROMPT_CHARS:
        raise SkillLearningValidationError("prompt_template is too large")

    def names(key: str) -> list[str]:
        raw = payload.get(key) or []
        if not isinstance(raw, list):
            raise SkillLearningValidationError(f"{key} must be a list")
        return list(dict.fromkeys(text for item in raw[:64] if (text := str(item)[:256].strip())))

    content = {
        "description": str(payload.get("description") or "")[:2_000].strip(),
        "prompt_template": prompt,
        "aliases": names("aliases"),
        "tags": names("tags"),
    }
    return {"name": name, **content}


def _skill_text(content: Mapping[str, Any]) -> str:
    from ..skills.loader import serialize_skill_to_yaml
    from ..skills.models import SkillDefinition, SkillTriggerMode

    return serialize_skill_to_yaml(SkillDefinition(**content, trigger_mode=SkillTriggerMode.MANUAL))


class SkillLearningService:
    def __init__(self, *, global_skills_dir: Optional[Path] = None) -> None:
        if global_skills_dir is None:
            from ..skills.loader import SKILLS_DIR

            global_skills_dir = SKILLS_DIR
        self._global_skills_dir = Path(global_skills_dir)

    @asynccontextmanager
    async def _session(self):
        from ..memory.database import get_database_manager

        session = await get_database_manager().get_session()
        try:
            yield session
        finally:
            await session.close()

    @asynccontextmanager
    async def _locked(self, proposal_id: str, actor_id: str):
        """本人の提案を1件、行の排他を取って開く。他人の提案は無いものとして扱う。"""
        try:
            key = uuid.UUID(str(proposal_id))
        except ValueError:
            raise SkillLearningNotFound("Skill proposal not found") from None
        async with self._session() as session:
            proposal = await session.scalar(
                select(SkillProposal)
                .where(SkillProposal.id == key, SkillProposal.user_id == str(actor_id))
                .with_for_update()
            )
            if proposal is None:
                raise SkillLearningNotFound("Skill proposal not found")
            yield session, proposal

    @staticmethod
    def _target(owner: str, name: str) -> Path:
        root = user_skill_root(owner)
        path = (root / f"{name}.yaml").resolve()
        if path.parent != root:
            raise SkillLearningValidationError("skill target escapes user workspace")
        return path

    def _assert_not_shared(self, content: Mapping[str, Any]) -> None:
        """個人スキルは、全社共有のスキルや組み込みと同じ呼び出し名を名乗れない。"""
        from ..skills.loader import load_skill_from_yaml

        wanted = {_identity(value) for value in (content["name"], *content["aliases"])} - {""}
        if wanted & _RESERVED_NAMES:
            raise SkillLearningConflict("Skill name is reserved for a built-in command")
        for path in sorted(self._global_skills_dir.glob("*.yaml")):
            skill = load_skill_from_yaml(path)
            if skill and wanted & {_identity(value) for value in (path.stem, skill.name, *skill.aliases)}:
                raise SkillLearningConflict("Skill name or alias is already used by a shared Skill")

    async def create_proposal(
        self,
        *,
        actor_id: str,
        target_name: str,
        proposed_content: Mapping[str, Any],
        provenance: Mapping[str, Any],
    ) -> dict[str, Any]:
        owner = skill_owner_key(actor_id)
        if owner is None:
            raise SkillLearningValidationError("Skill owner is invalid")
        content = _normalize(str(target_name or "").strip(), proposed_content)
        if self._target(owner, content["name"]).exists():
            raise SkillLearningConflict("Skill target already exists")
        self._assert_not_shared(content)
        now = datetime.utcnow()
        proposal = SkillProposal(
            id=uuid.uuid4(),
            user_id=owner,
            target_name=content["name"],
            status="pending",
            proposed_content=content,
            provenance=dict(provenance),
            created_at=now,
            updated_at=now,
        )
        async with self._session() as session:
            session.add(proposal)
            await session.commit()
            return proposal.to_dict()

    async def list_proposals(self, *, actor_id: str, limit: int = 100) -> list[dict[str, Any]]:
        async with self._session() as session:
            rows = await session.scalars(
                select(SkillProposal)
                .where(SkillProposal.user_id == str(actor_id))
                .order_by(SkillProposal.created_at.desc())
                .limit(max(1, min(int(limit), 200)))
            )
            return [row.to_dict() for row in rows]

    async def revise_proposal(
        self, proposal_id: str, *, actor_id: str, proposed_content: Mapping[str, Any]
    ) -> dict[str, Any]:
        async with self._locked(proposal_id, actor_id) as (session, proposal):
            if proposal.status != "pending":
                raise SkillLearningConflict("only pending proposals can be revised")
            content = _normalize(proposal.target_name, {**proposal.proposed_content, **proposed_content})
            self._assert_not_shared(content)
            proposal.proposed_content = content
            proposal.updated_at = datetime.utcnow()
            await session.commit()
            return proposal.to_dict()

    @staticmethod
    async def _mark_stale(session: Any, proposal: SkillProposal, message: str) -> SkillLearningStale:
        proposal.status = "stale"
        proposal.stale_at = proposal.updated_at = datetime.utcnow()
        await session.commit()
        return SkillLearningStale(message, proposal.to_dict())

    async def apply_proposal(self, proposal_id: str, *, actor_id: str) -> dict[str, Any]:
        async with self._locked(proposal_id, actor_id) as (session, proposal):
            if proposal.status == "applied" and proposal.rolled_back_at is None:
                return proposal.to_dict()
            if proposal.status != "pending":
                raise SkillLearningConflict("proposal is not pending")
            text = _skill_text(proposal.proposed_content)
            path = self._target(proposal.user_id, proposal.target_name)
            async with async_skill_target_lock(skill_namespace_lock_key(path)):
                current = read_target_text(path)
                # 同じ内容が残っているのは、前回の承認が確定の直前で止まったとき。
                if current is not None and _digest(current) != _digest(text):
                    raise await self._mark_stale(session, proposal, "Skill target already exists")
                self._assert_not_shared(proposal.proposed_content)
                try:
                    assert_skill_aliases_available(path, text)
                except SkillTargetIOError as exc:
                    raise SkillLearningConflict("Skill name or alias is already in use") from exc
                proposal.status = "applied"
                proposal.applied_hash = _digest(text)
                proposal.applied_at = proposal.updated_at = datetime.utcnow()
                await session.flush()
                try:
                    atomic_replace_text(path, text)
                    await session.commit()
                except BaseException:
                    atomic_remove(path)
                    raise
            return proposal.to_dict()

    async def reject_proposal(self, proposal_id: str, *, actor_id: str) -> dict[str, Any]:
        async with self._locked(proposal_id, actor_id) as (session, proposal):
            if proposal.status == "rejected":
                return proposal.to_dict()
            if proposal.status != "pending":
                raise SkillLearningConflict("only pending proposals can be rejected")
            proposal.status = "rejected"
            proposal.rejected_at = proposal.updated_at = datetime.utcnow()
            await session.commit()
            return proposal.to_dict()

    async def rollback_proposal(self, proposal_id: str, *, actor_id: str) -> dict[str, Any]:
        async with self._locked(proposal_id, actor_id) as (session, proposal):
            if proposal.status != "applied":
                raise SkillLearningConflict("only applied proposals can be rolled back")
            if proposal.rolled_back_at is not None:
                return proposal.to_dict()
            path = self._target(proposal.user_id, proposal.target_name)
            async with async_skill_target_lock(skill_namespace_lock_key(path)):
                current = read_target_text(path)
                if current is not None and _digest(current) != proposal.applied_hash:
                    raise await self._mark_stale(session, proposal, "applied Skill changed before rollback")
                proposal.rolled_back_at = proposal.updated_at = datetime.utcnow()
                await session.flush()
                try:
                    atomic_remove(path)
                    await session.commit()
                except BaseException:
                    if current is not None:
                        atomic_replace_text(path, current)
                    raise
            return proposal.to_dict()
