"""ロールプレイ会話セッション単位のキャラクター衣装・状態管理とプロンプト反映。

設計方針（状態更新経路の選定理由）:
- 既存の auto_image_gen は場面転換時に LLM が [SCENE_DESCRIPTION: ...] を出力する仕組みだが、
  直前の衣装・破損・濡れ・脱衣状態を保持する構造化状態が無かった。
- 毎ターン追加の LLM 呼び出しを行うとチャット応答のレイテンシとコストが増加し、
  オフライン/ローカル環境でも不安定になるため、以下のハイブリッド方式を採用する:
  1. 主経路（構造化出力）: システムプロンプトに現在の状態と [SCENE_STATE: ...] 出力指示を含め、
     状態変化があったターンにメイン LLM 自身が項目ごとの行を出力する（応答表示前に除去）。
  2. 補助経路（決定的キュー抽出）: 毎ターンのアシスタント応答・SCENE_DESCRIPTION から
     日本語/英語の衣装・状態変化表現（破れ/濡れ/はだけ/半裸/下着/脱衣/着直し/乾燥等）を
     単語境界・否定表現を考慮したルールベースで抽出し、LLM が [SCENE_STATE: ...] を省略した
     ターンでも状態変化を取りこぼさない。
- 永続化先は既存の ConversationSession.context["scene_state"]（JSON カラム）とし、
  DB スキーマ変更なしでセッション単位の永続化・フォーク継承・新規会話リセットに自然整合させる。
  並行更新時の Lost Update を防ぐため、セッション単位の asyncio.Lock と単一トランザクション
  （非 SQLite 環境では SELECT ... FOR UPDATE）で更新する。
- 73 Storyboard の outfit_state_is_undressed と同様に、はだけ・半裸・脱ぎかけ・下着は
  全裸（undressed）と区別して扱い、脱衣時のみ appearance_tags の固定衣装タグを除外する。
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from ..llm.text_records import log_dropped, read_records

logger = logging.getLogger(__name__)

OUTFIT_STAGES = (
    "clothed",
    "disheveled",
    "partially_undressed",
    "underwear",
    "undressed",
)

OUTFIT_STAGE_LABELS_JA: dict[str, str] = {
    "clothed": "着衣",
    "disheveled": "はだけ・着崩れ",
    "partially_undressed": "半脱ぎ・半裸",
    "underwear": "下着姿",
    "undressed": "脱衣（全裸）",
}

# 明示的な全裸表現（「下着も全部脱いで全裸」など部分除外語より優先する）
_EXPLICIT_FULL_NUDE_MARKERS = (
    "全裸",
    "一糸まとわぬ",
    "何も着ていない",
    "服を全部脱",
    "すべて脱",
    "全て脱",
    "下着も脱",
    "下着まで脱",
    "completely nude",
    "fully nude",
    "completely naked",
    "fully naked",
)

# 73 Storyboard の outfit_state_is_undressed 方針に合わせた着脱段階判定語
_UNDRESSED_MARKERS = (
    *_EXPLICIT_FULL_NUDE_MARKERS,
    "脱衣",
    "裸になる",
    "裸になっ",
    "裸で",
    "裸の",
    "ヌード",
    "undressed",
    "naked",
    "nude",
)
_PARTIAL_EXCLUSION_MARKERS = (
    "半裸",
    "脱ぎかけ",
    "はだけ",
    "下着",
    "半脱ぎ",
    "partially undressed",
    "half-naked",
    "half naked",
)
_UNDERWEAR_MARKERS = (
    "下着姿",
    "下着だけ",
    "下着のみ",
    "ブラとパンツ",
    "ランジェリー姿",
    "in underwear",
    "underwear only",
    "lingerie only",
)
_PARTIALLY_UNDRESSED_MARKERS = (
    "半裸",
    "半脱ぎ",
    "脱ぎかけ",
    "上着を脱",
    "シャツを脱",
    "トップスを脱",
    "スカートを脱",
    "ズボンを脱",
    "服を脱ぎかけ",
    "partially undressed",
    "half-naked",
    "half naked",
    "topless",
    "shirtless",
    "bottomless",
    "undressing",
)
_DISHEVELED_MARKERS = (
    "はだけ",
    "胸元が開",
    "胸元が露",
    "肩が露",
    "着崩れ",
    "服が乱れ",
    "衣装が乱れ",
    "ボタンが外れ",
    "ずり落ち",
    "disheveled clothes",
    "open clothes",
    "clothes pull",
    "clothes pulled aside",
    "wardrobe malfunction",
    "exposed shoulder",
)
_REDRESS_MARKERS = (
    "着替え終わ",
    "着替えた",
    "服を着直",
    "服を着た",
    "服を羽織り直",
    "新しい服に着替",
    "制服を着直",
    "身支度を整え",
    "dressed again",
    "put clothes back on",
    "changed into clean clothes",
    "fully clothed again",
)

# 状態タグ抽出ルール: (マッチ語群, 追加するDanbooruタグ群)
_CONDITION_ADD_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        (
            "破れ",
            "引き裂",
            "裂け",
            "ボロボロ",
            "ぼろぼろ",
            "ちぎれ",
            "torn clothes",
            "ripped clothes",
            "shredded clothes",
            "damaged clothes",
            "torn shirt",
            "torn dress",
            "torn uniform",
            "torn skirt",
        ),
        ("torn clothes",),
    ),
    (
        (
            "びしょ濡れ",
            "ずぶ濡れ",
            "濡れ",
            "濡らし",
            "雨に打たれ",
            "水を浴び",
            "水浸し",
            "透けて",
            "soaked",
            "drenched",
            "dripping wet",
            "wet clothes",
            "wet hair",
            "wet skin",
            "wet",
        ),
        ("wet", "wet clothes"),
    ),
    (
        (
            "泥だらけ",
            "泥汚れ",
            "汚れ",
            "土ぼこり",
            "すす汚れ",
            "dirty clothes",
            "muddy",
            "mud",
            "stained clothes",
        ),
        ("dirty clothes",),
    ),
    (
        ("汗だく", "汗ば", "玉の汗", "sweaty", "sweat", "covered in sweat"),
        ("sweat",),
    ),
    (
        ("顔を赤らめ", "頬を染め", "赤面", "真っ赤にな", "blush", "blushing"),
        ("blush",),
    ),
)

_DRY_MARKERS = (
    "乾いた",
    "乾かし",
    "タオルで拭",
    "水気を拭",
    "dried off",
    "dry now",
)
_CLEAN_MARKERS = (
    "汚れを落",
    "きれいに拭",
    "洗って綺麗",
    "cleaned off",
)

_CLAUSE_SPLIT_RE = re.compile(r"[。！？!\?\n、,.;；]+")
_EN_NEGATION_BEFORE_RE = re.compile(
    r"(?<![a-z0-9])(?:not|no|never|without|don't|doesn't|didn't|won't|wouldn't|can't|cannot|refuse|refused|refuses)\s+(?:\w+\s+){0,2}$",
    re.IGNORECASE,
)
_JA_NEGATION_AFTER_RE = re.compile(
    r"^(?:[てで]?はい?[なぬん]|てい?な|ておらず|ず(?:に|$)|ない|なく|なかった|ません|ませんでした|たくない|嫌|いや|だめ|ダメ|無理|やめ|拒否)"
)

# appearance_tags のうち衣装・服飾に該当するトークン判定キーワード
# 髪・目・耳・尻尾・体型などキャラ固有の外見タグは残し、衣装タグのみ競合時に外す
_OUTER_CLOTHING_KEYWORDS = (
    "uniform",
    "shirt",
    "blouse",
    "t-shirt",
    "tshirt",
    "sweater",
    "cardigan",
    "hoodie",
    "jacket",
    "coat",
    "blazer",
    "vest",
    "dress",
    "sundress",
    "gown",
    "skirt",
    "miniskirt",
    "pleated skirt",
    "pants",
    "trousers",
    "jeans",
    "shorts",
    "hotpants",
    "leggings",
    "kimono",
    "yukata",
    "hakama",
    "haori",
    "obi",
    "apron",
    "maid",
    "headdress",
    "armor",
    "armour",
    "cape",
    "cloak",
    "mantle",
    "robe",
    "tunic",
    "suit",
    "bodysuit",
    "leotard",
    "jumpsuit",
    "overalls",
    "sailor collar",
    "serafuku",
    "necktie",
    "bowtie",
    "neckerchief",
    "scarf",
    "muffler",
    "collar",
    "choker",
    "belt",
    "suspenders",
    "gloves",
    "mittens",
    "sleeves",
    "puffy sleeves",
    "long sleeves",
    "short sleeves",
    "sleeveless",
    "shoes",
    "boots",
    "loafers",
    "sneakers",
    "sandals",
    "heels",
    "slippers",
    "socks",
    "kneehighs",
    "thighhighs",
    "stockings",
    "pantyhose",
    "tights",
    "legwear",
    "hat",
    "cap",
    "beret",
    "hood",
    "ribbon",
    "bow",
    "swimsuit",
    "bikini",
    "one-piece swimsuit",
    "pajamas",
    "nightgown",
    "tracksuit",
    "gym uniform",
    "buruma",
    "towel",
    "clothes",
    "outfit",
    "costume",
    "attire",
    "wear",
    "garment",
    "clothed",
    "dressed",
)

_UNDERWEAR_KEYWORDS = (
    "underwear",
    "lingerie",
    "bra",
    "brassiere",
    "panties",
    "knickers",
    "briefs",
    "boxers",
    "camisole",
    "chemise",
    "slip",
    "garter",
    "corset",
    "bustier",
    "undershirt",
)

# 髪飾りなど身体/髪の一部として残すべき例外
_HAIR_ACCESSORY_EXCEPTIONS = (
    "hair ribbon",
    "hair bow",
    "hair ornament",
    "hairpin",
    "hairclip",
    "hairband",
    "headband",
    "hair bun",
    "twintails",
    "ponytail",
    "ahoge",
    "cat ears",
    "fox ears",
    "animal ears",
    "elf ears",
    "tail",
    "wings",
    "horns",
    "halo",
    "glasses",
    "eyewear",
)


def _compile_word_boundary_pattern(keywords: Sequence[str]) -> re.Pattern[str]:
    ordered = sorted({k.casefold() for k in keywords if k}, key=len, reverse=True)
    body = "|".join(re.escape(k) for k in ordered)
    return re.compile(rf"(?<![a-z0-9])(?:{body})(?![a-z0-9])", re.IGNORECASE)


_OUTER_CLOTHING_RE = _compile_word_boundary_pattern(_OUTER_CLOTHING_KEYWORDS)
_UNDERWEAR_RE = _compile_word_boundary_pattern(_UNDERWEAR_KEYWORDS)
_HAIR_ACCESSORY_EXCEPTION_RE = _compile_word_boundary_pattern(_HAIR_ACCESSORY_EXCEPTIONS)
_MARKER_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _get_marker_pattern(marker: str) -> re.Pattern[str]:
    key = marker.casefold()
    cached = _MARKER_PATTERN_CACHE.get(key)
    if cached is not None:
        return cached
    if key.isascii():
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", re.IGNORECASE)
    else:
        pattern = re.compile(re.escape(key))
    _MARKER_PATTERN_CACHE[key] = pattern
    return pattern


def has_marker_match(text: str, markers: Sequence[str], *, check_negation: bool = False) -> bool:
    if not text:
        return False
    if not check_negation:
        return any(_get_marker_pattern(m).search(text) is not None for m in markers)
    for clause in _CLAUSE_SPLIT_RE.split(text):
        clause_stripped = clause.strip()
        if not clause_stripped:
            continue
        for marker in markers:
            pat = _get_marker_pattern(marker)
            for match in pat.finditer(clause_stripped):
                before = clause_stripped[: match.start()]
                after = clause_stripped[match.end() :]
                if _EN_NEGATION_BEFORE_RE.search(before):
                    continue
                if _JA_NEGATION_AFTER_RE.search(after):
                    continue
                return True
    return False


_CLOTHES_CONDITION_TO_NUDE: dict[str, str | None] = {
    "wet clothes": "wet",
    "dirty clothes": "dirty",
    "torn clothes": None,
    "ripped clothes": None,
    "disheveled clothes": None,
    "open clothes": None,
    "clothes pull": None,
    "see-through": None,
    "soaked clothes": "wet",
}

_UNDRESSED_NEGATIVE_TAGS = (
    "clothes",
    "clothed",
    "dressed",
    "school uniform",
    "shirt",
    "skirt",
    "dress",
    "jacket",
    "pants",
    "underwear",
)


def default_scene_state() -> dict[str, Any]:
    """初期（デフォルト）のキャラクター状態辞書を返す。"""
    return {
        "outfit_stage": "clothed",
        "outfit_description": "",
        "condition_tags": [],
        "location": "",
        "pose": "",
        "expression": "",
        "updated_at": None,
        "turn_count": 0,
    }


def is_default_scene_state(state: Mapping[str, Any] | None) -> bool:
    """状態が初期状態と実質同一かを判定する。"""
    norm = normalize_scene_state(state)
    return (
        norm["outfit_stage"] == "clothed"
        and not norm["outfit_description"]
        and not norm["condition_tags"]
        and not norm["location"]
        and not norm["pose"]
        and not norm["expression"]
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def coerce_outfit_stage(raw: Any) -> str:
    return _match_outfit_stage(raw) or "clothed"


def _match_outfit_stage(raw: Any) -> str | None:
    """日本語・英語表記を含む衣装段階を正規 enum 値へ変換する。"""
    text = str(raw or "").strip().casefold()
    if not text:
        return None
    if text in OUTFIT_STAGES:
        return text
    if has_marker_match(text, _EXPLICIT_FULL_NUDE_MARKERS):
        return "undressed"
    if has_marker_match(text, _UNDERWEAR_MARKERS) or text in ("下着", "underwear", "lingerie"):
        return "underwear"
    if has_marker_match(text, _PARTIALLY_UNDRESSED_MARKERS) or text in ("半脱ぎ", "半裸"):
        return "partially_undressed"
    if has_marker_match(text, _DISHEVELED_MARKERS) or text in ("はだけ", "着崩れ", "乱れ"):
        return "disheveled"
    if outfit_state_is_undressed(text):
        return "undressed"
    if has_marker_match(text, ("着衣", "通常", "clothed", "dressed", "normal", "default")):
        return "clothed"
    return None


def outfit_state_is_undressed(outfit_state: str | None, *, check_negation: bool = False) -> bool:
    """衣装状態が脱衣（全裸）かを判定する（はだけ・半裸・下着は除外、明示的全裸は優先）。"""
    text = str(outfit_state or "").strip().casefold()
    if not text:
        return False
    if text == "undressed":
        return True
    if has_marker_match(text, _EXPLICIT_FULL_NUDE_MARKERS, check_negation=check_negation):
        return True
    if has_marker_match(text, _PARTIAL_EXCLUSION_MARKERS):
        return False
    return has_marker_match(text, _UNDRESSED_MARKERS, check_negation=check_negation)


def _normalize_tag_list(raw: Any, *, max_items: int = 20) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, Sequence):
        items = [str(part).strip() for part in raw]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = _translate_condition_alias(item)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


_CONDITION_ALIASES: dict[str, str] = {
    "破れ": "torn clothes",
    "破れた服": "torn clothes",
    "衣装破れ": "torn clothes",
    "濡れ": "wet",
    "びしょ濡れ": "wet",
    "ずぶ濡れ": "wet",
    "濡れた服": "wet clothes",
    "着衣濡れ": "wet clothes",
    "はだけ": "disheveled clothes",
    "着崩れ": "disheveled clothes",
    "汚れ": "dirty clothes",
    "泥汚れ": "dirty clothes",
    "汗": "sweat",
    "汗だく": "sweat",
    "赤面": "blush",
}


def _translate_condition_alias(tag: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(tag or "").strip())
    if not cleaned:
        return ""
    if cleaned in _CONDITION_ALIASES:
        return _CONDITION_ALIASES[cleaned]
    return cleaned.lower()[:64]


def _clean_short_text(value: Any, *, max_len: int = 160) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())[:max_len]


def normalize_scene_state(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """任意のマッピングを正規化された SceneState 辞書へ変換する。"""
    base = default_scene_state()
    if not isinstance(raw, Mapping):
        return base
    stage = coerce_outfit_stage(raw.get("outfit_stage"))
    tags = _normalize_tag_list(raw.get("condition_tags"))
    # 全裸状態では服前提のタグを整理する
    if stage == "undressed":
        tags = _adapt_condition_tags_for_undressed(tags)
    updated_at = raw.get("updated_at")
    turn_count = raw.get("turn_count", 0)
    try:
        turn_count_int = max(0, int(turn_count or 0))
    except (TypeError, ValueError):
        turn_count_int = 0
    return {
        "outfit_stage": stage,
        "outfit_description": _clean_short_text(raw.get("outfit_description")),
        "condition_tags": tags,
        "location": _clean_short_text(raw.get("location")),
        "pose": _clean_short_text(raw.get("pose")),
        "expression": _clean_short_text(raw.get("expression")),
        "updated_at": str(updated_at) if updated_at else None,
        "turn_count": turn_count_int,
    }


def _adapt_condition_tags_for_undressed(tags: Sequence[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        key = tag.casefold()
        if key in _CLOTHES_CONDITION_TO_NUDE:
            mapped = _CLOTHES_CONDITION_TO_NUDE[key]
            if mapped and mapped.casefold() not in seen:
                seen.add(mapped.casefold())
                out.append(mapped)
            continue
        if key not in seen:
            seen.add(key)
            out.append(tag)
    return out


_SCENE_STATE_MARKER_RE = re.compile(r"\n?[［\[]SCENE_STATE[:：]([^\]］]*)[\]］][ \t]*", re.IGNORECASE)
_TAG_FIELDS = ("condition_tags", "add_condition_tags", "remove_condition_tags")
_STATE_FIELDS = ("outfit_stage", "outfit_description", "location", "pose", "expression", *_TAG_FIELDS)
_CODE_FENCE_LINE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")


def _find_fenced_code_ranges(text: str) -> list[tuple[int, int]]:
    """Markdown のフェンスコードブロック（``` / ~~~）の文字範囲を返す。"""
    ranges: list[tuple[int, int]] = []
    open_char = ""
    open_len = 0
    block_start = -1
    offset = 0
    for line in text.splitlines(keepends=True):
        m = _CODE_FENCE_LINE_RE.match(line)
        if m:
            fence = m.group(1)
            if not open_char:
                open_char = fence[0]
                open_len = len(fence)
                block_start = offset
            elif fence[0] == open_char and len(fence) >= open_len and line[m.end() :].strip() == "":
                ranges.append((block_start, offset + len(line)))
                open_char = ""
                open_len = 0
                block_start = -1
        offset += len(line)
    if open_char and block_start >= 0:
        ranges.append((block_start, len(text)))
    return ranges


def _inside_ranges(index: int, ranges: Sequence[tuple[int, int]]) -> tuple[int, int] | None:
    for start, end in ranges:
        if start <= index < end:
            return (start, end)
    return None


def _iter_scene_state_spans(text: str) -> list[tuple[int, int, str]]:
    """説明用のコードブロックを残し、本文の状態マーカーだけを取り出す。"""
    fences = _find_fenced_code_ranges(text)
    return [
        (match.start(), match.end(), match[1])
        for match in _SCENE_STATE_MARKER_RE.finditer(text)
        if not _inside_ranges(match.start(1), fences)
    ]


def extract_scene_state_marker(response: str) -> dict[str, Any] | None:
    """応答中の最後の読み取れる状態差分を返す。"""
    for _, _, body in reversed(_iter_scene_state_spans(response or "")):
        delta: dict[str, Any] = {}
        skipped = 0
        for key, value in read_records(body, _STATE_FIELDS, job="scene_state"):
            if key == "outfit_stage":
                stage = _match_outfit_stage(value)
                if stage is None:
                    skipped += 1
                    continue
                delta[key] = stage
            elif key in _TAG_FIELDS:
                if key == "condition_tags" and value.casefold() in {"なし", "none"}:
                    delta[key] = []
                    continue
                tags = _normalize_tag_list(re.split("[,，、]", value))
                if not tags:
                    skipped += 1
                    continue
                delta.setdefault(key, []).extend(tags)
            else:
                delta[key] = value
        log_dropped("scene_state", skipped)
        if delta:
            return delta
    return None


def strip_scene_state_markers(response: str) -> str:
    """表示・保存する応答テキストから [SCENE_STATE: ...] マーカーを除去する。"""
    src = response or ""
    spans = _iter_scene_state_spans(src)
    if not spans:
        return src.strip()
    parts: list[str] = []
    cursor = 0
    for start, end, _ in spans:
        parts.append(src[cursor:start])
        cursor = end
    parts.append(src[cursor:])
    return "".join(parts).strip()


def _has_negated_marker(text: str, markers: Sequence[str]) -> bool:
    """テキスト内で対象マーカーが否定文脈で現れているかを判定する。"""
    if not text:
        return False
    for clause in _CLAUSE_SPLIT_RE.split(text):
        clause_stripped = clause.strip()
        if not clause_stripped:
            continue
        for marker in markers:
            pat = _get_marker_pattern(marker)
            for match in pat.finditer(clause_stripped):
                before = clause_stripped[: match.start()]
                after = clause_stripped[match.end() :]
                if _EN_NEGATION_BEFORE_RE.search(before) or _JA_NEGATION_AFTER_RE.search(after):
                    return True
    return False


def extract_state_delta_from_text(
    *,
    user_text: str = "",
    assistant_text: str = "",
    scene_description: str = "",
) -> dict[str, Any]:
    """テキスト（主に応答本文・SCENE_DESCRIPTION）から決定的に状態変化を抽出する。

    - 衣装段階の遷移は応答本文・SCENE_DESCRIPTION のみを対象とし、ユーザー単独要求で誤遷移させない。
    - 状態タグ（破れ/濡れ等）は応答本文を主とし、応答側で否定されていない場合のみユーザー描写を補助参照する。
    - 否定表現（「濡れてない」「脱がない」「not wet」等）は除外する。
    """
    primary_text = "\n".join(
        part for part in (assistant_text, scene_description) if part and part.strip()
    )
    target_text = primary_text if primary_text.strip() else (user_text or "")
    lowered_target = target_text.casefold()
    lowered_user = (user_text or "").casefold()
    if not lowered_target.strip():
        return {}

    delta: dict[str, Any] = {}
    add_tags: list[str] = []
    remove_tags: list[str] = []

    # 1. 着直し・着替え完了の判定（最優先でリセット方向を確認）
    redressed = has_marker_match(lowered_target, _REDRESS_MARKERS, check_negation=True)
    if redressed:
        delta["outfit_stage"] = "clothed"
        remove_tags.extend(
            ["torn clothes", "disheveled clothes", "open clothes", "clothes pull", "wet clothes", "dirty clothes"]
        )
    else:
        # 2. 衣装の着脱段階の判定（明示的全裸 → 下着 → 半脱ぎ → はだけ → 汎用脱衣）
        if has_marker_match(lowered_target, _EXPLICIT_FULL_NUDE_MARKERS, check_negation=True):
            delta["outfit_stage"] = "undressed"
        elif has_marker_match(lowered_target, _UNDERWEAR_MARKERS, check_negation=True):
            delta["outfit_stage"] = "underwear"
        elif has_marker_match(lowered_target, _PARTIALLY_UNDRESSED_MARKERS, check_negation=True):
            delta["outfit_stage"] = "partially_undressed"
        elif has_marker_match(lowered_target, _DISHEVELED_MARKERS, check_negation=True):
            delta["outfit_stage"] = "disheveled"
            add_tags.append("disheveled clothes")
        elif outfit_state_is_undressed(lowered_target, check_negation=True):
            delta["outfit_stage"] = "undressed"

    # 3. 破れ・濡れ・汚れ・汗・赤面の追加（応答側で否定されていない場合のみ user_text も補助参照）
    for markers, tags in _CONDITION_ADD_RULES:
        if has_marker_match(lowered_target, markers, check_negation=True):
            add_tags.extend(tags)
        elif (
            lowered_user
            and not _has_negated_marker(lowered_target, markers)
            and has_marker_match(lowered_user, markers, check_negation=True)
        ):
            add_tags.extend(tags)

    # 4. 乾燥・清拭による解除（完了描写のみ）
    if has_marker_match(lowered_target, _DRY_MARKERS, check_negation=True):
        remove_tags.extend(["wet", "wet clothes"])
    if has_marker_match(lowered_target, _CLEAN_MARKERS, check_negation=True):
        remove_tags.extend(["dirty", "dirty clothes"])

    if add_tags:
        delta["add_condition_tags"] = _normalize_tag_list(add_tags)
    if remove_tags:
        delta["remove_condition_tags"] = _normalize_tag_list(remove_tags)
    return delta


def merge_scene_state(
    current: Mapping[str, Any] | None,
    delta: Mapping[str, Any] | None,
    *,
    bump_turn: bool = False,
) -> dict[str, Any]:
    """現在状態に差分（構造化マーカーまたは抽出デルタ）をマージして新状態を返す。"""
    state = normalize_scene_state(current)
    if not isinstance(delta, Mapping) or not delta:
        return state

    changed = False

    if "outfit_stage" in delta and delta["outfit_stage"] is not None:
        new_stage = coerce_outfit_stage(delta["outfit_stage"])
        if new_stage != state["outfit_stage"]:
            state["outfit_stage"] = new_stage
            changed = True

    for field in ("outfit_description", "location", "pose", "expression"):
        if field in delta and delta[field] is not None:
            new_val = _clean_short_text(delta[field])
            if new_val != state[field]:
                state[field] = new_val
                changed = True

    tags = list(state["condition_tags"])
    if "condition_tags" in delta and delta["condition_tags"] is not None:
        new_tags = _normalize_tag_list(delta["condition_tags"])
        if new_tags != tags:
            tags = new_tags
            changed = True

    add_raw = delta.get("add_condition_tags")
    if add_raw:
        existing_keys = {t.casefold() for t in tags}
        for tag in _normalize_tag_list(add_raw):
            if tag.casefold() not in existing_keys:
                tags.append(tag)
                existing_keys.add(tag.casefold())
                changed = True

    remove_raw = delta.get("remove_condition_tags")
    if remove_raw:
        remove_keys = {t.casefold() for t in _normalize_tag_list(remove_raw)}
        filtered = [t for t in tags if t.casefold() not in remove_keys]
        if filtered != tags:
            tags = filtered
            changed = True

    if state["outfit_stage"] == "undressed":
        adapted = _adapt_condition_tags_for_undressed(tags)
        if adapted != tags:
            tags = adapted
            changed = True

    state["condition_tags"] = tags[:20]

    if changed or bump_turn:
        state["updated_at"] = _now_iso()
        if bump_turn:
            state["turn_count"] = int(state.get("turn_count") or 0) + 1

    return state


def format_scene_state_for_system_prompt(state: Mapping[str, Any] | None) -> str:
    """システムプロンプトへ注入する現在状態セクションを構築する。"""
    norm = normalize_scene_state(state)
    stage_ja = OUTFIT_STAGE_LABELS_JA.get(norm["outfit_stage"], norm["outfit_stage"])
    lines = [
        "\n## 現在のキャラクター状態（シーン画像連続性）",
        f"- 衣装段階: {stage_ja} ({norm['outfit_stage']})",
    ]
    if norm["outfit_description"]:
        lines.append(f"- 現在の服装メモ: {norm['outfit_description']}")
    if norm["condition_tags"]:
        lines.append(f"- 継続中の状態タグ: {', '.join(norm['condition_tags'])}")
    else:
        lines.append("- 継続中の状態タグ: なし")
    if norm["location"]:
        lines.append(f"- 現在の場所: {norm['location']}")
    if norm["pose"]:
        lines.append(f"- 現在の姿勢: {norm['pose']}")
    if norm["expression"]:
        lines.append(f"- 現在の表情: {norm['expression']}")
    lines.append(
        "上記の継続中の状態（破れ・濡れ・はだけ・脱衣など）は、着替えや乾燥など明示的な回復が起きない限り"
        "会話描写および [SCENE_DESCRIPTION: ...] に必ず引き継いでください。"
    )
    lines.append(
        "変化した項目を応答末尾に1行ずつ書きます。衣装段階は " + " / ".join(OUTFIT_STAGES) + "。例\n"
        "[SCENE_STATE:\noutfit_stage: disheveled\ncondition_tags: torn clothes, wet\n"
        "location: rainy street\npose: standing\n]"
    )
    return "\n".join(lines)


def _split_tags(text: str) -> list[str]:
    return [part.strip() for part in str(text or "").split(",") if part and part.strip()]


def _is_hair_or_identity_exception(tag_lower: str) -> bool:
    normalized = tag_lower.replace("_", " ")
    return _HAIR_ACCESSORY_EXCEPTION_RE.search(normalized) is not None


def _is_clothing_tag(tag: str, *, include_underwear: bool = True) -> bool:
    lowered = tag.strip().casefold().replace("_", " ")
    if not lowered or _is_hair_or_identity_exception(lowered):
        return False
    if _OUTER_CLOTHING_RE.search(lowered) is not None:
        return True
    if include_underwear and _UNDERWEAR_RE.search(lowered) is not None:
        return True
    return False


def resolve_appearance_and_state_tags(
    appearance_tags: str,
    scene_tags: str,
    scene_state: Mapping[str, Any] | None,
) -> tuple[str, str, list[str]]:
    """現在状態を優先し、appearance_tags / scene_tags の競合を解消する。

    Returns:
        (resolved_appearance_tags, resolved_scene_and_state_tags, extra_negative_tags)
    """
    norm = normalize_scene_state(scene_state)
    stage = norm["outfit_stage"]
    app_list = _split_tags(appearance_tags)
    scene_list = _split_tags(scene_tags)
    extra_negative: list[str] = []

    if stage == "undressed":
        # 全裸時は固定衣装タグと下着タグを両方外し、キャラ固有外見（髪・目等）だけを残す
        app_list = [t for t in app_list if not _is_clothing_tag(t, include_underwear=True)]
        scene_list = [t for t in scene_list if not _is_clothing_tag(t, include_underwear=True)]
        extra_negative.extend(_UNDRESSED_NEGATIVE_TAGS)
    elif stage == "underwear":
        # 下着姿では外衣タグを外し、下着タグは維持する
        app_list = [t for t in app_list if not _is_clothing_tag(t, include_underwear=False)]
        scene_list = [t for t in scene_list if not _is_clothing_tag(t, include_underwear=False)]
    elif norm["outfit_description"]:
        # 明示的な別衣装への着替えが指定されている場合、競合する固定外衣タグを外す
        app_list = [t for t in app_list if not _is_clothing_tag(t, include_underwear=False)]

    # 状態由来の優先タグを構築
    priority_tags: list[str] = []
    if stage == "undressed":
        priority_tags.extend(["nude", "completely nude"])
    elif stage == "underwear":
        priority_tags.append("underwear")
    elif stage == "partially_undressed":
        priority_tags.extend(["partially undressed", "undressing"])
    elif stage == "disheveled":
        priority_tags.extend(["disheveled clothes", "open clothes"])

    if norm["outfit_description"] and stage != "undressed":
        priority_tags.append(norm["outfit_description"])

    priority_tags.extend(norm["condition_tags"])

    if norm["location"]:
        priority_tags.append(norm["location"])
    if norm["pose"]:
        priority_tags.append(norm["pose"])
    if norm["expression"]:
        priority_tags.append(norm["expression"])

    # 重複排除しつつ、状態タグを scene_tags より先頭に配置して優先度を高める
    merged_scene: list[str] = []
    seen = {t.casefold() for t in app_list}
    for tag in [*priority_tags, *scene_list]:
        cleaned = tag.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        merged_scene.append(cleaned)

    return ", ".join(app_list), ", ".join(merged_scene), extra_negative


# ─── DB 永続化ヘルパー (ConversationSession.context["scene_state"]) ───

_SESSION_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def _get_session_lock(session_id: str) -> asyncio.Lock:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (loop_id, str(session_id))
    lock = _SESSION_LOCKS.get(key)
    if lock is None:
        if len(_SESSION_LOCKS) > 512:
            for existing_key in list(_SESSION_LOCKS.keys()):
                if not _SESSION_LOCKS[existing_key].locked():
                    _SESSION_LOCKS.pop(existing_key, None)
        lock = asyncio.Lock()
        _SESSION_LOCKS[key] = lock
    return lock


async def _mutate_session_context_atomic(
    session_id: str,
    mutator: Callable[[dict[str, Any]], tuple[bool, Any]],
) -> Any:
    """単一トランザクション＋セッション単位ロックで ConversationSession.context を原子更新する。"""
    from ..memory.conversation_repository import ConversationRepository
    from ..memory.models import ConversationSession

    try:
        session_uuid = uuid.UUID(str(session_id))
    except (TypeError, ValueError) as exc:
        raise KeyError(f"Session not found: {session_id}") from exc

    repo = ConversationRepository()
    lock = _get_session_lock(str(session_id))
    async with lock:
        async with await repo._get_session() as db:
            stmt = select(ConversationSession).where(ConversationSession.id == session_uuid)
            bind = getattr(db, "bind", None)
            dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
            if dialect_name and dialect_name != "sqlite":
                stmt = stmt.with_for_update()
            result = await db.execute(stmt)
            session = result.scalar_one_or_none()
            if session is None:
                raise KeyError(f"Session not found: {session_id}")
            ctx = copy.deepcopy(session.context) if isinstance(session.context, dict) else {}
            should_save, return_value = mutator(ctx)
            if should_save:
                session.context = ctx
                await db.commit()
            return return_value


async def load_session_scene_state(session_id: str | None) -> dict[str, Any]:
    """指定セッションの現在状態を DB から読み込む。存在しなければ初期状態を返す。"""
    if not session_id:
        return default_scene_state()
    try:
        from ..memory.conversation_repository import ConversationRepository

        repo = ConversationRepository()
        session = await repo.get_session_by_id(str(session_id))
        if session is None:
            return default_scene_state()
        ctx = session.context if isinstance(session.context, Mapping) else {}
        return normalize_scene_state(ctx.get("scene_state"))
    except Exception:
        logger.warning("[SceneState] セッション状態の読み込みに失敗(session=%s)", session_id, exc_info=True)
        return default_scene_state()


async def save_session_scene_state(
    session_id: str,
    state: Mapping[str, Any],
) -> dict[str, Any]:
    """指定セッションの scene_state を ConversationSession.context["scene_state"] へ保存する。"""
    normalized = normalize_scene_state(state)
    if not normalized.get("updated_at"):
        normalized["updated_at"] = _now_iso()

    def _mutate(ctx: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        ctx["scene_state"] = normalized
        return True, normalized

    return await _mutate_session_context_atomic(str(session_id), _mutate)


async def reset_session_scene_state(session_id: str) -> dict[str, Any]:
    """指定セッションの scene_state を初期状態へリセットする。"""
    fresh = default_scene_state()

    def _mutate(ctx: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        ctx.pop("scene_state", None)
        return True, fresh

    return await _mutate_session_context_atomic(str(session_id), _mutate)


async def update_session_scene_state_from_turn(
    session_id: str | None,
    *,
    user_text: str = "",
    assistant_text: str = "",
    scene_description: str = "",
) -> dict[str, Any]:
    """1ターン分の入出力から状態変化を抽出し、変化があれば永続化して最新状態を返す。"""
    marker_delta = extract_scene_state_marker(assistant_text)
    clean_assistant = strip_scene_state_markers(assistant_text)
    text_delta = extract_state_delta_from_text(
        user_text=user_text,
        assistant_text=clean_assistant,
        scene_description=scene_description,
    )

    def _apply_turn(current_raw: Mapping[str, Any] | None) -> tuple[bool, dict[str, Any]]:
        current = normalize_scene_state(current_raw)
        # ルール抽出を土台に、LLM の構造化マーカーを優先上書きする
        merged = merge_scene_state(current, text_delta, bump_turn=False)
        if marker_delta:
            merged = merge_scene_state(merged, marker_delta, bump_turn=False)

        changed = (
            merged["outfit_stage"] != current["outfit_stage"]
            or merged["outfit_description"] != current["outfit_description"]
            or merged["condition_tags"] != current["condition_tags"]
            or merged["location"] != current["location"]
            or merged["pose"] != current["pose"]
            or merged["expression"] != current["expression"]
        )
        if changed:
            merged["updated_at"] = _now_iso()
            merged["turn_count"] = int(current.get("turn_count") or 0) + 1
            return True, merged
        return False, current

    if not session_id:
        _, result = _apply_turn(None)
        return result

    try:
        def _mutate(ctx: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
            changed, next_state = _apply_turn(ctx.get("scene_state"))
            if changed:
                ctx["scene_state"] = next_state
            return changed, next_state

        return await _mutate_session_context_atomic(str(session_id), _mutate)
    except Exception:
        logger.warning(
            "[SceneState] セッション状態の保存に失敗(session=%s)",
            session_id,
            exc_info=True,
        )
        current = await load_session_scene_state(session_id)
        _, fallback = _apply_turn(current)
        return fallback
