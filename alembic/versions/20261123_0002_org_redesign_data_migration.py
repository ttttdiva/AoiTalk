"""組織再設計 Step 2: 全オーナーの既存 Agent・チームを新組織へべき等に移行する。

実施内容:
1. 全オーナーの既定窓口 `Aoi` (`private-agent:chat_default:<owner>:v1`) を `AoiDots` に改名し、
   `character_id` (`kotonoha_aoi_general`、未存在時は `kotonoha_aoi`) を引き継ぎ、新 revision を追記。
2. 全オーナーの空 `AoiDots` (`aoidots:agent:<owner>`) のセッション・権限を統合後 `AoiDots` へ付け替え後、物理削除。
3. 未使用の旧 Agent 群（CLI Development / Gateway Strata / 個人期限台帳 / 停止・退役 QA）を、
   進行中 Job・`telephony_routes`・`agent_automation_rule_revisions` 無参照の安全ガード確認と
   過去 Job の `dossier_json.archived_owner_agent` スナップショット退避を行った上で物理削除。
# edition:personal begin personal-ai
   ※ `muse-source-worker` は起動診断で使用中のため絶対に削除しない。
# edition:personal end personal-ai
4. `mediaops-media-director` → `指揮`、`ops-task-recorder` → `秘書`、および英語リーダー群を日本語名へ改名
   （新 revision 追記、`agents.display_name`、`agent_organization_profiles` 更新）。
5. `ops-librarian`（`司書`）などの役割を新設・有効化。
6. 全オーナーの `agent_teams` を再編し（文章・調査、画像・動画を分離）、
   `agent_team_members` の所属と共有参照を更新。
7. `AoiDots` の `delegate_policy` を `[指揮, 秘書, 司書]`、`指揮` の `delegate_policy` を
   `[各チームのリーダー + 共有の役割 3 名]` へ更新。
8. `app_config_settings` に完了マーカー `org_redesign_v1` を記録し、再実行時はノーオペにする。

Revision ID: 20261123_org_redesign_data
Revises: 20261123_org_nullable_fks
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator, Mapping

from alembic import op
import sqlalchemy as sa


revision = "20261123_org_redesign_data"
down_revision = "20261123_org_nullable_fks"
branch_labels = None
depends_on = None

logger = logging.getLogger(__name__)

MARKER_KEY = "org_redesign_v1"
TEAM_SEED_MARKER_PREFIX = "agent_team_seed_org_v2"
ACTIVE_JOB_STATUSES = ("queued", "running", "waiting_human", "waiting_child")
PROTECTED_SLUGS = frozenset({
    # edition:personal begin personal-ai
    "muse-source-worker",
    # edition:personal end personal-ai
})
EXPLICIT_QA_DELETE_SLUGS = frozenset({"session-a-bounded-gateway-command-qa-20261014"})

TEAMS_9 = (
    ("development", "開発", 0),
    ("writing", "文章", 1),
    ("research", "調査", 2),
    ("image", "画像", 3),
    ("video", "動画", 4),
    ("operations", "運用", 5),
    # edition:personal begin crowdworks
    ("crowdworks", "CrowdWorks", 6),
    # edition:personal end crowdworks
    # edition:personal begin sns
    ("sns", "SNS", 7),
    # edition:personal end sns
    # edition:personal begin nsfw
    ("adult", "成人向け", 8),
    # edition:personal end nsfw
)
SHARED_QA_TEAMS = ("development", "writing", "research", "image", "video", "operations")
DESIGN_CONSULTATION_TEAMS = ("development", "writing", "research", "image")

RENAMES_AND_TITLES: dict[str, tuple[str, str]] = {
    "ops-software-lead": ("開発リーダー", "開発リーダー"),
    "ops-article-lead": ("文章リーダー", "文章リーダー"),
    "ops-general-lead": ("調査リーダー", "調査リーダー"),
    "ops-survey-lead": ("アンケート担当", "アンケート担当"),
    "ops-image-lead": ("画像リーダー", "画像リーダー"),
    "ops-video-lead": ("動画リーダー", "動画リーダー"),
    "ops-operations-lead": ("運用リーダー", "運用リーダー"),
    # edition:personal begin crowdworks
    "crowdworks-chat-agent": ("CrowdWorks リーダー", "CrowdWorks リーダー"),
    "crowdworks-marketplace": ("CrowdWorks応募・連絡担当", "CrowdWorks応募・連絡担当"),
    # edition:personal end crowdworks
    # edition:personal begin nsfw
    "ops-adult-lead": ("成人向けリーダー", "成人向けリーダー"),
    # edition:personal end nsfw
}

TEAM_LEADER_SLUGS = (
    "ops-software-lead",
    "ops-article-lead",
    "ops-general-lead",
    "ops-image-lead",
    "ops-video-lead",
    "ops-operations-lead",
    # edition:personal begin crowdworks
    "crowdworks-chat-agent",
    # edition:personal end crowdworks
    # edition:personal begin sns
    "sns-lead",
    # edition:personal end sns
    # edition:personal begin nsfw
    "ops-adult-lead",
    # edition:personal end nsfw
)


# この移行を書いた時点の役割の定義。アプリの現行の定義が変わっても、移行の結果は変えない。
DIRECTOR_REVISION = {
    "display_name": "統括",
    "mission": "依頼に答え、必要なときにチームの担当と直接相談し、独立した仕事を割り振る。",
    "responsibility_summary": "依頼への回答、担当同士の相談と分担、成果の取りまとめ。",
    "operational_instructions": (
        "本人の依頼・制約を担当に引き継ぎ、必要な依存関係を決める。"
        "独立して進めるまとまった仕事は子Jobの責任者に委任できる。"
        "統括が仕事に応じて担当・人数・分担・途中確認を決める。"
        "専門知識が必要なときは統括が調査や相談を担当に割り当てる。"
        "最終版は別担当の独立レビューを必ず受け、合格した版を統括が確認して受け入れる。"
        "得られた成果を本人に返してください。"
    ),
    "capability_ceiling": ["workspace_read", "project_read", "docs_read", "aoi_tools"],
    "wake_policy": {"mode": "manual"},
    "budget_policy": {},
    "concurrency_policy": {"max_parallel_runs": 4, "max_parallel_tasks": 8},
    "model_overrides": {},
    "tool_ids": ["delegate", "workspace_read", "project_read", "docs_read", "job_status"],
    "delegate_policy": {"agents": []},
}

RECORDER_REVISION = {
    "display_name": "秘書",
    "mission": "Task の登録・既存 Task への結び付け・親子分割・説明文 7 項目の維持・進み具合の記録、および止まった仕事の見張りを行う。",
    "responsibility_summary": "Task の説明文（目的・現在の要件・決まったこと・未決のこと・完了の条件・現状・残り）の維持、要件変更の記録、停滞中の仕事の要約と次の一手の案内。Docs の書き込み・実作業・依頼への直接回答はしない。",
    "operational_instructions": (
        "あなたは AoiDots 直属の「秘書」です。Task の整理・進捗管理・止まった仕事の見張りだけを行い、実作業や Docs の書き込みはしません。"
        "工程の指示にある入力を読み、指示された形の JSON だけを返してください。Task への書き込みは、その JSON からシステムが行います。"
        "依頼に無い条件を足さず、依頼の条件を省きません。"
    ),
    "capability_ceiling": ["project_read", "project_write"],
    "wake_policy": {"mode": "manual"},
    "budget_policy": {},
    "concurrency_policy": {"max_parallel_runs": 1, "max_parallel_tasks": 1},
    "model_overrides": {},
    "tool_ids": ["project_read", "project_write", "job_status"],
    "delegate_policy": {"agents": []},
}

LIBRARIAN_REVISION = {
    "display_name": "司書",
    "mission": "直近の会話から覚えるべき永続メモリ（context_memories）を抽出し、完了した仕事の恒久知識を Docs（KnowledgeNode）へ整理する。",
    "responsibility_summary": "会話バッチからの永続メモリ抽出（証拠・機密・一時表現の厳格検証付き）と、仕事成果の Docs ノード作成・更新（重複防止）。Task の書き換えや実作業はしない。",
    "operational_instructions": (
        "あなたは AoiDots 直属の「司書」です。会話から永続メモリを抽出すること、および仕事の成果から長く残す知識を Docs へ整理することだけが仕事です。"
        "工程の指示にある入力を読み、指示された形の構造化 JSON だけを返してください。メモリと Docs への実際の書き込みは、検証後にシステムが行います。"
        "ユーザー発話に逐語一致する根拠がない内容、機密情報、一時的な表現は絶対に出力しないでください。"
        "ユーザーMemoryには本人・所有物・利用環境についての事実や嗜好を優先し、AIへの運用指示や作業手順、案件仕様をユーザー情報と混同しないでください。"
    ),
    "capability_ceiling": ["docs_read", "docs_write", "project_read", "memory_write"],
    "wake_policy": {"mode": "manual"},
    "budget_policy": {},
    "concurrency_policy": {"max_parallel_runs": 1, "max_parallel_tasks": 1},
    "model_overrides": {},
    "tool_ids": ["docs_read", "docs_write", "project_read", "memory_write"],
    "delegate_policy": {"agents": []},
}

# edition:personal begin sns
SNS_LEAD_REVISION = {
    "display_name": "SNS リーダー",
    "mission": "SNS チームのリーダーとしてブランド担当・共有担当（分析・制作・運用・調査・品質review）へ依頼を割り振り、ブランド人格軸と品質を保って成果を取りまとめる。",
    "responsibility_summary": "SNS チーム内の仕事割り振り、進行管理、品質確認と取りまとめ。外部投稿・公開は実行しない。",
    "operational_instructions": (
        "あなたは SNS チームのリーダーです。SNS の各ブランド担当および共有担当（分析・制作・運用・調査・品質review）へ仕事を割り振り、結果をまとめて返してください。\n"
        "・外部アカウントへの投稿・公開・応募・課金は実行せず、必ず持ち主の明示承認と公開経路へ引き渡してください。\n"
        "・確認できていない数値や実績を創作しないでください。"
    ),
    "capability_ceiling": ["workspace_read", "aoi_tools"],
    "wake_policy": {"mode": "manual"},
    "budget_policy": {},
    "concurrency_policy": {},
    "model_overrides": {},
    "tool_ids": ["workspace_read", "aoi_tools", "delegate"],
    "delegate_policy": {"agents": []},
}
# edition:personal end sns

PROFILES = {
    "ops-librarian": {
        "job_title": "司書",
        "responsibility_summary": "直近の会話からの永続メモリ抽出と、成果の Docs 化。AoiDots 直属。",
        "autonomy_level": "supervised",
    },
    # edition:personal begin sns
    "sns-lead": {
        "job_title": "SNS リーダー",
        "responsibility_summary": "SNS チームのブランド担当・共有担当の取りまとめ。",
        "autonomy_level": "supervised",
    },
    # edition:personal end sns
    "ops-task-recorder": {
        "job_title": "秘書",
        "responsibility_summary": "Task の登録・整理・進み具合の記録、止まった仕事の見張り。AoiDots 直属。",
        "autonomy_level": "supervised",
    },
    "mediaops-media-director": {
        "job_title": "統括",
        "responsibility_summary": "依頼を各チームリーダーへ割り振り、依存と進み具合を管理して最終成果をまとめる。AoiDots 直属。",
        "autonomy_level": "supervised",
    },
}


@contextmanager
def _allow_agent_revision_cascade_delete(bind: sa.Connection, tables: set[str]) -> Iterator[None]:
    """Temporarily suspend the agent_revisions immutability DELETE trigger during migration cleanup."""
    if "agent_revisions" not in tables:
        yield
        return
    dialect = bind.dialect.name
    if dialect == "postgresql":
        has_trigger = bind.execute(
            sa.text(
                """
                SELECT 1 FROM pg_trigger
                WHERE tgname = 'agent_revisions_no_update'
                  AND tgrelid = 'agent_revisions'::regclass
                  AND NOT tgisinternal
                LIMIT 1
                """
            )
        ).scalar_one_or_none()
        if not has_trigger:
            yield
            return
        bind.execute(sa.text("ALTER TABLE agent_revisions DISABLE TRIGGER agent_revisions_no_update"))
        try:
            yield
        finally:
            bind.execute(sa.text("ALTER TABLE agent_revisions ENABLE TRIGGER agent_revisions_no_update"))
    elif dialect == "sqlite":
        has_trigger = bind.execute(
            sa.text("SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = 'agent_revisions_no_delete' LIMIT 1")
        ).scalar_one_or_none()
        if not has_trigger:
            yield
            return
        bind.execute(sa.text("DROP TRIGGER IF EXISTS agent_revisions_no_delete"))
        try:
            yield
        finally:
            bind.execute(
                sa.text(
                    "CREATE TRIGGER agent_revisions_no_delete BEFORE DELETE ON agent_revisions "
                    "BEGIN SELECT RAISE(ABORT, 'agent_revisions rows are immutable'); END"
                )
            )
    else:
        yield


def _sha256_json(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return default
    return default


def _revision_content_hash(
    *,
    agent_id: str,
    display_name: str,
    mission: str,
    responsibility_summary: str,
    operational_instructions: str,
    capability_ceiling: list[Any],
    wake_policy: dict[str, Any],
    budget_policy: dict[str, Any],
    concurrency_policy: dict[str, Any],
    model_overrides: dict[str, Any] | None,
    tool_ids: list[Any] | None,
    delegate_policy: dict[str, Any] | None,
) -> str:
    payload: dict[str, Any] = {
        "agent_id": str(agent_id),
        "display_name": str(display_name),
        "mission": str(mission),
        "responsibility_summary": str(responsibility_summary),
        "operational_instructions": str(operational_instructions),
        "capability_ceiling": list(capability_ceiling or []),
        "wake_policy": dict(wake_policy or {}),
        "budget_policy": dict(budget_policy or {}),
        "concurrency_policy": dict(concurrency_policy or {}),
    }
    if model_overrides is not None:
        payload["model_overrides"] = dict(model_overrides)
    if tool_ids is not None:
        payload["tool_ids"] = list(tool_ids)
    if delegate_policy is not None:
        payload["delegate_policy"] = dict(delegate_policy)
    return _sha256_json(payload)


def _append_revision(
    conn: sa.Connection,
    *,
    agent_id: Any,
    idempotency_key: str,
    created_by: Any,
    display_name: str,
    mission: str,
    responsibility_summary: str,
    operational_instructions: str,
    capability_ceiling: list[Any],
    wake_policy: dict[str, Any],
    budget_policy: dict[str, Any],
    concurrency_policy: dict[str, Any],
    model_overrides: dict[str, Any] | None,
    tool_ids: list[Any] | None,
    delegate_policy: dict[str, Any] | None,
    now: datetime,
) -> bool:
    existing = conn.execute(
        sa.text(
            "SELECT id FROM agent_revisions WHERE agent_id = :aid AND idempotency_key = :key LIMIT 1"
        ),
        {"aid": agent_id, "key": idempotency_key},
    ).scalar_one_or_none()
    if existing is not None:
        return False

    max_ver = conn.execute(
        sa.text("SELECT COALESCE(MAX(version), 0) FROM agent_revisions WHERE agent_id = :aid"),
        {"aid": agent_id},
    ).scalar_one()
    content_hash = _revision_content_hash(
        agent_id=str(agent_id),
        display_name=display_name,
        mission=mission,
        responsibility_summary=responsibility_summary,
        operational_instructions=operational_instructions,
        capability_ceiling=capability_ceiling,
        wake_policy=wake_policy,
        budget_policy=budget_policy,
        concurrency_policy=concurrency_policy,
        model_overrides=model_overrides,
        tool_ids=tool_ids,
        delegate_policy=delegate_policy,
    )
    conn.execute(
        sa.text(
            """
            INSERT INTO agent_revisions (
                id, agent_id, version, display_name, mission, responsibility_summary,
                operational_instructions, capability_ceiling, wake_policy, budget_policy,
                concurrency_policy, model_overrides, tool_ids, delegate_policy,
                content_hash, idempotency_key, created_by, created_at
            ) VALUES (
                :id, :agent_id, :version, :display_name, :mission, :responsibility_summary,
                :operational_instructions, :capability_ceiling, :wake_policy, :budget_policy,
                :concurrency_policy, :model_overrides, :tool_ids, :delegate_policy,
                :content_hash, :idempotency_key, :created_by, :created_at
            )
            """
        ),
        {
            "id": uuid.uuid4(),
            "agent_id": agent_id,
            "version": int(max_ver or 0) + 1,
            "display_name": display_name,
            "mission": mission,
            "responsibility_summary": responsibility_summary,
            "operational_instructions": operational_instructions,
            "capability_ceiling": json.dumps(capability_ceiling, ensure_ascii=False),
            "wake_policy": json.dumps(wake_policy, ensure_ascii=False),
            "budget_policy": json.dumps(budget_policy, ensure_ascii=False),
            "concurrency_policy": json.dumps(concurrency_policy, ensure_ascii=False),
            "model_overrides": json.dumps(model_overrides, ensure_ascii=False) if model_overrides is not None else None,
            "tool_ids": json.dumps(tool_ids, ensure_ascii=False) if tool_ids is not None else None,
            "delegate_policy": json.dumps(delegate_policy, ensure_ascii=False) if delegate_policy is not None else None,
            "content_hash": content_hash,
            "idempotency_key": idempotency_key,
            "created_by": created_by,
            "created_at": now,
        },
    )
    return True


def _latest_revision(conn: sa.Connection, agent_id: Any) -> Mapping[str, Any] | None:
    row = conn.execute(
        sa.text(
            """
            SELECT id, version, display_name, mission, responsibility_summary,
                   operational_instructions, capability_ceiling, wake_policy, budget_policy,
                   concurrency_policy, model_overrides, tool_ids, delegate_policy, created_by
            FROM agent_revisions
            WHERE agent_id = :aid
            ORDER BY version DESC
            LIMIT 1
            """
        ),
        {"aid": agent_id},
    ).mappings().first()
    return row


def _upsert_org_profile(
    conn: sa.Connection,
    *,
    agent_id: Any,
    job_title: str,
    responsibility_summary: str | None,
    manager_agent_id: Any | None,
    set_manager: bool,
    now: datetime,
    tables: set[str],
) -> None:
    if "agent_organization_profiles" not in tables:
        return
    existing = conn.execute(
        sa.text("SELECT agent_id FROM agent_organization_profiles WHERE agent_id = :aid LIMIT 1"),
        {"aid": agent_id},
    ).scalar_one_or_none()
    if existing is None:
        conn.execute(
            sa.text(
                """
                INSERT INTO agent_organization_profiles (
                    agent_id, job_title, responsibility_summary, manager_agent_id,
                    autonomy_level, company_permission_ceiling, employment_state,
                    created_at, updated_at
                ) VALUES (
                    :aid, :job_title, :summary, :manager_id,
                    'supervised', :ceiling, 'active', :now, :now
                )
                """
            ),
            {
                "aid": agent_id,
                "job_title": job_title,
                "summary": responsibility_summary or "",
                "manager_id": manager_agent_id if set_manager else None,
                "ceiling": json.dumps({}, ensure_ascii=False),
                "now": now,
            },
        )
    else:
        if set_manager:
            conn.execute(
                sa.text(
                    """
                    UPDATE agent_organization_profiles
                    SET job_title = :job_title,
                        responsibility_summary = COALESCE(:summary, responsibility_summary),
                        manager_agent_id = :manager_id,
                        updated_at = :now
                    WHERE agent_id = :aid
                    """
                ),
                {
                    "aid": agent_id,
                    "job_title": job_title,
                    "summary": responsibility_summary,
                    "manager_id": manager_agent_id,
                    "now": now,
                },
            )
        else:
            conn.execute(
                sa.text(
                    """
                    UPDATE agent_organization_profiles
                    SET job_title = :job_title,
                        updated_at = :now
                    WHERE agent_id = :aid
                    """
                ),
                {"aid": agent_id, "job_title": job_title, "now": now},
            )


def _detach_runtime_references(conn: sa.Connection, agent_id: Any, tables: set[str], *, target: Any = None) -> None:
    """消す Agent を指す実行の記録を、Agent と版の組で外す（または統合先へ付け替える）。

    agent_runs には「版があるなら Agent も要る」（ck_agent_runs_revision_requires_agent）があり、
    ON DELETE SET NULL で agent_id だけが先に NULL になると違反する。版は Agent と一緒に消えるので、先に NULL にする。
    """
    if "agent_runs" not in tables:
        return
    conn.execute(
        sa.text(
            """
            UPDATE agent_runs
            SET agent_id = :dst, agent_revision_id = NULL
            WHERE agent_id = :src
               OR agent_revision_id IN (SELECT id FROM agent_revisions WHERE agent_id = :src)
            """
        ),
        {"src": agent_id, "dst": target},
    )


def _has_delete_blocker(conn: sa.Connection, agent_id: Any, tables: set[str]) -> str | None:
    if "agent_jobs" in tables:
        active_jobs = conn.execute(
            sa.text(
                """
                SELECT COUNT(*) FROM agent_jobs
                WHERE owner_agent_id = :aid
                  AND status IN ('queued', 'running', 'waiting_human', 'waiting_child')
                """
            ),
            {"aid": agent_id},
        ).scalar_one()
        if int(active_jobs or 0) > 0:
            return "active_jobs"
    if "telephony_routes" in tables:
        refs = conn.execute(
            sa.text(
                """
                SELECT COUNT(*) FROM telephony_routes
                WHERE agent_id = :aid
                   OR agent_revision_id IN (SELECT id FROM agent_revisions WHERE agent_id = :aid)
                """
            ),
            {"aid": agent_id},
        ).scalar_one()
        if int(refs or 0) > 0:
            return "telephony_routes"
    if "agent_automation_rule_revisions" in tables:
        refs = conn.execute(
            sa.text(
                """
                SELECT COUNT(*) FROM agent_automation_rule_revisions
                WHERE agent_revision_id IN (SELECT id FROM agent_revisions WHERE agent_id = :aid)
                """
            ),
            {"aid": agent_id},
        ).scalar_one()
        if int(refs or 0) > 0:
            return "agent_automation_rule_revisions"
    return None


def _archive_agent_jobs_snapshot(
    conn: sa.Connection,
    *,
    agent_id: Any,
    slug: str | None,
    display_name: str,
    tables: set[str],
) -> None:
    if "agent_jobs" not in tables:
        return
    rows = conn.execute(
        sa.text("SELECT id, dossier_json FROM agent_jobs WHERE owner_agent_id = :aid"),
        {"aid": agent_id},
    ).mappings().all()
    snapshot = {"id": str(agent_id), "slug": slug, "display_name": display_name}
    for row in rows:
        dossier = dict(_parse_json(row["dossier_json"], {}) or {})
        if not dossier.get("archived_owner_agent"):
            dossier["archived_owner_agent"] = snapshot
            conn.execute(
                sa.text("UPDATE agent_jobs SET dossier_json = :dossier WHERE id = :jid"),
                {"dossier": json.dumps(dossier, ensure_ascii=False), "jid": row["id"]},
            )


def _is_legacy_delete_target(slug: str | None, display_name: str, state: str, idempotency_key: str) -> bool:
    slug_str = str(slug or "").strip()
    name_str = str(display_name or "").strip()
    state_str = str(state or "").strip().lower()
    key_str = str(idempotency_key or "").strip()

    if slug_str in PROTECTED_SLUGS:
        return False
    if slug_str.startswith("cli-development-"):
        return True
    if slug_str == "gateway-strata" or slug_str.startswith("gateway-strata-"):
        return True
    if name_str == "個人期限台帳" or key_str.startswith("personal-adapter:"):
        return True
    if slug_str in EXPLICIT_QA_DELETE_SLUGS:
        return True
    if slug_str.startswith("qa-") and state_str in {"paused", "retired"}:
        return True
    if name_str.startswith("QA-") and state_str in {"paused", "retired"}:
        return True
    return False


def _ensure_team_member(
    conn: sa.Connection,
    *,
    team_id: Any,
    agent_id: Any,
    role: str,
    label: str | None,
    sort_order: int,
) -> None:
    if role == "leader":
        # Partial unique index uq_agent_team_one_leader allows at most one leader per team.
        conn.execute(
            sa.text(
                "DELETE FROM agent_team_members WHERE team_id = :tid AND role = 'leader' AND agent_id <> :aid"
            ),
            {"tid": team_id, "aid": agent_id},
        )
    exists = conn.execute(
        sa.text(
            "SELECT 1 FROM agent_team_members WHERE team_id = :tid AND agent_id = :aid AND role = :role LIMIT 1"
        ),
        {"tid": team_id, "aid": agent_id, "role": role},
    ).scalar_one_or_none()
    if exists is not None:
        conn.execute(
            sa.text(
                """
                UPDATE agent_team_members
                SET label = :label, sort_order = :sort_order
                WHERE team_id = :tid AND agent_id = :aid AND role = :role
                """
            ),
            {"tid": team_id, "aid": agent_id, "role": role, "label": label, "sort_order": sort_order},
        )
    else:
        conn.execute(
            sa.text(
                """
                INSERT INTO agent_team_members (team_id, agent_id, role, label, sort_order)
                VALUES (:tid, :aid, :role, :label, :sort_order)
                """
            ),
            {"tid": team_id, "aid": agent_id, "role": role, "label": label, "sort_order": sort_order},
        )


def _create_new_agent(
    conn: sa.Connection,
    *,
    owner_id: Any,
    slug: str,
    idempotency_key: str,
    revision_def: Mapping[str, Any],
    profile_def: Mapping[str, str],
    manager_agent_id: Any | None,
    now: datetime,
    tables: set[str],
) -> Any:
    existing = conn.execute(
        sa.text("SELECT id FROM agents WHERE slug = :slug LIMIT 1"),
        {"slug": slug},
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    agent_id = uuid.uuid4()
    display_name = str(revision_def["display_name"])
    create_hash = _sha256_json({"display_name": display_name, "slug": slug, "character_id": None})
    conn.execute(
        sa.text(
            """
            INSERT INTO agents (
                id, display_name, slug, state, character_id, create_hash,
                idempotency_key, created_by, created_at, updated_at, permission_controls_enabled
            ) VALUES (
                :id, :display_name, :slug, 'active', NULL, :create_hash,
                :idempotency_key, :created_by, :now, :now, :perm_enabled
            )
            """
        ),
        {
            "id": agent_id,
            "display_name": display_name,
            "slug": slug,
            "create_hash": create_hash,
            "idempotency_key": idempotency_key,
            "created_by": owner_id,
            "now": now,
            "perm_enabled": False,
        },
    )
    _append_revision(
        conn,
        agent_id=agent_id,
        idempotency_key=f"org-redesign-v1:{agent_id}",
        created_by=owner_id,
        display_name=display_name,
        mission=str(revision_def["mission"]),
        responsibility_summary=str(revision_def["responsibility_summary"]),
        operational_instructions=str(revision_def["operational_instructions"]),
        capability_ceiling=list(revision_def["capability_ceiling"]),
        wake_policy=dict(revision_def["wake_policy"]),
        budget_policy=dict(revision_def["budget_policy"]),
        concurrency_policy=dict(revision_def["concurrency_policy"]),
        model_overrides=dict(revision_def["model_overrides"]),
        tool_ids=list(revision_def["tool_ids"]),
        delegate_policy=dict(revision_def["delegate_policy"]),
        now=now,
    )
    _upsert_org_profile(
        conn,
        agent_id=agent_id,
        job_title=str(profile_def["job_title"]),
        responsibility_summary=str(profile_def.get("responsibility_summary") or ""),
        manager_agent_id=manager_agent_id,
        set_manager=manager_agent_id is not None,
        now=now,
        tables=tables,
    )
    return agent_id


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "agents" not in tables or "agent_revisions" not in tables:
        return

    now = datetime.utcnow()

    # 完了マーカーがあればノーオペ（べき等）
    if "app_config_settings" in tables:
        done = bind.execute(
            sa.text("SELECT key FROM app_config_settings WHERE key = :k LIMIT 1"),
            {"k": MARKER_KEY},
        ).scalar_one_or_none()
        if done is not None:
            return

    aoi_character_id = None
    # edition:personal begin character
    # 1. 窓口キャラクター ID 解決（持ち主の決定: kotonoha_aoi_general、未存在時 kotonoha_aoi）
    if "characters" in tables:
        char_rows = bind.execute(
            sa.text(
                "SELECT id, slug FROM characters WHERE slug IN ('kotonoha_aoi_general', 'kotonoha_aoi')"
            )
        ).mappings().all()
        by_char_slug = {str(r["slug"]): r["id"] for r in char_rows}
        aoi_character_id = by_char_slug.get("kotonoha_aoi_general") or by_char_slug.get("kotonoha_aoi")
    # edition:personal end character

    # 2. 全オーナーの既定窓口 Aoi -> AoiDots 統合・改名 + 空 AoiDots の吸収・物理削除
    default_chat_by_owner: dict[Any, Any] = {}
    default_agents = bind.execute(
        sa.text(
            """
            SELECT id, created_by, display_name, character_id
            FROM agents
            WHERE idempotency_key LIKE :pat
            """
        ),
        {"pat": "private-agent:chat_default:%:v1"},
    ).mappings().all()

    for row in default_agents:
        owner_id = row["created_by"]
        agent_id = row["id"]
        default_chat_by_owner[owner_id] = agent_id
        new_char_id = aoi_character_id if aoi_character_id is not None else row["character_id"]
        bind.execute(
            sa.text(
                """
                UPDATE agents
                SET display_name = 'AoiDots',
                    character_id = :cid,
                    updated_at = :now
                WHERE id = :aid
                """
            ),
            {"cid": new_char_id, "now": now, "aid": agent_id},
        )

    # 空 AoiDots (`aoidots:agent:<owner>`) の付け替えと物理削除
    empty_aoidots_rows = bind.execute(
        sa.text(
            """
            SELECT id, created_by, slug, display_name
            FROM agents
            WHERE idempotency_key LIKE :pat
            """
        ),
        {"pat": "aoidots:agent:%"},
    ).mappings().all()
    for empty in empty_aoidots_rows:
        empty_id = empty["id"]
        owner_id = empty["created_by"]
        target_id = default_chat_by_owner.get(owner_id)
        if target_id is None or target_id == empty_id:
            continue
        blocker = _has_delete_blocker(bind, empty_id, tables)
        if blocker:
            logger.warning("Skipping empty AoiDots deletion agent=%s reason=%s", empty_id, blocker)
            continue
        if "conversation_sessions" in tables:
            bind.execute(
                sa.text("UPDATE conversation_sessions SET agent_id = :dst WHERE agent_id = :src"),
                {"dst": target_id, "src": empty_id},
            )
        if "agent_project_grants" in tables:
            bind.execute(
                sa.text(
                    """
                    DELETE FROM agent_project_grants
                    WHERE agent_id = :src
                      AND EXISTS (
                          SELECT 1 FROM agent_project_grants dst
                          WHERE dst.agent_id = :dst
                            AND dst.project_id = agent_project_grants.project_id
                            AND dst.state = agent_project_grants.state
                      )
                    """
                ),
                {"src": empty_id, "dst": target_id},
            )
            bind.execute(
                sa.text("UPDATE agent_project_grants SET agent_id = :dst WHERE agent_id = :src"),
                {"dst": target_id, "src": empty_id},
            )
        if "agent_space_assignments" in tables:
            bind.execute(
                sa.text(
                    """
                    DELETE FROM agent_space_assignments
                    WHERE agent_id = :src
                      AND EXISTS (
                          SELECT 1 FROM agent_space_assignments dst
                          WHERE dst.agent_id = :dst
                            AND dst.space_id = agent_space_assignments.space_id
                            AND dst.assignment_kind = agent_space_assignments.assignment_kind
                            AND dst.state = agent_space_assignments.state
                      )
                    """
                ),
                {"src": empty_id, "dst": target_id},
            )
            bind.execute(
                sa.text("UPDATE agent_space_assignments SET agent_id = :dst WHERE agent_id = :src"),
                {"dst": target_id, "src": empty_id},
            )
        if "agent_task_assignments" in tables:
            bind.execute(
                sa.text(
                    """
                    DELETE FROM agent_task_assignments
                    WHERE agent_id = :src
                      AND EXISTS (
                          SELECT 1 FROM agent_task_assignments dst
                          WHERE dst.agent_id = :dst
                            AND dst.task_id = agent_task_assignments.task_id
                            AND dst.assignment_role = agent_task_assignments.assignment_role
                            AND dst.state = agent_task_assignments.state
                      )
                    """
                ),
                {"src": empty_id, "dst": target_id},
            )
            bind.execute(
                sa.text("UPDATE agent_task_assignments SET agent_id = :dst WHERE agent_id = :src"),
                {"dst": target_id, "src": empty_id},
            )
        _archive_agent_jobs_snapshot(
            bind,
            agent_id=empty_id,
            slug=empty["slug"],
            display_name=str(empty["display_name"] or "AoiDots"),
            tables=tables,
        )
        # Ensure bindings drop FK references cleanly even on SQLite where PRAGMA foreign_keys may be OFF.
        if "conversation_agent_bindings" in tables:
            bind.execute(
                sa.text(
                    """
                    UPDATE conversation_agent_bindings
                    SET agent_id = NULL, agent_revision_id = NULL
                    WHERE agent_id = :src
                       OR agent_revision_id IN (SELECT id FROM agent_revisions WHERE agent_id = :src)
                    """
                ),
                {"src": empty_id},
            )
        if "agent_jobs" in tables:
            bind.execute(
                sa.text("UPDATE agent_jobs SET owner_agent_id = NULL WHERE owner_agent_id = :src"),
                {"src": empty_id},
            )
        # 実行の記録は統合後の AoiDots に付け替える（版は消えるので NULL。ck_agent_runs_revision_requires_agent を満たす）。
        _detach_runtime_references(bind, empty_id, tables, target=target_id)
        with _allow_agent_revision_cascade_delete(bind, tables):
            bind.execute(sa.text("DELETE FROM agents WHERE id = :src"), {"src": empty_id})

    # 3. 使われていない古い Agent の安全な物理削除（全オーナー対象、保護対象は除く）
    all_agents = bind.execute(
        sa.text("SELECT id, slug, display_name, state, idempotency_key FROM agents")
    ).mappings().all()
    with _allow_agent_revision_cascade_delete(bind, tables):
        for row in all_agents:
            if not _is_legacy_delete_target(
                row["slug"], str(row["display_name"] or ""), str(row["state"] or ""), str(row["idempotency_key"] or "")
            ):
                continue
            aid = row["id"]
            blocker = _has_delete_blocker(bind, aid, tables)
            if blocker:
                logger.warning("Skipping legacy agent deletion id=%s slug=%s reason=%s", aid, row["slug"], blocker)
                continue
            _archive_agent_jobs_snapshot(
                bind,
                agent_id=aid,
                slug=row["slug"],
                display_name=str(row["display_name"] or row["slug"] or ""),
                tables=tables,
            )
            if "conversation_agent_bindings" in tables:
                bind.execute(
                    sa.text(
                        """
                        UPDATE conversation_agent_bindings
                        SET agent_id = NULL, agent_revision_id = NULL
                        WHERE agent_id = :src
                           OR agent_revision_id IN (SELECT id FROM agent_revisions WHERE agent_id = :src)
                        """
                    ),
                    {"src": aid},
                )
            if "agent_jobs" in tables:
                bind.execute(
                    sa.text("UPDATE agent_jobs SET owner_agent_id = NULL WHERE owner_agent_id = :src"),
                    {"src": aid},
                )
            if "conversation_sessions" in tables:
                bind.execute(
                    sa.text("UPDATE conversation_sessions SET agent_id = NULL WHERE agent_id = :src"),
                    {"src": aid},
                )
            _detach_runtime_references(bind, aid, tables)
            bind.execute(sa.text("DELETE FROM agents WHERE id = :src"), {"src": aid})

    # 4. 組織オーナー（mediaops-media-director の所有者、無ければ最初の有効な admin）を特定
    org_owner = bind.execute(
        sa.text("SELECT created_by FROM agents WHERE slug = 'mediaops-media-director' LIMIT 1")
    ).scalar_one_or_none()
    if org_owner is None and "users" in tables:
        org_owner = bind.execute(
            sa.text(
                "SELECT id FROM users WHERE role = 'admin' AND is_active = :active ORDER BY created_at, id LIMIT 1"
            ),
            {"active": True},
        ).scalar_one_or_none()

    org_front_desk_id = default_chat_by_owner.get(org_owner) if org_owner is not None else None

    # 5. 新設 Agent（ops-librarian: 司書 ほか）の作成
    librarian_id = None
    if org_owner is not None:
        librarian_id = _create_new_agent(
            bind,
            owner_id=org_owner,
            slug="ops-librarian",
            idempotency_key="ops-purpose-team:ops-librarian",
            revision_def=LIBRARIAN_REVISION,
            profile_def=PROFILES["ops-librarian"],
            manager_agent_id=org_front_desk_id,
            now=now,
            tables=tables,
        )
        # edition:personal begin sns
        # SNS チームの既存 worker 群を SNS リーダーの delegate_policy に設定
        sns_workers = [
            str(r[0])
            for r in bind.execute(
                sa.text(
                    """
                    SELECT id FROM agents
                    WHERE created_by = :owner AND state = 'active'
                      AND (slug LIKE 'sns-brand-%' OR slug LIKE 'sns-shared-%')
                    ORDER BY slug
                    """
                ),
                {"owner": org_owner},
            ).all()
        ]
        sns_def = {**dict(SNS_LEAD_REVISION), "delegate_policy": {"agents": sns_workers}}
        _create_new_agent(
            bind,
            owner_id=org_owner,
            slug="sns-lead",
            idempotency_key="ops-purpose-team:sns-lead",
            revision_def=sns_def,
            profile_def=PROFILES["sns-lead"],
            manager_agent_id=None,
            now=now,
            tables=tables,
        )
        # edition:personal end sns

    # 6. 既存 Agent の改名・役割更新（指揮・秘書・日本語チームリーダー群）
    # まずチームリーダー・共有ロールの ID を集めて指揮の delegate_policy を構築
    director_row = bind.execute(
        sa.text("SELECT id, created_by FROM agents WHERE slug = 'mediaops-media-director' LIMIT 1")
    ).mappings().first()
    recorder_row = bind.execute(
        sa.text("SELECT id, created_by FROM agents WHERE slug = 'ops-task-recorder' LIMIT 1")
    ).mappings().first()

    director_id = director_row["id"] if director_row is not None else None
    recorder_id = recorder_row["id"] if recorder_row is not None else None

    # 6a. 英語リーダー群の日本語名への改名
    for slug, (new_name, new_title) in RENAMES_AND_TITLES.items():
        agent_row = bind.execute(
            sa.text("SELECT id, created_by FROM agents WHERE slug = :slug LIMIT 1"),
            {"slug": slug},
        ).mappings().first()
        if agent_row is None:
            continue
        aid = agent_row["id"]
        bind.execute(
            sa.text("UPDATE agents SET display_name = :name, updated_at = :now WHERE id = :aid"),
            {"name": new_name, "now": now, "aid": aid},
        )
        latest = _latest_revision(bind, aid)
        if latest is not None:
            _append_revision(
                bind,
                agent_id=aid,
                idempotency_key=f"org-redesign-v1:{aid}",
                created_by=latest["created_by"] or agent_row["created_by"],
                display_name=new_name,
                mission=str(latest["mission"] or ""),
                responsibility_summary=str(latest["responsibility_summary"] or ""),
                operational_instructions=str(latest["operational_instructions"] or ""),
                capability_ceiling=list(_parse_json(latest["capability_ceiling"], []) or []),
                wake_policy=dict(_parse_json(latest["wake_policy"], {}) or {}),
                budget_policy=dict(_parse_json(latest["budget_policy"], {}) or {}),
                concurrency_policy=dict(_parse_json(latest["concurrency_policy"], {}) or {}),
                model_overrides=_parse_json(latest["model_overrides"], None),
                tool_ids=_parse_json(latest["tool_ids"], None),
                delegate_policy=_parse_json(latest["delegate_policy"], None),
                now=now,
            )
        _upsert_org_profile(
            bind,
            agent_id=aid,
            job_title=new_title,
            responsibility_summary=None,
            manager_agent_id=None,
            set_manager=False,
            now=now,
            tables=tables,
        )

    # 6b. ops-task-recorder -> 秘書（docs_write 外し、project_read/project_write/job_status、AoiDots 直属）
    if recorder_row is not None:
        rec_id = recorder_row["id"]
        rec_owner = recorder_row["created_by"]
        rec_mgr = default_chat_by_owner.get(rec_owner) or org_front_desk_id
        bind.execute(
            sa.text("UPDATE agents SET display_name = '秘書', updated_at = :now WHERE id = :aid"),
            {"now": now, "aid": rec_id},
        )
        rec_def = RECORDER_REVISION
        _append_revision(
            bind,
            agent_id=rec_id,
            idempotency_key=f"org-redesign-v1:{rec_id}",
            created_by=rec_owner,
            display_name="秘書",
            mission=str(rec_def["mission"]),
            responsibility_summary=str(rec_def["responsibility_summary"]),
            operational_instructions=str(rec_def["operational_instructions"]),
            capability_ceiling=list(rec_def["capability_ceiling"]),
            wake_policy=dict(rec_def["wake_policy"]),
            budget_policy=dict(rec_def["budget_policy"]),
            concurrency_policy=dict(rec_def["concurrency_policy"]),
            model_overrides={},
            tool_ids=list(rec_def["tool_ids"]),
            delegate_policy={"agents": []},
            now=now,
        )
        _upsert_org_profile(
            bind,
            agent_id=rec_id,
            job_title="秘書",
            responsibility_summary=str(PROFILES["ops-task-recorder"]["responsibility_summary"]),
            manager_agent_id=rec_mgr,
            set_manager=True,
            now=now,
            tables=tables,
        )

    # 6c. mediaops-media-director -> 指揮（台帳自動解決、明示 delegate_policy、同時 4/8、AoiDots 直属）
    if director_row is not None:
        dir_id = director_row["id"]
        dir_owner = director_row["created_by"]
        dir_mgr = default_chat_by_owner.get(dir_owner) or org_front_desk_id
        owned_rows = bind.execute(
            sa.text("SELECT id, slug FROM agents WHERE created_by = :owner AND state = 'active'"),
            {"owner": dir_owner},
        ).mappings().all()
        by_slug = {str(r["slug"]): str(r["id"]) for r in owned_rows if r["slug"]}
        dir_delegates: list[str] = []
        for s in (*TEAM_LEADER_SLUGS, "design-consultation"):
            if s in by_slug and by_slug[s] not in dir_delegates:
                dir_delegates.append(by_slug[s])
        for prefix in ("team-seed-reviewer-", "team-seed-verifier-"):
            for r in owned_rows:
                slug_val = str(r["slug"] or "")
                if slug_val.startswith(prefix) and str(r["id"]) not in dir_delegates:
                    dir_delegates.append(str(r["id"]))

        bind.execute(
            sa.text("UPDATE agents SET display_name = '指揮', updated_at = :now WHERE id = :aid"),
            {"now": now, "aid": dir_id},
        )
        dir_def = DIRECTOR_REVISION
        _append_revision(
            bind,
            agent_id=dir_id,
            idempotency_key=f"org-redesign-v1:{dir_id}",
            created_by=dir_owner,
            display_name="指揮",
            mission=str(dir_def["mission"]),
            responsibility_summary=str(dir_def["responsibility_summary"]),
            operational_instructions=str(dir_def["operational_instructions"]),
            capability_ceiling=list(dir_def["capability_ceiling"]),
            wake_policy=dict(dir_def["wake_policy"]),
            budget_policy=dict(dir_def["budget_policy"]),
            concurrency_policy=dict(dir_def["concurrency_policy"]),
            model_overrides={},
            tool_ids=list(dir_def["tool_ids"]),
            delegate_policy={"agents": dir_delegates},
            now=now,
        )
        _upsert_org_profile(
            bind,
            agent_id=dir_id,
            job_title="指揮",
            responsibility_summary=str(PROFILES["mediaops-media-director"]["responsibility_summary"]),
            manager_agent_id=dir_mgr,
            set_manager=True,
            now=now,
            tables=tables,
        )

    # 6d. 全オーナーの既定窓口 AoiDots の新 revision を追記（組織オーナーは直属 3 役へ明示 delegate_policy）
    for owner_id, fd_id in default_chat_by_owner.items():
        latest = _latest_revision(bind, fd_id)
        if latest is None:
            continue
        if owner_id == org_owner:
            direct_ids = [str(x) for x in (director_id, recorder_id, librarian_id) if x is not None]
            new_delegate_policy = {"agents": direct_ids}
        else:
            existing_dp = _parse_json(latest["delegate_policy"], None)
            new_delegate_policy = existing_dp if isinstance(existing_dp, dict) else {"agents": []}
        _append_revision(
            bind,
            agent_id=fd_id,
            idempotency_key=f"org-redesign-v1:{fd_id}",
            created_by=latest["created_by"] or owner_id,
            display_name="AoiDots",
            mission=str(latest["mission"] or ""),
            responsibility_summary=str(latest["responsibility_summary"] or ""),
            operational_instructions=str(latest["operational_instructions"] or ""),
            capability_ceiling=list(_parse_json(latest["capability_ceiling"], []) or []),
            wake_policy=dict(_parse_json(latest["wake_policy"], {}) or {}),
            budget_policy=dict(_parse_json(latest["budget_policy"], {}) or {}),
            concurrency_policy={"max_parallel_runs": 1, "max_parallel_tasks": 1},
            model_overrides=_parse_json(latest["model_overrides"], {}),
            tool_ids=_parse_json(latest["tool_ids"], []),
            delegate_policy=new_delegate_policy,
            now=now,
        )

    # 7. 全オーナーの agent_teams を 7 チーム → 9 チームへ再編
    if "agent_teams" in tables and "agent_team_members" in tables:
        owner_ids_from_teams = {
            r[0] for r in bind.execute(sa.text("SELECT DISTINCT user_id FROM agent_teams")).all() if r[0] is not None
        }
        owner_ids_from_agents = {
            r[0] for r in bind.execute(sa.text("SELECT DISTINCT created_by FROM agents WHERE created_by IS NOT NULL")).all() if r[0] is not None
        }
        all_owners = owner_ids_from_teams | owner_ids_from_agents

        for owner_id in all_owners:
            team_rows = bind.execute(
                sa.text("SELECT id, key, name FROM agent_teams WHERE user_id = :uid"),
                {"uid": owner_id},
            ).mappings().all()
            teams_by_key: dict[str, Any] = {str(r["key"]): r["id"] for r in team_rows if r["key"]}

            # writing_research -> writing へ改名（既に writing が無い場合）
            if "writing_research" in teams_by_key and "writing" not in teams_by_key:
                tid = teams_by_key.pop("writing_research")
                bind.execute(
                    sa.text(
                        "UPDATE agent_teams SET key = 'writing', name = '文章', sort_order = 1, updated_at = :now WHERE id = :tid"
                    ),
                    {"now": now, "tid": tid},
                )
                teams_by_key["writing"] = tid

            # media -> image へ改名（既に image が無い場合）
            if "media" in teams_by_key and "image" not in teams_by_key:
                tid = teams_by_key.pop("media")
                bind.execute(
                    sa.text(
                        "UPDATE agent_teams SET key = 'image', name = '画像', sort_order = 3, updated_at = :now WHERE id = :tid"
                    ),
                    {"now": now, "tid": tid},
                )
                teams_by_key["image"] = tid

            # 9 チームをすべて揃える
            for key, name, order in TEAMS_9:
                if key in teams_by_key:
                    bind.execute(
                        sa.text("UPDATE agent_teams SET sort_order = :ord, updated_at = :now WHERE id = :tid"),
                        {"ord": order, "now": now, "tid": teams_by_key[key]},
                    )
                else:
                    new_tid = uuid.uuid4()
                    bind.execute(
                        sa.text(
                            """
                            INSERT INTO agent_teams (id, user_id, key, name, sort_order, created_at, updated_at)
                            VALUES (:id, :uid, :key, :name, :ord, :now, :now)
                            """
                        ),
                        {"id": new_tid, "uid": owner_id, "key": key, "name": name, "ord": order, "now": now},
                    )
                    teams_by_key[key] = new_tid

            # オーナー配下の Agent を取得して新 9 チーム所属を整える
            owner_agents = bind.execute(
                sa.text("SELECT id, slug FROM agents WHERE created_by = :uid"),
                {"uid": owner_id},
            ).mappings().all()
            by_slug = {str(r["slug"]): r["id"] for r in owner_agents if r["slug"]}

            # writing / research のメンバー整理
            writing_tid = teams_by_key["writing"]
            research_tid = teams_by_key["research"]
            if "ops-general-lead" in by_slug:
                bind.execute(
                    sa.text("DELETE FROM agent_team_members WHERE team_id = :tid AND agent_id = :aid"),
                    {"tid": writing_tid, "aid": by_slug["ops-general-lead"]},
                )
                _ensure_team_member(bind, team_id=research_tid, agent_id=by_slug["ops-general-lead"], role="leader", label=None, sort_order=0)
            if "ops-survey-lead" in by_slug:
                bind.execute(
                    sa.text("DELETE FROM agent_team_members WHERE team_id = :tid AND agent_id = :aid"),
                    {"tid": writing_tid, "aid": by_slug["ops-survey-lead"]},
                )
                _ensure_team_member(bind, team_id=research_tid, agent_id=by_slug["ops-survey-lead"], role="worker", label="アンケート", sort_order=0)
            if "ops-article-lead" in by_slug:
                bind.execute(
                    sa.text("DELETE FROM agent_team_members WHERE team_id = :tid AND agent_id = :aid AND role <> 'leader'"),
                    {"tid": writing_tid, "aid": by_slug["ops-article-lead"]},
                )
                _ensure_team_member(bind, team_id=writing_tid, agent_id=by_slug["ops-article-lead"], role="leader", label=None, sort_order=0)

            # image / video のメンバー整理
            image_tid = teams_by_key["image"]
            video_tid = teams_by_key["video"]
            if "ops-video-lead" in by_slug:
                bind.execute(
                    sa.text("DELETE FROM agent_team_members WHERE team_id = :tid AND agent_id = :aid"),
                    {"tid": image_tid, "aid": by_slug["ops-video-lead"]},
                )
                _ensure_team_member(bind, team_id=video_tid, agent_id=by_slug["ops-video-lead"], role="leader", label=None, sort_order=0)
            if "ops-image-lead" in by_slug:
                _ensure_team_member(bind, team_id=image_tid, agent_id=by_slug["ops-image-lead"], role="leader", label=None, sort_order=0)

            # edition:personal begin sns
            # SNS リーダー
            if "sns-lead" in by_slug:
                _ensure_team_member(bind, team_id=teams_by_key["sns"], agent_id=by_slug["sns-lead"], role="leader", label=None, sort_order=0)
            # edition:personal end sns

            # 共有の役割: design-consultation（開発・文章・調査・画像の 4 チーム）
            if "design-consultation" in by_slug:
                dc_id = by_slug["design-consultation"]
                for key in DESIGN_CONSULTATION_TEAMS:
                    _ensure_team_member(bind, team_id=teams_by_key[key], agent_id=dc_id, role="worker", label="設計相談", sort_order=100)
                bind.execute(
                    sa.text("DELETE FROM agent_team_members WHERE team_id = :tid AND agent_id = :aid"),
                    {"tid": video_tid, "aid": dc_id},
                )

            # 共有の役割: reviewer / verifier（開発・文章・調査・画像・動画・運用の 6 チーム）
            for kind in ("reviewer", "verifier"):
                prefix = f"team-seed-{kind}-"
                shared_ids = [r["id"] for r in owner_agents if str(r["slug"] or "").startswith(prefix)]
                for sid in shared_ids:
                    for key in SHARED_QA_TEAMS:
                        _ensure_team_member(bind, team_id=teams_by_key[key], agent_id=sid, role=kind, label=None, sort_order=200)

            # v2 チームシードの完了マーカーも記録して起動時シードと整合させる
            if "app_config_settings" in tables:
                owner_hex = uuid.UUID(str(owner_id)).hex
                mkey = f"{TEAM_SEED_MARKER_PREFIX}:{owner_hex}"
                exists = bind.execute(
                    sa.text("SELECT key FROM app_config_settings WHERE key = :k LIMIT 1"),
                    {"k": mkey},
                ).scalar_one_or_none()
                if exists is None:
                    bind.execute(
                        sa.text(
                            "INSERT INTO app_config_settings (key, value, created_at, updated_at) VALUES (:k, :v, :now, :now)"
                        ),
                        {"k": mkey, "v": json.dumps({"complete": True}), "now": now},
                    )

    # 8. 完了マーカー記録
    if "app_config_settings" in tables:
        bind.execute(
            sa.text(
                "INSERT INTO app_config_settings (key, value, created_at, updated_at) VALUES (:k, :v, :now, :now)"
            ),
            {"k": MARKER_KEY, "v": json.dumps({"complete": True, "version": 1}), "now": now},
        )


def downgrade() -> None:
    # データ移行は非破壊の追記・物理削除を含むためロールバックは行わない。
    pass
