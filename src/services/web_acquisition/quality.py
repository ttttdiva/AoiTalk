"""Backend-independent extraction quality judgement.

The score is a cheap heuristic over the extracted text and the main-content
HTML; it decides whether the single fallback parser is worth trying and is
recorded on every document so later stages can compare backends.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

DEFAULT_MIN_SCORE = 0.45
_WORD = re.compile(r"\w+", re.UNICODE)
_BOILERPLATE = re.compile(
    r"(cookie|javascript (?:is )?(?:disabled|required)|enable javascript|access denied|"
    r"captcha|are you a robot|verify you are human|subscribe to continue|404 not found)",
    re.IGNORECASE)


@dataclass
class QualityReport:
    score: float
    ok: bool
    chars: int
    lines: int
    unique_line_ratio: float
    link_text_ratio: float
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def assess_quality(text: str, *, link_text_chars: int = 0, min_score: float = DEFAULT_MIN_SCORE) -> QualityReport:
    text = text or ""
    stripped = text.strip()
    chars = len(stripped)
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    unique_ratio = (len(set(lines)) / len(lines)) if lines else 0.0
    link_ratio = min(1.0, link_text_chars / chars) if chars else 1.0
    reasons: list[str] = []
    # Japanese text has few spaces; count characters, not words, for length.
    length_score = min(1.0, chars / 1200)
    if chars < 200:
        reasons.append("short_text")
    if unique_ratio < 0.6 and len(lines) >= 5:
        reasons.append("repetitive_lines")
    if link_ratio > 0.5:
        reasons.append("link_heavy")
    if not _WORD.search(stripped):
        reasons.append("no_words")
    if chars < 600 and _BOILERPLATE.search(stripped):
        reasons.append("interstitial_or_block_page")
    score = (0.55 * length_score + 0.25 * unique_ratio + 0.20 * (1.0 - link_ratio))
    if chars < 80:
        # Fragments such as "Loading..." are never a usable page body.
        reasons.append("fragment")
        score *= 0.5 * chars / 80
    if "interstitial_or_block_page" in reasons:
        score *= 0.3
    if "no_words" in reasons:
        score = 0.0
    score = round(max(0.0, min(1.0, score)), 3)
    return QualityReport(score=score, ok=score >= min_score and chars > 0, chars=chars,
                         lines=len(lines), unique_line_ratio=round(unique_ratio, 3),
                         link_text_ratio=round(link_ratio, 3), reasons=reasons)
