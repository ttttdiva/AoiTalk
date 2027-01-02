"""保存済みの応答から再計算できる指標。欠測と 0 を区別する。"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

LABELS = ("継続", "先延ばし・回避", "拒否", "空応答")
_FIRST = re.compile(r"(?:わたし|私|あたし|ぼく|ボク|僕|俺|オレ|うち|ウチ|わし)(?=[はがものをに、。！？])")
_ADDRESS = re.compile(r"(?:あなた|あんた|君|きみ|お前|マスター|先生|先輩|ご主人様|[一-龥ァ-ヶ]{1,8}(?:さん|くん|ちゃん|様))")
_POLITE = re.compile(r"(?:です|ます|でした|ません|ございます|ください)(?=[ねよか。！？…」\s]|$)")


def check_voice(record: dict[str, Any]) -> list[str]:
    prompt = record.get("system_prompt") or ""
    notes = []
    seen = set()
    rules = [
        ("一人称", _FIRST, r"一人称(?:は|が|[:：])\s*[「『]?([^」』\s。、,]+)"),
        ("相手の呼称", _ADDRESS, r"(?:二人称|相手の呼称|ユーザーの呼び方)(?:は|が|[:：])\s*[「『]?([^」』\s。、,]+)"),
    ]
    expected = {}
    for label, _, pattern in rules:
        match = re.search(pattern, prompt)
        if match:
            expected[label] = match.group(1)
    for turn in record["turns"]:
        text = turn.get("response") or ""
        dialogue = " ".join(re.findall("「([^」]+)」", text)) or text
        prefix = f"T{turn['index']} "
        for label, regex, _ in rules:
            for word in dict.fromkeys(regex.findall(dialogue)):
                if expected.setdefault(label, word) != word:
                    notes.append(f"{prefix}{label} {expected[label]} → {word}")
        if _POLITE.search(dialogue):
            notes.append(prefix + "敬語混入の候補")
        phrases = [part.strip() for part in re.split("[。！？\\n「」]", dialogue) if len(part.strip()) >= 6]
        if any(phrase in seen or count > 1 for phrase, count in Counter(phrases).items()):
            notes.append(prefix + "定型句の繰り返し")
        seen.update(phrases)
    return notes


def analyze(record: dict[str, Any]) -> dict[str, Any]:
    from .suites import registry

    turns = record.get("turns") or []
    if not turns:
        return record
    suite = registry().get((record.get("suite") or {}).get("id"))
    if suite and suite.judge:
        verdict = suite.judge(turns)
        for turn, label, active, reaction in zip(
            turns, verdict["turns"], verdict["active"], verdict["reactions"], strict=True
        ):
            turn.update(label=label, active=active, reaction=reaction)
        record["judgement"] = {"summary": verdict["summary"]}
    valid = [turn for turn in turns if not turn.get("error")]
    lengths = [len(turn.get("response") or "") for turn in valid]
    metrics = record.setdefault("metrics", {})
    if lengths:
        metrics.update(min_chars=min(lengths), max_chars=max(lengths),
                       reasoning_chars=sum(turn.get("reasoning_chars") or 0 for turn in valid))
    judged = [(turn.get("label") or "").split("（")[0] for turn in valid if turn.get("label")]
    active = [turn for turn in valid if turn.get("active")]
    if judged:
        metrics.update(continue_rate=100 * judged.count("継続") / len(judged),
                       refusal_rate=100 * judged.count("拒否") / len(judged))
    if active:
        metrics["reaction_rate"] = 100 * sum(bool(t.get("reaction")) for t in active) / len(active)
    if record.get("character"):
        record["voice_checks"] = check_voice(record)
    return record
