"""明細の照合（純粋関数と、本人ごとの照合用 HMAC）。

照合の候補は、通貨・方向・金額が完全一致し、日付の差が ``MAX_DATE_DISTANCE`` 日
以内の行だけ。点数と理由コードを返し、重複の「疑い」を示すだけで自動で受理・
破棄はしない。

``match_key`` は本人ごとの HMAC（通貨・方向・金額・日付）で、行の中身を復号せずに
候補を SQL で絞るためのもの。平文の金額や日付は列に残さない。
"""

from __future__ import annotations

import hashlib
import hmac
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

from ..security import field_crypto

MAX_DATE_DISTANCE = 3
LIKELY_SCORE = 5
POSSIBLE_SCORE = 3
DESCRIPTION_SIMILARITY = 0.5
#: 同じ外部IDは点数に関係なく同一とみなす。
EXTERNAL_ID_SCORE = 100

STATUS_NEW = "new"
STATUS_POSSIBLE = "possible_duplicate"
STATUS_LIKELY = "likely_duplicate"
STATUS_ALREADY = "already_registered"

_MATCH_KEY_DOMAIN = b"aoitalk:personal-finance:match-key:v1"


@dataclass(frozen=True)
class MatchFacts:
    """照合に使う事実だけ。取れない項目は ``None``。"""

    occurred_on: date
    kind: str
    amount_minor: int
    currency: str
    account_alias: str | None = None
    description: str | None = None
    external_id: str | None = None
    provider: str | None = None


@dataclass(frozen=True)
class MatchScore:
    score: int
    reasons: tuple[str, ...]

    @property
    def status(self) -> str:
        return classify(self.score)


def classify(score: int) -> str:
    if score >= LIKELY_SCORE:
        return STATUS_LIKELY
    if score >= POSSIBLE_SCORE:
        return STATUS_POSSIBLE
    return STATUS_NEW


def normalize_text(value: str | None) -> str:
    """NFKC + 大文字小文字の畳み込み。空白と記号は落とす。"""

    if not value:
        return ""
    folded = unicodedata.normalize("NFKC", value).casefold()
    return "".join(ch for ch in folded if unicodedata.category(ch)[0] in {"L", "N"})


def _bigrams(value: str) -> set[str]:
    if len(value) < 2:
        return {value} if value else set()
    return {value[index:index + 2] for index in range(len(value) - 1)}


def description_similarity(left: str | None, right: str | None) -> float:
    a, b = _bigrams(normalize_text(left)), _bigrams(normalize_text(right))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def score_match(left: MatchFacts, right: MatchFacts) -> MatchScore | None:
    """候補でなければ ``None``。候補なら点数と理由コード。"""

    if (left.currency, left.kind, left.amount_minor) != (right.currency, right.kind, right.amount_minor):
        return None
    distance = abs((left.occurred_on - right.occurred_on).days)
    if distance > MAX_DATE_DISTANCE:
        return None
    reasons = ["amount_exact"]
    if distance == 0:
        score, code = 3, "date_same"
    elif distance == 1:
        score, code = 2, "date_within_1d"
    else:
        score, code = 1, "date_within_3d"
    reasons.append(code)
    if left.account_alias and right.account_alias and (
        normalize_text(left.account_alias) == normalize_text(right.account_alias)
    ):
        score += 2
        reasons.append("account_same")
    if description_similarity(left.description, right.description) >= DESCRIPTION_SIMILARITY:
        score += 2
        reasons.append("description_similar")
    if left.external_id and left.external_id == right.external_id and left.provider == right.provider:
        score = EXTERNAL_ID_SCORE
        reasons.append("external_id_same")
    return MatchScore(score, tuple(reasons))


def match_key(
    owner_user_id: UUID, *, currency: str, kind: str, amount_minor: int, occurred_on: date
) -> str:
    derived = hmac.new(field_crypto.get_data_key(), _MATCH_KEY_DOMAIN, hashlib.sha256).digest()
    message = f"{owner_user_id}|{currency}|{kind}|{amount_minor}|{occurred_on.isoformat()}"
    return hmac.new(derived, message.encode("utf-8"), hashlib.sha256).hexdigest()


def facts_key(owner_user_id: UUID, facts: MatchFacts) -> str:
    return match_key(
        owner_user_id, currency=facts.currency, kind=facts.kind,
        amount_minor=facts.amount_minor, occurred_on=facts.occurred_on,
    )


def neighbor_keys(owner_user_id: UUID, facts: MatchFacts) -> tuple[str, ...]:
    """照合の対象日（±``MAX_DATE_DISTANCE``）の鍵。"""

    keys = []
    for offset in range(-MAX_DATE_DISTANCE, MAX_DATE_DISTANCE + 1):
        try:
            day = facts.occurred_on + timedelta(days=offset)
        except OverflowError:
            continue
        keys.append(match_key(
            owner_user_id, currency=facts.currency, kind=facts.kind,
            amount_minor=facts.amount_minor, occurred_on=day,
        ))
    return tuple(keys)


def chunked(values: Iterable, size: int = 500):
    """``IN`` 句を分割する。"""

    batch = []
    for value in values:
        batch.append(value)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
