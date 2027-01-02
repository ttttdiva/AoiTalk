"""Preview and atomically apply owner-scoped temporary route preferences."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json

from sqlalchemy import select

from . import model_ledger, model_priority as priority, model_selection, quota_status
from .models import ModelPriorityRule
from .team_composition import automatic_campaign_budget_available, setting


class StalePreview(ValueError):
    """Another edit, expiry or change in eligibility invalidated the preview."""


_REVIEW_AGAIN = "設定または対象が変わりました。もう一度プレビューしてください。"
_EXCLUSIONS = {
    "role_banned": "この用途では禁止されています",
    "restricted_model_for_role": "この用途では禁止されています",
    "job_model_reserved": "モデルを責任者のために確保しています",
    "job_harness_reserved": "プロバイダーを責任者のために確保しています",
    "claude_replacement_required": "Claude Code の置換前モデルは使用できません",
    "model_disabled": "モデルが無効です",
    "harness_unavailable": "接続不可",
    "harness_paused": "実行経路を一時停止中です",
    "local_cards_only": "担当「ローカル」の時だけ使います",
    "effort_unavailable": "この用途の推論レベルには対応していません",
    "duplicate_effort": "同じ推論レベルの経路と重複します",
    "provider_authentication_required": "再認証が必要です",
    "quota_exhausted": "利用枠を使い切っています",
    "metered_billing_disabled": "従量課金の利用許可がありません",
    "balance_unknown": "残高を確認できません",
    "api_billing_policy": "現在の課金設定では利用できません",
    "campaign_unavailable": "無料キャンペーン枠を利用できません",
    "tools_unsupported": "この用途に必要なツールを利用できません",
}


def _selected(payload, active):
    for values in (payload.ledger_ids, payload.uses, payload.rule_ids):
        if len(set(values)) != len(values):
            raise ValueError("同じ対象を重複して指定できません")
    if payload.action == "set":
        if payload.rule_ids or not payload.ledger_ids or bool(payload.uses) == payload.all_uses:
            raise ValueError("経路と用途を選択してください。全用途を選ぶ場合は個別の用途を外してください")
        uses = priority.PRIORITY_USES if payload.all_uses else payload.uses
        if set(uses).difference(priority.PRIORITY_USES):
            raise ValueError("一時優先を指定できない用途です")
        if set(payload.ledger_ids).difference(model_ledger.DEFAULT_BY_ID):
            raise ValueError("台帳に存在しない経路です")
        keys = [(ident, use) for use in uses for ident in payload.ledger_ids]
    else:
        if not payload.rule_ids or payload.ledger_ids or payload.uses or payload.all_uses or payload.replace_existing:
            raise ValueError("編集・解除には対象の設定IDだけを指定してください")
        by_id = {item.id: key for key, item in active.items()}
        if set(payload.rule_ids).difference(by_id):
            raise StalePreview(_REVIEW_AGAIN)
        keys = [by_id[rule_id] for rule_id in payload.rule_ids]
        edits = (payload.direction is not None or payload.rank is not None or bool(payload.ranks)
                 or payload.expires_at is not None or payload.until_reset or payload.reason is not None)
        if (payload.action == "edit") != edits:
            raise ValueError("編集時のみ変更内容を指定してください")
    selected = set(keys)
    if any(not ranks or any((ident, use) not in selected for ident in ranks)
           for use, ranks in payload.ranks.items()):
        raise ValueError("選択していない用途・経路の順位は変更できません")
    return keys


def _eligibility(config, registry, keys, priorities, campaign_ready, owner):
    """Use the same model scores, billing, effort and workspace gates as route selection."""
    from src.aoidots.control_plane import settings as control_settings
    # edition:personal begin free-team
    from src.llm.hiapi_text import HIAPI_AUX_LEDGER_ID
    # edition:personal end free-team
    # edition:personal begin personal-ai
    from .gemini_web_owner import gemini_web_owner_allowed, gemini_web_owner_bound
    # edition:personal end personal-ai
    from .team_detection import detect_providers

    models = {model_ledger.DEFAULT_BY_ID[ident].model_id for ident, _ in keys}
    # An effort override on another ledger row can dispatch the very same
    # model and effort as the proposed route. Keep every peer in the sort.
    rows = [row for row in model_ledger.ledger(config) if row.model_id in models]
    inputs = model_ledger._RouteInputs(rows)
    billing = setting(config, "agent_jobs.provider_billing", {}) or {}
    control = control_settings(config)
    # An installation-wide readiness receipt is not an owner grant.
    unbound: set[str] = set()
    # edition:personal begin personal-ai
    unbound = {
        row.id for row in rows
        if (row.executor == "gemini_web" and gemini_web_owner_bound(config)
            and not gemini_web_owner_allowed(config, owner))
    }
    # edition:personal end personal-ai
    availability = ({item["id"]: item["available"] for item in detect_providers(config, registry)}
                    if registry is not None else {})
    reasons, related = {}, set()
    for use in dict.fromkeys(use for _, use in keys):
        if use == "aux":
            aux_ledger_id = None
            # edition:personal begin free-team
            aux_ledger_id = HIAPI_AUX_LEDGER_ID
            # edition:personal end free-team
            for row in rows:
                if row.id != aux_ledger_id:
                    reasons[row.id, use] = "通常チャットの補助に対応していません"
                elif not row.enabled or not campaign_ready:
                    reasons[row.id, use] = _EXCLUSIONS["campaign_unavailable"]
            continue
        role = ("work_workspace" if use == "coding" else "review" if use == "review"
                else "plan" if use in model_ledger.MANAGEMENT_USES else "work")
        diagnostics = []
        # A rank counts for each difficulty the model is good enough for, so work asks for the lowest of the scores.
        lowest = model_selection.floor(use, "light") if use in model_selection.WORK_ROLES else None
        # The owner naming a route for a use is an instruction, not an automatic pick, so the models ordinary work
        # holds back stay registrable. A disabled row may keep a saved rank; it is
        # simply not selected until enabled again. Bans, allowances and minima still decide.
        model_ledger.candidate_routes(
            config, role, "standard", billing=billing, registry=registry, priorities=priorities,
            campaign_budget_available=campaign_ready, diagnostics=diagnostics, quality_use=use,
            purpose_use=use if use in model_ledger.SYSTEM_USES else None, _inputs=inputs,
            release=model_selection.NOMINATED,
        )
        variants = {}
        for item in diagnostics:
            ident = item["ledger_id"]
            exclusion = item["exclusion"]
            needed = item["minimum"] if lowest is None else lowest
            if item["executor"] == "claude_code" and exclusion in (None, "duplicate_effort"):
                variants.setdefault((item["model"], item["effort"]), set()).add((ident, use))
            if ident in unbound:
                reasons[ident, use] = "本人の認証済みプロファイルを確認できません"
            elif exclusion == "model_disabled":
                pass
            elif exclusion:
                reasons[ident, use] = _EXCLUSIONS.get(exclusion, f"利用できない経路です（{exclusion}）")
            elif item["executor"] == "local_llm" and control.mode == "cloud":
                reasons[ident, use] = "クラウド専用設定では利用できません"
            elif use == "secretary" and item.get("billing") == "paid":
                reasons[ident, use] = "秘書には従量課金の経路を使えません"
            elif item["reserve"]:
                reasons[ident, use] = "この用途では予備に指定されています"
            elif item["score"] is None or item["score"] < needed:
                score = item["score"] if item["score"] is not None else "未評価"
                reasons[ident, use] = f"性能点 {score}（必要な最低性能 {needed}）"
            elif availability.get(item["executor"]) is False:
                reasons[ident, use] = "接続または認証を確認できません"
        for peers in variants.values():
            if len(peers) > 1 and not peers.isdisjoint(keys):
                related.update(peers)
    return reasons, related


def _plan(payload, active, keys, statuses, now, reasons, related=(), *, policy=None, notes=None, config=None):
    targets, excluded, changes = [], [], {}
    existing_ids, ranks = set(), set()
    common_deadline = None
    if payload.expires_at is not None or (payload.action == "set" and not payload.until_reset):
        common_deadline = priority.resolve_deadline(
            "", payload.expires_at, payload.until_reset, statuses=statuses, now=now,
        )
    for ident, use in keys:
        old = active.get((ident, use))
        reason = reasons.get((ident, use), "")
        if old and payload.action == "set" and not payload.replace_existing:
            reason = "既存の設定を維持します"
        editing = payload.action != "set"
        direction = payload.direction or (old.direction if editing else "prefer")
        rank = payload.ranks.get(use, {}).get(ident, payload.rank)
        if rank is None:
            rank = old.rank if editing else 1
        if direction == "avoid":
            rank = None
        deadline = common_deadline
        until_reset = payload.until_reset
        if until_reset:
            try:
                deadline = priority.resolve_deadline(ident, None, True, statuses=statuses, now=now, policy=policy)
            except ValueError as exc:
                reason = reason or str(exc)
        elif deadline is None and old:
            deadline = old.expires_at
            until_reset = old.until_reset
        view = {
            "ledger_id": ident, "ledger_label": model_ledger.DEFAULT_BY_ID[ident].label,
            "use": use, "use_label": model_ledger.USE_LABELS.get(use, use),
            "direction": direction, "rank": rank, "expires_at": deadline.isoformat() if deadline else None,
            "reason": reason or (notes or {}).get((ident, use), ""), "existing_id": old.id if old else None,
        }
        if old:
            existing_ids.add(old.id)
        if reason:
            excluded.append(view)
            continue
        targets.append(view)
        if direction == "prefer" and payload.action != "clear":
            ranks.add((use, rank or 1))
        changes[ident, use] = {
            "ledger_id": ident, "use": use, "direction": direction, "rank": rank,
            "expires_at": deadline, "until_reset": until_reset, "effort": old.effort if old else None,
            "reason": payload.reason.strip() if payload.reason is not None else old.reason if old else "",
        }
    conflicts = [priority.serialize_rule(rule, statuses, now, config=config)
                 for rule in sorted(active.values(), key=lambda item: item.id)
                 if rule.id in existing_ids or (rule.ledger_id, rule.use) in related
                 or (rule.direction == "prefer" and (rule.use, rule.rank or 1) in ranks)]
    return {"targets": targets, "excluded": excluded, "conflicts": conflicts}, changes


async def process(session, owner, payload, *, config=None, registry=None, now=None):
    """Rebuild the plan under the same owner lock as single writes. Caller owns commit."""
    if not owner:
        raise ValueError("持ち主のユーザー ID が必要です")
    if payload.preview_token:
        await priority.lock_owner(session, owner)
    current = priority._utc(now) if now else datetime.now(timezone.utc)
    statuses = quota_status.cached()
    rows = (await session.execute(
        select(ModelPriorityRule).where(ModelPriorityRule.owner_user_id == owner)
    )).scalars().all()
    existing = {(row.ledger_id, row.use): row for row in rows}
    active = {(item.ledger_id, item.use): item for item in map(priority._from_row, rows)
              if priority.is_active(item, statuses, current)}
    keys = _selected(payload, active)
    policy = model_selection.settings(config)
    disabled = {row.id for row in model_ledger.ledger(config) if not row.enabled}
    notes = {(ident, use): "現在OFFのため選出されません。ONに戻すとこの順位が適用されます。"
             for ident, use in keys if ident in disabled}
    result, changes = _plan(payload, active, keys, statuses, current, {}, policy=policy,
                            notes=notes, config=config)
    if changes and payload.action != "clear":
        campaign_ready = False
        # edition:personal begin free-team
        if any(model_ledger.DEFAULT_BY_ID[ident].executor == "hiapi" for ident, _ in keys):
            campaign_ready = await automatic_campaign_budget_available(config, None)
        # edition:personal end free-team
        projected = dict(active)
        for key, values in changes.items():
            projected[key] = priority.ModelPriority(
                id="", owner_user_id=owner, created_at=current, **values,
            )
        priorities = priority.active_priority_map(projected.values(), statuses, current)
        reasons, related = await asyncio.to_thread(
            _eligibility, config, registry, changes, priorities, campaign_ready, owner)
        result, changes = _plan(payload, active, keys, statuses, current, reasons, related,
                                policy=policy, notes=notes, config=config)
    snapshot = [owner, payload.model_dump(exclude={"preview_token"}), result]
    token = sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    result.update(applied=False, preview_token=token, rules=[])
    if not payload.preview_token:
        return result
    if payload.preview_token != token:
        raise StalePreview(_REVIEW_AGAIN)
    if not changes:
        raise ValueError("適用できる対象がありません")
    changed = []
    for key, values in changes.items():
        row = existing.get(key)
        if payload.action == "clear":
            await session.delete(row)
        else:
            row = priority.store_rule(session, owner, row, **values, now=current)
        changed.append(row)
    await session.flush()
    result.update(applied=True, rules=[priority.serialize_rule(priority._from_row(row), statuses, current,
                                                               config=config)
                                       for row in changed])
    return result
