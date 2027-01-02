"""シーン画像の仕様データ（YAML / JSON）を読み込む。

読み込み元は ``config/scene_image_specs/`` 配下（サブディレクトリを含む）と、
環境変数 ``AOITALK_SCENE_IMAGE_SPEC_DIRS``（``os.pathsep`` 区切り）のディレクトリ。
壊れたファイルはそのファイルだけを警告して飛ばし、残りで生成を続ける。
ファイルの追加・更新は再起動なしで次の生成から反映する。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from src.runtime_paths import HOME_ROOT

logger = logging.getLogger(__name__)

SPEC_DIR_ENV = "AOITALK_SCENE_IMAGE_SPEC_DIRS"
DEFAULT_SPEC_DIR = HOME_ROOT / "config" / "scene_image_specs"
SCHEMA_VERSION = 1
RATINGS = frozenset({"general", "adult"})
_SPEC_SUFFIXES = frozenset({".yaml", ".yml", ".json"})
_WHEN_KEYS = frozenset({"keywords", "outfit_stage", "conditions_any", "character_type"})


class SceneImageSpecError(ValueError):
    pass


@dataclass(frozen=True)
class SlotOption:
    id: str
    tags: str
    negative: str = ""
    weight: float = 1.0


@dataclass(frozen=True)
class SceneRule:
    id: str
    priority: int
    rating: str
    keywords: tuple[str, ...]
    outfit_stage: tuple[str, ...]
    conditions_any: tuple[str, ...]
    character_type: tuple[str, ...]
    slots: Mapping[str, tuple[SlotOption, ...]]


@dataclass(frozen=True)
class SceneImageSpec:
    rules: tuple[SceneRule, ...]
    slot_skip_keywords: Mapping[str, tuple[str, ...]]
    slot_order: tuple[str, ...]


def spec_dirs() -> list[Path]:
    extra = [
        Path(item.strip())
        for item in (os.getenv(SPEC_DIR_ENV) or "").split(os.pathsep)
        if item.strip()
    ]
    return [DEFAULT_SPEC_DIR, *extra]


def _spec_files(directories: Iterable[Path]) -> list[Path]:
    files: list[Path] = []
    for directory in directories:
        if not directory.is_dir():
            continue
        files.extend(
            path
            for path in sorted(directory.rglob("*"))
            if path.suffix.lower() in _SPEC_SUFFIXES and path.is_file()
        )
    return list(dict.fromkeys(path.resolve() for path in files))


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise SceneImageSpecError(f"{where} は文字列のリストで指定してください")
    return tuple(item.strip() for item in value if item.strip())


def _option(raw: Any, where: str) -> SlotOption:
    if isinstance(raw, str):
        raw = {"tags": raw}
    if not isinstance(raw, Mapping):
        raise SceneImageSpecError(f"{where} は文字列かマップで指定してください")
    unknown = set(raw) - {"id", "tags", "negative", "weight"}
    if unknown:
        raise SceneImageSpecError(f"{where} に未知のキーがあります: {sorted(unknown)}")
    tags = str(raw.get("tags") or "").strip()
    negative = str(raw.get("negative") or "").strip()
    if not tags and not negative:
        raise SceneImageSpecError(f"{where} に tags がありません")
    weight = raw.get("weight", 1.0)
    if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight <= 0:
        raise SceneImageSpecError(f"{where}.weight は正の数で指定してください")
    return SlotOption(
        id=str(raw.get("id") or tags or negative).strip(),
        tags=tags,
        negative=negative,
        weight=float(weight),
    )


def _rule(raw: Any, *, rating: str, where: str) -> SceneRule:
    if not isinstance(raw, Mapping):
        raise SceneImageSpecError(f"{where} はマップで指定してください")
    unknown = set(raw) - {"id", "priority", "when", "slots"}
    if unknown:
        raise SceneImageSpecError(f"{where} に未知のキーがあります: {sorted(unknown)}")
    rule_id = str(raw.get("id") or "").strip()
    if not rule_id:
        raise SceneImageSpecError(f"{where}.id がありません")
    when = raw.get("when") or {}
    if not isinstance(when, Mapping) or set(when) - _WHEN_KEYS:
        raise SceneImageSpecError(f"{where}.when に使えるキーは {sorted(_WHEN_KEYS)} です")
    slots_raw = raw.get("slots")
    if not isinstance(slots_raw, Mapping) or not slots_raw:
        raise SceneImageSpecError(f"{where}.slots がありません")
    slots: dict[str, tuple[SlotOption, ...]] = {}
    for slot, options in slots_raw.items():
        if not isinstance(options, list) or not options:
            raise SceneImageSpecError(f"{where}.slots.{slot} は候補のリストで指定してください")
        slots[str(slot).strip()] = tuple(
            _option(item, f"{where}.slots.{slot}[{index}]")
            for index, item in enumerate(options)
        )
    priority = raw.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise SceneImageSpecError(f"{where}.priority は整数で指定してください")
    return SceneRule(
        id=rule_id,
        priority=priority,
        rating=rating,
        keywords=_strings(when.get("keywords"), f"{where}.when.keywords"),
        outfit_stage=_strings(when.get("outfit_stage"), f"{where}.when.outfit_stage"),
        conditions_any=_strings(when.get("conditions_any"), f"{where}.when.conditions_any"),
        character_type=_strings(when.get("character_type"), f"{where}.when.character_type"),
        slots=slots,
    )


def parse_spec_file(path: Path) -> SceneImageSpec:
    """1ファイルを検証して読み込む。問題があれば :class:`SceneImageSpecError`。"""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SceneImageSpecError(f"{path.name} を読み込めません: {exc}") from exc
    if not isinstance(data, Mapping):
        raise SceneImageSpecError(f"{path.name} の最上位はマップで指定してください")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SceneImageSpecError(f"{path.name}: schema_version は {SCHEMA_VERSION} です")
    unknown = set(data) - {
        "schema_version", "name", "description", "rating",
        "slot_order", "slot_skip_keywords", "rules",
    }
    if unknown:
        raise SceneImageSpecError(f"{path.name} に未知のキーがあります: {sorted(unknown)}")
    rating = str(data.get("rating") or "").strip()
    if rating not in RATINGS:
        raise SceneImageSpecError(f"{path.name}: rating は general か adult です")
    rules_raw = data.get("rules") or []
    if not isinstance(rules_raw, list):
        raise SceneImageSpecError(f"{path.name}: rules はリストで指定してください")
    skip_raw = data.get("slot_skip_keywords") or {}
    if not isinstance(skip_raw, Mapping):
        raise SceneImageSpecError(f"{path.name}: slot_skip_keywords はマップで指定してください")
    return SceneImageSpec(
        rules=tuple(
            _rule(raw, rating=rating, where=f"{path.name}:rules[{index}]")
            for index, raw in enumerate(rules_raw)
        ),
        slot_skip_keywords={
            str(slot): _strings(words, f"{path.name}:slot_skip_keywords.{slot}")
            for slot, words in skip_raw.items()
        },
        slot_order=_strings(data.get("slot_order"), f"{path.name}:slot_order"),
    )


_CACHE: tuple[tuple[tuple[str, int, int], ...], SceneImageSpec] | None = None


def load_scene_image_spec(directories: Iterable[Path] | None = None) -> SceneImageSpec:
    """全仕様ファイルを統合する。同じ rule id は後から読んだものが置き換える。"""
    global _CACHE
    files = _spec_files(spec_dirs() if directories is None else directories)
    signature: list[tuple[str, int, int]] = []
    for path in files:
        stat = path.stat()
        signature.append((str(path), stat.st_mtime_ns, stat.st_size))
    key = tuple(signature)
    if _CACHE is not None and _CACHE[0] == key:
        return _CACHE[1]

    rules: dict[str, SceneRule] = {}
    skip: dict[str, tuple[str, ...]] = {}
    order: list[str] = []
    for path in files:
        try:
            part = parse_spec_file(path)
        except SceneImageSpecError as exc:
            logger.warning("シーン画像の仕様ファイルを読み飛ばします: %s", exc)
            continue
        for rule in part.rules:
            rules[rule.id] = rule
        for slot, words in part.slot_skip_keywords.items():
            skip[slot] = tuple(dict.fromkeys([*skip.get(slot, ()), *words]))
        order.extend(part.slot_order)
    merged = SceneImageSpec(
        rules=tuple(rules.values()),
        slot_skip_keywords=skip,
        slot_order=tuple(dict.fromkeys(order)),
    )
    _CACHE = (key, merged)
    return merged
