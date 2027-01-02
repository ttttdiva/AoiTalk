"""CrowdWorks の受注制作の開始前確認・変更範囲の実測・採用判定。

判定は、案件の記録・カード・作業フォルダの実測だけを根拠にし、モデルの申告を根拠にしない。
進め方は ``crowdworks_fulfillment_card``。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import select

from . import change_scope
from .build_verification import workspace_digest

QA_REVIEWER_SLUG = "crowdworks-qa-reviewer"
_HISTORY_LIMIT = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------- #
# 開始前確認
# --------------------------------------------------------------------------- #

def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def evaluate_fulfillment_conditions(session: Any, opportunity: Any, *, check_application: bool = True,
                                          now: datetime | None = None) -> dict[str, Any]:
    """受注制作の開始前確認。``blocking`` が空のときだけ制作に進める。"""

    from ...memory.models.operations import ApplicationDraft
    from ..user_settings_service import get_crowdworks_applicant_profile
    from ...utils.development_requirements import development_blocking_requirements
    from .crowdworks_application_validation import CrowdWorksApplicationError, validate_accepted_application
    from .crowdworks_scan_records import detail_section, latest_assessment, listing_conditions
    from .crowdworks_specialists import is_development_kind, normalize_worker_kind

    now = now or datetime.now(timezone.utc)
    metadata = dict(opportunity.metadata_json or {}) if isinstance(opportunity.metadata_json, dict) else {}
    confirmation = metadata.get("fulfillment_confirmation")
    confirmation = confirmation if isinstance(confirmation, dict) else {}
    blocking: list[dict[str, str]] = []

    def block(code: str, message: str) -> None:
        blocking.append({"code": code, "message": message})

    if opportunity.status != "contract_accepted":
        block("opportunity_not_accepted", f"案件が受注済みの状態ではありません（{opportunity.status}）")
    if metadata.get("escrow_confirmation") is not True:
        block("escrow_unconfirmed", "仮払いの完了を確認できていません")
    if check_application:
        try:
            await validate_accepted_application(session, opportunity)
        except CrowdWorksApplicationError as exc:
            block("application_invalid", f"応募・契約の条件を確認できません（{exc.code}）")

    # 納期: 契約上の納期（案件詳細・契約ページから読んだ日付、または人が入力した日付）を使う。
    # 日付が分からない値は推測せず「未確認」として、人が確認・入力するまで制作を始めない。
    deadline_raw = metadata.get("delivery_deadline_at")
    deadline = _parse_time(deadline_raw)
    deadline_confirmed_by_human = confirmation.get("delivery_deadline_confirmed") is True
    if deadline_raw and deadline is None:
        deadline_status = "invalid"
        block("delivery_deadline_invalid", "納期の記録を解釈できません")
    elif deadline is not None and deadline <= now:
        deadline_status = "passed"
        block("delivery_deadline_passed", f"納期 {deadline.isoformat()} を過ぎています")
    elif deadline is not None:
        deadline_status = "ok"
    elif deadline_confirmed_by_human:
        deadline_status = "confirmed_none"
    else:
        deadline_status = "unconfirmed"
        recorded = str(metadata.get("delivery_deadline_evidence") or "").strip()
        block("delivery_deadline_unconfirmed",
              "契約上の納期を確認できていません。人が納期を確認して入力するか、納期の定めが無いことを確認してください"
              + (f"（案件の記載: {recorded[:80]}）" if recorded else ""))
    delivery_estimate = None
    draft_id = metadata.get("application_draft_id")
    if draft_id:
        try:
            draft = await session.get(ApplicationDraft, UUID(str(draft_id)))
        except (TypeError, ValueError):
            draft = None
        if draft is not None and draft.opportunity_id == opportunity.id:
            delivery_estimate = draft.delivery_estimate

    # 依頼本文だけで判定する（クライアント欄の「本人確認済み」やフッタの注意書きは要求ではない）。
    detected = listing_conditions(detail_section(opportunity.source_text))
    assessment = await latest_assessment(session, opportunity.id)

    # AI 利用条件
    if detected["ai_usage"] == "forbidden" or (assessment is not None and assessment.ai_usage == "forbidden"):
        ai_usage = "forbidden"
        block("ai_use_forbidden", "案件でAIの利用が禁止されています（AIで制作できません）")
    elif detected["ai_usage"] == "allowed" or (assessment is not None and assessment.ai_usage == "allowed"):
        ai_usage = "allowed"
    else:
        ai_usage = "unknown"

    # 素材
    kind = normalize_worker_kind(metadata.get("worker_kind"))
    materials = list(detected["required_materials"])
    for value in (assessment.required_materials if assessment is not None else []) or []:
        if value not in materials:
            materials.append(value)
    development_blockers = development_blocking_requirements(metadata) if is_development_kind(kind) else []
    if development_blockers:
        block("development_requirements_unresolved", "開発開始前に必要な顧客提供物・要件が未解消です: "
              + "、".join(development_blockers[:5]))
    materials_confirmed = confirmation.get("materials_confirmed") is True
    if materials and not materials_confirmed:
        block("materials_unconfirmed", "顧客提供の素材を受領したか確認できていません: " + "、".join(materials[:5]))

    # 本人情報
    personal_items = list(detected["personal_info_items"])
    for value in (assessment.personal_info_items if assessment is not None else []) or []:
        if value not in personal_items:
            personal_items.append(value)
    personal_required = bool(personal_items) or (assessment is not None and assessment.personal_info_required == "required")
    profile = await get_crowdworks_applicant_profile(session, str(opportunity.owner_user_id))
    profile_text = profile.get("profile") or ""
    if detected["identity_documents"] and confirmation.get("identity_confirmed") is not True:
        block("identity_documents_required", "本人確認書類など人が用意する本人情報が必要です: "
              + "、".join(detected["identity_documents"]))
    if personal_required and not profile_text:
        block("personal_info_missing", "案件で本人情報が必要ですが、応募者プロフィールが未入力です"
              + (f"（{'、'.join(personal_items[:5])}）" if personal_items else ""))

    # Use the specialist's explicit semantic declaration and verify its citations.
    # Older assessments without a declaration remain unclassified; reviewers
    # must evaluate the original request rather than assume an unrestricted diff.
    specialist = metadata.get("specialist_assessment")
    declared = specialist.get("change_constraints") if isinstance(specialist, Mapping) else None
    change = change_scope.change_constraints(declared, source_text=detail_section(opportunity.source_text)) if is_development_kind(kind) else None
    conditions = {
        "opportunity_id": str(opportunity.id),
        "worker_kind": kind,
        "change_scope": change,
        "deadline": {"delivery_deadline_at": deadline.isoformat() if deadline else None, "status": deadline_status,
                     "source": metadata.get("delivery_deadline_source") if deadline else None,
                     "evidence": str(metadata.get("delivery_deadline_evidence") or "")[:200] or None,
                     "confirmed_by_human": deadline_confirmed_by_human,
                     "delivery_estimate": delivery_estimate},
        "ai_usage": {"status": ai_usage, "evidence": detected["ai_usage_evidence"]},
        "materials": {"required": materials[:20], "confirmed": materials_confirmed,
                      "received": [str(item)[:200] for item in (confirmation.get("received_materials") or [])
                                   if isinstance(item, str) and item.strip()][:20],
                      "note": str(confirmation.get("note") or "")[:500] or None},
        "personal_info": {"required": personal_required, "items": personal_items[:20],
                          "profile_present": bool(profile_text),
                          "profile": profile_text if personal_required else None},
        "scan_assessment_id": str(assessment.id) if assessment is not None else None,
    }
    return {"passed": not blocking, "blocking": blocking, "checked_at": now.isoformat(), "conditions": conditions}


def conditions_document(result: Mapping[str, Any]) -> str:
    """制作・QA に渡す制作条件。未確認の値は未確認と書き、推測で埋めない。"""

    from .crowdworks_specialists import is_development_kind as _is_development_scope

    conditions = result.get("conditions") or {}
    deadline = conditions.get("deadline") or {}
    ai = conditions.get("ai_usage") or {}
    materials = conditions.get("materials") or {}
    personal = conditions.get("personal_info") or {}
    ai_label = {"allowed": "許可されている", "forbidden": "禁止（制作不可）", "unknown": "案件本文に記載なし（禁止の記載は無い）"}
    source_label = {"listing_body": "案件詳細ページの記載", "contract_page": "契約ページの記載", "human": "人が確認して入力"}
    deadline_status = str(deadline.get("status") or "")
    if deadline.get("delivery_deadline_at"):
        deadline_line = (f"- 納期: {deadline['delivery_deadline_at']}（{source_label.get(str(deadline.get('source')), '記録済み')}"
                         + (f"。根拠: {deadline['evidence']}" if deadline.get("evidence") else "") + "）")
    elif deadline_status == "confirmed_none":
        deadline_line = "- 納期: 日付の指定なし（人が確認済み）。成果物に納期の日付を書かない"
    else:
        deadline_line = "- 納期: 未確認（推測で決めない。成果物に納期を書く場合は未確認と明記）"
    received = materials.get("received") or []
    lines = [
        f"## 制作条件（開始前確認 {result.get('checked_at')}）",
        deadline_line,
        "- 応募時に提示した納期: " + (deadline.get("delivery_estimate") or "記録なし"),
        "- AI利用条件: " + ai_label.get(str(ai.get("status")), "未確認") + (f"（根拠: {ai['evidence']}）" if ai.get("evidence") else ""),
        "- 顧客提供素材: " + ("、".join(materials.get("required") or []) or "必要な素材の記載なし")
        + ("／受領確認済み" if materials.get("confirmed") else "／受領未確認のため、受け取っていない素材を使ったように書かない"),
    ]
    if received:
        lines.append("  人が登録した受領済み素材: " + "、".join(received)
                     + "（これ以外の素材を受け取った・使ったと書かない）")
    if personal.get("required"):
        lines.append("- 本人情報: 必要（" + ("、".join(personal.get("items") or []) or "記載あり") + "）。"
                     "使ってよい本人情報は次の登録済みプロフィールだけ。これ以外の経歴・資格・実績・連絡先を書かない。")
        lines.append("  登録済みプロフィール: " + json.dumps(personal.get("profile") or "", ensure_ascii=False))
    else:
        lines.append("- 本人情報: 不要。本人の経歴・資格・実績を書かない。")
    change = conditions.get("change_scope")
    if isinstance(change, dict):
        protected, allowed = change.get("protected") or [], change.get("allowed_only") or []
        if protected or allowed:
            parts = []
            if protected:
                parts.append("変更しないファイル: " + "、".join(protected) + "（案件本文の指定。内容も削除も不可。独立QAが制作開始前の基準との差分で実測し、変更されていれば差し戻す）")
            if allowed:
                parts.append("変更してよい既存ファイル: " + "、".join(allowed) + " のみ（案件本文の指定。ほかの既存ファイルは変更しない。新しいファイルの追加は可）")
            lines.append("- 変更範囲: " + "／".join(parts))
        else:
            lines.append("- 変更範囲: 案件本文から変更禁止・変更範囲の指定は読み取れない。依頼の要件の範囲で変更し、"
                         "既存のテストを書き換えて通さない（独立QAは制作開始前の基準との差分を実測し、変更したファイルを確認する）。")
    elif conditions.get("worker_kind") and _is_development_scope(conditions["worker_kind"]):
        lines.append("- 変更範囲: 専門評価の構造化記録が未取得。案件本文の変更条件を実装担当と独立QAが直接照合し、未確認の条件を合格としない。")
    lines.extend([
        "- 事実制約: 案件本文・上記条件・提供済み素材にない事実、数値、出典、実績を作らない。",
        "- 実行していない調査・build・test・確認を実施済みと書かない。未実施は未実施と明記する。",
        "- 外部への納品・公開・顧客への連絡は行わない。",
    ])
    return "\n".join(lines)


def _bounded_history(values: Any, entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    history = [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []
    history.append(dict(entry))
    return history[-_HISTORY_LIMIT:]


async def record_preflight(session: Any, opportunity: Any, *, card_id: str, stage: str, result: Mapping[str, Any]) -> None:
    metadata = dict(opportunity.metadata_json or {})
    entry = {"card_id": card_id, "stage": stage,
             "passed": bool(result.get("passed")), "blocking": list(result.get("blocking") or []),
             "checked_at": result.get("checked_at")}
    metadata["fulfillment_preflight"] = entry
    metadata["fulfillment_preflight_history"] = _bounded_history(metadata.get("fulfillment_preflight_history"), entry)
    opportunity.metadata_json = metadata
    await session.flush()


# --------------------------------------------------------------------------- #
# 独立QA
# --------------------------------------------------------------------------- #

QA_INSTRUCTION = (
    "あなたは制作担当とは別の独立QA担当です。直前の制作成果を、案件の要件と「制作条件」に照らして確認してください。"
    "要件の漏れ、案件本文や素材にない事実・数値・実績の捏造、AI利用条件・本人情報・素材条件の違反、"
    "実行していないテストや確認を実施済みと書いていないかを確認します。"
    "開発成果は、システムが実行したbuild/testの証拠と、変更範囲の実測（制作開始前の基準との差分）を根拠にしてください"
    "（build/testの証拠が無い・失敗はapprovedにしない）。「このファイルは変更しない」「変更は〇〇のみ」といった条件は、"
    "変更範囲の実測（変更・追加・削除したファイルと差分、変更されていないファイルのsha256）で判定します。"
    "実測に載らない条件は差し戻さず未検証に。次の形式で、修正点と未検証は1件1行。\n"
    "verdict: approved / changes_requested\nsummary: 判定の要点\n"
    "item: 具体的な修正点 | ファイル名など\nunverified: 条件 | 理由"
)


async def resolve_fulfillment_reviewer(session: Any, producer_agent_id: Any) -> tuple[str, str] | None:
    """制作担当と別の active Agent（QA 担当を優先）と、その最新 revision。"""

    from ...memory.models import Agent, AgentRevision
    from .crowdworks_bootstrap import AGENT_SLUG
    from .crowdworks_specialists import SPECIALISTS

    for slug in (QA_REVIEWER_SLUG, AGENT_SLUG, *(spec.slug for spec in SPECIALISTS.values())):
        agent = await session.scalar(select(Agent).where(Agent.slug == slug).limit(1))
        if agent is None or agent.state != "active" or str(agent.id) == str(producer_agent_id):
            continue
        revision = await session.scalar(select(AgentRevision).where(AgentRevision.agent_id == agent.id)
                                        .order_by(AgentRevision.version.desc()).limit(1))
        if revision is not None:
            return str(agent.id), str(revision.id)
    return None


# --------------------------------------------------------------------------- #
# 独立 build/test
# --------------------------------------------------------------------------- #

def baseline_dir(workspace: Path, card_id: str) -> Path:
    """制作開始前の source の基準を置く場所（顧客案件の ``source/`` の隣。ソース ZIP・digest に入らない）。"""

    return Path(workspace).resolve().parent / "baselines" / str(card_id)


def ensure_baseline(workspace: Path, card_id: str, stage: str) -> dict[str, Any]:
    """基準が無ければ記録する（あれば最初の基準のまま）。制作の前に呼ぶ。"""

    return change_scope.take_baseline(Path(workspace), baseline_dir(workspace, card_id), job_id=str(card_id), stage=stage)


def measure_change_scope(workspace: Path, card_id: str, constraints: Mapping[str, Any] | None) -> dict[str, Any]:
    """基準との差を実測し、依頼の変更範囲（変更禁止・許可の範囲）に反するファイルを添える。"""

    scope = change_scope.measure(Path(workspace), baseline_dir(workspace, card_id))
    scope["constraints"] = {"protected": list((constraints or {}).get("protected") or []),
                            "allowed_only": list((constraints or {}).get("allowed_only") or [])}
    scope["violations"] = change_scope.constraint_violations(scope, constraints or {})
    return scope


def scope_violation_items(scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """変更範囲の実測が依頼に反しているときの、機械が決めた指摘項目（修正担当へ渡る）。"""

    return [{"description": f"`{item['path']}`: {item['reason']}。制作開始前の内容に戻してください（変更範囲の実測: 基準との差分）。",
             "kind": "required", "severity": "blocker", "location": item["path"],
             "basis": "案件本文の変更範囲の指定（変更しないファイル・変更してよい範囲）を、制作開始前の基準との差分で実測した結果"}
            for item in scope.get("violations") or []]


def evidence_failure_items(evidence: Mapping[str, Any]) -> list[dict[str, Any]]:
    items = []
    for item in evidence.get("commands") or []:
        if item.get("exit_code") != 0:
            items.append({"description": f"`{' '.join(item.get('argv') or [])}` が失敗しました（exit {item.get('exit_code')}）。"
                                         f"出力末尾: {str(item.get('output_tail') or '')[-800:]}",
                          "severity": "blocker", "location": None})
    if not evidence.get("commands"):
        items.append({"description": "独立に実行できる build/test がありません。package.json の scripts や tests を用意してください。"
                                     f"（{evidence.get('reason')}）", "severity": "blocker", "location": None})
    return items


# --------------------------------------------------------------------------- #
# 採用判定
# --------------------------------------------------------------------------- #

def adoption_decision(card: Any, product: Any, reviews: list[Mapping[str, Any]], *, evidence: Mapping[str, Any] | None,
                      workspace: Path) -> dict[str, Any]:
    """制作カード・独立QA・build/test の実測から採用/不採用を決める。"""

    reasons: list[str] = []
    producer, reviewer = card.options["producer"][0], card.options["reviewer"][0]
    qa = reviews[-1] if reviews else {}
    if product.status != "done":
        reasons.append("制作が完了していません")
    if qa.get("verdict") != "approved":
        reasons.append("独立QAが合格していません")
    if producer == reviewer:
        reasons.append("QA担当が制作担当と同じです")
    if card.options.get("development"):
        if evidence is None or not evidence.get("passed") or not evidence.get("commands"):
            reasons.append("独立 build/test が失敗または未実施です")
        elif (evidence.get("change_scope") or {}).get("violations"):
            reasons.append("依頼の変更範囲に反する変更があります")
        elif workspace_digest(Path(workspace)) != evidence.get("workspace_digest"):
            reasons.append("build/test 後にワークスペースが変更されています")
    scope = (evidence or {}).get("change_scope")
    return {
        "decision": "rejected" if reasons else "adopted", "reasons": reasons,
        "card_id": str(card.id), "product_card_id": str(product.id),
        "producer_agent_id": producer, "reviewer_agent_id": reviewer,
        "qa_verdict": qa.get("verdict"), "qa_rounds": len(reviews),
        # 独立QAが測定手段が無いとして挙げた条件（満たしたとは扱わない。最終レビューに明記する）。
        "qa_unverified": [{key: str(item.get(key) or "")[:500] for key in ("condition", "reason")}
                          for item in qa.get("unverified") or [] if isinstance(item, Mapping) and item.get("condition")][:20],
        "development": bool(card.options.get("development")),
        "build_test": None if evidence is None else {
            "passed": bool(evidence.get("passed")), "reason": evidence.get("reason"),
            "commands": [{"argv": item.get("argv"), "exit_code": item.get("exit_code"),
                          "output_sha256": item.get("output_sha256")} for item in evidence.get("commands") or []],
            "workspace_digest": evidence.get("workspace_digest"),
            "sha256": hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest(),
        },
        # 制作開始前の基準との差（実測）。基準を記録できていなければ available=False（変更範囲は未検証）。
        "change_scope": None if not isinstance(scope, Mapping) else {
            "available": bool(scope.get("available")), "baseline_taken_at": scope.get("baseline_taken_at"),
            "changed_paths": list(scope.get("changed_paths") or [])[:50], "violations": list(scope.get("violations") or [])[:20]},
        "decided_at": _now(),
    }


async def record_decision(session: Any, opportunity: Any, decision: Mapping[str, Any]) -> None:
    metadata = dict(opportunity.metadata_json or {})
    entry = dict(decision)
    metadata["fulfillment_decision"] = entry
    metadata["fulfillment_decision_history"] = _bounded_history(metadata.get("fulfillment_decision_history"), entry)
    opportunity.metadata_json = metadata
    await session.flush()


def decision_document(decision: Mapping[str, Any]) -> str:
    label = "採用" if decision.get("decision") == "adopted" else "不採用"
    lines = [f"## 採用判定: {label}", f"- 判定時刻: {decision.get('decided_at')}",
             f"- 制作カード: {decision.get('product_card_id')}（担当 {decision.get('producer_agent_id')}）",
             f"- 独立QA（担当 {decision.get('reviewer_agent_id')}、"
             f"判定 {decision.get('qa_verdict')}、{decision.get('qa_rounds')} 回目）"]
    build = decision.get("build_test")
    if build:
        lines.append(f"- build/test: {'PASS' if build.get('passed') else 'FAIL'}（証拠 sha256 {build.get('sha256')}）")
        for item in build.get("commands") or []:
            lines.append(f"  - `{' '.join(item.get('argv') or [])}` → exit {item.get('exit_code')}")
        scope = decision.get("change_scope")
        if isinstance(scope, dict):
            lines.append("- 変更範囲（制作開始前の基準との差）: "
                         + (("、".join(scope.get("changed_paths") or []) or "なし") if scope.get("available") else "基準が無く実測できていません（未検証）"))
    elif decision.get("development"):
        lines.append("- build/test: 証拠なし（採用不可）")
    unverified = decision.get("qa_unverified") or []
    if unverified:
        lines.append("- 未検証の条件（独立QAが測定手段が無いとして挙げた。満たしたとは扱っていない。人が納品前に確認する）:")
        for item in unverified:
            lines.append(f"  - {item.get('condition')}" + (f"（{item['reason']}）" if item.get("reason") else ""))
    for reason in decision.get("reasons") or []:
        lines.append(f"- 不採用理由: {reason}")
    return "\n".join(lines)


__all__ = [
    "QA_INSTRUCTION",
    "QA_REVIEWER_SLUG",
    "adoption_decision",
    "baseline_dir",
    "conditions_document",
    "decision_document",
    "ensure_baseline",
    "evaluate_fulfillment_conditions",
    "evidence_failure_items",
    "measure_change_scope",
    "record_decision",
    "record_preflight",
    "resolve_fulfillment_reviewer",
    "scope_violation_items",
]
