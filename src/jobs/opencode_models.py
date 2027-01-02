"""The free models of OpenCode, as OpenCode itself lists them while AoiTalk runs.

A model that is new joins the ledger, the chat and the settings without a change of code, and one that is gone leaves
them. Its score is that of the same model in the catalog, or else what its published test results come to beside the
models that have a score. A model nobody has tested gets easy work only. The owner's own score goes before all of these.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
import json
import re
from typing import Any

import httpx

from src.llm.cli_backends import opencode_free
from . import model_catalog, model_catalog_data, model_ledger, model_selection

#: What OpenCode takes requests for now, and what each model costs and can do. OpenCode's own client reads the second.
LIVE_URL = "https://opencode.ai/zen/v1/models"
CATALOG_URL, RESULTS_URL = "https://models.dev/api.json", "https://models.dev/models.json"
UNTESTED = model_selection.FLOORS["light"]
#: Published results alone do not make a model fit for hard work.
MOST = model_selection.FLOORS["hard"] - 1
#: So many scored models must have taken the same test before it says something about another one.
_ENOUGH = 6
_SAME = re.compile(r"(?:-(?:a?\d+b|\d{4,8}))+")
_BASE = {key: row["score"] for key, row in model_catalog_data.DEFAULT_MODELS.items() if type(row.get("score")) is int}
_ADDED: set[str] = set()


def _tail(ident: str) -> str:
    return ident.rsplit("/", 1)[-1].lower()


def _known(name: str) -> str | None:
    """The catalog's model of this name. A date or a size at its end makes no other model."""
    return next((key for key in sorted(_BASE, key=len, reverse=True)
                 if name == key or name.startswith(key) and _SAME.fullmatch(name[len(key):])), None)


def _results(model: Any) -> dict[tuple[str, str], float]:
    best: dict[tuple[str, str], float] = {}
    for item in (model or {}).get("benchmarks") or ():
        if type(item.get("score")) in (int, float):
            test = str(item.get("name")), str(item.get("version") or "")
            best[test] = max(item["score"], best.get(test, item["score"]))
    return best


def _scale(tested: Mapping[str, dict[tuple[str, str], float]]) -> dict[tuple[str, str], tuple[float, float]]:
    """Each test as a straight line from its result to our score, through the scored models that took it."""
    points: dict[tuple[str, str], list[tuple[float, int]]] = {}
    for name, results in tested.items():
        if key := _known(name):
            for test, value in results.items():
                points.setdefault(test, []).append((value, _BASE[key]))
    lines = {}
    for test, taken in points.items():
        x, y = (sum(axis) / len(taken) for axis in zip(*taken))
        spread = sum((a - x) ** 2 for a, _ in taken)
        slope = sum((a - x) * (b - y) for a, b in taken) / spread if spread else 0
        if len(taken) >= _ENOUGH and slope > 0:
            lines[test] = slope, y - slope * x
    return lines


def _estimate(results: Mapping[tuple[str, str], float], scale: Mapping[tuple[str, str], tuple[float, float]]) -> tuple[int, list[str]] | None:
    found = {" ".join(filter(None, test)): scale[test][0] * value + scale[test][1] for test, value in results.items() if test in scale}
    return (max(0, min(MOST, round(sum(found.values()) / len(found)))), sorted(found)) if found else None


def read(live: Any, catalog: Any, results: Any) -> list[dict[str, Any]]:
    """The models that OpenCode offers now, that cost nothing, are not being withdrawn and can use tools."""
    offered = {item["id"] for item in live["data"]}
    tested = {_tail(ident): found for ident, model in results.items() if (found := _results(model))}
    scale, rows = _scale(tested), []
    for ident, model in catalog["opencode"]["models"].items():
        cost = model.get("cost") or {}
        if (ident not in offered or cost.get("input") != 0 or cost.get("output") != 0
                or model.get("status") == "deprecated" or not model.get("tool_call")):
            continue
        name = _tail(model.get("canonical_model_id") or ident.removesuffix("-free"))
        known = _known(name)
        score, tests = (_BASE[known], []) if known else _estimate(tested.get(name, {}), scale) or (UNTESTED, [])
        limit = model.get("limit") or {}
        rows.append({"id": "opencode/" + ident, "live": True, "label": model.get("name") or ident,
                     "context": limit.get("context") or 128_000, "output": limit.get("output") or 32_000,
                     "model_id": known or name, "score": score, "tests": tests})
    return rows


async def fetch() -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
        answers = [await client.get(url) for url in (LIVE_URL, CATALOG_URL, RESULTS_URL)]
    return read(*(answer.raise_for_status().json() for answer in answers))


def install(rows: list[dict[str, Any]]) -> None:
    """Put them where the choice of a worker, the chat and the settings look."""
    if not any(row.get("live") for row in rows):
        return
    opencode_free.use_models(rows)
    models = model_catalog_data.DEFAULT_MODELS
    for row in rows:  # Also those that are gone: a setting of the owner may still name them, and they can come back.
        ident = row["model_id"]
        if ident in _BASE or ident in models and ident not in _ADDED:
            continue
        _ADDED.add(ident)
        tests = row.get("tests")
        models[ident] = {
            "label": row["label"].removesuffix(" Free"), "score": row["score"], "input_usd_per_1m": 0.0, "output_usd_per_1m": 0.0,
            "pricing_url": opencode_free.SOURCE, "price_checked_at": row.get("seen", ""), "price_source": "提供元・無料",
            "price_note": "OpenCodeの一覧から自動で追加", "confidence": "低",
            "score_source": "公開試験から自動計算" if tests else "未試験（簡単な作業から）",
            "score_note": "、".join(tests) if tests else "公開試験の結果が出るか、点を変えるまで簡単な作業だけに使う",
            "score_url": "https://models.dev/" if tests else "", "score_checked_at": row.get("seen", "")}
    for row in rows:
        if row.get("live"):
            model_catalog.ROUTE_MODELS["opencode_free:" + row["id"]] = row["model_id"]
    model_ledger.renew_opencode_free()


def start() -> None:
    install(opencode_free.known_models())


_REFRESH_TASK: asyncio.Task[bool] | None = None


async def _do_refresh() -> bool:
    before = opencode_free.known_models()
    now = await fetch()
    if not now:
        return False
    today = datetime.now(timezone.utc).date().isoformat()
    ids = {row["id"] for row in now}
    rows = [*({**row, "seen": today} for row in now), *({**row, "live": False} for row in before if row["id"] not in ids)]
    path = opencode_free.state_dir() / opencode_free.MODELS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps({"models": rows}, ensure_ascii=False, indent=1), "utf-8")
    pending.replace(path)
    install(rows)
    return ids != {row["id"] for row in before if row.get("live")}


async def refresh() -> bool:
    """Read the lists again (single-flight). True when a model came or went. Without an answer the last list stands."""
    global _REFRESH_TASK
    if _REFRESH_TASK is None or _REFRESH_TASK.done():
        _REFRESH_TASK = asyncio.create_task(_do_refresh())
    return await _REFRESH_TASK
