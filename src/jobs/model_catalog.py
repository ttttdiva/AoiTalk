"""Model-level assessment and standard API price, independent of billing and effort."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from math import isfinite
from sys import float_info
from typing import Any
from urllib.parse import urlsplit

from .model_catalog_data import ACTIVE_ROUTES, DEFAULT_MODELS, RETIRED_IDENTITIES

SETTING_KEY = "agent_jobs.model_catalog"
RETIRED_ROUTES = frozenset(RETIRED_IDENTITIES)
ROUTE_MODELS = {**ACTIVE_ROUTES, **{key: row[0] for key, row in RETIRED_IDENTITIES.items()}}
_RETIRED_WIRE = {(provider, model) for _, _, provider, model in RETIRED_IDENTITIES.values()}
_RETIRED_EXECUTORS = {(executor, model) for _, executor, _, model in RETIRED_IDENTITIES.values()}
# Two token counts, each capped at one billion by the selection policy.
_MAX_PRICE = float_info.max / 2_000_000_000
EDITABLE = ("score", "input_usd_per_1m", "output_usd_per_1m", "pricing_url", "price_checked_at")


def is_retired_route(executor, provider, model, effort=None, billing=None) -> bool:
    """Exact AoiDots identities only. Callers resolve specialty local references separately."""
    from src.llm.deployment_resolver import is_withdrawn

    if is_withdrawn(model):
        return True
    # Local models are not retired by identity: any installed local model
    # may serve. Installation/ledger eligibility is checked by callers.
    if model == "gemini-4-carbon" and (provider == "antigravity-cli" or executor == "antigravity"):
        return True
    return ((provider, model) in _RETIRED_WIRE
            or (not provider and (executor, model) in _RETIRED_EXECUTORS))


def validate_catalog(value: Any) -> dict[str, dict[str, Any]]:
    """Return the editable delta. Null price/score means unknown, not zero or reset."""
    if not isinstance(value, Mapping):
        raise ValueError("モデル設定が不正です")
    result = {}
    for model_id, row in value.items():
        default = DEFAULT_MODELS.get(model_id)
        if not default or not isinstance(row, Mapping) or set(row) - default.keys():
            raise ValueError("モデルまたは項目が不正です")
        score = row.get("score")
        if score is not None and (type(score) is not int or not 0 <= score <= 100):
            raise ValueError("共通性能点は0〜100の整数か未採点です")
        for key in ("input_usd_per_1m", "output_usd_per_1m"):
            amount = row.get(key)
            if amount is not None and (type(amount) not in (float, int) or amount < 0
                                       or amount >= _MAX_PRICE or not isfinite(amount)):
                raise ValueError("標準単価は0以上の数値か未確認です")
        url = row.get("pricing_url", "")
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError("料金表のURLが不正です")
        if url:
            parsed = urlsplit(url)
            if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username is not None:
                raise ValueError("料金表のURLが不正です")
        checked = row.get("price_checked_at", "")
        if not isinstance(checked, str) or (checked and date.fromisoformat(checked).isoformat() != checked):
            raise ValueError("料金の確認日は年-月-日で指定してください")
        diff = {key: row[key] for key in EDITABLE if key in row and row[key] != default[key]}
        if diff:
            result[model_id] = diff
    return result


def model_catalog(config: Any = None) -> dict[str, dict[str, Any]]:
    """Read rows independently so stale or malformed data cannot reset unrelated models."""
    from .team_composition import setting

    overrides = setting(config, SETTING_KEY, {}) or {}
    result = {key: dict(value) for key, value in DEFAULT_MODELS.items()}
    if isinstance(overrides, Mapping):
        for key, row in overrides.items():
            if key not in result:
                continue
            try:
                result[key].update(validate_catalog({key: row}).get(key, {}))
            except ValueError:
                continue
    return result
