"""AoiDots の固定の役割（秘書・司書）の seed。

起動時は主 owner の固定 slug と既定 revision の移行を維持する。
owner を明示した呼び出しでは、その人の担当を優先し、不足分を owner 固有 slug で補う。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import operations_purpose_team_definitions as definitions
from .agent_identity_service import (
    AgentIdentityAuthorizationError,
    AgentIdentityConflictError,
    AgentIdentityService,
)
from .operations_team_identity import owner_team_slug

RECORDER_SLUG = "ops-task-recorder"
LIBRARIAN_SLUG = "ops-librarian"
_INACTIVE_EMPLOYMENT = {"on_leave", "suspended", "terminated"}

logger = logging.getLogger(__name__)

SEED_KEY_PREFIX = "ops-purpose-team"

#: revision として保存する項目（``AgentIdentityService.create_revision`` の引数名）。
_REVISION_FIELDS = (
    "display_name", "mission", "responsibility_summary", "operational_instructions",
    "capability_ceiling", "wake_policy", "budget_policy", "concurrency_policy",
    "model_overrides", "tool_ids", "delegate_policy",
)


@dataclass(frozen=True)
class PurposeTeamSpec:
    """固定の役割 1 名の定義。"""

    slug: str
    revision: Mapping[str, Any]
    #: この seed が以前に作った定義。最新の revision が内容まで一致するときだけ現行の定義へ移す。
    previous_fingerprints: Sequence[str] = ()

    @property
    def profile(self) -> Mapping[str, str]:
        return definitions.PROFILES[self.slug]


def purpose_team_specs() -> tuple[PurposeTeamSpec, ...]:
    """秘書・司書の現行の定義。"""
    return (
        PurposeTeamSpec(RECORDER_SLUG, definitions.RECORDER_REVISION,
                        ("d7cf1f18031ecb5845c38c4c075cd27d0f93eac05989d07277a739217dd72c24",)),
        PurposeTeamSpec(LIBRARIAN_SLUG, definitions.LIBRARIAN_REVISION,
                        ("ea6a2bb6b4c126d497de777616a37028af1de93e08c354b7a72e309161e81c7d",)),
    )


def content_fingerprint(revision: Any) -> str:
    """revision の内容の指紋。Agent の ID を含めない（環境が違っても同じ内容は同じ値になる）。"""
    from .agent_identity_service import sha256_json

    payload = dict(AgentIdentityService._revision_content_payload(revision))
    payload.pop("agent_id", None)
    return sha256_json(payload)


@dataclass
class SeedReport:
    skipped: str | None = None
    created: list[str] = field(default_factory=list)
    upgraded: list[str] = field(default_factory=list)
    #: ユーザーが編集済み等で、現行の定義へ移さなかった担当。
    left_as_is: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


class _SessionManager:
    """``AgentIdentityService`` が使う ``get_session()`` だけを持つ薄い管理オブジェクト。"""

    def __init__(self, factory: Any) -> None:
        self._factory = factory

    async def get_session(self) -> Any:
        import inspect

        session = self._factory()
        return await session if inspect.isawaitable(session) else session


class _SeedIdentityService(AgentIdentityService):
    """この seed の内部で、指定された active owner 本人の担当を作る。"""

    def __init__(self, manager: _SessionManager, owner: UUID) -> None:
        super().__init__(manager)
        self._owner = owner

    async def _assert_admin(self, session: Any, user_id: Any) -> UUID:
        if user_id != self._owner:
            raise AgentIdentityAuthorizationError("purpose team seed owner mismatch")
        return await self._assert_active_human_owner(session, self._owner)

    async def _assert_agent_editor(self, session: Any, agent: Any, actor_user_id: Any) -> UUID:
        if agent.created_by != self._owner:
            raise AgentIdentityAuthorizationError("purpose team Agent belongs to another owner")
        return await self._assert_admin(session, actor_user_id)


def _revision_arguments(spec: PurposeTeamSpec) -> dict[str, Any]:
    return {name: spec.revision[name] for name in _REVISION_FIELDS}


def _matches_definition(revision: Any, definition: Mapping[str, Any]) -> bool:
    """本文と設定を照合する。以前の seed は委任先に UUID の一覧を書いたので、委任先は比べない。"""
    payload = {**AgentIdentityService._revision_content_payload(revision),
               "delegate_policy": definition["delegate_policy"]}
    return content_fingerprint(payload) == content_fingerprint(definition)


async def _latest_revision(session: Any, agent_id: UUID) -> Any:
    from src.memory.models import AgentRevision

    return await session.scalar(
        select(AgentRevision).where(AgentRevision.agent_id == agent_id)
        .order_by(AgentRevision.version.desc()).limit(1)
    )


async def _ensure_profile(
    session: Any, identity: _SeedIdentityService, spec: PurposeTeamSpec, agent_id: UUID, actor: UUID,
) -> None:
    from src.memory.models import AgentOrganizationProfile
    from .agent_organization_service import lock_reporting_graph

    if await session.get(AgentOrganizationProfile, agent_id) is None:
        await lock_reporting_graph(session)
        if await session.get(AgentOrganizationProfile, agent_id) is None:
            await identity.upsert_organization_profile(
                agent_id=agent_id, actor_user_id=actor,
                payload={**spec.profile, "employment_state": "active", "company_permission_ceiling": {}},
            )


async def _seed_member(
    session: Any,
    identity: _SeedIdentityService,
    spec: PurposeTeamSpec,
    actor: UUID,
    *,
    legacy: bool,
) -> tuple[str, str | None]:
    from src.memory.models import Agent, AgentOrganizationProfile

    scoped_slug = owner_team_slug(spec.slug, actor)
    owned = (await session.scalars(
        select(Agent).where(Agent.created_by == actor, Agent.slug.in_((spec.slug, scoped_slug)))
        .with_for_update(key_share=True)
    )).all()
    by_slug = {row.slug: row for row in owned}
    agent = by_slug.get(spec.slug) or by_slug.get(scoped_slug)
    slug = agent.slug if agent is not None else (spec.slug if legacy else scoped_slug)
    legacy_agent = legacy and slug == spec.slug
    key = f"{SEED_KEY_PREFIX}:{slug}"
    wanted = content_fingerprint(spec.revision)
    revision_key = f"{key}:{wanted[:16]}"
    if agent is None:
        if legacy and await session.scalar(select(Agent.id).where(Agent.slug == slug)) is not None:
            return slug, "left_as_is"
        created = await identity.create_agent(
            display_name=spec.revision["display_name"], slug=slug, idempotency_key=key, actor_user_id=actor,
        )
        if created["created_by"] != str(actor) or created["slug"] != slug:
            raise AgentIdentityConflictError("purpose team seed key belongs to another Agent")
        agent = await session.get(Agent, UUID(created["id"]))
    elif agent.state in {"paused", "retired"}:
        return slug, "left_as_is"

    latest = await _latest_revision(session, agent.id)
    if agent.state == "draft":
        # 旧 seed は作成・revision・profile・有効化を別々に確定していた。
        # その途中で止まった draft だけを再開する。
        if agent.idempotency_key != key or (
            latest is not None
            and (latest.created_by != actor or latest.idempotency_key != revision_key
                 or not _matches_definition(latest, spec.revision))
        ):
            return slug, "left_as_is"
        profile = await session.get(AgentOrganizationProfile, agent.id)
        if profile is not None and profile.employment_state in _INACTIVE_EMPLOYMENT:
            return slug, "left_as_is"
        if latest is None:
            await identity.create_revision(
                agent_id=agent.id, actor_user_id=actor, idempotency_key=revision_key, version=1,
                **_revision_arguments(spec),
            )
        await _ensure_profile(session, identity, spec, agent.id, actor)
        await identity.transition_agent(agent.id, "active", actor_user_id=actor, expected_state="draft")
        return slug, "created"

    if latest is None:
        return slug, "left_as_is"
    if _matches_definition(latest, spec.revision):
        if legacy_agent:
            await _ensure_profile(session, identity, spec, agent.id, actor)
        return slug, None

    # An owner-scoped Agent is upgraded only from an untouched seed revision.
    seeded_revision = latest.created_by == actor and str(latest.idempotency_key or "").startswith(SEED_KEY_PREFIX + ":")
    if not (legacy_agent or seeded_revision) or content_fingerprint(latest) not in spec.previous_fingerprints:
        return slug, "left_as_is"

    await identity.create_revision(
        agent_id=agent.id, actor_user_id=actor, version=latest.version + 1,
        idempotency_key=revision_key, **_revision_arguments(spec),
    )
    agent.display_name = spec.revision["display_name"]
    await _ensure_profile(session, identity, spec, agent.id, actor)
    return slug, "upgraded"


async def ensure_purpose_team(session_factory: Any, *, owner_user_id: UUID | str | None = None) -> SeedReport:
    """起動時の固定の役割、または明示した owner の不足担当を用意する。"""
    from src.memory.models import User

    report = SeedReport()
    legacy = owner_user_id is None
    async with await _SessionManager(session_factory).get_session() as session:
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            # sqlite3 では明示 BEGIN がないと外側の最初の SAVEPOINT が単独で確定する。
            await session.execute(text("BEGIN IMMEDIATE"))
        actor = (
            await session.scalar(
                select(User.id).where(User.role == "admin", User.is_active.is_(True))
                .order_by(User.created_at, User.id).limit(1)
            )
            if legacy else UUID(str(owner_user_id))
        )
        if actor is None:
            report.skipped = "no_admin_user"
            return report
        if dialect == "postgresql":
            await session.execute(select(func.pg_advisory_xact_lock(
                func.hashtextextended(f"{SEED_KEY_PREFIX}:{actor}", 0)
            )))
        # IdentityService の各 commit を同一接続の SAVEPOINT に閉じ込め、
        # 失敗した担当だけを巻き戻す。並行の seed は owner ロックの後で再読込する。
        factory = async_sessionmaker(
            await session.connection(), expire_on_commit=False, autoflush=False,
            join_transaction_mode="create_savepoint",
        )
        identity = _SeedIdentityService(_SessionManager(factory), actor)
        try:
            await identity._assert_active_human_owner(session, actor)
        except AgentIdentityAuthorizationError:
            report.skipped = "inactive_owner"
            return report

        for spec in purpose_team_specs():
            try:
                async with factory.begin() as member_session:
                    slug, outcome = await _seed_member(
                        member_session, identity, spec, actor, legacy=legacy,
                    )
                if outcome is not None:
                    getattr(report, outcome).append(slug)
            except Exception as exc:  # noqa: BLE001 - 残りの担当の seed は継続する
                report.failed[spec.slug] = f"{type(exc).__name__}: {str(exc)[:200]}"
                logger.warning(
                    "Operations purpose team seed failed for %s: %s", spec.slug, type(exc).__name__,
                )
        await session.commit()

    if report.created or report.upgraded:
        logger.info("Operations purpose team seed: created=%s upgraded=%s", report.created, report.upgraded)
    return report


__all__ = [
    "LIBRARIAN_SLUG",
    "PurposeTeamSpec",
    "RECORDER_SLUG",
    "SeedReport",
    "content_fingerprint",
    "ensure_purpose_team",
    "purpose_team_specs",
]
