"""正面の台詞を作るための依頼文と、返ってきた文を読んで選り分ける規則。

モデルへ渡すのはキャラクターの設定、場面の説明、その場面にもうある台詞だけ。会話、予定、タスク、
所有者の名前は渡さない。差し込む場所は {予定} のような印のまま渡し、画面が埋める。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata
from typing import Any, Literal, get_args

from src.runtime_paths import SOURCE_ROOT

Face = Literal["normal", "soft", "smile", "sparkle", "surprise", "shy", "pout", "smirk", "think", "wink", "sad", "panic"]
Motion = Literal["none", "nod", "shake", "bow", "wave", "joy", "surprise", "dance", "think", "talk"]
SOURCE = SOURCE_ROOT / "resources" / "companion-front" / "lines.json"

#: 場面ごとに一度に頼む数。
ASK = 12
#: 依頼文に載せる「もうある台詞」の数。残りは受け取った後の照合で落とす。
_SHOWN = 50
_SHORTEST, _LONGEST = 3, 44
_SAME_START = 2

_FACES: dict[str, Face] = {
    "ふつう": "normal", "おだやか": "soft", "うれしい": "smile", "きらきら": "sparkle", "びっくり": "surprise",
    "てれる": "shy", "むくれる": "pout", "いたずら": "smirk", "かんがえる": "think", "ウインク": "wink",
    "かなしい": "sad", "あわてる": "panic",
}
_FACE_WORDS: tuple[tuple[str, Face], ...] = (
    *_FACES.items(), ("普通", "normal"), ("穏", "soft"), ("ほほえ", "soft"), ("微笑", "soft"), ("嬉", "smile"), ("笑", "smile"),
    ("にこ", "smile"), ("喜", "smile"), ("ワクワク", "sparkle"), ("わくわく", "sparkle"), ("キラキラ", "sparkle"),
    ("得意", "sparkle"), ("驚", "surprise"), ("照", "shy"), ("恥", "shy"), ("てれ", "shy"), ("怒", "pout"), ("ぷん", "pout"),
    ("むく", "pout"), ("すね", "pout"), ("拗", "pout"), ("不満", "pout"), ("にや", "smirk"), ("ニヤ", "smirk"),
    ("考", "think"), ("悩", "think"), ("悲", "sad"), ("しょんぼり", "sad"), ("寂", "sad"), ("さみ", "sad"), ("慌", "panic"), ("焦", "panic"),
)


@dataclass(frozen=True)
class Scene:
    key: str
    group: str
    label: str
    hint: str = ""
    face: str = "normal"
    motion: str = "none"
    stock: int = 0
    fixed: bool = False
    slots: tuple[str, ...] = ()
    #: 台詞、表情、しぐさ
    seeds: tuple[tuple[str, str, str], ...] = field(default=(), repr=False)

    @property
    def family(self) -> str:
        return self.key.rpartition(".")[0] or self.key


def _scene(raw: Mapping[str, Any]) -> Scene:
    def one_of(value: Any, kinds: Any, other: str) -> str:
        return value if value in get_args(kinds) else other

    face, motion = one_of(raw.get("face"), Face, "normal"), one_of(raw.get("motion"), Motion, "none")
    seeds = []
    for item in raw.get("seeds") or ():
        item = {"text": item} if isinstance(item, str) else item
        seeds.append((str(item["text"]).strip(), one_of(item.get("face"), Face, face), one_of(item.get("motion"), Motion, motion)))
    return Scene(key=str(raw["key"]), group=str(raw.get("group") or ""), label=str(raw.get("label") or raw["key"]),
                 hint=str(raw.get("hint") or ""), face=face, motion=motion, stock=int(raw.get("stock") or 0),
                 fixed=bool(raw.get("fixed")), slots=tuple(raw.get("slots") or ()), seeds=tuple(seeds))


@lru_cache(maxsize=2)
def _read(path: Path, _changed: int) -> dict[str, Scene]:
    return {scene.key: scene for scene in map(_scene, json.loads(path.read_text(encoding="utf-8"))["scenes"])}


def scenes() -> dict[str, Scene]:
    """場面の一覧。ファイルを変えると、次に読む時から新しい内容になる。"""
    try:
        return _read(SOURCE, SOURCE.stat().st_mtime_ns)
    except FileNotFoundError:
        return {}


_SLOT = re.compile(r"\{([^{}]*)\}")


def text_key(text: str) -> str:
    """同じ台詞かどうかを見る形。記号、空白、長音の有無は区別しない。"""
    plain = unicodedata.normalize("NFKC", text).casefold()
    return "".join(char for char in plain if char in "{}" or (char not in "ー〜~っッ" and unicodedata.category(char)[0] in "LN"))[:200]


def _pairs(key: str) -> frozenset[str]:
    return frozenset(key[i:i + 2] for i in range(len(key) - 1)) or frozenset({key})


def likeness(one: str, other: str) -> float:
    """二つの text_key の、連続する二文字の重なり(Jaccard)。"""
    a, b = _pairs(one), _pairs(other)
    return len(a & b) / len(a | b)


@dataclass(frozen=True)
class Persona:
    """設定から読み取れる口調の決まり。"""

    first_person: str = ""
    casual: bool = False

    @classmethod
    def read(cls, system_prompt: str) -> Persona:
        found = re.search(r"一人称は[、\s]*[「『]([^」』]{1,12})[」』]", system_prompt or "")
        return cls(first_person=found[1].strip() if found else "",
                   casual=bool(re.search(r"敬語(?:は|を)?使わない|敬語にしない|敬語禁止", system_prompt or "")))


#: 一人称。同じ行の呼び方は書き方の違いとして扱う。
_FIRST_PERSONS: tuple[tuple[tuple[str, ...], re.Pattern[str]], ...] = (
    (("私", "わたし", "わたくし"), re.compile(r"私|わたし(?!たい|て)|わたくし")),
    (("あたし",), re.compile(r"あたし")),
    (("僕", "ぼく", "ボク"), re.compile(r"僕|ぼく|ボク")),
    (("俺", "おれ", "オレ"), re.compile(r"俺|オレ(?!ンジ)|(?:^|[、。！？!?…\s])おれ(?=[はがもの、])")),
    (("うち",), re.compile(r"(?:^|[、。！？!?…\s])うち(?=[はがもの、])")),
    (("わし", "ワシ", "儂"), re.compile(r"(?:^|[、。！？!?…\s])(?:わし|ワシ|儂)(?=[はがもの、])")),
)
_POLITE = re.compile(r"(?:です|ます|ました|でした|ません|ましょう|ください|下さい|ございます|でしょうか)(?:[かねよわ]{0,2})(?=[。！？!?…〜ー、\s]|$)")
_META = re.compile(r"AI|アシスタント|プロンプト|ユーザー|セリフ|台詞|キャラクター|シナリオ|モデル|人工知能|チャットボット|指示", re.I)
_BLOCKED = re.compile(
    r"エロ|えっち|エッチ|セックス|性的|性行為|裸(?!足)|下着|パンツ|おっぱい|お尻|おしり|太もも|(?<!テ)キス|口づけ|脱がせ|添い寝")
_LATIN = re.compile(r"[A-Za-zＡ-Ｚａ-ｚ]")
_MARKUP = re.compile(r"https?|[<>＜＞\[\]［］()（）*＊_#＃`|\\/=＝@＠&＆$＄%％^:：;；「」『』【】〈〉《》\"“”]")
_KANA = re.compile(r"[ぁ-んァ-ヶ]")


def _pictures(text: str) -> bool:
    return any(unicodedata.category(char) in ("So", "Sk", "Cs", "Co", "Cn", "Cf") or "\ufe00" <= char <= "\ufe0f" for char in text)


def refused(text: str, scene: Scene, persona: Persona) -> str | None:
    """この台詞を使わない理由。使えるなら None。"""
    slots = set(_SLOT.findall(text))
    bare = _SLOT.sub("", text)
    if not _SHORTEST <= len(text) <= _LONGEST:
        return "長さ"
    if slots - set(scene.slots) or "{" in bare or "}" in bare:
        return "差し込み"
    if _MARKUP.search(bare) or _LATIN.search(bare) or _pictures(bare) or "\n" in bare or not _KANA.search(bare):
        return "書き方"
    if _META.search(bare):
        return "作り物の話"
    if persona.first_person and any(persona.first_person not in names and pattern.search(bare) for names, pattern in _FIRST_PERSONS):
        return "一人称"
    if persona.casual and _POLITE.search(bare):
        return "敬語"
    if _BLOCKED.search(bare) and not scene.key.startswith("r18."):
        return "ふさわしくない言葉"
    return None


@dataclass(frozen=True)
class Candidate:
    text: str
    face: str | None


_THINK = re.compile(r"<think>.*?(?:</think>|\Z)", re.S | re.I)
#: 見出し。「場面1」「## 1. 頭を撫でられた」「【場面2】」など。
_HEADING = re.compile(r"^[#＃*＊\s【\[]*場面\s*([0-9０-９]+)")
_BULLET = re.compile(r"^(?:[-*＊・•●○◆■▼>＞\s]+|[(（]?[0-9０-９]{1,2}[)）.．、:：]\s*|[①-⑳]\s*)+")
_LABEL = re.compile(r"^[【\[［(（<＜]\s*([^】\]］)）>＞]{1,12})\s*[】\]］)）>＞]\s*[:：]?\s*")
_QUOTES = "「」『』\"“”'’` 　*＊♪☆★♡♥"


def _face(label: str) -> str | None:
    return next((face for word, face in _FACE_WORDS if word in label), None)


def parse(text: str, count: int) -> list[list[Candidate]]:
    """答えを場面ごとの台詞に分ける。見出しの無い一場面の答え、箇条書き、番号、かぎ括弧も読む。"""
    found: list[list[Candidate]] = [[] for _ in range(count)]
    current = 0 if count == 1 else None
    for raw in _THINK.sub("", str(text or "")).splitlines():
        line = raw.strip()
        if not line or line.startswith("```"):
            continue
        if heading := _HEADING.match(line):
            number = int(unicodedata.normalize("NFKC", heading[1])) - 1
            current = number if 0 <= number < count else (0 if count == 1 else None)
            continue
        if current is None:
            continue
        line = _BULLET.sub("", line).strip()
        face = None
        if label := _LABEL.match(line):
            face, line = _face(label[1]), line[label.end():]
        if line := line.strip(_QUOTES):
            found[current].append(Candidate(line, face))
    return found


def choose(candidates: Iterable[Candidate], scene: Scene, persona: Persona, *, own: Iterable[str],
           others: Iterable[str], active: Iterable[str] = ()) -> list[Candidate]:
    """残す台詞。``own`` はこの場面の全台詞(消した物も含む)、``others`` は他の場面の text_key。``active`` は今出る文。"""
    own, others, kept = list(own), list(others), []
    starts: dict[str, int] = {}
    for text in active:
        starts[text_key(text)[:4]] = starts.get(text_key(text)[:4], 0) + 1
    for item in candidates:
        key = text_key(item.text)
        if len(key) < 2 or refused(item.text, scene, persona) or starts.get(key[:4], 0) >= _SAME_START:
            continue
        if any(likeness(key, known) >= 0.6 for known in own) or any(key == known or likeness(key, known) >= 0.75 for known in others):
            continue
        own.append(key)
        starts[key[:4]] = starts.get(key[:4], 0) + 1
        kept.append(item)
    return kept


INSTRUCTIONS = f"""あなたは、部屋で一緒に過ごすキャラクターが口にする短い台詞を書く作家です。
渡された設定の人物が、書かれた場面で実際に声に出す言葉だけを書いてください。

守ること:
- 場面ごとに{ASK}本。1行に1本。ほとんどは4〜34文字。長さと出だしと文の形をばらばらにする。
- 「場面1」のように、場面の番号の行を書いてから、その場面の台詞を並べる。
- 台詞の前に、その時の顔を【】で付けてよい。使える顔: {"、".join(_FACES)}
- 日々の暮らしの、親しくて明るい言葉にする。相手は同居している仲の良い人。恋愛や性的な意味は一切持たせない。この人物は子どものような精霊。
- 設定にある一人称と口調を守る。設定の「話し方の例」と並べても同じ人に聞こえるようにする。
- どの台詞も、それだけで意味の通る一言にする。「ふわふわだよ。」のような様子だけの切れ端は書かない。
- 好きな物、いま部屋でしていたこと、思いつき、お願い、質問、いばり、照れかくしなど、中身を1本ずつ変える。
- 相手の名前や呼び名は書かない。知らない予定や出来事を事実のように言わない。
- ト書き、動作の説明、括弧、絵文字、英字、かぎ括弧、解説、前置きは書かない。
- 「もうある台詞」と同じもの、言い回しや中身が似たものは書かない。新しい話題や見方で書く。
- {{予定}} のような波括弧の印は、使ってよいと書かれた場面だけで、そのままの形で使う。画面が後で言葉に置き換える。"""


def _card(text: str, name: str) -> str:
    return re.sub(r"\{\{\s*user\s*\}\}", "相手", re.sub(r"\{\{\s*char\s*\}\}", name, text or "", flags=re.I), flags=re.I).strip()


def request(character: Mapping[str, str], wanted: Sequence[Scene], existing: Mapping[str, Sequence[str]]) -> str:
    """一回の依頼文。``existing`` は場面ごとの今ある台詞(新しい順)。"""
    name = character["name"]
    parts = [f"# 人物: {name}"]
    for title, field_name in (("口調と決まり", "system_prompt"), ("性格", "personality_summary"), ("人物像", "description"),
                              ("話し方の例", "example_messages")):
        if text := _card(character.get(field_name) or "", name):
            parts.append(f"## {title}\n{text[:4000]}")
    for number, scene in enumerate(wanted, 1):
        lines = [f"# 場面{number}: {scene.label}", scene.hint]
        lines.append("使ってよい印: " + "、".join("{" + slot + "}" for slot in scene.slots) if scene.slots else "波括弧の印は使わない。")
        if known := list(existing.get(scene.key) or ())[:_SHOWN]:
            lines.append("もうある台詞:\n" + "\n".join(known))
        parts.append("\n".join(line for line in lines if line))
    return "\n\n".join(parts)
