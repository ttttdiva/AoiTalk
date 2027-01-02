"""状況・キャラクター状態・仕様データから、1枚分のプロンプトを組み立てる。

固定の外見タグと現在の状態が競合したときは状態側を優先する
（``resolve_appearance_and_state_tags`` に委ねる）。スロットの候補は、直近の選択を
避けながら seed で選ぶので、同じ状況でも毎回同じ組み合わせにはならない。
"""

from __future__ import annotations

import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..scene_state_service import (
    has_marker_match,
    normalize_scene_state,
    resolve_appearance_and_state_tags,
)
from .spec import SceneImageSpec, SceneRule, SlotOption

DEFAULT_SLOT_ORDER = (
    "viewpoint", "action", "pose", "expression", "camera",
    "composition", "background", "effect", "quality",
)
# 直近の生成でこの回数以内に使った候補は避ける。
_AVOID_RECENT = 3
# 直近の生成でこの回数以内と全スロットが同じなら選び直す。
_AVOID_SAME_COMBINATION = 8
# 会話状態が同じ内容を持つとき、仕様側の候補を足さないスロット。
_STATE_OWNED_SLOTS = {"pose": "pose", "expression": "expression", "background": "location"}

_MINOR_MARKERS = (
    "loli", "lolita", "shota", "child", "children", "toddler", "young girl", "young boy",
    "little girl", "little boy", "elementary school", "middle school", "kindergarten",
    "幼女", "ロリ", "ショタ", "小学生", "中学生", "高校生", "女子高生", "園児", "児童", "幼児",
)
_MINOR_AGE_RE = re.compile(
    r"(?<!\d)(?:[1-9]|1[0-7])\s*(?:歳|才|[- ]?years?[- ]old|yo(?![a-z]))"
    r"|(?:年齢|\bage)\s*[:：]?\s*(?:[1-9]|1[0-7])(?!\d)",
    re.IGNORECASE,
)
_SEXUAL_MARKERS = (
    "nude", "naked", "nipples", "topless", "bottomless", "sex", "penis", "pussy", "cum",
    "panties", "underwear", "lingerie", "undressing", "cameltoe", "spread legs", "erotic",
    "裸", "下着", "脱い", "脱が", "脱ぐ", "パンツ", "おっぱい", "セックス", "エッチ",
)
_SEXUAL_STAGES = frozenset({"partially_undressed", "underwear", "undressed"})


@dataclass(frozen=True)
class ComposedPrompt:
    positive: str
    negative: str
    selection: dict[str, str]
    rule_ids: tuple[str, ...]


class SceneImageBlocked(Exception):
    """生成してはいけない組み合わせ（未成年を示す情報と性的な内容の同居）。"""


def _indicates_minor(*texts: str) -> bool:
    joined = "\n".join(text for text in texts if text)
    return has_marker_match(joined, _MINOR_MARKERS) or _MINOR_AGE_RE.search(joined) is not None


def _rule_matches(
    rule: SceneRule, *, text: str, outfit_stage: str,
    conditions: Sequence[str], character_type: str,
) -> bool:
    if rule.keywords and not has_marker_match(text, rule.keywords, check_negation=True):
        return False
    if rule.outfit_stage and outfit_stage not in rule.outfit_stage:
        return False
    if rule.conditions_any:
        current = {item.casefold() for item in conditions}
        if not any(item.casefold() in current for item in rule.conditions_any):
            return False
    if rule.character_type and character_type not in rule.character_type:
        return False
    return True


def _candidates(rules: Sequence[SceneRule], slot: str) -> list[SlotOption]:
    defining = [rule for rule in rules if slot in rule.slots]
    if not defining:
        return []
    top = max(rule.priority for rule in defining)
    options: dict[str, SlotOption] = {}
    for rule in defining:
        if rule.priority == top:
            for option in rule.slots[slot]:
                options.setdefault(option.id, option)
    return list(options.values())


def _pick_pool(
    options: list[SlotOption], slot: str, history: Sequence[Mapping[str, Any]]
) -> list[SlotOption]:
    recent = {item.get(slot) for item in history[:_AVOID_RECENT]}
    fresh = [option for option in options if option.id not in recent]
    if fresh:
        return fresh
    last = history[0].get(slot) if history else None
    return [option for option in options if option.id != last] or options


def _select(
    pools: Mapping[str, list[SlotOption]],
    history: Sequence[Mapping[str, Any]],
    rng: random.Random,
) -> dict[str, SlotOption]:
    used = [dict(item) for item in history[:_AVOID_SAME_COMBINATION]]
    chosen: dict[str, SlotOption] = {}
    for _ in range(20):
        chosen = {
            slot: rng.choices(pool, weights=[option.weight for option in pool])[0]
            for slot, pool in pools.items()
        }
        if {slot: option.id for slot, option in chosen.items()} not in used:
            break
    return chosen


def _join_tags(parts: Sequence[str]) -> str:
    seen: set[str] = set()
    merged: list[str] = []
    for part in parts:
        for tag in str(part or "").split(","):
            cleaned = tag.strip()
            if cleaned and cleaned.casefold() not in seen:
                seen.add(cleaned.casefold())
                merged.append(cleaned)
    return ", ".join(merged)


def compose_scene_prompt(
    spec: SceneImageSpec,
    *,
    scene_description: str,
    user_text: str = "",
    assistant_text: str = "",
    appearance_tags: str = "",
    negative_tags: str = "",
    character_type: str = "",
    character_profile: str = "",
    scene_state: Mapping[str, Any] | None = None,
    seed: int = 0,
    history: Sequence[Mapping[str, Any]] = (),
) -> ComposedPrompt:
    """``history`` は直近の選択（新しい順）。"""
    state = normalize_scene_state(scene_state)
    text = "\n".join(part for part in (scene_description, user_text, assistant_text) if part)

    minor = _indicates_minor(appearance_tags, character_profile, text)
    if minor and (
        state["outfit_stage"] in _SEXUAL_STAGES
        or has_marker_match(f"{appearance_tags}\n{text}", _SEXUAL_MARKERS)
    ):
        raise SceneImageBlocked("minor_sexual_content")

    matched = [
        rule
        for rule in spec.rules
        if not (minor and rule.rating == "adult")
        and _rule_matches(
            rule,
            text=text,
            outfit_stage=state["outfit_stage"],
            conditions=state["condition_tags"],
            character_type=character_type,
        )
    ]

    slot_names = dict.fromkeys(slot for rule in matched for slot in rule.slots)
    slot_names.pop("negative", None)
    ordered = [*DEFAULT_SLOT_ORDER, *spec.slot_order]
    # 順序指定の無い独自スロットは quality の直前に置く。
    custom = [slot for slot in slot_names if slot not in ordered]
    ordered = list(dict.fromkeys(ordered))
    ordered[ordered.index("quality"):ordered.index("quality")] = custom

    pools: dict[str, list[SlotOption]] = {}
    for slot in ordered:
        state_key = _STATE_OWNED_SLOTS.get(slot)
        if state_key and state[state_key]:
            continue
        skip_words = spec.slot_skip_keywords.get(slot)
        if skip_words and has_marker_match(scene_description, skip_words):
            continue
        options = _candidates(matched, slot)
        if options:
            pools[slot] = _pick_pool(options, slot, history)
    chosen = _select(pools, history, random.Random(seed))

    def _tags(*slots: str) -> list[str]:
        return [chosen[slot].tags for slot in slots if slot in chosen]

    scene_parts = _join_tags(
        [
            scene_description,
            *_tags(*(slot for slot in ordered if slot not in ("viewpoint", "quality"))),
        ]
    )
    appearance, scene_tags, state_negative = resolve_appearance_and_state_tags(
        appearance_tags, scene_parts, scene_state
    ) if scene_state else (appearance_tags, scene_parts, [])
    positive = _join_tags([*_tags("viewpoint"), appearance, scene_tags, *_tags("quality")])

    negatives = [negative_tags]
    for rule in matched:
        negatives.extend(
            option.negative or option.tags for option in rule.slots.get("negative", ())
        )
    negatives.extend(option.negative for option in chosen.values() if option.negative)
    negatives.extend(state_negative)
    return ComposedPrompt(
        positive=positive,
        negative=_join_tags(negatives),
        selection={slot: option.id for slot, option in chosen.items()},
        rule_ids=tuple(rule.id for rule in matched),
    )
