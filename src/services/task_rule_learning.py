"""Task-creation rules learned from user corrections.

A learned rule is an ordinary ``ContextMemory`` row whose
``source_type`` is ``task_rule`` and whose ``structured_data["task_rule"]``
holds the machine-readable form.  The same row is

* injected into the model context by the existing Memory retrieval (it is an
  always-on ``instruction`` while active), and
* applied deterministically by the agent ``create_task`` tool through
  :func:`apply_learned_task_rules`.

There is no second rule store.  Corrections captured by
``LearningCaptureRouter`` are observed here; a rule stays ``candidate`` until
the same correction is seen in at least two Chat sessions (or the user states
an explicit standing rule), then becomes ``active``.  Later corrections replace
the active row through the canonical ``upsert_memory`` supersede chain, so only
one version of a rule is ever active.  The consumed raw capture memories are
superseded by the rule row so the model is not shown stale wording next to it.

Parsing is deterministic and never calls an LLM.

A rule is about something: the *target* the correction pointed at ("読書会", "散髪", "外出の予定").  The
target is taken from the correction text deterministically and saved with the rule; a later Task gets the
rule only when its title / request is about that target.  A correction that names no target is never made
a rule for every Task.

A rule that cannot be honoured when a Task is made (Project gone, tag missing from the Space,
Agent confined to another Project) is reported in the tool result and never blocks the Task.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import or_, select

from .task_rule_intent import (
    TaskCallClaims,
    chat_may_target_named_project,
    load_user_request,
    names_other_space,
    text_mentions,
    verified_user_fields,
)

logger = logging.getLogger(__name__)

TASK_RULE_SOURCE = "task_rule"
TASK_RULE_SCHEMA = 1
PROMOTION_MIN_SESSIONS = 2
REFERENT_WINDOW_HOURS = 12
HONOUR_DIAGNOSTIC_REASONS = frozenset(
    {
        "target_project_missing",
        "target_project_space_changed",
        "agent_project_scope",
        "user_named_other_space",
        "tag_project_has_no_space",
        "tag_not_found_in_space",
        "tag_ambiguous_in_space",
    }
)
KIND_ANY = "any"  # every Task: only for an explicit "all Tasks" statement or inside one Project
KIND_OUTING = "outing"  # the outing family (散髪, 外出, 通院 ...), matched by _OUTING_TASK_RE
KIND_SUBJECT = "subject"  # Tasks about the subjects saved in ``applies_to.subjects``
KIND_UNSPECIFIED = "unspecified"  # the correction named no target: not a rule
MAX_SUBJECTS = 3
_LEARNING_CAPTURE_SOURCES = ("learning_capture", "learning_capture_auto")
_RULE_FIELDS = ("project", "end_at", "tags")

# Statement-level signals ----------------------------------------------------

_TASK_SIGNAL_RE = re.compile(r"task|タスク|予定|todo|作成|作っ|作り|作る|作ら|入れ|登録|所属", re.I)
_RULE_HINT_RE = re.compile(
    r"タグ|\btags?\b|時間後|分後|時間半後|hours?\s+after|minutes?\s+after|所属|"
    r"期限|締め?切り?|\bdue\b|終了|開始|project|プロジェクト|space|スペース",
    re.I,
)
_OUTING_STATEMENT_RE = re.compile(
    r"外出|お出かけ|出かけ|出掛け|散髪|床屋|美容院|美容室|通院|来店|\bouting\b|going\s+out",
    re.I,
)
_OUTING_TASK_RE = re.compile(
    r"外出|お出かけ|出かけ|出掛け|散髪|床屋|理容|美容院|美容室|ヘアカット|通院|病院|"
    r"クリニック|歯医者|歯科|眼科|皮膚科|耳鼻科|来店|買い物|旅行|帰省|外食|ランチ|"
    r"ディナー|飲み会|映画館|観光|役所|郵便局|\bouting\b|\btrip\b|\btravel\b|"
    r"haircut|dentist|clinic",
    re.I,
)
# A correction / relocation / standing-instruction cue.  A Task placement statement only
# becomes a rule with one of these (a plain "散髪をHomeに作って" is just a request).
_RULE_CUE_RE = re.compile(
    r"訂正|間違|違(?:う(?![ァ-ヶー一-龥A-Za-z0-9])|い(?:ます|ました|ません)|った|って)|ちがう|ちがい|ちがっ|"
    r"そうじゃ|そうでは|(?<!ん)じゃな(?:く|い)|ではなく|でなく|正しくは|本当は|"
    r"やっぱり|やはり|やっぱ|改めて|今度から|"
    r"移して|移動して|移す|入れ直|作り直|付け直|つけ直|やり直|直して|付け替|入れ替|変更し|変更す|変えて|変える|"
    r"次(?:回)?から|次回以降|今後|これから|以後|いつも|毎回|常に|普段|基本(?:的)?(?:に|は)|デフォルト|"
    r"\bcorrection\b|\binstead\b|\bwrong\b|\bfrom\s+now\s+on\b|\balways\b|\bevery\s+time\b|\bgoing\s+forward\b",
    re.I,
)
# The subject a correction is about: "読書会はQA読書会に入れて" / "読書会のタスクは" / "読書会のDueは" /
# "請求書を送るタスクは".  Nouns are kanji / katakana / Latin runs, so the particle after them ends the match.
_SUBJECT_NOUN = r"[ァ-ヶー一-龥A-Za-z0-9][ァ-ヶー一-龥A-Za-z0-9_\-]{1,19}"
_SUBJECT_TASKWORD = r"(?:の?(?:予定|タスク|task|todo|もの|分|件))+"
_SUBJECT_FOLLOW = (
    r"(?=[^。\n]{0,60}?(?:に入れ|に作|に所属|に移|に登録|に置|に付け|プロジェクト|project|タグ|tag|"
    r"\bdue\b|期限|終了|開始|時間後|分後))"
)
_SUBJECT_PATTERNS = (
    re.compile(rf"(?P<s>{_SUBJECT_NOUN}){_SUBJECT_TASKWORD}(?:には|では|は|も|を|について)" + _SUBJECT_FOLLOW, re.I),
    re.compile(
        rf"(?P<s>{_SUBJECT_NOUN})の(?:due|期限|締め?切り?|終了|開始|タグ|tag|project|プロジェクト|所属)", re.I
    ),
    re.compile(rf"(?P<s>{_SUBJECT_NOUN})(?:は|も)" + _SUBJECT_FOLLOW, re.I),
    re.compile(
        rf"(?P<s>{_SUBJECT_NOUN})を(?:[ぁ-ん一-龥ァ-ヶー]{{0,8}}?(?:タスク|予定|task)|[^。\n]{{0,8}}?(?:入れ|作|登録|追加))",
        re.I,
    ),
)
_SUBJECT_STOPWORDS = {
    "task", "tasks", "todo", "タスク", "予定", "この", "その", "あの", "これ", "それ", "あれ", "全て", "すべて",
    "全部", "全体", "今後", "今回", "次回", "次", "いつも", "毎回", "常に", "due", "期限", "締切", "締め切り",
    "終了", "開始", "時間", "タグ", "tag", "project", "プロジェクト", "space", "スペース", "案件", "同じ", "別",
    "既存", "新規", "新しい", "自分", "私", "わたし", "俺", "僕", "こちら", "そちら", "inbox", "もの", "こと",
}
_SUBJECT_TIME_RE = re.compile(
    r"^(?:\d|来週|今週|先週|週末|平日|明日|明後日|昨日|今日|毎週|毎日|毎月|今月|来月|午前|午後|今朝|今夜|朝|昼|夜|"
    r"月曜|火曜|水曜|木曜|金曜|土曜|日曜)"
)
_SUBJECT_TASKWORD_TAIL_RE = re.compile(r"(?:の?(?:予定|タスク|task|todo))+$", re.I)
_SUBJECT_STRUCTURE_RE = re.compile(r"(?:space|スペース|プロジェクト|project|案件|タグ|tag)$", re.I)
# "Taskは必ず", "全てのTask": the user states a rule for every Task.
_UNIVERSAL_RE = re.compile(
    r"全ての|すべての|全部の|あらゆる|どの(?:task|タスク|予定)|(?:task|タスク|予定)は(?:必ず|全て|すべて|全部|常に)|"
    r"(?:task|タスク)は[^。\n]{0,10}必ず|(?:全て|すべて|全部)の(?:task|タスク)|every\s+task|all\s+tasks",
    re.I,
)
# Words that point back at the Task the assistant just made ("これ", "さっきの", "この予定").
_DEICTIC_RE = re.compile(r"これ|それ|この(?:予定|task|タスク)|その(?:予定|task|タスク)|さっき|先ほど|今の|上の|今作った", re.I)
_THIS_PROJECT_RE = re.compile(r"この\s*(?:project|プロジェクト|案件|pj)", re.I)
_PLACEMENT_VERB_RE = re.compile(
    r"作|所属|入れ|登録|追加|置|まとめ|移|使|create|put|file|assign|move", re.I
)
# A placement verb inside a prohibition ("タスクの作成や更新はしないでください") places nothing.
_PROHIBITION_RE = re.compile(
    r"ない|なかっ|禁止|けない|ならない|やめ|避け|控え|ずに|せず|don't|do\s+not|never|avoid|without", re.I
)
_CLAUSE_END_RE = re.compile(r"[。.!?！？\n、,;；]")
_NEGATION_RE = re.compile(r"\s*(?:ではなく|じゃなく|でなく|ではない|じゃない|でない|以外|instead)", re.I)
_PROJECT_SUFFIX_RE = re.compile(r"\s*(?:project|プロジェクト|案件|pj)", re.I)
_SPACE_SUFFIX_RE = re.compile(r"\s*(?:space|スペース)", re.I)

# Due (= Task.end_at) relative to start ---------------------------------------

_NUMBER = r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十])"
_UNIT = r"(?:時間半|時間|分|hours?|hrs?|h|minutes?|mins?)(?![a-z])"
_OFFSET_RE = re.compile(
    rf"(?P<hn>{_NUMBER})\s*時間\s*(?P<mn>{_NUMBER})\s*分|(?P<n>{_NUMBER})\s*(?P<u>{_UNIT})",
    re.I,
)
_AFTER_RE = re.compile(r"\s*(?:後|あと|経過後|経過|after|later)", re.I)
_BEFORE_RE = re.compile(r"\s*(?:前|まえ|before)", re.I)
_NEGATED_VALUE_RE = re.compile(r"\s*(?:ではなく|じゃなく)")
_START_ANCHOR_RE = re.compile(r"(?:開始|スタート|着手|start)(?:日時|時刻|時間|時点)?", re.I)
_START_JOINER_RE = re.compile(r"(?:\s|の|から|より|時点の|時点から|\+|=)*")
_END_ANCHOR_RE = re.compile(
    r"(?:due|期限|締め?切り?|終了(?:日時|時刻|時間)?|終わり|end(?:\s*time)?)", re.I
)
_END_VALUE_JOINER_RE = re.compile(r"\s*(?:を|が|は)\s*")
_KANJI_NUMBERS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_MAX_END_OFFSET_MINUTES = 7 * 24 * 60
_END_ANCHOR_WINDOW = 40

# Tags ----------------------------------------------------------------------

_Q_OPEN = "「『\"“"
_Q_CLOSE = "」』\"”"
_TAG_WORD = r"(?:タグ|(?<![A-Za-z0-9_])tags?(?![A-Za-z0-9_]))"
_TAG_NAME_STOPWORDS = {
    "既存", "新規", "新しい", "別", "同じ", "この", "その", "task", "タスク", "the", "a",
    "same", "existing", "new", "外出", "予定",
    # Verb stems that follow the word "タグ" ("タグ付けして", "タグを外して"), never names.
    "付", "付け", "付与", "外", "外し", "削除", "追加", "設定", "指定", "変更", "変",
    "選", "使", "全", "全て", "全部", "何", "無", "無し", "なし",
}


def _tag_name_pattern(group: str, *, quoted_only: bool = False) -> str:
    quoted = rf"[{_Q_OPEN}](?P<{group}q>[^{_Q_CLOSE}]{{1,40}})[{_Q_CLOSE}]"
    if quoted_only:
        return rf"(?:{quoted})"
    return (
        rf"(?:{quoted}"
        rf"|(?P<{group}b>[A-Za-z0-9][A-Za-z0-9_\-]{{0,39}}|[ァ-ヶー一-龥]{{1,20}}))"
    )


_NOT_PREV_WORD = r"(?<![A-Za-z0-9_\-])"
_TAG_REPLACE_RE = re.compile(
    _tag_name_pattern("neg")
    + r"\s*(?:"
    + _TAG_WORD
    + r")?\s*(?:ではなく|じゃなく)て?\s*"
    + _tag_name_pattern("pos")
    + r"\s*"
    + _TAG_WORD,
    re.I,
)
_TAG_REPLACE_FIRST_RE = re.compile(
    _TAG_WORD
    + r"\s*(?:には|では|は|を|が|に)?\s*"
    + _tag_name_pattern("neg")
    + r"\s*(?:ではなく|じゃなく)て?\s*"
    + _tag_name_pattern("pos"),
    re.I,
)
# "travelタグ" / "travelというタグ" / 「旅行」のタグ
_TAG_AFTER_RE = re.compile(
    _NOT_PREV_WORD + _tag_name_pattern("name") + r"\s*(?:という|と言う|の)?\s*" + _TAG_WORD,
    re.I,
)
# "タグはtravel" / "タグ: travel" / "タグ「旅行」".  A bare name needs a connector so that
# "タグ付けして" never reads 付 as a tag name.
_TAG_BEFORE_RE = re.compile(
    _TAG_WORD
    + r"\s*(?:(?P<conn>には|では|は|を|が|に|も|:|=)\s*"
    + _tag_name_pattern("name")
    + r"|"
    + _tag_name_pattern("name2", quoted_only=True)
    + r")",
    re.I,
)
_TAG_HASH_RE = re.compile(
    r"(?<![A-Za-z0-9_&#])#(?P<name>[A-Za-z0-9][A-Za-z0-9_\-]{0,39}|[ァ-ヶー一-龥]{1,20})"
)
_TAG_REMOVE_TAIL_RE = re.compile(
    r"^\s*(?:を|は|も|だけは)?\s*(?:外し|外す|外せ|外さ|はずし|はずす|削除|消し|消す|取り除|取り外|"
    r"付けな|つけな|付けず|付けた?くな|不要|いらな|要らな|やめ|使わな)"
)
_TAG_ADD_RE = re.compile(r"^\s*(?:タグ|tag)?\s*(?:も|を追加|も追加|も付け|もつけ)", re.I)


def _nfkc(text: Any) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def extract_subjects(text: Any, *, exclude: Iterable[str] = ()) -> list[str]:
    """The subjects (読書会, 請求書 ...) a correction is about, in order of appearance.

    Names of Projects, Spaces and tags are not subjects (they are where the Task goes); neither are
    structure words (タスク, Due, この ...) or times (来週, 13時).
    """
    normalized = _nfkc(text)
    skip = {_fold(item) for item in exclude if _fold(item)}
    found: list[tuple[int, str]] = []
    for pattern in _SUBJECT_PATTERNS:
        for match in pattern.finditer(normalized):
            name = _SUBJECT_TASKWORD_TAIL_RE.sub("", match.group("s")).strip()
            key = name.casefold()
            if (
                len(name) < 2
                or key in _SUBJECT_STOPWORDS
                or key in skip
                or _SUBJECT_TIME_RE.match(name)
                or _SUBJECT_STRUCTURE_RE.search(name)
                or name.isdigit()
            ):
                continue
            found.append((match.start("s"), name))
    subjects: list[str] = []
    for _, name in sorted(found):
        if name.casefold() not in {item.casefold() for item in subjects}:
            subjects.append(name)
    return subjects[:MAX_SUBJECTS]


def has_rule_cue(text: Any) -> bool:
    """True when ``text`` reads as a correction, a relocation or a standing instruction."""
    return _RULE_CUE_RE.search(_nfkc(text)) is not None


def _fold(text: Any) -> str:
    return _nfkc(text).strip().casefold()


def _uuid(value: Any) -> Optional[uuid.UUID]:
    if value in (None, ""):
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _number(raw: str) -> float:
    if raw in _KANJI_NUMBERS:
        return float(_KANJI_NUMBERS[raw])
    return float(raw)


def _minutes(raw_number: str, unit: str) -> int:
    value = _number(raw_number)
    unit = unit.casefold()
    if unit == "時間半":
        return int(round(value * 60 + 30))
    if unit in {"時間", "hour", "hours", "hr", "hrs", "h"}:
        return int(round(value * 60))
    return int(round(value))


@dataclass
class _OffsetValue:
    minutes: int
    end: int
    has_after: bool
    negated: bool


def _offset_at(text: str, pos: int) -> Optional[_OffsetValue]:
    """Parse an offset expression starting exactly at ``pos`` (``None`` for "1時間前")."""
    match = _OFFSET_RE.match(text, pos)
    if match is None:
        return None
    if match.group("hn"):
        minutes = int(round(_number(match.group("hn")) * 60 + _number(match.group("mn"))))
    else:
        minutes = _minutes(match.group("n"), match.group("u"))
    end = match.end()
    after = _AFTER_RE.match(text, end)
    if after is not None:
        end = after.end()
    if _BEFORE_RE.match(text, end):
        return None
    return _OffsetValue(
        minutes=minutes,
        end=end,
        has_after=after is not None,
        negated=_NEGATED_VALUE_RE.match(text, end) is not None,
    )


def _sentence_end(text: str, start: int) -> int:
    ends = [i for i in (text.find(mark, start) for mark in ("。", "\n", "!", "?")) if i >= 0]
    return min(ends) if ends else len(text)


def parse_end_offset_minutes(text: str) -> Optional[int]:
    """Return the Due offset from start stated in ``text`` (last one wins).

    Accepted shapes: "開始の1時間後", "開始から1時間", "開始+1h" (an offset from
    the start), "Dueは1時間後" / "期限は開始の1時間後" (a Due word then an
    "after" value) and "1時間後を期限に" (the value first).  Values negated with
    "ではなく", "N時間前" and "開始は1時間後" (the start itself) never count.
    """
    normalized = _nfkc(text)
    found: list[tuple[int, int]] = []

    def keep(position: int, value: Optional[_OffsetValue]) -> None:
        if value is not None and not value.negated and 0 < value.minutes <= _MAX_END_OFFSET_MINUTES:
            found.append((position, value.minutes))

    for anchor in _START_ANCHOR_RE.finditer(normalized):
        joiner = _START_JOINER_RE.match(normalized, anchor.end())
        keep(anchor.start(), _offset_at(normalized, joiner.end()))
    for anchor in _END_ANCHOR_RE.finditer(normalized):
        stop = min(_sentence_end(normalized, anchor.end()), anchor.end() + _END_ANCHOR_WINDOW)
        for value in _OFFSET_RE.finditer(normalized, anchor.end(), stop):
            parsed = _offset_at(normalized, value.start())
            if parsed is not None and parsed.has_after:
                keep(value.start(), parsed)
    for value in _OFFSET_RE.finditer(normalized):
        parsed = _offset_at(normalized, value.start())
        if parsed is None or not parsed.has_after:
            continue
        joiner = _END_VALUE_JOINER_RE.match(normalized, parsed.end)
        if joiner is not None and _END_ANCHOR_RE.match(normalized, joiner.end()):
            keep(value.start(), parsed)
    return max(found)[1] if found else None


def _tag_from_match(match: re.Match, group: str) -> Optional[str]:
    names = match.groupdict()
    name = names.get(f"{group}q") or names.get(f"{group}b")
    name = _nfkc(name).strip()
    if not name or name.casefold() in _TAG_NAME_STOPWORDS:
        return None
    return name


def parse_tag_operations(text: str) -> dict[str, list[str]]:
    """Return ``{"set": [...], "add": [...], "remove": [...]}`` tag names."""
    normalized = _nfkc(text)
    removed: list[str] = []
    positive: list[tuple[int, str, bool]] = []
    consumed: list[tuple[int, int]] = []

    def inside_consumed(span: tuple[int, int]) -> bool:
        return any(start <= span[0] and span[1] <= end for start, end in consumed)

    for pattern in (_TAG_REPLACE_RE, _TAG_REPLACE_FIRST_RE):
        for match in pattern.finditer(normalized):
            if inside_consumed(match.span()):
                continue
            neg, pos = _tag_from_match(match, "neg"), _tag_from_match(match, "pos")
            if neg:
                removed.append(neg)
            if pos:
                positive.append((match.start(), pos, False))
            consumed.append(match.span())
    for pattern in (_TAG_AFTER_RE, _TAG_BEFORE_RE):
        for match in pattern.finditer(normalized):
            if inside_consumed(match.span()):
                continue
            name = _tag_from_match(match, "name") or _tag_from_match(match, "name2")
            if not name:
                continue
            tail = normalized[match.end(): match.end() + 12]
            if _NEGATION_RE.match(tail) or _TAG_REMOVE_TAIL_RE.match(tail):
                removed.append(name)
                continue
            additive = bool(_TAG_ADD_RE.match(tail)) or match.groupdict().get("conn") == "も"
            positive.append((match.start(), name, additive))
    for match in _TAG_HASH_RE.finditer(normalized):
        name = _nfkc(match.group("name")).strip()
        if name and name.casefold() not in _TAG_NAME_STOPWORDS and not inside_consumed(match.span()):
            positive.append((match.start(), name, False))
    result: dict[str, list[str]] = {"set": [], "add": [], "remove": []}
    seen: set[str] = set()
    for _, name, additive in sorted(positive):
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        result["add" if additive else "set"].append(name)
    result["remove"] = [
        name for name in dict.fromkeys(removed) if name.casefold() not in seen
    ]
    return result


@dataclass
class ProjectRef:
    id: str
    name: str
    space_id: Optional[str] = None
    space_name: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "space_id": self.space_id,
            "space_name": self.space_name,
        }


def _name_occurrences(text: str, name: str) -> Iterable[re.Match]:
    folded_name = _fold(name)
    if len(folded_name) < 2:
        return []
    ascii_name = folded_name.isascii()
    pattern = re.escape(folded_name)
    if ascii_name:
        pattern = rf"(?<![a-z0-9_]){pattern}(?![a-z0-9_])"
    return re.finditer(pattern, text)


def _placement_follows(rest: str) -> bool:
    """Does ``rest`` hold a placement verb (作る / 入れる / 所属 ...) that is not itself prohibited?"""
    for match in _PLACEMENT_VERB_RE.finditer(rest):
        clause = _CLAUSE_END_RE.split(rest[match.end():], 1)[0]
        if not _PROHIBITION_RE.search(clause[:30]):
            return True
    return False


def parse_target_project(
    text: str,
    projects: list[ProjectRef],
    context_project: Optional[ProjectRef],
    *,
    loose: bool = False,
) -> tuple[Optional[ProjectRef], Optional[str]]:
    """Return the project the statement assigns Tasks to and a reason when not.

    ``loose`` is for an elliptical correction about the Task just made ("そうじゃなくて
    Home に", "Homeだよ"): a named, not-negated Project counts without a
    placement verb after it.
    """
    folded = _fold(text)
    named: dict[str, tuple[int, ProjectRef]] = {}
    for project in projects:
        for match in _name_occurrences(folded, project.name):
            tail = folded[match.end(): match.end() + 40]
            suffix = _PROJECT_SUFFIX_RE.match(tail)
            rest = tail[suffix.end():] if suffix else tail
            if _NEGATION_RE.match(rest):
                continue
            if not loose and not _placement_follows(rest[:30]):
                continue
            score = len(_fold(project.name)) + (100 if suffix else 0)
            previous = named.get(project.id)
            if previous is None or previous[0] < score:
                named[project.id] = (score, project)
    if named:
        best = max(score for score, _ in named.values())
        winners = [project for score, project in named.values() if score == best]
        if len(winners) != 1:
            return None, "ambiguous_project"
        target = winners[0]
        # A named Space must agree with the Project's Space.
        for space_name in {p.space_name for p in projects if p.space_name}:
            for match in _name_occurrences(folded, space_name):
                if _SPACE_SUFFIX_RE.match(folded[match.end(): match.end() + 12]):
                    if _fold(space_name) != _fold(target.space_name or ""):
                        if not any(
                            _fold(p.space_name or "") == _fold(target.space_name or "")
                            for p in projects
                            if _fold(p.space_name or "") == _fold(space_name)
                        ):
                            return None, "space_mismatch"
        return target, None
    for match in _THIS_PROJECT_RE.finditer(folded):
        tail = folded[match.end(): match.end() + 40]
        if _NEGATION_RE.match(tail):
            continue
        if _placement_follows(tail):
            if context_project is None:
                return None, "context_project_missing"
            return context_project, None
    return None, None


@dataclass
class RecentTask:
    """The Task the assistant most recently made in this Chat (what a correction points at)."""

    id: str
    title: str
    description: str
    project_id: Optional[str]

    @property
    def kind(self) -> str:
        return KIND_OUTING if _OUTING_TASK_RE.search(_nfkc(f"{self.title}\n{self.description}")) else KIND_ANY


@dataclass
class ParsedStatement:
    kind: str
    project_scope: bool
    project: Optional[ProjectRef]
    project_reason: Optional[str]
    end_offset_minutes: Optional[int]
    tags: dict[str, list[str]] = field(default_factory=dict)
    from_referent: bool = False
    subjects: list[str] = field(default_factory=list)
    universal: bool = False

    @property
    def has_actions(self) -> bool:
        return bool(
            self.project
            or self.end_offset_minutes
            or self.tags.get("set")
            or self.tags.get("add")
            or self.tags.get("remove")
        )


def parse_task_rule_statement(
    text: str,
    *,
    projects: list[ProjectRef],
    context_project: Optional[ProjectRef],
    referent: Optional[RecentTask] = None,
) -> Optional[ParsedStatement]:
    """Deterministically parse a correction into Task-creation rule actions.

    A statement that names Tasks is a rule when it carries a rule hint (Project / tag /
    Due words) or a correction cue.  An elliptical correction ("そうじゃなくて Home に",
    "Home に移して") names no Task at all; it needs a cue and the ``referent`` Task the
    assistant just made in the same Chat, whose kind the rule then takes.
    """
    normalized = _nfkc(text)
    task_words = bool(_TASK_SIGNAL_RE.search(normalized))
    hinted = bool(_RULE_HINT_RE.search(normalized))
    cue = has_rule_cue(normalized)
    tags = parse_tag_operations(normalized)
    names = [item for p in projects for item in (p.name, p.space_name or "")]
    names += tags["set"] + tags["add"] + tags["remove"]
    subjects = extract_subjects(normalized, exclude=names)
    # "請求書を…", "読書会のDueは…": a named subject is what makes it a statement about Tasks.
    if not ((task_words or subjects) and (hinted or cue)) and not (referent is not None and cue):
        return None
    elliptical = referent is not None and cue and not subjects and not (task_words and hinted)
    project, reason = parse_target_project(normalized, projects, context_project, loose=elliptical)
    project_scope = bool(_THIS_PROJECT_RE.search(_fold(normalized)))
    universal = False
    if _OUTING_STATEMENT_RE.search(normalized):
        kind, subjects = KIND_OUTING, []
    elif (
        referent is not None
        and not subjects
        and (elliptical or _DEICTIC_RE.search(normalized))
        and referent.kind == KIND_OUTING
    ):
        kind = KIND_OUTING
    else:
        if subjects:
            kind = KIND_SUBJECT
        elif _UNIVERSAL_RE.search(normalized) or project_scope:
            kind, universal = KIND_ANY, True
        else:
            kind = KIND_UNSPECIFIED  # nothing says what the correction is about: never "every Task"
    parsed = ParsedStatement(
        kind=kind,
        project_scope=project_scope,
        project=project,
        project_reason=reason,
        end_offset_minutes=parse_end_offset_minutes(normalized),
        tags=tags,
        from_referent=elliptical,
        subjects=subjects,
        universal=universal,
    )
    return parsed if parsed.has_actions else None


# Pure rule algebra -----------------------------------------------------------


def _tag_key(item: Any) -> str:
    return _fold(item.get("name") if isinstance(item, dict) else item)


def _tag_list(values: Iterable[Any]) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for value in values or []:
        item = dict(value) if isinstance(value, dict) else {"name": str(value), "id": None}
        if not _tag_key(item):
            continue
        out.setdefault(_tag_key(item), {"name": item.get("name"), "id": item.get("id")})
    return list(out.values())


def merge_actions(base: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any]:
    """Apply one observation on top of rule actions (later statement wins)."""
    merged = copy.deepcopy(base or {})
    if observation.get("project"):
        merged["project"] = copy.deepcopy(observation["project"])
    if observation.get("end_offset_minutes"):
        merged["end_offset_minutes"] = int(observation["end_offset_minutes"])
    tags = _tag_list(merged.get("tags") or [])
    removed = _tag_list(merged.get("removed_tags") or [])
    if observation.get("tags_set"):
        new_set = _tag_list(observation["tags_set"])
        new_keys = {_tag_key(item) for item in new_set}
        removed += [item for item in tags if _tag_key(item) not in new_keys]
        tags = new_set
    tags = _tag_list(tags + list(observation.get("tags_add") or []))
    drop = {_tag_key(item) for item in _tag_list(observation.get("tags_remove") or [])}
    removed += [item for item in tags if _tag_key(item) in drop]
    removed += _tag_list(observation.get("tags_remove") or [])
    tags = [item for item in tags if _tag_key(item) not in drop]
    keys = {_tag_key(item) for item in tags}
    merged["tags"] = tags
    merged["removed_tags"] = [item for item in _tag_list(removed) if _tag_key(item) not in keys]
    return {key: value for key, value in merged.items() if value not in (None, [], {})}


def _action_signature(actions: dict[str, Any]) -> dict[str, Any]:
    """The meaning of one observation, independent of how the user worded it.

    "travelタグを付けて", "travelタグも付けて" and "タグはtravel" state the same tag; a
    Project is its id, a Due offset its minutes, a tag its folded name.
    """
    exclusive = {key for key in (_tag_key(t) for t in actions.get("tags_set") or []) if key}
    additive = {key for key in (_tag_key(t) for t in actions.get("tags_add") or []) if key}
    removed = {key for key in (_tag_key(t) for t in actions.get("tags_remove") or []) if key}
    project = (actions.get("project") or {}).get("id")
    offset = actions.get("end_offset_minutes")
    return {
        "project": str(project) if project else None,
        "offset": int(offset) if offset else None,
        "exclusive": exclusive,
        "positive": exclusive | additive,
        "removed": removed,
    }


def observations_compatible(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Two observations agree when no field they both state conflicts."""
    a, b = _action_signature(left.get("actions") or {}), _action_signature(right.get("actions") or {})
    if a["project"] and b["project"] and a["project"] != b["project"]:
        return False
    if a["offset"] and b["offset"] and a["offset"] != b["offset"]:
        return False
    if a["exclusive"] and b["exclusive"] and a["exclusive"] != b["exclusive"]:
        return False
    return not (a["removed"] & b["positive"] or b["removed"] & a["positive"])


def evaluate_candidate(observations: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the consensus actions and whether they qualify for activation."""
    if not observations:
        return {"promote": False, "actions": {}, "sessions": []}
    latest = observations[-1]
    agreeing = [obs for obs in observations if observations_compatible(obs, latest)]
    actions: dict[str, Any] = {}
    for obs in agreeing:
        actions = merge_actions(actions, obs.get("actions") or {})
    sessions = sorted(
        {
            str(obs.get("session_id") or f"{obs.get('origin')}:{obs.get('message_id') or obs.get('observed_at')}")
            for obs in agreeing
        }
    )
    return {
        "promote": len(sessions) >= PROMOTION_MIN_SESSIONS,
        "actions": actions,
        "sessions": sessions,
    }


def rule_key(*, user_id: str, kind: str, project_ids: Iterable[str], subjects: Iterable[str] = ()) -> str:
    parts: dict[str, Any] = {"user": str(user_id), "kind": kind, "projects": sorted(str(p) for p in project_ids)}
    folded = sorted({_fold(item) for item in subjects if _fold(item)})
    if folded:  # absent for outing / any rules, so their keys (and stored rules) are unchanged
        parts["subjects"] = folded
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:40]


def _minutes_label(minutes: int) -> str:
    hours, rest = divmod(int(minutes), 60)
    if hours and rest:
        return f"{hours}時間{rest}分"
    if hours:
        return f"{hours}時間"
    return f"{rest}分"


def render_rule_content(rule: dict[str, Any], *, status: str, scope_names: list[str]) -> str:
    applies = rule.get("applies_to") or {}
    actions = rule.get("actions") or {}
    subjects = [str(item) for item in applies.get("subjects") or []]
    if applies.get("task_kind") == KIND_OUTING:
        kind_label = "外出の予定Task"
    elif applies.get("task_kind") == KIND_SUBJECT and subjects:
        kind_label = f"「{'」「'.join(subjects)}」に関するTask"
    else:
        kind_label = "Task"
    scope_label = (
        f"Project「{'」「'.join(scope_names)}」内で作るとき"
        if applies.get("project_ids")
        else "Project指定なし（Inbox）で作るとき"
    )
    parts: list[str] = []
    project = actions.get("project")
    if project:
        space = f"{project.get('space_name')} Space の " if project.get("space_name") else ""
        parts.append(f"所属は {space}{project.get('name')} Project")
    if actions.get("end_offset_minutes"):
        parts.append(f"Due（終了日時）は開始の{_minutes_label(actions['end_offset_minutes'])}後")
    if actions.get("tags"):
        parts.append("タグ " + "・".join(t["name"] for t in actions["tags"]) + " を付ける")
    if actions.get("removed_tags"):
        parts.append("タグ " + "・".join(t["name"] for t in actions["removed_tags"]) + " は付けない")
    text = f"【Task作成規則】{kind_label}を{scope_label}: " + "、".join(parts) + "。"
    if status == "candidate":
        sessions = len((rule.get("promotion") or {}).get("sessions") or [])
        text += f"（候補: {sessions}/{PROMOTION_MIN_SESSIONS} Chat で確認済み、未適用）"
    else:
        text += "create_task が自動適用し、Task の metadata.applied_task_rules に記録します。"
    return text


# Learning ------------------------------------------------------------------


async def accessible_projects(session, actor_id: Any) -> list[ProjectRef]:
    """Projects ``actor_id`` owns or is a member of (the Projects a statement of theirs can name)."""
    from ..memory.models import Project, ProjectMember, Space

    actor_uuid = _uuid(actor_id)
    if actor_uuid is None:
        return []
    member_ids = select(ProjectMember.project_id).where(ProjectMember.user_id == actor_uuid)
    rows = (
        await session.execute(
            select(Project.id, Project.name, Project.space_id, Space.name)
            .outerjoin(Space, Space.id == Project.space_id)
            .where(
                Project.deleted_at.is_(None),
                or_(Project.owner_id == actor_uuid, Project.id.in_(member_ids)),
            )
        )
    ).all()
    return [
        ProjectRef(
            id=str(row[0]),
            name=str(row[1] or ""),
            space_id=str(row[2]) if row[2] else None,
            space_name=str(row[3]) if row[3] else None,
        )
        for row in rows
    ]


class TaskRuleLearner:
    """Turn captured corrections into candidate/active Task rules."""

    def __init__(self, *, memory_service: Any) -> None:
        self._memory = memory_service

    @staticmethod
    def supports(memory_service: Any) -> bool:
        from .scoped_memory_service import ScopedMemoryService

        return isinstance(memory_service, ScopedMemoryService)

    async def _session(self):
        return await self._memory._new_session()

    async def _accessible_projects(self, session, actor_id: str) -> list[ProjectRef]:
        return await accessible_projects(session, actor_id)

    async def _resolve_tags(
        self, session, names: list[str], project: Optional[ProjectRef]
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Resolve tag names in the Project's Space; return ``(tags, unresolved names)``.

        A name the Space does not have (or has twice) is not a tag to learn: it is dropped and
        reported.  Without a Space to look in, the name is kept and resolved when a Task is made.
        """
        from ..memory.models import Tag

        items = [{"name": name, "id": None} for name in names]
        if not items or project is None or not project.space_id:
            return items, []
        rows = (
            await session.execute(
                select(Tag.id, Tag.name).where(Tag.space_id == _uuid(project.space_id))
            )
        ).all()
        kept: list[dict[str, Any]] = []
        unresolved: list[str] = []
        for item in items:
            matches = [row for row in rows if _fold(row[1]) == _fold(item["name"])]
            if len(matches) == 1:
                kept.append({"name": str(matches[0][1]), "id": str(matches[0][0])})
            else:
                unresolved.append(item["name"])
        return kept, unresolved

    async def _recent_chat_task(self, session, *, actor_id: str, session_id: Any) -> Optional[RecentTask]:
        """The Task the assistant last made for this user in this Chat (what "移して" points at)."""
        from ..memory.models import Task, TaskReference

        actor_uuid, session_uuid = _uuid(actor_id), _uuid(session_id)
        if actor_uuid is None or session_uuid is None:
            return None
        horizon = datetime.utcnow() - timedelta(hours=REFERENT_WINDOW_HOURS)
        row = (
            await session.execute(
                select(Task.id, Task.title, Task.description, Task.project_id)
                .join(TaskReference, TaskReference.task_id == Task.id)
                .where(
                    TaskReference.reference_type == "conversation_session",
                    TaskReference.relation_type == "source",
                    TaskReference.target_id == str(session_uuid),
                    TaskReference.created_by == actor_uuid,
                    Task.deleted_at.is_(None),
                    Task.created_at >= horizon,
                )
                .order_by(Task.created_at.desc())
                .limit(1)
            )
        ).first()
        if row is None:
            return None
        return RecentTask(
            id=str(row[0]),
            title=str(row[1] or ""),
            description=str(row[2] or ""),
            project_id=str(row[3]) if row[3] else None,
        )

    async def _rule_rows(self, session, *, actor_id: str, scope_type: str, scope_id: str, key: str):
        from ..memory.models import ContextMemory

        rows = (
            await session.execute(
                select(ContextMemory).where(
                    ContextMemory.user_id == str(actor_id),
                    ContextMemory.scope_type == scope_type,
                    ContextMemory.scope_id == scope_id,
                    ContextMemory.dedupe_key == f"task_rule:{key}",
                    ContextMemory.status.in_(("active", "candidate")),
                    ContextMemory.source_type == TASK_RULE_SOURCE,
                )
            )
        ).scalars().all()
        active = next((row for row in rows if row.status == "active"), None)
        candidate = next((row for row in rows if row.status == "candidate"), None)
        return active, candidate

    async def build_observation(
        self,
        *,
        actor_id: str,
        text: str,
        context_project_id: Optional[str],
        session_id: Optional[str],
        message_id: Optional[str],
        source_memory_id: Optional[str],
        origin: str,
    ) -> Optional[dict[str, Any]]:
        normalized = _nfkc(text)
        cue = has_rule_cue(normalized)
        if not (cue or _RULE_HINT_RE.search(normalized)):
            return None
        session = await self._session()
        try:
            projects = await self._accessible_projects(session, actor_id)
            context = next((p for p in projects if p.id == str(context_project_id)), None)
            referent = (
                await self._recent_chat_task(session, actor_id=actor_id, session_id=session_id)
                if cue and session_id
                else None
            )
            parsed = parse_task_rule_statement(
                normalized, projects=projects, context_project=context, referent=referent
            )
            if parsed is None:
                return None
            if parsed.kind == KIND_UNSPECIFIED:
                return {"skipped": "target_unspecified"}
            if parsed.project_scope and context is None:
                return {"skipped": "project_scope_without_context"}
            tag_project = parsed.project or context
            tags_set, missing_set = await self._resolve_tags(session, parsed.tags.get("set") or [], tag_project)
            tags_add, missing_add = await self._resolve_tags(session, parsed.tags.get("add") or [], tag_project)
        finally:
            await session.close()
        unresolved_tags = missing_set + missing_add
        if unresolved_tags and not (
            parsed.project
            or parsed.end_offset_minutes
            or tags_set
            or tags_add
            or parsed.tags.get("remove")
        ):
            return {"skipped": "unresolved_tags", "unresolved_tags": unresolved_tags}
        project_ids = [context.id] if parsed.project_scope and context else []
        actions: dict[str, Any] = {}
        if parsed.project:
            actions["project"] = parsed.project.as_dict()
        if parsed.end_offset_minutes:
            actions["end_offset_minutes"] = parsed.end_offset_minutes
        if tags_set:
            actions["tags_set"] = tags_set
        if tags_add:
            actions["tags_add"] = tags_add
        if parsed.tags.get("remove"):
            actions["tags_remove"] = [{"name": n, "id": None} for n in parsed.tags["remove"]]
        return {
            "user_id": str(actor_id),
            "kind": parsed.kind,
            "subjects": parsed.subjects,
            "universal": parsed.universal,
            "project_ids": project_ids,
            "scope_names": [context.name] if project_ids and context else [],
            "project_reason": parsed.project_reason,
            "unresolved_tags": unresolved_tags,
            "observation": {
                "message_id": str(message_id) if message_id else None,
                "session_id": str(session_id) if session_id else None,
                "source_memory_id": str(source_memory_id) if source_memory_id else None,
                "origin": origin,
                "referent_task_id": referent.id if referent is not None and parsed.from_referent else None,
                "observed_at": datetime.utcnow().isoformat(),
                "actions": actions,
            },
        }

    async def observe(
        self,
        *,
        actor_id: str,
        text: str,
        context_project_id: Optional[str] = None,
        session_id: Optional[str] = None,
        message_id: Optional[str] = None,
        source_memory_id: Optional[str] = None,
        standing: bool,
        origin: str = "chat_capture",
        extra_evidence: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Record one correction; activate or update the rule when warranted."""
        built = await self.build_observation(
            actor_id=actor_id,
            text=text,
            context_project_id=context_project_id,
            session_id=session_id,
            message_id=message_id,
            source_memory_id=source_memory_id,
            origin=origin,
        )
        if built is None:
            return {"status": "not_task_rule"}
        if built.get("skipped"):
            skipped = {"status": "skipped", "reason": built["skipped"]}
            if built.get("unresolved_tags"):
                skipped["unresolved_tags"] = built["unresolved_tags"]
            return skipped
        from .scoped_memory_service import ScopedMemoryConflict

        for _attempt in range(3):
            try:
                outcome = await self._apply_observation(
                    built, standing=standing, extra_evidence=extra_evidence or []
                )
            except ScopedMemoryConflict:
                continue
            if built.get("unresolved_tags"):
                outcome["unresolved_tags"] = built["unresolved_tags"]
            return outcome
        return {"status": "conflict"}

    async def _apply_observation(
        self, built: dict[str, Any], *, standing: bool, extra_evidence: list[dict[str, Any]]
    ) -> dict[str, Any]:
        actor_id = built["user_id"]
        project_ids = built["project_ids"]
        subjects = list(built.get("subjects") or [])
        key = rule_key(user_id=actor_id, kind=built["kind"], project_ids=project_ids, subjects=subjects)
        scope_type, scope_id = (
            ("project", project_ids[0]) if project_ids else ("user", str(actor_id))
        )
        observation = built["observation"]
        session = await self._session()
        try:
            active, candidate = await self._rule_rows(
                session, actor_id=actor_id, scope_type=scope_type, scope_id=scope_id, key=key
            )
            active_rule = copy.deepcopy((active.structured_data or {}).get("task_rule") or {}) if active else None
            candidate_rule = (
                copy.deepcopy((candidate.structured_data or {}).get("task_rule") or {}) if candidate else None
            )
            active_id = str(active.id) if active else None
            candidate_id = str(candidate.id) if candidate else None
            active_evidence = list(active.evidence_refs or []) if active else []
            candidate_evidence = list(candidate.evidence_refs or []) if candidate else []
        finally:
            await session.close()

        def known(rule: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
            return list((rule or {}).get("observations") or [])

        message_id = observation.get("message_id")
        for rule in (active_rule, candidate_rule):
            if message_id and any(o.get("message_id") == message_id for o in known(rule)):
                return {
                    "status": "already_observed",
                    "rule_memory_id": active_id if rule is active_rule else candidate_id,
                }

        base_rule = {
            "schema": TASK_RULE_SCHEMA,
            "rule_key": key,
            "applies_to": {
                "user_id": actor_id,
                "task_kind": built["kind"],
                "project_ids": project_ids,
            },
        }
        if subjects:
            base_rule["applies_to"]["subjects"] = subjects
        if built.get("universal"):
            base_rule["applies_to"]["universal"] = True
        if active_rule:
            new_actions = merge_actions(active_rule.get("actions") or {}, observation["actions"])
            observations = known(active_rule) + [observation]
            if new_actions == (active_rule.get("actions") or {}):
                status, reason = "active", "confirmed_active_rule"
            else:
                status, reason = "active", "correction_replaced_active_rule"
            replaces = active_id
            evidence = active_evidence
        else:
            observations = known(candidate_rule) + [observation]
            verdict = evaluate_candidate(observations)
            new_actions = verdict["actions"]
            if standing:
                status, reason = "active", "explicit_standing_rule"
                new_actions = merge_actions(new_actions, observation["actions"])
            elif verdict["promote"]:
                status, reason = "active", "repeated_in_chat_sessions"
            else:
                status, reason = "candidate", "awaiting_repetition"
            replaces = candidate_id
            evidence = candidate_evidence
        rule = dict(base_rule)
        rule["actions"] = new_actions
        rule["observations"] = observations
        rule["promotion"] = {
            "status": status,
            "reason": reason,
            "sessions": evaluate_candidate(observations)["sessions"],
            "decided_at": datetime.utcnow().isoformat(),
        }
        evidence = list(evidence) + [
            item
            for item in (
                {"type": "conversation_message", "message_id": message_id,
                 "evidence_identity": f"chat:{message_id}"} if message_id else None,
                {"type": "context_memory", "id": observation.get("source_memory_id")}
                if observation.get("source_memory_id") else None,
            )
            if item
        ] + list(extra_evidence)
        content = render_rule_content(rule, status=status, scope_names=built.get("scope_names") or [])
        result = await self._memory.upsert_memory(
            actor_id=str(actor_id),
            content=content,
            scope_type=scope_type,
            scope_id=scope_id,
            project_id=project_ids[0] if project_ids else None,
            memory_type="instruction",
            title="Task作成規則",
            structured_data={"task_rule": rule},
            source_type=TASK_RULE_SOURCE,
            source_ref=f"task_rule:{key}",
            confidence=1.0 if status == "active" else 0.5,
            importance=9 if status == "active" else 5,
            trust_level="verified" if status == "active" else "inferred",
            evidence_refs=evidence,
            dedupe_key=f"task_rule:{key}",
            status=status,
            idempotency_key=f"task-rule:{key}:{len(observations)}:{message_id or observation['observed_at']}",
            expected_replaces_id=replaces,
            turn_context={"user_id": str(actor_id), "session_id": observation.get("session_id"),
                          "message_id": message_id},
        )
        rule_memory_id = str(result.get("memory_id") or "")
        consolidated: list[str] = []
        if status == "active":
            consolidated = await self._supersede_consumed_captures(
                actor_id=actor_id,
                rule_memory_id=rule_memory_id,
                memory_ids=[o.get("source_memory_id") for o in observations],
            )
        return {
            "status": status,
            "reason": reason,
            "rule_memory_id": rule_memory_id,
            "replaced_id": result.get("replaced_id"),
            "rule_key": key,
            "actions": new_actions,
            "consolidated_capture_memory_ids": consolidated,
        }

    async def _supersede_consumed_captures(
        self, *, actor_id: str, rule_memory_id: str, memory_ids: list[Optional[str]]
    ) -> list[str]:
        """Retire raw capture rows the active rule now represents (never deleted)."""
        from ..memory.models import ContextMemory
        from .scoped_memory_service import _audit_snapshot

        ids = [value for value in (_uuid(m) for m in memory_ids) if value is not None]
        if not ids:
            return []
        session = await self._session()
        done: list[str] = []
        try:
            rows = (
                await session.execute(
                    select(ContextMemory)
                    .where(
                        ContextMemory.id.in_(ids),
                        ContextMemory.user_id == str(actor_id),
                        ContextMemory.status.in_(("active", "candidate")),
                        ContextMemory.source_type.in_(_LEARNING_CAPTURE_SOURCES),
                    )
                    .with_for_update()
                )
            ).scalars().all()
            now = datetime.utcnow()
            for row in rows:
                before = _audit_snapshot(row)
                row.status = "superseded"
                row.updated_at = now
                self._memory._add_audit(
                    session,
                    memory=row,
                    actor_id=str(actor_id),
                    operation="superseded",
                    before=before,
                    after=row,
                    turn_context={"user_id": str(actor_id), "task_rule_memory_id": rule_memory_id},
                    reason="consolidated_into_task_rule",
                )
                done.append(str(row.id))
            await session.commit()
        except Exception:
            await session.rollback()
            logger.warning("Task rule capture consolidation failed", exc_info=True)
            return []
        finally:
            await session.close()
        return done

    async def relearn_from_statement(
        self,
        *,
        actor_id: str,
        statement: str,
        context_project_id: Optional[str] = None,
        evidence_refs: Optional[list[dict[str, Any]]] = None,
        origin: str = "relearn",
    ) -> dict[str, Any]:
        """Learn an explicit user statement as an active rule (migration path).

        Used to re-learn a rule whose earlier Memory rows were captured under the
        wrong Project scope.  Existing rows are never edited or deleted; only a
        task-rule row for the stated scope is created or updated.
        """
        return await self.observe(
            actor_id=actor_id,
            text=statement,
            context_project_id=context_project_id,
            session_id=None,
            message_id=None,
            source_memory_id=None,
            standing=True,
            origin=origin,
            extra_evidence=evidence_refs or [],
        )

    async def rebuild_from_captures(self, *, actor_id: str, dry_run: bool = True) -> list[dict[str, Any]]:
        """Re-observe existing capture Memory rows in creation order.

        ``dry_run`` only reports the parsed observations so a migration can be
        reviewed before anything is written.
        """
        from ..memory.models import ContextMemory

        session = await self._session()
        try:
            rows = (
                await session.execute(
                    select(ContextMemory)
                    .where(
                        ContextMemory.user_id == str(actor_id),
                        ContextMemory.source_type.in_(_LEARNING_CAPTURE_SOURCES),
                        ContextMemory.status.in_(("active", "candidate")),
                    )
                    .order_by(ContextMemory.created_at)
                )
            ).scalars().all()
            items = [
                {
                    "memory_id": str(row.id),
                    "status": row.status,
                    "source_type": row.source_type,
                    "content": row.content,
                    "turn": dict((row.projection_metadata or {}).get("turn_context") or {}),
                }
                for row in rows
            ]
        finally:
            await session.close()
        report: list[dict[str, Any]] = []
        for item in items:
            turn = item["turn"]
            kwargs = dict(
                actor_id=actor_id,
                text=item["content"],
                context_project_id=turn.get("project_id"),
                session_id=turn.get("session_id"),
                message_id=turn.get("message_id"),
                source_memory_id=item["memory_id"],
            )
            if dry_run:
                built = await self.build_observation(origin="rebuild", **kwargs)
                if built is not None:
                    report.append({"memory_id": item["memory_id"], "observation": built})
                continue
            outcome = await self.observe(
                standing=(item["source_type"] == "learning_capture" and item["status"] == "active"),
                origin="rebuild",
                **kwargs,
            )
            if outcome.get("status") != "not_task_rule":
                report.append({"memory_id": item["memory_id"], "outcome": outcome})
        return report


# Deterministic application ----------------------------------------------------


@dataclass
class TaskRuleDecision:
    project_id: Optional[uuid.UUID]
    end_at: Optional[datetime]
    add_tag_ids: list[uuid.UUID] = field(default_factory=list)
    removed_tag_names: set[str] = field(default_factory=set)
    applied: list[dict[str, Any]] = field(default_factory=list)
    not_applied: list[dict[str, Any]] = field(default_factory=list)
    rows: list[Any] = field(default_factory=list)
    # Which fields the user really stated (verified against their request) and where that text came from.
    user_fields: list[str] = field(default_factory=list)
    request_source: str = "none"

    @property
    def diagnostics(self) -> list[dict[str, Any]]:
        """Rules that matched but could not (or must not) be honoured, as opposed to plain mismatches."""
        return [item for item in self.not_applied if item.get("reason") in HONOUR_DIAGNOSTIC_REASONS]

    def mark_used(self) -> None:
        """Stamp applied rule rows in the Task's transaction (read-back aid)."""
        now = datetime.utcnow()
        for row in self.rows:
            row.last_used_at = now


def tag_name_key(name: Any) -> str:
    return _fold(name)


def _rule_target_mismatch(
    applies: dict[str, Any], *, title: str, description: str, request_text: str
) -> Optional[str]:
    """Why this rule is not about the Task being made (``None``: it is).

    An outing rule matches the outing family, a subject rule the Tasks whose title / description / request
    mention one of its subjects.  A rule for every Task needs the explicit "all Tasks" mark or a Project scope;
    an older unmarked "any" rule has no stated target and is never applied.
    """
    kind = str(applies.get("task_kind") or KIND_ANY)
    if kind == KIND_OUTING:
        if _OUTING_TASK_RE.search(_nfkc(f"{title}\n{description}")):
            return None
        return "task_kind_mismatch"
    if kind == KIND_SUBJECT:
        haystack = f"{title}\n{description}\n{request_text}"
        if any(text_mentions(haystack, str(subject)) for subject in applies.get("subjects") or []):
            return None
        return "task_subject_mismatch"
    if kind == KIND_ANY:
        if applies.get("universal") or applies.get("project_ids"):
            return None
        return "rule_target_unspecified"
    return "task_kind_mismatch"


def parse_user_specified_fields(value: str) -> set[str]:
    aliases = {"due": "end_at", "end": "end_at", "end_at": "end_at", "project": "project",
               "project_id": "project", "tags": "tags", "tag": "tags", "tag_ids": "tags",
               "tag_names": "tags"}
    return {aliases[p] for p in (_fold(x) for x in str(value or "").split(",")) if p in aliases}


async def load_active_task_rules(session, *, user_id: uuid.UUID) -> list[Any]:
    from ..memory.models import ContextMemory

    rows = (
        await session.execute(
            select(ContextMemory).where(
                ContextMemory.user_id == str(user_id),
                ContextMemory.status == "active",
                ContextMemory.source_type == TASK_RULE_SOURCE,
            )
        )
    ).scalars().all()
    now = datetime.utcnow()
    return [row for row in rows if row.expires_at is None or row.expires_at > now]


async def apply_learned_task_rules(
    session,
    *,
    user_id: uuid.UUID,
    title: str,
    description: str,
    resolved_project_id: Optional[uuid.UUID],
    runtime_project_id: Optional[uuid.UUID],
    start_at: Optional[datetime],
    end_at: Optional[datetime],
    all_day: bool,
    claims: TaskCallClaims,
    turn: Any = None,
    agent_run_id: Optional[str] = None,
) -> TaskRuleDecision:
    """Decide the rule-driven Project / Due / Tags for one new Task.

    The model's ``project`` / ``end_at`` / tag arguments are only claims; a rule yields to a field
    only when the *user* stated it, verified against the user's own request (``task_rule_intent``).
    A Project the model made up is ignored (the rule or the current Project context decides).  A rule
    that cannot be honoured (its Project is gone or moved, a tag is missing from the Space, the Agent is
    confined to its own Project) is reported in ``not_applied`` and the Task is still created: a stale
    rule must never stop the user's Task from being made.  An Agent confined to one Project is never
    moved out of it by a rule.
    """
    from ..memory.models import Project
    from ..memory.project_repository import ProjectRepository

    decision = TaskRuleDecision(project_id=resolved_project_id, end_at=end_at)
    rows = await load_active_task_rules(session, user_id=user_id)
    if not rows:
        return decision
    request = await load_user_request(session, turn=turn, agent_run_id=agent_run_id)
    try:
        chosen_project = await session.get(Project, resolved_project_id) if resolved_project_id else None
    except Exception:  # noqa: BLE001 - an unreadable Project only means "not the user's choice"
        chosen_project = None
    user_specified = verified_user_fields(request, project=chosen_project, claims=claims)
    decision.request_source = request.source
    if (
        "project" not in user_specified
        and request.source == "chat"
        and request.current
        and chat_may_target_named_project(turn)
    ):
        # The user wrote "... を Sigoto に入れて" but the call carries no (usable) Project: their Project
        # is the Task's, ahead of any rule.  Only in their own Project-less chat (see the intent module).
        visible = await accessible_projects(session, user_id)
        named, _reason = parse_target_project(_nfkc(request.current_blob), visible, None)
        if named is None and len(request.project_ids) == 1:  # one validated @ reference
            named = next((p for p in visible if p.id.casefold() in request.project_ids), None)
        named_row = await session.get(Project, _uuid(named.id)) if named is not None else None
        if named_row is not None and named_row.deleted_at is None:
            resolved_project_id = decision.project_id = named_row.id
            user_specified = set(user_specified) | {"project"}
            decision.not_applied.append(
                {"memory_id": None, "reason": "project_named_in_request", "project": named_row.name}
            )
    decision.user_fields = sorted(user_specified)
    explicit_project_id = resolved_project_id if "project" in user_specified else None
    context_project_id = None if "project" in user_specified else runtime_project_id
    user_text = request.blob
    project_locked = bool(
        getattr(turn, "strict_project_scope", False)
        or (
            getattr(turn, "agent_execution_binding", None) is not None
            and not getattr(turn, "default_chat_agent", False)
        )
    )
    # The personal Inbox is the default container, not a deliberate case.
    inbox_project_id = await ProjectRepository.get_user_inbox_project_id(session, user_id)
    candidates: list[tuple[tuple, Any, dict[str, Any]]] = []
    for row in rows:
        rule = (row.structured_data or {}).get("task_rule") or {}
        applies = rule.get("applies_to") or {}
        actions = rule.get("actions") or {}
        if rule.get("schema") != TASK_RULE_SCHEMA or str(applies.get("user_id")) != str(user_id):
            decision.not_applied.append({"memory_id": str(row.id), "reason": "invalid_rule"})
            continue
        kind = str(applies.get("task_kind") or KIND_ANY)
        mismatch = _rule_target_mismatch(
            applies, title=title, description=description, request_text=request.current_blob
        )
        if mismatch is not None:
            decision.not_applied.append({"memory_id": str(row.id), "reason": mismatch})
            continue
        scope_ids = {str(p) for p in applies.get("project_ids") or []}
        allowed = set(scope_ids)
        if (actions.get("project") or {}).get("id"):
            allowed.add(str(actions["project"]["id"]))
        explicit = explicit_project_id if explicit_project_id != inbox_project_id else None
        context = context_project_id if context_project_id != inbox_project_id else None
        if explicit is not None:
            if str(explicit) not in allowed:
                decision.not_applied.append({"memory_id": str(row.id), "reason": "explicit_unrelated_project"})
                continue
        elif context is not None:
            if str(context) not in allowed:
                decision.not_applied.append({"memory_id": str(row.id), "reason": "context_unrelated_project"})
                continue
        elif scope_ids:
            decision.not_applied.append({"memory_id": str(row.id), "reason": "outside_rule_project_scope"})
            continue
        specificity = (1 if scope_ids else 0, 1 if kind != KIND_ANY else 0, row.updated_at or datetime.min)
        candidates.append((specificity, row, rule))
    candidates.sort(key=lambda item: item[0], reverse=True)

    winners: dict[str, tuple[Any, dict[str, Any]]] = {}
    for _, row, rule in candidates:
        actions = rule.get("actions") or {}
        if actions.get("project") and "project" not in winners:
            winners["project"] = (row, rule)
        if actions.get("end_offset_minutes") and "end_at" not in winners:
            winners["end_at"] = (row, rule)
        if (actions.get("tags") or actions.get("removed_tags")) and "tags" not in winners:
            winners["tags"] = (row, rule)

    applied: dict[str, dict[str, Any]] = {}

    def record(row, rule, field_name: str, value: Any, before: Any) -> None:
        entry = applied.setdefault(
            str(row.id),
            {
                "memory_id": str(row.id),
                "version": int(row.version or 1),
                "rule_key": rule.get("rule_key"),
                "fields": {},
            },
        )
        entry["fields"][field_name] = {"value": value, "before": before}
        if row not in decision.rows:
            decision.rows.append(row)

    if "project" in winners and "project" not in user_specified:
        row, rule = winners["project"]
        target = rule["actions"]["project"]
        project = await session.get(Project, _uuid(target.get("id")))
        skip_reason: Optional[str] = None
        if project is None or project.deleted_at is not None:
            skip_reason = "target_project_missing"
        elif target.get("space_id") and str(project.space_id) != str(target["space_id"]):
            skip_reason = "target_project_space_changed"
        elif project_locked and decision.project_id != project.id:
            skip_reason = "agent_project_scope"
        elif decision.project_id != project.id and names_other_space(user_text, target.get("space_name")):
            skip_reason = "user_named_other_space"
        if skip_reason is not None:
            decision.not_applied.append(
                {"memory_id": str(row.id), "reason": skip_reason, "project": target.get("name")}
            )
        elif decision.project_id != project.id:
            record(row, rule, "project_id", str(project.id),
                   str(decision.project_id) if decision.project_id else None)
            decision.project_id = project.id
        else:
            record(row, rule, "project_id", str(project.id), str(project.id))
    if "end_at" in winners and "end_at" not in user_specified and start_at and not all_day:
        row, rule = winners["end_at"]
        new_end = start_at + timedelta(minutes=int(rule["actions"]["end_offset_minutes"]))
        record(row, rule, "end_at", new_end.isoformat(), end_at.isoformat() if end_at else None)
        decision.end_at = new_end
    if "tags" in winners and "tags" not in user_specified:
        row, rule = winners["tags"]
        decision.removed_tag_names = {_tag_key(t) for t in rule["actions"].get("removed_tags") or []}
        wanted = rule["actions"].get("tags") or []
        if wanted:
            decision.add_tag_ids, skipped = await _resolve_rule_tags(
                session, project_id=decision.project_id, tags=wanted, rule_id=str(row.id)
            )
            decision.not_applied += skipped
        if decision.add_tag_ids or decision.removed_tag_names:
            record(
                row,
                rule,
                "tag_ids",
                [str(t) for t in decision.add_tag_ids],
                {"removed_tag_names": sorted(decision.removed_tag_names)},
            )
    decision.applied = list(applied.values())
    reported = {item["memory_id"] for item in decision.not_applied}
    decision.not_applied += [
        {"memory_id": str(row.id), "reason": "overridden_by_more_specific_rule"}
        for _, row, _ in candidates
        if str(row.id) not in applied and str(row.id) not in reported
    ]
    return decision


async def _resolve_rule_tags(
    session, *, project_id: Optional[uuid.UUID], tags: list[dict[str, Any]], rule_id: str
) -> tuple[list[uuid.UUID], list[dict[str, Any]]]:
    """Resolve a rule's tags in the Task's Project Space; unresolved ones are reported, not fatal."""
    from ..memory.models import Project, Tag

    project = await session.get(Project, project_id) if project_id else None
    if project is None or project.space_id is None:
        return [], [
            {
                "memory_id": rule_id,
                "reason": "tag_project_has_no_space",
                "tags": [str(tag.get("name")) for tag in tags],
            }
        ]
    rows = (await session.execute(select(Tag.id, Tag.name).where(Tag.space_id == project.space_id))).all()
    resolved: list[uuid.UUID] = []
    skipped: list[dict[str, Any]] = []
    for tag in tags:
        by_id = [row for row in rows if tag.get("id") and str(row[0]) == str(tag["id"])]
        matches = by_id or [row for row in rows if _fold(row[1]) == _tag_key(tag)]
        if len(matches) != 1:
            skipped.append(
                {
                    "memory_id": rule_id,
                    "reason": "tag_ambiguous_in_space" if matches else "tag_not_found_in_space",
                    "tag": str(tag.get("name")),
                }
            )
            continue
        if matches[0][0] not in resolved:
            resolved.append(matches[0][0])
    return resolved, skipped
