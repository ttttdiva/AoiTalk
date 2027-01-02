"""実行記録（run_id ごとに1 JSON）の保存と履歴の読み出し。

画面の最新結果・履歴はここから読む。同じ内容を Docs にも1実行1ノードで記録する。
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from src.runtime_paths import HOME_ROOT

from .analysis import analyze

logger = logging.getLogger(__name__)

_RUN_ID = re.compile(r"\d{14}-[0-9a-f]{8}")
LOCAL_V1_ID = "local-v1"
LOCAL_V1_LABEL = "速度・VRAM・タスク"


def from_benchmark(result: dict[str, Any], model: dict[str, Any] | None = None) -> dict[str, Any]:
    """scripts/local_llm_benchmark.py の結果を実行記録の形にする（CLI と試験場で共通）。"""
    speed = result["speed"]
    vram = result.get("vram") or {}
    return {
        "run_id": result["run_id"],
        "status": "completed",
        "started_at": result["measured_at"],
        "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "suite": {
            "id": LOCAL_V1_ID,
            "label": LOCAL_V1_LABEL,
            "version": result["suite_version"],
            "hash": result["suite_hash"],
        },
        "model": {
            "id": result["model"],
            "label": result["label"],
            "alias": result["model"],
            "runtime": None,
            "endpoint": result["endpoint"],
            **(model or {}),
        },
        "character": None,
        "prompt_engine": None,
        "system_prompt": "",
        "generation": {},
        "turns": [],
        "metrics": {
            "tokens_per_second": speed["tokens_per_second"],
            "ttft_seconds": speed["ttft_seconds"],
            "completion_seconds": speed["completion_seconds"],
            "vram_gb": vram.get("peak_gb"),
            "load_seconds": None,
            "average_reply_chars": None,
        },
        "benchmark": {key: value for key, value in result.items() if key != "docs"},
        "vram": vram,
        "judgement": None,
        "warnings": [],
        "error": None,
        "docs": None,
        "docs_error": None,
    }


def root_dir() -> Path:
    return HOME_ROOT / "data/model_lab/runs"


def new_run_id(now: datetime) -> str:
    return f"{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8]}"


def save(record: dict[str, Any], root: Path | None = None) -> Path:
    run_id = str(record["run_id"])
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError(f"run_id が不正です: {run_id}")
    directory = root or root_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{run_id}.json"
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporary, target)
    return target


def load(run_id: str, root: Path | None = None) -> dict[str, Any] | None:
    if not _RUN_ID.fullmatch(str(run_id or "")):
        return None
    path = (root or root_dir()) / f"{run_id}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _custom_path(record: dict[str, Any]) -> str | None:
    model = record.get("model") or {}
    choice = record.get("model_choice") or {}
    # model_choice 保存前の手動GGUFも lab- から始まる別名を持つ。
    if choice.get("custom") or (not choice and str(model.get("id") or "").startswith("lab-")):
        return model.get("model_path") or (choice.get("custom") or {}).get("model_path")
    return None


def summary(record: dict[str, Any]) -> dict[str, Any]:
    """一覧・結果表に使う項目だけを取り出す。"""
    analyze(record)
    character = record.get("character") or {}
    model = record.get("model") or {}
    suite = record.get("suite") or {}
    metrics = record.get("metrics") or {}
    tasks = (record.get("benchmark") or {}).get("tasks") or {}
    turns = record.get("turns") or []
    return {
        "run_id": record.get("run_id"),
        "status": record.get("status"),
        "started_at": record.get("started_at"),
        "finished_at": record.get("finished_at"),
        "suite_id": suite.get("id"),
        "suite_label": suite.get("label"),
        "suite_version": suite.get("version"),
        "model_id": model.get("id"),
        "model_label": model.get("label"),
        "custom_path": _custom_path(record),
        "character_slug": character.get("slug"),
        "character_label": character.get("label"),
        "prompt_engine": record.get("prompt_engine"),
        "tokens_per_second": metrics.get("tokens_per_second"),
        "ttft_seconds": metrics.get("ttft_seconds"),
        "completion_seconds": metrics.get("completion_seconds"),
        "vram_gb": metrics.get("vram_gb"),
        "load_seconds": metrics.get("load_seconds"),
        "average_reply_chars": metrics.get("average_reply_chars"),
        "task_seconds": tasks.get("task_seconds"),
        "task_success_rate": tasks.get("task_success_rate"),
        **{key: metrics.get(key) for key in (
            "min_chars", "max_chars", "reasoning_chars", "continue_rate", "refusal_rate", "reaction_rate"
        )},
        "labels": [(t.get("label") or "").split("（")[0] for t in turns],
        "turn_count": len(turns),
        "turn_errors": sum(1 for turn in turns if turn.get("error")),
        "judgement": (record.get("judgement") or {}).get("summary"),
        "error": record.get("error"),
        "docs_node_id": (record.get("docs") or {}).get("node_id"),
        "docs_error": record.get("docs_error"),
    }


def summaries(root: Path | None = None) -> list[dict[str, Any]]:
    directory = root or root_dir()
    if not directory.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in directory.glob("*.json"):
        if not _RUN_ID.fullmatch(path.stem):
            continue
        try:
            rows.append(summary(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError, AttributeError):
            logger.warning("model lab record is unreadable: %s", path.name, exc_info=True)
    # run_id は開始時刻で始まるため、そのまま新しい順に並ぶ。
    return sorted(rows, key=lambda row: str(row.get("run_id")), reverse=True)


def matching_replies(user: str, root: Path | None = None) -> list[dict[str, Any]]:
    """同一発言への応答をモデルごとに新しい順から一件返す。"""
    matches = {}
    for path in sorted((root or root_dir()).glob("*.json"), reverse=True):
        try:
            run = load(path.stem, root)
            if not run or run["status"] != "completed":
                continue
            model = run["model"]
            key = _custom_path(run) or model.get("id") or model["label"]
            if key in matches:
                continue
            for turn in run["turns"]:
                if turn["user"] == user and not turn.get("error"):
                    matches[key] = {"run_id": run["run_id"], "response": turn["response"]}
                    break
        except (OSError, ValueError, KeyError):
            logger.warning("model lab record is unreadable: %s", path.name)
    return list(matches.values())


def _normalize_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(str(Path(path).resolve(strict=False))))


def custom_models(
    root: Path | None = None,
    *,
    registered_paths: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """過去の実行記録・HF登録で追加された未登録GGUFのうち、今も存在する物をパスごとに新しい順で1件返す。"""
    from .huggingface import load_registered_models

    directory = root or root_dir()
    registered = {_normalize_path(item) for item in registered_paths if str(item or "").strip()}
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json"), reverse=True):
            if not _RUN_ID.fullmatch(path.stem):
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logger.warning("model lab record is unreadable: %s", path.name, exc_info=True)
                continue
            raw_path = _custom_path(record)
            if not raw_path:
                continue
            cleaned = str(raw_path).strip().strip('"')
            if not cleaned:
                continue
            candidate = Path(cleaned)
            if not candidate.is_file():
                continue
            normalized = _normalize_path(cleaned)
            if normalized in registered or normalized in seen:
                continue
            seen.add(normalized)
            custom = (record.get("model_choice") or {}).get("custom") or {}
            items.append({
                "label": candidate.stem,
                "model_path": cleaned,
                "context_size": custom.get("context_size"),
                "gpu_layers": custom.get("gpu_layers"),
                "runtime_profile_id": custom.get("runtime_profile_id"),
                "required_vram_gb": record.get("required_vram_gb"),
                "last_run_id": record.get("run_id"),
            })
    for entry in load_registered_models(root):
        cleaned = str(entry.get("model_path") or "").strip().strip('"')
        if not cleaned:
            continue
        candidate = Path(cleaned)
        if not candidate.is_file():
            continue
        normalized = _normalize_path(cleaned)
        if normalized in registered or normalized in seen:
            continue
        seen.add(normalized)
        items.append({
            "label": str(entry.get("label") or candidate.stem),
            "model_path": cleaned,
            "context_size": entry.get("context_size"),
            "gpu_layers": entry.get("gpu_layers"),
            "runtime_profile_id": entry.get("runtime_profile_id"),
            "required_vram_gb": entry.get("required_vram_gb"),
            "last_run_id": entry.get("last_run_id"),
        })
    return items
