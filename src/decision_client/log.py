"""Secret-safe decision log: one JSON line per call, never any content."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .types import Decision

_KEEP_DAYS = 14
_lock = threading.Lock()
_pruned: set[str] = set()


def record_of(app_id: str, purpose_id: str, decision: Decision) -> dict[str, Any]:
    """The whole log schema. Text, questions, answers, keys and URLs have no field here."""
    return {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "app_id": app_id,
        "purpose_id": purpose_id,
        "request_id": decision.request_id,
        "status": decision.status,
        "route": decision.route,
        "provider": decision.provider,
        "model": decision.model,
        "reason_code": decision.reason_code,
        "latency_ms": round(decision.latency_ms, 1),
        "replayed": decision.replayed,
        "attempts": [a.to_dict() for a in decision.attempts],
    }


def write(settings: Settings, app_id: str, purpose_id: str, decision: Decision) -> None:
    """Best effort. A logging fault never changes a decision."""
    try:
        directory = settings.state_dir / "logs"
        directory.mkdir(parents=True, exist_ok=True)
        day = time.strftime("%Y%m%d")
        line = json.dumps(record_of(app_id, purpose_id, decision), ensure_ascii=True, separators=(",", ":")) + "\n"
        with _lock:
            with open(directory / f"decision-{day}.jsonl", "ab") as handle:
                handle.write(line.encode("ascii"))
            if str(directory) + day not in _pruned:
                _pruned.add(str(directory) + day)
                _prune(directory)
    except (OSError, ValueError, TypeError):
        return


def _prune(directory: Path) -> None:
    cutoff = time.time() - _KEEP_DAYS * 86_400
    for path in directory.glob("decision-*.jsonl"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue
