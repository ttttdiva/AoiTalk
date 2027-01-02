"""CrowdWorks の検索 run ごとの検索結果・候補・採否評価を保存し、読み戻す。

検索 run は自動化の1回の実行（``AutomationRun``）である。
run の中で一覧に出た案件、候補として返した案件、詳細を読んだ案件、および
採用/非採用の評価を ``crowdworks_scan_items`` に 1 案件 1 行で残す。
期限・報酬・AI 利用禁止・本人情報・素材は、案件本文と保存済み snapshot から
決定的に読み取れるものを優先し、Agent の判断で上書きしない。
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable
from uuid import UUID

from sqlalchemy import func, select

from ...memory.models.operations import (
    ApplicationDraft,
    CrowdWorksScanItem,
    EngagementOpportunity,
    ExternalAction,
    OpportunityEvaluation,
    sanitize_source_url,
)
from .crowdworks_brief import (
    CROWDWORKS_DETAIL_END_MARKERS,
    CROWDWORKS_DETAIL_HEADING,
    DETAIL_UNAVAILABLE_SCAN_REASON_CODES,
    crowdworks_detail_page_problem,
)

logger = logging.getLogger(__name__)

#: 採否。``pending``（保留）は「条件が揃えば採用し得る」案件で、理由コード（``HOLD_REASONS``）が必須。
#: 理由が解消されたら（``candidate_states``）次の検索 run の候補に戻る。
DECISIONS = frozenset({"adopted", "rejected", "pending"})
#: 保留の理由コード。解消の判定は決定的（``candidate_states``）で、モデルの申告には依存しない。
HOLD_APPLICANT_PROFILE_MISSING = "applicant_profile_missing"
HOLD_REASONS = {
    HOLD_APPLICANT_PROFILE_MISSING: "本人プロフィールが未入力のため、適合を確認できない（入力されたら再評価する）",
}
#: 依頼本文・応募者プロフィールの変化で結論が変わらない、確定した除外の理由コード。
_FINAL_REASON_CODES = frozenset({"ai_use_forbidden", "detail_private", "detail_deleted"})
_TERMINAL_UNAVAILABLE_CODES = frozenset({"detail_private", "detail_deleted"})
EVALUATION_MARKER_KEY = "crowdworks_evaluation"
AI_USAGE_VALUES = frozenset({"allowed", "forbidden", "unknown"})
PERSONAL_INFO_VALUES = frozenset({"required", "not_required", "unknown"})
NOT_ASSESSED_CODE = "not_assessed_in_run"
#: 評価保存の応答（``crowdworks_record_assessment``）と最終結果の ID の呼び分け。
#: 「評価ID」は ``evaluation_id`` だけで、``scan_run_report`` の ``items[].evaluation_id`` と一致する。
#: ``assessment_id`` は run 内の案件記録（scan item）の ID（``items[].id``）で、評価IDではない。
EVALUATION_ID_LABEL = "評価ID"
SCAN_ITEM_ID_LABEL = "案件記録ID"
ASSESSMENT_ID_NOTE = (
    f"evaluation_id が{EVALUATION_ID_LABEL}（検索 run の読み戻しの items の evaluation_id と同じ）、"
    f"assessment_id が検索 run 内の{SCAN_ITEM_ID_LABEL}（{EVALUATION_ID_LABEL}ではない）です。"
    f"最終結果に『{EVALUATION_ID_LABEL}』と書く値は evaluation_id だけにし、assessment_id の値は『{SCAN_ITEM_ID_LABEL}』と書いてください。"
)
_DETAIL_UNAVAILABLE_SCAN_CODES = frozenset(DETAIL_UNAVAILABLE_SCAN_REASON_CODES.values())
_MAX_REASON_CHARS = 2000
_MAX_LIST_ITEMS = 20
_MAX_ITEM_CHARS = 200

_AI_SUBJECT = r"(?:生成\s*AI|AI|ChatGPT|チャットGPT|GPT|Claude|Gemini|AIツール|AIライティング|AI文章|AI生成)"
_AI_FORBIDDEN = re.compile(
    _AI_SUBJECT + r"[^。\n]{0,16}?(?:禁止|不可|NG|厳禁|お断り|ご遠慮|使わないで|使用しないで|利用しないで|認めません|認めておりません|(?:使用|利用)(?:は|が)?できません)",
    re.IGNORECASE,
)
_AI_ALLOWED = re.compile(
    _AI_SUBJECT + r"[^。\n]{0,12}?(?:使用|利用|活用)?[^。\n]{0,6}?(?:可(?!能性)|OK|歓迎|大歓迎|問題ありません|問題ございません|構いません|かまいません|問いません)",
    re.IGNORECASE,
)
# CrowdWorks の詳細ページ本文は、ヘッダ・クライアント欄・フッタを含むページ全体で保存される。
# 本人情報・AI 利用・素材の判定は依頼本文（「仕事の詳細」欄）だけで行う。クライアント欄の
# 「本人確認済み/未提出」バッジやフッタの「電話番号…を聞かれた場合は辞退」の注意書きを
# 案件の要求と取り違えないため。
_DETAIL_START = CROWDWORKS_DETAIL_HEADING
_OVERVIEW_START = "仕事の概要"
_DETAIL_END_MARKERS = CROWDWORKS_DETAIL_END_MARKERS
_MONEY_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_MONEY_UNIT = r"万円|千円|円"
_REWARD_UNITS = r"本|件|記事|枚|点|回|問|名|人|ページ|動画|投稿|作品|セット|文字|字"
_PER_UNIT_REWARD = re.compile(
    rf"(?<![\d,.])(?:1|一)\s*(?P<unit>{_REWARD_UNITS})\s*(?:あたり|当たり|につき)?\s*[:：=]?\s*(?:\(?税[込抜]\)?\s*)?"
    rf"(?P<amount>{_MONEY_NUMBER})\s*(?P<yen>{_MONEY_UNIT})"
)
_PER_UNIT_SUFFIX_REWARD = re.compile(
    rf"(?P<amount>{_MONEY_NUMBER})\s*(?P<yen>{_MONEY_UNIT})\s*[/／]\s*(?:1\s*)?(?P<unit>{_REWARD_UNITS})(?![a-zA-Z])"
)
_CHAR_RATE_REWARD = re.compile(rf"文字単価\s*[:：]?\s*(?P<amount>{_MONEY_NUMBER})\s*(?P<yen>{_MONEY_UNIT})")
_HOURLY_REWARD = re.compile(
    rf"時給\s*[:：]?\s*(?P<amount>{_MONEY_NUMBER})\s*(?P<yen>{_MONEY_UNIT})"
    rf"|(?P<amount2>{_MONEY_NUMBER})\s*(?P<yen2>{_MONEY_UNIT})\s*[/／]\s*(?:1\s*)?(?:時間|時)"
)
_MONTHLY_REWARD = re.compile(
    rf"月額\s*[:：]?\s*(?:報酬\s*)?(?P<amount>{_MONEY_NUMBER})\s*(?P<yen>{_MONEY_UNIT})?"
    rf"(?:\s*(?:〜|～|~|-|−|―|–|から)\s*(?P<upper>{_MONEY_NUMBER})\s*(?P<upper_yen>{_MONEY_UNIT}))?"
)
_STATED_FIXED_REWARD = re.compile(
    rf"(?:報酬|契約金額|お支払い金額)(?:額)?\s*(?:\(?税[込抜]\)?\s*)?[:：]\s*(?P<amount>{_MONEY_NUMBER})\s*(?P<yen>{_MONEY_UNIT})?"
    rf"(?:\s*(?:〜|～|~|-|−|―|–|から)\s*(?P<upper>{_MONEY_NUMBER})\s*(?P<upper_yen>{_MONEY_UNIT}))?"
)
REWARD_TYPE_PER_UNIT = "per_unit"
_PERSONAL_INFO_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("本人確認書類", re.compile(r"本人確認|身分証|マイナンバー"), True),
    ("顔写真・顔出し", re.compile(r"顔写真|顔出し"), True),
    ("実名", re.compile(r"実名|フルネーム"), False),
    ("住所", re.compile(r"(?:ご|お)?住所(?:の)?(?:記載|提出|ご提示|お知らせ|明記)"), False),
    ("電話番号", re.compile(r"電話番号"), False),
    ("経歴・職務経歴", re.compile(r"職務経歴|経歴書|ご経歴|経歴(?:を|の)(?:記載|提出|ご提示|明記)"), False),
    ("資格証明", re.compile(r"資格(?:証明|証|の証明)|免許証"), True),
    ("実績・ポートフォリオ", re.compile(r"ポートフォリオ|実績(?:を|の)?(?:提出|添付|URL|ご提示|記載)"), False),
)
_MATERIAL_PATTERN = re.compile(
    r"(素材|画像|写真|資料|原稿|データ|ロゴ|テキスト|マニュアル|テンプレート|音声|動画|ファイル|アカウント|ログイン情報)"
    r"[^。\n]{0,14}?(支給|ご提供|提供いたします|提供します|お渡し|共有いたします|共有します|お送りします|お送りいたします|ご用意します)"
)


def _normalized(text: Any) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def _section(text: Any, start_marker: str) -> str | None:
    value = " ".join(str(text or "").split())
    start = value.find(start_marker)
    if start < 0:
        return None
    body_start = start + len(start_marker)
    ends = [index for index in (value.find(marker, body_start) for marker in _DETAIL_END_MARKERS) if index >= 0]
    return value[body_start:min(ends) if ends else len(value)].strip()


def detail_section(text: Any) -> str:
    """CrowdWorks 詳細ページ本文から依頼本文（「仕事の詳細」欄）だけを返す。

    欄の見出しが無い本文（一覧カードや手入力の本文）はそのまま返す。
    """

    section = _section(text, _DETAIL_START)
    return section if section is not None else " ".join(str(text or "").split())


def detail_brief(text: Any, *, limit: int) -> str:
    """Agent へ渡す本文。ページのヘッダ・フッタを除き、概要欄と詳細欄だけにする。"""

    value = " ".join(str(text or "").split())
    start = value.find(_OVERVIEW_START)
    if start < 0:
        start = value.find(_DETAIL_START)
    if start < 0:
        return value[:limit]
    ends = [index for index in (value.find(marker, start) for marker in _DETAIL_END_MARKERS) if index >= 0]
    return value[start:min(ends) if ends else len(value)][:limit]


def detail_captured(opportunity: Any) -> bool:
    """検証済みの詳細ページ本文が保存されているときだけ True。

    長さとハッシュが合うだけでは足りない。閲覧不可・非公開・削除・ログイン要求の
    案内ページは本文ではないので、「仕事の詳細」欄が実在する本文だけを取得済みとする。
    """

    from .crowdworks_brief import crowdworks_brief_status

    snapshot = opportunity.source_snapshot_json if isinstance(getattr(opportunity, "source_snapshot_json", None), dict) else {}
    source_text = getattr(opportunity, "source_text", None)
    return (
        crowdworks_brief_status(snapshot, source_text) == "complete"
        and crowdworks_detail_page_problem(source_text) is None
    )


def _yen(number: str, unit: str | None) -> float:
    amount = float(number.replace(",", ""))
    return amount * (10_000 if unit == "万円" else 1_000 if unit == "千円" else 1)


def body_reward(text: Any) -> tuple[float, str, str | None] | None:
    """依頼本文に明記された単価・時給・月額を返す（無ければ None）。

    CrowdWorks の一覧・概要欄の「固定報酬制 100,000円〜150,000円」は予算帯で、
    本文に「1本500円～」のような単価が書かれていれば、そちらが実際の報酬条件。
    返り値は ``(金額, 種別, 単位)``。種別は per_unit / hourly / monthly。
    """

    body = _normalized(detail_section(text))
    if not body:
        return None
    hourly = _HOURLY_REWARD.search(body)
    if hourly:
        amount, unit = (hourly.group("amount"), hourly.group("yen")) if hourly.group("amount") else (
            hourly.group("amount2"), hourly.group("yen2"))
        return _yen(amount, unit), "hourly", None
    per_unit = _PER_UNIT_REWARD.search(body) or _PER_UNIT_SUFFIX_REWARD.search(body)
    if per_unit:
        unit = "文字" if per_unit.group("unit") == "字" else per_unit.group("unit")
        return _yen(per_unit.group("amount"), per_unit.group("yen")), REWARD_TYPE_PER_UNIT, unit
    char_rate = _CHAR_RATE_REWARD.search(body)
    if char_rate:
        return _yen(char_rate.group("amount"), char_rate.group("yen")), REWARD_TYPE_PER_UNIT, "文字"
    monthly = _MONTHLY_REWARD.search(body)
    if monthly and (monthly.group("yen") or monthly.group("upper_yen")):
        if monthly.group("upper"):
            return _yen(monthly.group("upper"), monthly.group("upper_yen")), "monthly", None
        return _yen(monthly.group("amount"), monthly.group("yen")), "monthly", None
    stated = _STATED_FIXED_REWARD.search(body)
    if stated and (stated.group("yen") or stated.group("upper_yen")):
        if stated.group("upper"):
            return _yen(stated.group("upper"), stated.group("upper_yen")), "fixed", None
        return _yen(stated.group("amount"), stated.group("yen")), "fixed", None
    return None


def stored_reward_type(kind: str | None, unit: str | None) -> str | None:
    """単価型は ``per_unit:本`` の形で保存する（列は 16 文字）。"""

    if kind == REWARD_TYPE_PER_UNIT and unit:
        return f"{REWARD_TYPE_PER_UNIT}:{unit}"[:16]
    return kind


def split_reward_type(value: Any) -> tuple[str | None, str | None]:
    text = str(value or "") or None
    if text and text.startswith(REWARD_TYPE_PER_UNIT + ":"):
        return REWARD_TYPE_PER_UNIT, text.split(":", 1)[1] or None
    return text, None


def listing_conditions(text: Any) -> dict[str, Any]:
    """案件本文から決定的に読める AI 利用条件・本人情報・素材を返す。"""

    normalized = _normalized(text)
    forbidden = _AI_FORBIDDEN.search(normalized)
    allowed = _AI_ALLOWED.search(normalized)
    if forbidden:
        ai_usage, evidence = "forbidden", forbidden.group(0)
    elif allowed:
        ai_usage, evidence = "allowed", allowed.group(0)
    else:
        ai_usage, evidence = "unknown", None
    personal: list[str] = []
    identity: list[str] = []
    for label, pattern, document in _PERSONAL_INFO_PATTERNS:
        if pattern.search(normalized):
            personal.append(label)
            if document:
                identity.append(label)
    materials = []
    for match in _MATERIAL_PATTERN.finditer(normalized):
        label = f"{match.group(1)}（{match.group(2)}）"
        if label not in materials:
            materials.append(label)
    return {
        "ai_usage": ai_usage,
        "ai_usage_evidence": evidence[:_MAX_ITEM_CHARS] if evidence else None,
        "personal_info_items": personal,
        "identity_documents": identity,
        "required_materials": materials[:_MAX_LIST_ITEMS],
    }


def _bounded_list(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple)):
        return []
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()[:_MAX_ITEM_CHARS]
        if text and text not in result:
            result.append(text)
        if len(result) >= _MAX_LIST_ITEMS:
            break
    return result


def _merge(*groups: Iterable[str]) -> list[str]:
    result: list[str] = []
    for group in groups:
        for value in group:
            if value and value not in result:
                result.append(value)
    return result[:_MAX_LIST_ITEMS]


def listed_reward(opportunity: Any) -> tuple[float | None, str | None]:
    """一覧カードで解析済みの報酬（予算帯）だけを返す。"""

    metadata = opportunity.metadata_json if isinstance(getattr(opportunity, "metadata_json", None), dict) else {}
    snapshot = opportunity.source_snapshot_json if isinstance(getattr(opportunity, "source_snapshot_json", None), dict) else {}
    source = metadata if metadata.get("compensation_parse_code") is not None else snapshot
    amount = source.get("compensation_yen")
    if (source.get("compensation_parse_code") != "reward_parsed" or isinstance(amount, bool)
            or not isinstance(amount, (int, float)) or not math.isfinite(float(amount))):
        return None, None
    kind = source.get("compensation_type")
    return float(amount), kind if isinstance(kind, str) else None


def opportunity_reward_terms(opportunity: Any) -> tuple[float | None, str | None, str | None]:
    """同じ案件の報酬条件を ``(金額, 種別, 単位)`` で返す（推測しない）。

    検証済みの詳細本文に単価・時給・月額が明記されていれば本文を優先する。
    時間単価制の案件は一覧の時給をそのまま使う。それ以外は一覧の予算帯。
    """

    amount, kind = listed_reward(opportunity)
    if kind != "hourly" and detail_captured(opportunity):
        stated = body_reward(getattr(opportunity, "source_text", None))
        if stated is not None:
            return stated
    return amount, kind, None


def opportunity_reward(opportunity: Any) -> tuple[float | None, str | None]:
    """scan item に保存する ``(金額, 種別)``。単価型は ``per_unit:<単位>``。"""

    amount, kind, unit = opportunity_reward_terms(opportunity)
    return amount, stored_reward_type(kind, unit)


def opportunity_conditions(opportunity: Any, *, detail_read: bool = False) -> dict[str, Any]:
    """詳細本文を取得済みの案件だけ、依頼本文から AI 利用・本人情報・素材を読む。

    本文が無い案件（一覧カードだけ）は推測せず、すべて unknown / 空にする。
    """

    if not (detail_read or detail_captured(opportunity)):
        # 明文の「AI 利用禁止」だけは推測ではなく本文の証拠なので、採用を止めるために残す。
        stated = listing_conditions(detail_section(getattr(opportunity, "source_text", None)))
        forbidden = stated["ai_usage"] == "forbidden"
        return {"ai_usage": "forbidden" if forbidden else "unknown",
                "ai_usage_evidence": stated["ai_usage_evidence"] if forbidden else None,
                "personal_info_items": [], "identity_documents": [], "required_materials": [],
                "detail_available": False}
    return {**listing_conditions(detail_section(getattr(opportunity, "source_text", None))), "detail_available": True}


def _deadline(opportunity: Any) -> tuple[str | None, str | None]:
    from .crowdworks_deadline import _deadline_state

    try:
        return _deadline_state(opportunity)
    except Exception:
        return None, "unverified"


def scan_run_condition(run_id):
    return CrowdWorksScanItem.automation_run_id == UUID(str(run_id))


async def _items(session: Any, run_id: UUID, opportunity_ids: list[UUID]) -> dict[UUID, Any]:
    if not opportunity_ids:
        return {}
    rows = (await session.scalars(select(CrowdWorksScanItem).where(
        scan_run_condition(run_id),
        CrowdWorksScanItem.opportunity_id.in_(opportunity_ids),
    ))).all()
    return {row.opportunity_id: row for row in rows}


async def record_scan_items(session: Any, *, run_id: Any, owner_user_id: Any, connection_id: Any,
                            opportunity_ids: Iterable[Any], stage: str) -> int:
    """run 内で見た案件を記録する。``stage`` は listed / candidate / detail_read。

    ``detail_read`` は詳細本文を実際に取得できた案件だけに付ける（呼び出し側の
    ``crowdworks_read_job`` が :func:`detail_captured` を確認してから記録する）。
    """

    if stage not in {"listed", "candidate", "detail_read"}:
        raise ValueError("invalid scan item stage")
    run = UUID(str(run_id))
    owner = UUID(str(owner_user_id))
    identifiers: list[UUID] = []
    for value in opportunity_ids:
        try:
            identifier = UUID(str(value))
        except (TypeError, ValueError):
            continue
        if identifier not in identifiers:
            identifiers.append(identifier)
    if not identifiers:
        return 0
    owned = set((await session.scalars(select(EngagementOpportunity.id).where(
        EngagementOpportunity.id.in_(identifiers),
        EngagementOpportunity.owner_user_id == owner,
        EngagementOpportunity.connection_id == UUID(str(connection_id)),
    ))).all())
    existing = await _items(session, run, [identifier for identifier in identifiers if identifier in owned])
    count = 0
    for identifier in identifiers:
        if identifier not in owned:
            continue
        row = existing.get(identifier)
        if row is None:
            row = CrowdWorksScanItem(owner_user_id=owner, connection_id=UUID(str(connection_id)),
                                     automation_run_id=run, opportunity_id=identifier, listed=False,
                                     candidate=False, detail_read=False,
                                     required_materials=[], personal_info_items=[])
            session.add(row)
        setattr(row, stage, True)
        count += 1
    await session.flush()
    return count


async def _next_evaluation_version(session: Any, opportunity_id: UUID) -> int:
    current = await session.scalar(select(func.max(OpportunityEvaluation.version)).where(
        OpportunityEvaluation.opportunity_id == opportunity_id))
    return int(current or 0) + 1


async def has_proposal(session: Any, opportunity_id: Any) -> bool:
    identifier = UUID(str(opportunity_id))
    draft = await session.scalar(select(ApplicationDraft.id).where(ApplicationDraft.opportunity_id == identifier).limit(1))
    if draft is not None:
        return True
    return await session.scalar(select(ExternalAction.id).where(ExternalAction.opportunity_id == identifier).limit(1)) is not None


async def record_scan_assessment(
    session: Any,
    *,
    run_id: Any,
    owner_user_id: Any,
    connection_id: Any,
    opportunity: Any,
    decision: str,
    reason: str,
    ai_usage: str = "unknown",
    required_materials: Any = (),
    personal_info_required: str = "unknown",
    personal_info_items: Any = (),
    reason_code: str | None = None,
    evaluation_id: Any = None,
    assessed_by: str = "agent",
    create_evaluation: bool = True,
    hold_reason_code: str | None = None,
) -> Any:
    """1 案件の採否評価を run に保存する。本文で AI 利用禁止なら必ず非採用にする。

    ``decision=pending``（保留）は ``hold_reason_code`` が必須。AI 利用禁止の本文は保留にせず非採用にする。
    """

    if decision not in DECISIONS:
        raise ValueError("decision must be adopted, rejected or pending")
    if decision == "pending" and hold_reason_code not in HOLD_REASONS:
        raise ValueError("a pending decision needs a known hold_reason_code")
    run = UUID(str(run_id))
    identifier = UUID(str(opportunity.id))
    row = (await _items(session, run, [identifier])).get(identifier)
    if row is None:
        row = CrowdWorksScanItem(owner_user_id=UUID(str(owner_user_id)), connection_id=UUID(str(connection_id)),
                                 automation_run_id=run, opportunity_id=identifier, listed=False, candidate=False,
                                 detail_read=False)
        session.add(row)
    ai_usage = ai_usage if ai_usage in AI_USAGE_VALUES else "unknown"
    personal_info_required = personal_info_required if personal_info_required in PERSONAL_INFO_VALUES else "unknown"
    detected = opportunity_conditions(opportunity, detail_read=bool(row.detail_read))
    if not detected["detail_available"]:
        # 詳細本文を取得していない案件は、題名や一覧の断片から本人情報・素材・AI 利用を推測しない。
        # （保存済みの本文に明文の AI 利用禁止があれば、下の判定で forbidden になる。）
        ai_usage, personal_info_required, personal_info_items, required_materials = "unknown", "unknown", (), ()
    reason = str(reason or "").strip()[:_MAX_REASON_CHARS]
    evidence = None
    if detected["ai_usage"] == "forbidden":
        ai_usage, evidence = "forbidden", detected["ai_usage_evidence"]
        if decision != "rejected" or not reason_code:
            reason_code = "ai_use_forbidden"
        if decision in {"adopted", "pending"}:
            reason = f"案件本文でAI利用が禁止されているため非採用（{evidence}）。" + (f" Agent判断: {reason}" if reason else "")
        decision = "rejected"
    elif detected["ai_usage"] == "allowed" and ai_usage == "unknown":
        ai_usage, evidence = "allowed", detected["ai_usage_evidence"]
    if ai_usage == "forbidden" and decision in {"adopted", "pending"}:
        decision, reason_code = "rejected", "ai_use_forbidden"
    if decision == "pending":
        reason_code = hold_reason_code
    else:
        hold_reason_code = None
    items = _merge(_bounded_list(personal_info_items), detected["personal_info_items"])
    if items:
        personal_info_required = "required"
    materials = _merge(_bounded_list(required_materials), detected["required_materials"])
    deadline_at, deadline_status = _deadline(opportunity)
    reward_yen, reward_type = opportunity_reward(opportunity)
    if evaluation_id is None and create_evaluation:
        evaluation = OpportunityEvaluation(
            opportunity_id=identifier, owner_user_id=UUID(str(owner_user_id)),
            project_id=getattr(opportunity, "project_id", None),
            version=await _next_evaluation_version(session, identifier),
            fit={"adopted": "採用", "pending": "保留"}.get(decision, "見送り"),
            risks=[], missing_requirements=[],
            summary=reason or {"adopted": "採用", "pending": "保留"}.get(decision, "見送り"),
            evidence_refs=[{"kind": "crowdworks_scan_item", "run_id": str(run)}],
        )
        session.add(evaluation)
        await session.flush()
        evaluation_id = evaluation.id
    if (
        not reason_code
        and decision == "rejected"
        and row.reason_code in _DETAIL_UNAVAILABLE_SCAN_CODES
        and not detected["detail_available"]
    ):
        # 本文を取得できなかった理由（非公開・削除など）は、Agent の評価保存で「rejected」に潰さない。
        reason_code = row.reason_code
    row.decision = decision
    row.reason_code = (reason_code or decision)[:64]
    row.reason = reason or None
    row.deadline_at, row.deadline_status = deadline_at, deadline_status
    row.ai_usage = ai_usage
    row.ai_usage_evidence = evidence
    row.reward_yen, row.reward_type = reward_yen, reward_type
    row.required_materials = materials
    row.personal_info_required = personal_info_required
    row.personal_info_items = items
    row.evaluation_id = UUID(str(evaluation_id)) if evaluation_id else None
    row.assessed_by = assessed_by
    row.assessed_at = datetime.utcnow()
    metadata = dict(opportunity.metadata_json or {})
    metadata["crowdworks_scan_assessment"] = {
        "run_id": str(run), "decision": decision, "reason_code": row.reason_code,
        "ai_usage": ai_usage, "personal_info_required": personal_info_required,
        "personal_info_items": items, "required_materials": materials,
        "evaluation_id": str(row.evaluation_id) if row.evaluation_id else None,
    }
    if assessed_by == "agent" or row.reason_code in _TERMINAL_UNAVAILABLE_CODES:
        # 検索 run をまたいで残る「この案件は評価済み」の印。``crowdworks_scan_assessment`` は run の
        # 最新の記録（system の未評価記録で上書きされる）なので、評価済みの判定は別のキーで持つ。
        metadata[EVALUATION_MARKER_KEY] = {
            "run_id": str(run), "decision": decision, "reason_code": row.reason_code,
            "assessed_by": assessed_by, "assessed_at": row.assessed_at.isoformat(),
            "source_snapshot_hash": getattr(opportunity, "source_snapshot_hash", None),
            "applicant_profile_sha256": await applicant_profile_hash(session, owner_user_id),
            "hold": ({"reason_code": hold_reason_code, "resolves_when": "applicant_profile_present"}
                     if decision == "pending" else None),
        }
    opportunity.metadata_json = metadata
    await session.flush()
    return row


async def applicant_profile_hash(session: Any, owner_user_id: Any) -> str:
    """応募者プロフィールの内容ハッシュ。未入力は空文字（「プロフィールが無かった」と区別できる）。"""

    from ..user_settings_service import get_crowdworks_applicant_profile

    profile = (await get_crowdworks_applicant_profile(session, str(owner_user_id))).get("profile") or ""
    return hashlib.sha256(profile.encode("utf-8")).hexdigest() if profile else ""


async def finalize_scan_run(session: Any, run_id: Any) -> dict[str, int]:
    """run 終了時、評価されなかった案件も「この run では未評価のため非採用」で残す。"""

    run = UUID(str(run_id))
    rows = (await session.scalars(select(CrowdWorksScanItem).where(
        scan_run_condition(run), CrowdWorksScanItem.decision.is_(None)))).all()
    for row in rows:
        opportunity = await session.get(EngagementOpportunity, row.opportunity_id)
        if opportunity is None:
            continue
        stage = "詳細を読んだが評価が保存されなかった" if row.detail_read else (
            "候補に挙がったが詳細を読まなかった" if row.candidate else "一覧に出たが候補に残らなかった")
        await record_scan_assessment(
            session, run_id=run, owner_user_id=row.owner_user_id, connection_id=row.connection_id,
            opportunity=opportunity, decision="rejected", reason=f"この巡回では採用判断に至らなかった（{stage}）。",
            reason_code=NOT_ASSESSED_CODE, assessed_by="system", create_evaluation=False,
        )
    return await scan_run_counts(session, run)


@dataclass(frozen=True)
class CandidateState:
    """検索の候補に出す案件が、なぜ候補なのか。

    kind: new（まだ評価されていない）/ hold_resolved（保留の理由が解消した）/
    source_changed（評価した後に案件内容が変わった）/ profile_changed（評価した後に応募者
    プロフィールが変わった）。
    """

    kind: str
    previous_decision: str | None
    previous_reason_code: str | None
    offers: int
    detail_reads: int


#: 候補の並び順（小さいほど先）。保留が解消した案件 → 未評価・内容が変わった案件 →
#: 詳細は読んだが評価が保存されなかった案件 → プロフィール更新で再評価する案件。
_CANDIDATE_GROUP = {"hold_resolved": 0, "new": 1, "source_changed": 1, "profile_changed": 3}
#: 同じ案件を候補に出した検索 run の数。この数ごとに 1 段階後ろへ回し、モデルが読まずに
#: 見送り続ける上位案件だけが毎回の枠を占めないようにする。
_OFFER_TIER_SIZE = 3


def candidate_sort_key(state: CandidateState, reward_yen: float | None, fit_rank: int = 1) -> tuple[int, int, int, float]:
    """候補の並べ方。理由の段 → 候補に出した回数の段 → 向き（``crowdworks_listing_fit.listing_fit_rank``。
    AI で仕上げやすい作業が先）→ 報酬の高い順。"""

    group = _CANDIDATE_GROUP.get(state.kind, 1)
    if state.kind == "new" and state.detail_reads > 0:
        group = 2
    return group, state.offers // _OFFER_TIER_SIZE, int(fit_rank), -float(reward_yen or 0)


async def candidate_states(
    session: Any, rows: list[Any], *, owner_user_id: Any,
) -> tuple[dict[UUID, CandidateState], dict[str, int]]:
    """候補になり得る案件のうち、検索で（再）評価すべきものと、その理由を返す。

    評価済み（Agent が採否を保存した、または非公開・削除で確定した）で、評価した後に案件内容
    （source snapshot）も応募者プロフィールも変わっていない案件は、候補から外す。保留は、理由が
    解消するまで外す。第 2 戻り値は外した件数（``evaluated`` / ``on_hold``）。
    """

    states: dict[UUID, CandidateState] = {}
    skipped = {"evaluated": 0, "on_hold": 0}
    if not rows:
        return states, skipped
    ids = [row.id for row in rows]
    items = (await session.scalars(select(CrowdWorksScanItem).where(CrowdWorksScanItem.opportunity_id.in_(ids)))).all()
    offers: dict[UUID, int] = {}
    reads: dict[UUID, int] = {}
    latest: dict[UUID, Any] = {}
    for item in items:
        offers[item.opportunity_id] = offers.get(item.opportunity_id, 0) + (1 if item.candidate else 0)
        reads[item.opportunity_id] = reads.get(item.opportunity_id, 0) + (1 if item.detail_read else 0)
        if item.decision is None or not (item.assessed_by == "agent" or item.reason_code in _TERMINAL_UNAVAILABLE_CODES):
            continue
        current = latest.get(item.opportunity_id)
        if current is None or (item.assessed_at or datetime.min, str(item.id)) > (current.assessed_at or datetime.min, str(current.id)):
            latest[item.opportunity_id] = item
    profile_hash = await applicant_profile_hash(session, owner_user_id)
    for row in rows:
        base = {"offers": offers.get(row.id, 0), "detail_reads": reads.get(row.id, 0)}
        item = latest.get(row.id)
        if item is None:
            states[row.id] = CandidateState("new", None, None, **base)
            continue
        metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
        marker = metadata.get(EVALUATION_MARKER_KEY)
        marker = marker if isinstance(marker, dict) else None
        # 印が無い（この仕組みの前に保存された）評価は、案件内容は評価時から変わっておらず、応募者
        # プロフィールは未入力だった（本番で入力された形跡が無い）ものとして扱う。
        evaluated_source = marker.get("source_snapshot_hash") if marker else None
        evaluated_profile = str(marker.get("applicant_profile_sha256") or "") if marker else ""
        previous = {"previous_decision": item.decision, "previous_reason_code": item.reason_code, **base}
        if evaluated_source and str(row.source_snapshot_hash or "") != evaluated_source:
            states[row.id] = CandidateState("source_changed", **previous)
        elif item.decision == "pending":
            if profile_hash and profile_hash != evaluated_profile:
                states[row.id] = CandidateState("hold_resolved", **previous)
            else:
                skipped["on_hold"] += 1
        elif item.reason_code not in _FINAL_REASON_CODES and profile_hash != evaluated_profile:
            states[row.id] = CandidateState("profile_changed", **previous)
        else:
            skipped["evaluated"] += 1
    return states, skipped


async def unsaved_read_items(session: Any, run_id: Any) -> list[Any]:
    """この検索 run で詳細を読んだのに、採否の評価が保存されていない案件の記録。

    run の完了判定に使う（決定的。モデルの「保存した」という申告には依存しない）。
    """

    return list((await session.scalars(select(CrowdWorksScanItem).where(
        scan_run_condition(run_id),
        CrowdWorksScanItem.detail_read.is_(True),
        CrowdWorksScanItem.decision.is_(None),
    ).order_by(CrowdWorksScanItem.created_at, CrowdWorksScanItem.id))).all())


async def scan_run_counts(session: Any, run_id: Any) -> dict[str, int]:
    run = UUID(str(run_id))
    rows = (await session.scalars(select(CrowdWorksScanItem).where(scan_run_condition(run)))).all()
    return {
        "seen": len(rows),
        "listed": sum(1 for row in rows if row.listed),
        "candidates": sum(1 for row in rows if row.candidate),
        "detail_read": sum(1 for row in rows if row.detail_read),
        "adopted": sum(1 for row in rows if row.decision == "adopted"),
        "rejected": sum(1 for row in rows if row.decision == "rejected" and row.reason_code != NOT_ASSESSED_CODE),
        "pending": sum(1 for row in rows if row.decision == "pending"),
        "not_assessed": sum(1 for row in rows if row.decision is None or row.reason_code == NOT_ASSESSED_CODE),
        "ai_forbidden": sum(1 for row in rows if row.ai_usage == "forbidden"),
    }


async def latest_assessment(session: Any, opportunity_id: Any) -> Any | None:
    return await session.scalar(select(CrowdWorksScanItem).where(
        CrowdWorksScanItem.opportunity_id == UUID(str(opportunity_id)),
        CrowdWorksScanItem.decision.is_not(None),
        CrowdWorksScanItem.assessed_by != "system",
    ).order_by(CrowdWorksScanItem.assessed_at.desc(), CrowdWorksScanItem.id.desc()).limit(1))


async def scan_run_listing(session: Any, run_id: Any) -> dict[str, Any]:
    """検索 run の一覧取得の結果。``listed`` が 0 の run が「案件がなかった」のか「一覧を取得できなかった」のかを区別する。

    state: listed（件数あり）/ empty（取得できたが 0 件）/ failed（取得できなかった。error_code が理由）/ not_attempted。
    """
    from src.memory.models.automation_platform import AutomationRun

    run = await session.get(AutomationRun, UUID(str(run_id)))
    return ((run.context if run is not None else None) or {}).get("_listing_receipt", {"state": "not_attempted"})


async def scan_run_report(session: Any, *, run_id: Any, owner_user_id: Any) -> dict[str, Any] | None:
    """run を検索結果・候補・評価・応募提案と結合して返す。所有者以外には返さない。"""

    from src.memory.models.automation_platform import AutomationDefinition, AutomationRun

    try:
        run_id = UUID(str(run_id))
    except (TypeError, ValueError):
        return None
    run = await session.get(AutomationRun, run_id)
    definition = await session.get(AutomationDefinition, run.definition_id) if run is not None else None
    if (definition is None or definition.owner_user_id != str(owner_user_id)
            or not str(definition.system_key or "").startswith("crowdworks:scan:")):
        return None
    rows = (await session.scalars(select(CrowdWorksScanItem).where(scan_run_condition(run_id))
                                  .order_by(CrowdWorksScanItem.created_at, CrowdWorksScanItem.id))).all()
    items = []
    for row in rows:
        opportunity = await session.get(EngagementOpportunity, row.opportunity_id)
        evaluation = await session.get(OpportunityEvaluation, row.evaluation_id) if row.evaluation_id else None
        action = await session.scalar(select(ExternalAction).where(
            ExternalAction.opportunity_id == row.opportunity_id,
            ExternalAction.action_type == "engagement.submit_application",
        ).order_by(ExternalAction.created_at.desc()).limit(1))
        item = row.to_safe_dict()
        item["reward_type"], item["reward_unit"] = split_reward_type(row.reward_type)
        item["opportunity"] = None if opportunity is None else {
            "id": str(opportunity.id), "title": str(opportunity.title or "")[:200],
            "source_url": sanitize_source_url(opportunity.source_url), "status": opportunity.status,
            "workflow_stage": (opportunity.metadata_json or {}).get("workflow_stage"),
        }
        item["evaluation"] = None if evaluation is None else {
            "id": str(evaluation.id), "version": int(evaluation.version or 0), "fit": evaluation.fit,
            "summary": evaluation.summary,
        }
        item["application_action"] = None if action is None else {"id": str(action.id), "status": action.status}
        items.append(item)
    return {
        "run_id": str(run_id), "status": run.state, "title": definition.name,
        "created_at": run.created_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "result_summary": str((run.context or {}).get("_direct_result") or run.error or "")[:4096],
        "counts": await scan_run_counts(session, run_id),
        "listing": await scan_run_listing(session, run_id),
        "items": items,
    }


__all__ = [
    "ASSESSMENT_ID_NOTE",
    "CandidateState",
    "DECISIONS",
    "EVALUATION_MARKER_KEY",
    "HOLD_APPLICANT_PROFILE_MISSING",
    "HOLD_REASONS",
    "applicant_profile_hash",
    "candidate_sort_key",
    "candidate_states",
    "unsaved_read_items",
    "EVALUATION_ID_LABEL",
    "NOT_ASSESSED_CODE",
    "REWARD_TYPE_PER_UNIT",
    "SCAN_ITEM_ID_LABEL",
    "body_reward",
    "detail_brief",
    "detail_captured",
    "detail_section",
    "finalize_scan_run",
    "has_proposal",
    "latest_assessment",
    "listed_reward",
    "listing_conditions",
    "opportunity_conditions",
    "opportunity_reward",
    "opportunity_reward_terms",
    "record_scan_assessment",
    "record_scan_items",
    "scan_run_counts",
    "scan_run_listing",
    "scan_run_report",
    "split_reward_type",
    "stored_reward_type",
]
