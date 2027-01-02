"""Owner-recorded lifecycle notes for models (use, adoption state, evidence).

The notes are separate from the ledger scores: they never change routing.
Records are keyed by the ledger ID (``local:<profile>`` for managed local
models) or a namespaced catalogue ID such as ``decision:<model>``.  A record
outlives its profile, so a retired or deleted model keeps its history.  Every
update keeps the replaced version in ``history``.

Nothing owner-specific is seeded in code: a model without a record is shown as
``unknown`` together with the facts the configuration can prove (selected as
the local default, the Job local route, the Decision model).
"""
from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timezone
from typing import Any

from src import special_routes
from src.llm.basalt_profile import BASALT_MODEL_ID
SETTING_KEY = "agent_jobs.model_lifecycle"
STATUSES: dict[str, str] = {
    "adopted": "採用中",
    "testing": "検証中",
    "reserve": "予備",
    "rejected": "不採用",
    "deleted": "削除済み",
    "unknown": "不明",
}
MEASUREMENT_KINDS: dict[str, str] = {"measured": "実測", "reported": "申告・過去記録"}
MAX_TAGS = 8
MAX_TAG_LENGTH = 24
MAX_USAGE_LENGTH = 200
MAX_REASON_LENGTH = 300
MAX_TEXT_LENGTH = 400
MAX_LABEL_LENGTH = 120
MAX_MEASUREMENTS = 12
MAX_HISTORY = 50
MAX_RECORDS = 400
PUBLIC_HISTORY = 20
RECORD_FIELDS = ("label", "tags", "usage", "status", "reason", "introduced_on",
                 "last_evaluated_on", "measurements")
_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@+\-]{0,199}$")
_DECISION_MODELS = (("decision:torchcast-decision-4b-v1.3", "Torchcast Decision 4B v1.3.1"),)


class LifecycleConflict(ValueError):
    """The record changed after the editor loaded it."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _text(value: Any, limit: int, label: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label}は文字列で指定してください")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"{label}は{limit}文字以内です")
    return value


def _date(value: Any, label: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label}はYYYY-MM-DDで指定してください")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{label}はYYYY-MM-DDで指定してください") from None


def _tags(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > MAX_TAGS:
        raise ValueError(f"用途タグは{MAX_TAGS}個以内です")
    tags: list[str] = []
    for item in value:
        tag = _text(item, MAX_TAG_LENGTH, "用途タグ")
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _measurements(value: Any) -> list[dict[str, Any]]:
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > MAX_MEASUREMENTS:
        raise ValueError(f"性能の記録は{MAX_MEASUREMENTS}件以内です")
    result = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) - {"kind", "measured_on", "metrics", "conditions", "source"}:
            raise ValueError("性能の記録が不正です")
        kind = item.get("kind", "measured")
        if kind not in MEASUREMENT_KINDS:
            raise ValueError("性能の記録の種別が不正です")
        metrics = _text(item.get("metrics"), MAX_TEXT_LENGTH, "実測性能")
        if not metrics:
            raise ValueError("実測性能を入力してください")
        result.append({
            "kind": kind,
            "measured_on": _date(item.get("measured_on"), "測定日"),
            "metrics": metrics,
            "conditions": _text(item.get("conditions"), MAX_TEXT_LENGTH, "測定条件"),
            "source": _text(item.get("source"), MAX_TEXT_LENGTH, "根拠"),
        })
    return result


def validate_record(value: Any) -> dict[str, Any]:
    """Normalize one editable record (without history and timestamps)."""
    if not isinstance(value, Mapping) or set(value) - set(RECORD_FIELDS):
        raise ValueError("モデル管理情報が不正です")
    status = value.get("status", "unknown")
    if status not in STATUSES:
        raise ValueError("採否の状態が不正です")
    return {
        "label": _text(value.get("label"), MAX_LABEL_LENGTH, "表示名"),
        "tags": _tags(value.get("tags")),
        "usage": _text(value.get("usage"), MAX_USAGE_LENGTH, "用途"),
        "status": status,
        "reason": _text(value.get("reason"), MAX_REASON_LENGTH, "採否理由"),
        "introduced_on": _date(value.get("introduced_on"), "導入日"),
        "last_evaluated_on": _date(value.get("last_evaluated_on"), "最終評価日"),
        "measurements": _measurements(value.get("measurements")),
    }


def _stored_entry(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    try:
        record = validate_record({key: value.get(key) for key in RECORD_FIELDS if key in value})
    except ValueError:
        return None
    history = []
    for item in value.get("history") or []:
        if not isinstance(item, Mapping):
            continue
        try:
            old = validate_record({key: item.get(key) for key in RECORD_FIELDS if key in item})
        except ValueError:
            continue
        history.append({**old, "updated_at": str(item.get("updated_at") or ""),
                        "replaced_at": str(item.get("replaced_at") or "")})
    return {**record, "updated_at": str(value.get("updated_at") or ""), "history": history[-MAX_HISTORY:]}


def stored_records(value: Any) -> dict[str, dict[str, Any]]:
    """Return the valid stored records; a malformed entry is skipped, never the whole map."""
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for ident, entry in value.items():
        if isinstance(ident, str) and _ID_PATTERN.match(ident):
            normalized = _stored_entry(entry)
            if normalized is not None:
                result[ident] = normalized
    return result


def _setting(config: Any, key: str, default: Any = None) -> Any:
    from .team_composition import setting
    return setting(config, key, default)


def apply_update(stored_value: Any, model_id: Any, record: Any, expected_updated_at: Any,
                 known_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Return the full stored map with one record replaced and the old version kept."""
    if not isinstance(model_id, str) or not _ID_PATTERN.match(model_id):
        raise ValueError("モデルIDが不正です")
    records = stored_records(stored_value)
    if model_id not in records and model_id not in set(known_ids):
        raise ValueError(f"モデル一覧に無いIDです: {model_id}")
    if expected_updated_at is not None and not isinstance(expected_updated_at, str):
        raise ValueError("更新日時の指定が不正です")
    current = records.get(model_id)
    if (current["updated_at"] if current else None) != (expected_updated_at or None):
        raise LifecycleConflict("モデル管理情報が変更されています。再取得してください")
    new = validate_record(record)
    if current and {key: current[key] for key in RECORD_FIELDS} == new:
        return records
    history = list(current["history"]) if current else []
    if current:
        history.append({**{key: current[key] for key in RECORD_FIELDS},
                        "updated_at": current["updated_at"], "replaced_at": _now()})
    if len(records) >= MAX_RECORDS and model_id not in records:
        raise ValueError("モデル管理情報の件数が上限に達しています")
    records[model_id] = {**new, "updated_at": _now(), "history": history[-MAX_HISTORY:]}
    return records


def _route_model(row: Mapping[str, Any]) -> str:
    route = row.get("route") if isinstance(row.get("route"), Mapping) else {}
    return str(route.get("model") or "")


def _active_uses(config: Any) -> dict[str, list[str]]:
    """Facts the configuration proves, keyed by lifecycle ID (never an owner judgement)."""
    uses: dict[str, list[str]] = {}

    def add(ident: str, label: str) -> None:
        if label not in uses.setdefault(ident, []):
            uses[ident].append(label)

    local_model = str(_setting(config, "openai_compatible_local.model", "") or "")
    if local_model:
        add("local:" + local_model, "ローカル既定")
    if _setting(config, "llm_provider") == "openai_compatible_local" and _setting(config, "llm_model"):
        add("local:" + str(_setting(config, "llm_model")), "既定チャット")
    if BASALT_MODEL_ID:
        add("local:" + BASALT_MODEL_ID, "カード・裏方のローカル経路")
    specialty = _setting(config, f"agent_jobs.specialty_teams.{special_routes.current().team}.local_route")
    if isinstance(specialty, Mapping) and specialty.get("model"):
        add("local:" + str(specialty["model"]), "専用チームのローカル経路")
    return uses


def public_lifecycle(config: Any, ledger_rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Rows for the editor: ledger rows, Decision models, local profiles, records."""

    records = stored_records(_setting(config, SETTING_KEY, {}) or {})
    active = _active_uses(config)
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def append(ident: str, label: str, source: str, executor: str = "", model: str = "",
               default_status: str = "unknown", default_reason: str = "") -> None:
        if ident in seen:
            return
        seen.add(ident)
        record = records.get(ident)
        entry = copy.deepcopy(record) if record else None
        history = entry.pop("history", []) if entry else []
        rows.append({
            "id": ident, "label": label, "source": source, "executor": executor, "model": model,
            "record": entry,
            "effective_status": entry["status"] if entry else default_status,
            "default_reason": default_reason,
            "active_uses": active.get(ident, []),
            "history": list(reversed(history))[:PUBLIC_HISTORY],
            "history_count": len(history),
        })

    for row in ledger_rows:
        ident = str(row.get("id") or "")
        if ident:
            append(ident, str(row.get("label") or ident), "ledger", str(row.get("executor") or ""), _route_model(row))
    from .model_ledger import DEFAULT_LEDGER, LOCAL_ROW_PREFIX
    # Managed local profiles stay listed while the local harness is paused or hidden.
    for entry in DEFAULT_LEDGER:
        if entry.id.startswith(LOCAL_ROW_PREFIX):
            append(entry.id, entry.label, "ledger", entry.executor, str(entry.route.get("model") or ""))
    for ident, label in _DECISION_MODELS:
        append(ident, label, "decision", "decision", ident.split(":", 1)[1])
    # Every registered local profile gets a row; installation state itself
    # is managed in settings and proven on disk, not by a retired list.
    from src.llm.basalt_profile import basalt_model_options
    from src.llm.openai_compatible_local_profiles import (
        freetoken_model_profiles, llama_cpp_model_profiles, strata_model_profiles,
    )

    local_profiles = [
        *strata_model_profiles(), *llama_cpp_model_profiles(),
        *freetoken_model_profiles(),
        *[{"id": option["id"], "label": option["label"]}
          for option in basalt_model_options("win32")],
    ]
    for profile in local_profiles:
        model = str(profile["id"])
        append("local:" + model, str(profile.get("label") or model),
               "local-profile", "local_llm", model, "unknown",
               "ローカルモデル（インストール状態は設定タブで管理）")
    # Retiring an AoiDots route does not remove a specialty profile or its notes.
    from .model_catalog_data import RETIRED_IDENTITIES
    for ident, (_, executor, _, model) in RETIRED_IDENTITIES.items():
        append(ident, f"{executor} / {model}", "retired", executor, model, "deleted",
               "AoiDotsの一般選出から経路を削除。通常チャットと専用チームは対象外")
    for ident, record in records.items():
        append(ident, record.get("label") or ident, "record")
    return {
        "statuses": [{"id": key, "label": label} for key, label in STATUSES.items()],
        "measurement_kinds": [{"id": key, "label": label} for key, label in MEASUREMENT_KINDS.items()],
        "rows": rows,
    }


def known_ids(config: Any, ledger_rows: Iterable[Mapping[str, Any]]) -> set[str]:
    return {row["id"] for row in public_lifecycle(config, ledger_rows)["rows"]}
