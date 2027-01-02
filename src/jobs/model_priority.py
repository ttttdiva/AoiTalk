"""Owner-scoped temporary model priority / avoidance rules."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Iterable, Mapping
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from . import model_ledger, model_selection, quota_status
from .models import ModelPriorityRule
from .model_selection import DEFAULT_ORDER

UTC = timezone.utc
DEFAULT_TIMEZONE = ZoneInfo("Asia/Tokyo")
DIRECTIONS = ("prefer", "avoid")
DIRECTION_LABELS = {"prefer": "優先", "avoid": "避ける"}
# aux is the separate ordinary-chat helper. The desk never accepts temporary rules.

PRIORITY_USES = tuple(role for role in DEFAULT_ORDER if role != "desk") + ("aux",)
MAX_REASON_LENGTH = 500
MAX_RULE_DURATION = timedelta(days=31)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelPriority:
    id: str
    owner_user_id: str
    ledger_id: str
    use: str
    direction: str
    expires_at: datetime | None
    until_reset: bool
    reason: str
    created_at: datetime
    rank: int | None = None
    effort: str | None = None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _naive_utc(value: datetime | None) -> datetime | None:
    return _utc(value).replace(tzinfo=None) if value is not None else None


def parse_expires_at(value: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp (defaulting naive timestamps to Asia/Tokyo) into UTC."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("期限が空です")
        if raw.endswith("Z") or raw.endswith("z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(f"期限の日時形式が不正です: {value}") from exc
    else:
        raise ValueError("期限の日時形式が不正です")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=DEFAULT_TIMEZONE)
    return parsed.astimezone(UTC)


def _renewal_status(ledger_id: str, snapshot: Mapping[str, Any], now: datetime, policy=None):
    entry = model_ledger.DEFAULT_BY_ID.get(ledger_id)
    if entry is None:
        return None
    billing = "free" if entry.cost_tier in model_ledger.RENEWABLE_FREE else entry.route.get("billing")
    model = entry.route.get("model")
    status = quota_status.for_route(snapshot, entry.executor, model, billing=billing, now=now)
    if status is None or status.source != "measured":
        return None
    minutes = getattr(status, "window_minutes", None)
    # A five-hour rate window must not expire an owner's weekly priority rule.
    return None if isinstance(minutes, int) and minutes < 1440 else status


def effective_expires_at(
    rule: ModelPriority,
    statuses: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> datetime | None:
    """Only the timestamp captured when registering the rule can authorize it."""
    return _utc(rule.expires_at) if rule.expires_at is not None else None


def is_active(
    rule: ModelPriority,
    statuses: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Whether ``rule`` is currently in effect."""
    if rule.ledger_id not in model_ledger.DEFAULT_BY_ID or rule.use not in PRIORITY_USES:
        return False
    if rule.direction not in DIRECTIONS:
        return False
    current = _utc(now) if now is not None else datetime.now(UTC)
    deadline = effective_expires_at(rule, statuses, current)
    return deadline is not None and deadline > current


class PriorityMap(dict):
    """Direction mapping compatible with existing callers; explicit ranks are separate."""
    def __init__(self):
        super().__init__()
        self.ranks: dict[tuple[str, str], int] = {}
        self.efforts: dict[tuple[str, str], str] = {}


def active_priority_map(
    rules: Iterable[ModelPriority],
    statuses: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[tuple[str, str], str]:
    """Map ``(ledger_id, use) -> direction`` for all currently active rules (newest wins)."""
    current = _utc(now) if now is not None else datetime.now(UTC)
    snapshot = statuses if statuses is not None else quota_status.cached()
    ordered = sorted(rules, key=lambda item: _utc(item.created_at))
    result = PriorityMap()
    for rule in ordered:
        if is_active(rule, snapshot, current):
            key = (rule.ledger_id, rule.use)
            result[key] = rule.direction
            if rule.direction == "prefer" and rule.rank is not None:
                result.ranks[key] = rule.rank
            else:
                result.ranks.pop(key, None)
            if rule.direction == "prefer" and rule.effort:
                result.efforts[key] = rule.effort
            else:
                result.efforts.pop(key, None)
    return result


def _from_row(row: ModelPriorityRule) -> ModelPriority:
    return ModelPriority(
        id=str(row.id),
        owner_user_id=str(row.owner_user_id),
        ledger_id=str(row.ledger_id),
        use=str(row.use),
        direction=str(row.direction),
        rank=row.rank,
        effort=row.effort,
        expires_at=_utc(row.expires_at) if row.expires_at is not None else None,
        until_reset=bool(row.until_reset),
        reason=str(row.reason or ""),
        created_at=_utc(row.created_at) if row.created_at is not None else datetime.now(UTC),
    )


def format_deadline_ja(deadline: datetime | None, until_reset: bool, *, short_window: bool = False) -> str:
    if deadline is not None:
        local = _utc(deadline).astimezone(DEFAULT_TIMEZONE)
        weekday = "月火水木金土日"[local.weekday()]
        stamp = f"{local.month}/{local.day}({weekday}) {local:%H:%M}"
        if until_reset:
            label = "5時間枠リセットまで" if short_window else "週次リセットまで"
            return f"{label}（{stamp}）"
        return f"{stamp} まで"
    return "リセットまで" if until_reset else "期限未設定"


def serialize_rule(
    rule: ModelPriority,
    statuses: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    *,
    config: Any = None,
) -> dict[str, Any]:
    current = _utc(now) if now is not None else datetime.now(UTC)
    snapshot = statuses if statuses is not None else quota_status.cached()
    entry = model_ledger.DEFAULT_BY_ID.get(rule.ledger_id)
    ledger_enabled = bool(entry and model_ledger.route_enabled(
        config, entry.executor, entry.route.get("provider"), entry.route.get("model")))
    deadline = effective_expires_at(rule, snapshot, current)
    return {
        "id": rule.id,
        "ledger_id": rule.ledger_id,
        "ledger_label": entry.label if entry is not None else rule.ledger_id,
        "executor": entry.executor if entry is not None else "",
        "use": rule.use,
        "use_label": model_ledger.USE_LABELS.get(rule.use, rule.use),
        "direction": rule.direction,
        "rank": rule.rank,
        "effort": rule.effort,
        "expires_at": deadline.isoformat() if deadline is not None else None,
        "until_reset": rule.until_reset,
        "deadline_label": format_deadline_ja(deadline, rule.until_reset),
        "reason": rule.reason,
        "created_at": _utc(rule.created_at).isoformat(),
        "ledger_enabled": ledger_enabled,
        "selection_note": "" if ledger_enabled else "現在OFFのため選出されません。ONに戻すとこの順位が適用されます。",
    }


def _validate_rule_spec(
    item: Mapping[str, Any],
    *,
    statuses: Mapping[str, Any],
    now: datetime,
    ledger: Mapping[str, model_ledger.LedgerEntry] | None = None,
    policy=None,
) -> tuple[str, str, str, datetime | None, bool, str, int | None, str | None, bool, str | None, bool]:
    if ledger is None:
        ledger = model_ledger.DEFAULT_BY_ID
    ledger_id = str(item.get("ledger_id") or "").strip()
    if ledger_id not in ledger:
        valid = ", ".join(entry.id for entry in model_ledger.DEFAULT_LEDGER)
        raise ValueError(f"台帳に存在しないモデル行です: {ledger_id}（指定可能: {valid}）")
    # Saving a temporary rank is separate from the ledger ON/OFF switch: a
    # disabled row stays unselected until it is enabled again.
    use = str(item.get("use") or "").strip()
    if use not in PRIORITY_USES:
        raise ValueError(f"用途が不正です: {use}（指定可能: {', '.join(PRIORITY_USES)}）")
    direction = str(item.get("direction") or "prefer").strip().casefold()
    if direction not in DIRECTIONS:
        raise ValueError(f"向きが不正です: {direction}（prefer または avoid を指定してください）")
    order_only = item.get("order_only") is True
    until_reset = bool(item.get("until_reset", False))
    expires_at = resolve_deadline(ledger_id, item.get("expires_at"), until_reset,
                                  statuses=statuses, now=now, order_only=order_only, policy=policy)
    reason = str(item.get("reason") or "").strip()[:MAX_REASON_LENGTH]
    rank = item.get("rank")
    if rank is not None and (type(rank) is not int or not 1 <= rank <= 10000):
        raise ValueError("優先順位は1～10000の整数を指定してください")
    replace_id = item.get("replace_rule_id")
    if replace_id:
        try:
            replace_id = str(uuid.UUID(str(replace_id)))
        except ValueError:
            raise ValueError("編集対象のIDが不正です") from None
    if order_only and not replace_id:
        raise ValueError("順位変更には編集対象のIDが必要です")
    effort = item.get("effort")
    if effort is not None and (direction != "prefer" or not isinstance(effort, str)
            or effort not in model_ledger.priority_effort_options(ledger[ledger_id])):
        raise ValueError("このモデルでは指定された推論レベルを利用できません")
    return ledger_id, use, direction, expires_at, until_reset, reason, rank if direction == "prefer" else None, replace_id, order_only, effort, "effort" in item


def resolve_deadline(ledger_id, raw_expires, until_reset, *, statuses, now, order_only=False, policy=None):
    if until_reset and raw_expires and not order_only:
        raise ValueError("リセット期限と満了日時は同時に指定できません")
    if raw_expires is not None and str(raw_expires).strip():
        expires_at = parse_expires_at(raw_expires)
        if expires_at <= now:
            raise ValueError("期限は現在時刻より未来の日時を指定してください")
        if expires_at > now + MAX_RULE_DURATION:
            raise ValueError("期限は最大31日先までです（期間限定の指示のため上限を超える期限は登録できません）")
        return expires_at
    if until_reset:
        # Capture the weekly reset, never a short-window cooldown.
        status = _renewal_status(ledger_id, statuses, now, policy)
        if not status or not status.resets_at or _utc(status.resets_at) <= now:
            raise ValueError("利用枠の次回リセット日時が未確認です。満了日時を指定してください")
        return _utc(status.resets_at)
    if not order_only:
        raise ValueError("期限（expires_at または until_reset=true）を指定してください")
    return None


async def list_active_rules(
    session: Any,
    owner_user_id: str,
    *,
    statuses: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> list[ModelPriority]:
    owner = str(owner_user_id or "").strip()
    if not owner:
        return []
    current = _utc(now) if now is not None else datetime.now(UTC)
    snapshot = statuses if statuses is not None else quota_status.cached()
    naive_now = current.replace(tzinfo=None)
    # Read-only: expired rows are filtered out below (and by is_active), never
    # deleted here.  Callers such as GET endpoints and the tool's list action do
    # not commit, so a DELETE would only take row locks and roll back; cleanup
    # of expired rows belongs to write paths.
    rows = (
        await session.execute(
            select(ModelPriorityRule)
            .where(ModelPriorityRule.owner_user_id == owner)
            .where(ModelPriorityRule.expires_at > naive_now)
            .order_by(ModelPriorityRule.created_at.desc())
        )
    ).scalars().all()
    rules = [_from_row(row) for row in rows]
    return [rule for rule in rules if is_active(rule, snapshot, current)]


async def load_active_rules_safe(
    session: Any,
    owner_user_id: str | None,
    *,
    statuses: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> list[ModelPriority]:
    """Read active priority rules, returning an empty list if the table is absent (e.g. minimal unit-test DBs)."""
    owner = str(owner_user_id or "").strip()
    if session is None or not owner:
        return []
    try:
        begin_nested = getattr(session, "begin_nested", None)
        if callable(begin_nested):
            # Run inside a SAVEPOINT: if the read fails (e.g. table not created
            # yet), only the savepoint rolls back and the caller's transaction
            # (a Job step's transaction on PostgreSQL) stays usable instead of
            # being left in the aborted state.
            async with begin_nested():
                return await list_active_rules(session, owner, statuses=statuses, now=now)
        return await list_active_rules(session, owner, statuses=statuses, now=now)
    except (OperationalError, ProgrammingError):
        return []
    except Exception:
        logger.debug("Could not load model priority rules for %s", owner, exc_info=True)
        return []


async def lock_owner(session: Any, owner: str) -> None:
    """Serialize single, tool and batch mutations, including inserts into empty targets."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('model_priority_rules'), hashtext(:owner))"),
            {"owner": owner},
        )


def store_rule(session, owner, previous, *, ledger_id, use, direction, rank, effort, expires_at,
               until_reset, reason, now):
    """Stage a validated rule without committing or re-evaluating its captured reset."""
    row = previous
    if row is None:
        row = ModelPriorityRule(id=uuid.uuid4(), owner_user_id=owner)
        session.add(row)
    if row.until_reset != until_reset or _naive_utc(row.expires_at) != _naive_utc(expires_at):
        row.created_at = _naive_utc(now)
    row.expires_at = _naive_utc(expires_at)
    row.until_reset = until_reset
    row.ledger_id = ledger_id
    row.use = use
    row.direction = direction
    row.rank = rank if direction == "prefer" else None
    row.effort = effort if direction == "prefer" else None
    row.reason = reason
    return row


async def set_rules(
    session: Any,
    owner_user_id: str,
    items: Iterable[Mapping[str, Any]],
    *,
    statuses: Mapping[str, Any] | None = None,
    now: datetime | None = None,
    config: Any = None,
) -> list[ModelPriority]:
    owner = str(owner_user_id or "").strip()
    if not owner:
        raise ValueError("持ち主のユーザー ID が必要です")
    ledger = ({entry.id: entry for entry in await asyncio.to_thread(model_ledger.ledger, config)}
              if config is not None else None)
    await lock_owner(session, owner)
    current = _utc(now) if now is not None else datetime.now(UTC)
    snapshot = statuses if statuses is not None else quota_status.cached()
    policy = model_selection.settings(config)
    validated = [_validate_rule_spec(item, statuses=snapshot, now=current, ledger=ledger, policy=policy) for item in items]
    if not validated:
        raise ValueError("登録する優先の指示が指定されていません")
    # The same (ledger_id, use) twice in one call: the last one wins.  Without
    # de-duplication the second row would violate the unique constraint at
    # flush time because the first row is not visible to the DELETE yet.
    deduped: dict[tuple[str, str], tuple] = {}
    for spec in validated:
        deduped[(spec[0], spec[1])] = spec
    validated = list(deduped.values())

    created: list[ModelPriority] = []
    for ledger_id, use, direction, expires_at, until_reset, reason, rank, replace_id, order_only, effort, effort_given in validated:
        existing = (await session.execute(select(ModelPriorityRule).where(
            ModelPriorityRule.owner_user_id == owner,
            ModelPriorityRule.ledger_id == ledger_id,
            ModelPriorityRule.use == use,
        ))).scalar_one_or_none()
        previous = existing
        if replace_id:
            previous = (await session.execute(select(ModelPriorityRule).where(
                ModelPriorityRule.owner_user_id == owner,
                ModelPriorityRule.id == uuid.UUID(replace_id),
            ))).scalar_one_or_none()
            if previous is None:
                raise ValueError("編集対象の優先設定が見つかりません")
            if existing is not None and existing.id != previous.id:
                raise ValueError("変更先のモデル・用途には既に設定があります")
        if order_only:
            if (previous is None or existing is None or previous.id != existing.id
                    or not is_active(_from_row(previous), snapshot, current)):
                raise ValueError("順位変更の対象が見つからないか期限切れです")
            previous.direction = direction
            previous.rank = rank
            if direction == "avoid":
                previous.effort = None
            await session.flush()
            created.append(_from_row(previous))
            continue
        preserve_rank = (previous is not None and previous.direction == direction == "prefer"
                         and is_active(_from_row(previous), snapshot, current))
        if rank is None and preserve_rank and not replace_id:
            rank = previous.rank
        if not effort_given and preserve_rank and previous.ledger_id == ledger_id:
            effort = previous.effort
        row = store_rule(
            session, owner, previous, ledger_id=ledger_id, use=use, direction=direction,
            rank=rank, effort=effort, expires_at=expires_at, until_reset=until_reset, reason=reason, now=current,
        )
        await session.flush()
        created.append(_from_row(row))
    return created


async def clear_rules(
    session: Any,
    owner_user_id: str,
    *,
    rule_id: str | None = None,
    ledger_id: str | None = None,
    use: str | None = None,
    clear_all: bool = False,
) -> list[ModelPriority]:
    owner = str(owner_user_id or "").strip()
    if not owner:
        raise ValueError("持ち主のユーザー ID が必要です")
    await lock_owner(session, owner)
    stmt = select(ModelPriorityRule).where(ModelPriorityRule.owner_user_id == owner)
    if rule_id:
        try:
            target_uuid = uuid.UUID(str(rule_id).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError(f"ルール ID が不正です: {rule_id}") from exc
        stmt = stmt.where(ModelPriorityRule.id == target_uuid)
    elif not clear_all:
        if not ledger_id and not use:
            raise ValueError("削除対象（rule_id、ledger_id、use、または clear_all=true）を指定してください")
        if ledger_id:
            stmt = stmt.where(ModelPriorityRule.ledger_id == str(ledger_id).strip())
        if use:
            stmt = stmt.where(ModelPriorityRule.use == str(use).strip())

    rows = (await session.execute(stmt)).scalars().all()
    removed = [_from_row(row) for row in rows]
    for row in rows:
        await session.delete(row)
    await session.flush()
    return removed
