"""CrowdWorks の応募条件と担当の既定値。"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select

from ...features import Features
from ...memory.models import Agent, AgentOrganizationProfile, AgentRevision
from ...memory.models.operations import ExternalConnection
from ..agent_action_policy_service import ActionPolicyError, AgentActionPolicyService
from ..agent_identity_service import AgentIdentityService, OrganizationService
from .crowdworks_action import CrowdWorksPolicy
from .crowdworks_specialists import (
    DEVELOPMENT_CAPABILITIES,
    SPECIALISTS,
    SPECIALIST_CAPABILITY_CEILING,
    SpecialistSpec,
)


logger = logging.getLogger(__name__)

BOOTSTRAP_KEY = "crowdworks-marketplace-v1"
AGENT_SLUG = "crowdworks-marketplace"
#: 既定の検索先。応募者が生成 AI で作ってオンラインで納品できる作業の職種（カテゴリ）の公開一覧だけを巡回する。
#: ID と名前は CrowdWorks の公開一覧（ログイン不要）の職種の辞書と各カテゴリのページで確かめたもの（2026-11-25）。
DEFAULT_SEARCH_URLS: tuple[str, ...] = (
    "https://crowdworks.jp/public/jobs/category/52",   # データ入力
    "https://crowdworks.jp/public/jobs/category/54",   # データ検索・データ収集
    "https://crowdworks.jp/public/jobs/category/203",  # エクセル作成
    "https://crowdworks.jp/public/jobs/category/13",   # Excel VBA・マクロ開発
    "https://crowdworks.jp/public/jobs/category/282",  # スクレイピング・データ収集
    "https://crowdworks.jp/public/jobs/category/83",   # 業務システム・ソフトウェア
    "https://crowdworks.jp/public/jobs/category/173",  # Webプログラミング
    "https://crowdworks.jp/public/jobs/category/370",  # AIシステム開発・導入・自動化支援
    "https://crowdworks.jp/public/jobs/category/86",   # 調査・リサーチ
    "https://crowdworks.jp/public/jobs/category/146",  # 資料作成・マニュアル作成
    "https://crowdworks.jp/public/jobs/category/37",   # 記事・Webコンテンツ作成
    "https://crowdworks.jp/public/jobs/category/39",   # 翻訳・通訳
    "https://crowdworks.jp/public/jobs/category/371",  # AIメディア・コンテンツ構築支援
)
DEFAULT_CONSTRAINTS = CrowdWorksPolicy(
    search_urls=list(DEFAULT_SEARCH_URLS),
    scan_interval_minutes=180,
    max_pages_per_scan=3,
    min_expected_profit=5000.0,
    min_profit_per_hour=2500.0,
).model_dump()
QA_REVIEWER_BOOTSTRAP_KEY = "crowdworks-qa-reviewer-v1"
_QA_REVIEWER_ROUTE_ROLES = ("chat", "code", "research", "review")


def _qa_reviewer_sol_overrides(model: str) -> dict[str, Any]:
    return {
        role: {"routes": [{"kind": "llm", "provider": "openai", "model": model, "effort": "high"}]}
        for role in _QA_REVIEWER_ROUTE_ROLES
    }


# 空の model_overrides は有料 OpenRouter を含みうるグローバル設定に落ちる。
QA_REVIEWER_DEFAULT_MODEL_OVERRIDES = _qa_reviewer_sol_overrides("gpt-6.1-sol")


def _paid_openrouter_route(route: Any) -> bool:
    if not isinstance(route, dict) or str(route.get("provider") or "").strip().lower() != "openrouter":
        return False
    model = str(route.get("model") or "").strip()
    return not (model.endswith(":free") or model == "openrouter/free")


def qa_reviewer_model_overrides(source: Any) -> dict[str, Any]:
    """QA担当の明示経路。CrowdWorks担当の経路が有料 OpenRouter を含まなければそれを使う。"""

    if isinstance(source, dict):
        blocks = {role: source.get(role) for role in _QA_REVIEWER_ROUTE_ROLES}
        if all(
            isinstance(block, dict)
            and isinstance(block.get("routes"), list) and block["routes"]
            and block.get("allow_paid_fallback") is not True
            and not any(_paid_openrouter_route(route) for route in block["routes"])
            for block in blocks.values()
        ):
            return json.loads(json.dumps(blocks))
    return json.loads(json.dumps(QA_REVIEWER_DEFAULT_MODEL_OVERRIDES))


DEFAULT_RATE_LIMIT = {"window_seconds": 86400, "max_actions": 8}


class CrowdWorksBootstrapService:
    """接続に対して、担当と応募条件をそろえる。"""

    def __init__(self, db_manager: Any, *, config: Any = None, policy_service: AgentActionPolicyService | None = None):
        self.db_manager = db_manager
        self.config = config
        self.identity = AgentIdentityService(db_manager, config=config)
        self.organizations = OrganizationService(db_manager)
        self.policies = policy_service or AgentActionPolicyService(db_manager, config=config)

    async def _ensure_organization(self, actor_user_id: Any) -> dict[str, Any]:
        current = await self.organizations.get(bootstrap=False)
        if current is None:
            return await self.organizations.bootstrap(
                {
                    "display_name": "AoiTalk",
                    "locale": "ja-JP",
                    "timezone": "Asia/Tokyo",
                    "autonomy_level": "supervised",
                    "policy": {
                        "allow_agent_runtime": True,
                        "allow_external_actions": True,
                        "require_human_approval": True,
                    },
                    "budget_policy": {},
                }
            )

        # Existing organization ceilings and autonomy are user-owned. Setup is
        # not permission to undo a revocation or broaden the installation.
        return current

    async def _ensure_agent_definition(
        self,
        actor_user_id: Any,
        *,
        slug: str,
        bootstrap_key: str,
        display_name: str,
        revision: dict[str, Any],
        profile: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Create or reuse one Agent through the normal identity service."""

        session = await self.db_manager.get_session()
        try:
            row = await session.scalar(select(Agent).where(Agent.slug == slug).limit(1))
            agent = row.to_safe_dict() if row is not None else None
        finally:
            await session.close()

        created = agent is None
        if created:
            agent = await self.identity.create_agent(
                display_name=display_name,
                slug=slug,
                idempotency_key=bootstrap_key,
                actor_user_id=actor_user_id,
            )
        if agent.get("state") == "retired":
            raise RuntimeError(f"crowdworks_bootstrap_agent_retired:{slug}")

        session = await self.db_manager.get_session()
        try:
            rows = (
                await session.scalars(
                    select(AgentRevision)
                    .where(AgentRevision.agent_id == UUID(str(agent["id"])))
                    .order_by(AgentRevision.version.desc())
                )
            ).all()
            revisions = []
            for row in rows:
                record = row.to_safe_dict()
                record["_bootstrap_idempotency_key"] = row.idempotency_key
                revisions.append(record)
        finally:
            await session.close()
        # Latest means the user's current identity contract, even when it is
        # intentionally less capable. Never resurrect a bootstrap revision or
        # publish an automatic upgrade above a newer user-authored revision.
        current_revision = revisions[0] if revisions else None
        if current_revision is None:
            current_revision = await self.identity.create_revision(
                agent_id=agent["id"],
                display_name=display_name,
                idempotency_key=bootstrap_key,
                actor_user_id=actor_user_id,
                **revision,
            )
        current_revision.pop("_bootstrap_idempotency_key", None)
        session = await self.db_manager.get_session()
        try:
            existing_profile = await session.get(AgentOrganizationProfile, UUID(str(agent["id"])))
        finally:
            await session.close()
        if existing_profile is None:
            await self.identity.upsert_organization_profile(
                agent_id=agent["id"], actor_user_id=actor_user_id, payload=profile,
            )
        current = await self.identity.get_agent(agent["id"])
        if created and current and current.get("state") == "draft":
            agent = await self.identity.transition_agent(
                agent["id"], "active", actor_user_id=actor_user_id,
                expected_state="draft",
            )
        else:
            agent = current or agent
        return agent, current_revision

    async def _ensure_agent(self, actor_user_id: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        return await self._ensure_agent_definition(
            actor_user_id,
            slug=AGENT_SLUG,
            bootstrap_key=BOOTSTRAP_KEY,
            display_name="CrowdWorks担当",
            revision={
                "mission": "利益期待値の高いCrowdWorks案件を継続的に発見し、採算評価・応募・受注後作業を進める。",
                "responsibility_summary": "案件取得、採算評価、応募、契約監視、レビュー前成果物の作成。Web制作・アプリ開発案件は専門担当へ引き継ぐ。",
                "operational_instructions": (
                    "CrowdWorksの外部操作は登録済みengagement.submit_application Policyの範囲だけで行う。"
                    "応募結果が不明な場合は再送せずuncertainとして停止する。最終納品は行わない。"
                ),
                "model_overrides": {},
                "tool_ids": ["external_action_propose"],
                "delegate_policy": {"agents": []},
                "capability_ceiling": ["external_action_propose"],
                "wake_policy": {"mode": "interval", "interval_seconds": 1800, "max_wakes_per_day": 48},
                "concurrency_policy": {"max_parallel_runs": 1, "max_parallel_tasks": 1, "queue_class": "marketplace"},
                "budget_policy": {},
            },
            profile={
                "job_title": "CrowdWorks担当",
                "responsibility_summary": "案件探索から最終レビュー待ちまでを自動化する。",
                "autonomy_level": "bounded",
                "employment_state": "active",
                "company_permission_ceiling": {
                    "capabilities": ["external_action_propose"],
                },
            },
        )

    async def _ensure_specialist(
        self, actor_user_id: Any, spec: SpecialistSpec
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Create the specialist Agent with an explicit v2 tool ceiling.

        The model/runner is chosen by the revision's role routes, so a human
        can change it from the Agent screen by creating a revision.
        """

        return await self._ensure_agent_definition(
            actor_user_id,
            slug=spec.slug,
            bootstrap_key=spec.bootstrap_key,
            display_name=spec.display_name,
            revision={
                "mission": spec.mission,
                "responsibility_summary": spec.responsibility_summary,
                "operational_instructions": spec.operational_instructions,
                "model_overrides": {},
                "tool_ids": list(DEVELOPMENT_CAPABILITIES),
                "delegate_policy": {"agents": []},
                "capability_ceiling": list(SPECIALIST_CAPABILITY_CEILING),
                "wake_policy": {"mode": "event"},
                "concurrency_policy": {"max_parallel_runs": 1, "max_parallel_tasks": 1, "queue_class": "client_development"},
                "budget_policy": {},
            },
            profile={
                "job_title": spec.display_name,
                "responsibility_summary": spec.responsibility_summary,
                "autonomy_level": "bounded",
                "employment_state": "active",
                "company_permission_ceiling": {
                    "capabilities": list(SPECIALIST_CAPABILITY_CEILING),
                },
            },
        )

    async def _marketplace_model_overrides(self) -> Any:
        session = await self.db_manager.get_session()
        try:
            agent = await session.scalar(select(Agent).where(Agent.slug == AGENT_SLUG).limit(1))
            if agent is None:
                return None
            revision = await session.scalar(
                select(AgentRevision).where(AgentRevision.agent_id == agent.id)
                .order_by(AgentRevision.version.desc(), AgentRevision.id.desc()).limit(1)
            )
            return revision.model_overrides if revision is not None else None
        finally:
            await session.close()

    async def _ensure_qa_reviewer(self, actor_user_id: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        """受注成果を制作担当とは別に確認する独立QA担当。ツール権限は持たない。"""
        from .crowdworks_fulfillment_flow import QA_REVIEWER_SLUG

        return await self._ensure_agent_definition(
            actor_user_id,
            slug=QA_REVIEWER_SLUG,
            bootstrap_key=QA_REVIEWER_BOOTSTRAP_KEY,
            display_name="CrowdWorks品質確認担当",
            revision={
                "mission": "CrowdWorksの受注成果を、制作担当とは独立に要件・事実・条件の観点で確認する。",
                "responsibility_summary": "受注成果の独立QA（要件の漏れ、捏造、AI利用・素材・本人情報条件の違反、未実施テストの申告の確認）。",
                "operational_instructions": (
                    "制作担当の申告を根拠にせず、成果物と案件要件、開始前確認の制作条件、"
                    "AoiTalkが実行したbuild/testの証拠だけで判定する。証拠の無いテストを合格にしない。"
                    "外部への送信・納品は行わない。"
                ),
                "model_overrides": qa_reviewer_model_overrides(await self._marketplace_model_overrides()),
                "tool_ids": [],
                "delegate_policy": {"agents": []},
                "capability_ceiling": [],
                "wake_policy": {"mode": "event"},
                "concurrency_policy": {"max_parallel_runs": 1, "max_parallel_tasks": 1, "queue_class": "marketplace"},
                "budget_policy": {},
            },
            profile={
                "job_title": "CrowdWorks品質確認担当",
                "responsibility_summary": "受注成果の独立QA。",
                "autonomy_level": "bounded",
                "employment_state": "active",
                "company_permission_ceiling": {"capabilities": []},
            },
        )

    async def _ensure_specialists(self, actor_user_id: Any) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for kind, spec in SPECIALISTS.items():
            agent, revision = await self._ensure_specialist(actor_user_id, spec)
            result[kind] = {"agent": agent, "agent_revision_id": revision["id"]}
        return result

    async def setup(self, actor_user_id: Any, connection_id: Any) -> dict[str, Any]:
        """接続に応募条件が無ければ、担当をそろえて停止中の応募条件を1つ作る。"""
        if not Features.autonomous_agent_runtime():
            raise ActionPolicyError("agent_features_disabled", 404)
        session = await self.db_manager.get_session()
        try:
            await self.policies.admin(session, actor_user_id)
            existing = await self.policies.list_policies(
                session, actor_user_id=actor_user_id, connection_id=connection_id)
            connection = await session.get(ExternalConnection, UUID(str(connection_id)))
            if connection is None or str(connection.owner_user_id) != str(actor_user_id):
                raise ActionPolicyError("integration_provider_mismatch")
        finally:
            await session.close()
        if existing:
            return existing[0]
        await self._ensure_organization(actor_user_id)
        agent, _revision = await self._ensure_agent(actor_user_id)
        await self._ensure_specialists(actor_user_id)
        await self._ensure_qa_reviewer(actor_user_id)

        session = await self.db_manager.get_session()
        try:
            key = "crowdworks-application-" + str(connection_id)
            policy = await self.policies.create_policy(
                session, actor_user_id=actor_user_id, agent_id=agent["id"],
                display_name="CrowdWorksの応募", idempotency_key=key)
            if policy["current_revision"] is None:
                policy = await self.policies.create_revision(
                    session, policy["id"], actor_user_id=actor_user_id,
                    expected_version=policy["version"], idempotency_key=key,
                    action_type="engagement.submit_application", connection_id=connection_id,
                    constraints=dict(DEFAULT_CONSTRAINTS), rate_limit=dict(DEFAULT_RATE_LIMIT))
            await session.commit()
            return policy
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


__all__ = [
    "AGENT_SLUG",
    "DEFAULT_CONSTRAINTS",
    "DEFAULT_RATE_LIMIT",
    "DEFAULT_SEARCH_URLS",
    "CrowdWorksBootstrapService",
]
