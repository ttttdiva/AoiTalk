"""試験 suite の登録。

このパッケージ直下のモジュールが ``SUITE``（:class:`Suite`）を持てば自動で登録される。
suite を増やす時はモジュールを1つ置くだけでよく、ここや API・画面は編集しない。

``kind``:

- ``conversation``: ``turns``（利用者の発言列）を順に送り、応答を全文記録する汎用経路。
- ``benchmark``: 固定条件の速度・VRAM・タスク計測（local-v1）。

``judge`` を持つ suite は、記録済みのターン列を受け取り
``{"turns": [ターンごとの判定文字列 or None, ...], "summary": "..."}`` を返す。
"""

from __future__ import annotations

import hashlib
import importlib
import json
import pkgutil
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable, Mapping, Sequence

CONVERSATION = "conversation"
BENCHMARK = "benchmark"


@dataclass(frozen=True)
class Suite:
    id: str
    label: str
    version: str
    kind: str
    description: str
    order: int = 100
    requires_character: bool = False
    allows_character: bool = False
    allows_system_prompt: bool = False
    default_turns: tuple[str, ...] = ()
    active_turns: tuple[int, ...] = ()
    generation_defaults: Mapping[str, Any] = field(default_factory=dict)
    judge: Callable[[Sequence[dict[str, Any]]], dict[str, Any]] | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "version": self.version,
            "kind": self.kind,
            "description": self.description,
            "requires_character": self.requires_character,
            "allows_character": self.requires_character or self.allows_character,
            "allows_system_prompt": self.allows_system_prompt,
            "active_turns": list(self.active_turns),
            "default_turns": list(self.default_turns),
            "generation_defaults": dict(self.generation_defaults),
        }

    def fingerprint(self, turns: Sequence[str]) -> str:
        """同じ版・同じターン列の記録だけを比較できるようにするハッシュ。"""
        canonical = json.dumps(
            [self.id, self.version, list(turns)], ensure_ascii=False, separators=(",", ":")
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def registry() -> dict[str, Suite]:
    found: list[Suite] = []
    for info in pkgutil.iter_modules(__path__):
        module = importlib.import_module(f"{__name__}.{info.name}")
        suite = getattr(module, "SUITE", None)
        if suite is not None:
            found.append(suite)
    result: dict[str, Suite] = {}
    for suite in sorted(found, key=lambda item: (item.order, item.id)):
        if suite.id in result:
            raise RuntimeError(f"suite id が重複しています: {suite.id}")
        result[suite.id] = suite
    return result


def get_suite(suite_id: str) -> Suite:
    suite = registry().get(suite_id)
    if suite is None:
        raise ValueError(f"未登録の試験種別です: {suite_id}")
    return suite
