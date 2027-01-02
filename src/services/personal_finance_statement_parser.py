"""明細 CSV（マネーフォワード ME / Moneytree）の厳格な解析。純粋関数のみ。

ファイル I/O・ネットワーク・推測はしない。読めない値は空のままにして理由コードを
付け、本人が画面で直すか除外する。行ごとに元ファイルの行番号とバイト範囲を持ち、
出典として台帳まで引き継ぐ。

- マネーフォワード ME: 公開ヘルプに載る 10 列の完全一致。
- Moneytree: 実ファイルの列は未確認のため、列名の別名表で対応させ、足りなければ
  ``needs_mapping`` を返して本人が列を対応させる。
"""

from __future__ import annotations

import csv
import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from uuid import NAMESPACE_URL, UUID, uuid5

from .personal_finance_contracts import (
    FinanceInputError,
    MAX_ACCOUNT_ALIAS_LENGTH,
    MAX_AMOUNT_MINOR,
    MAX_CATEGORY_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_MEMO_LENGTH,
)
from .personal_finance_matching import normalize_text

PARSER_VERSION = "statement_csv_v1"
PROVIDER_ME = "mf_me_csv"
PROVIDER_MONEYTREE = "moneytree_csv"
PROVIDER_AUTO = "auto"
PROVIDERS = (PROVIDER_ME, PROVIDER_MONEYTREE)
MAX_STATEMENT_ROWS = 10_000
MAX_COLUMNS = 64

FLAG_CALC_EXCLUDED = "calc_excluded"
FLAG_TRANSFER = "transfer"
#: 本人が値を直さないと登録できない理由。
BLOCKING_REASONS = frozenset({
    "date_invalid", "amount_invalid", "amount_zero", "amount_ambiguous",
    "kind_unresolved", "refund_suspected", "account_missing", "account_too_long",
    "column_mismatch", "duplicate_external_id", "calc_flag_invalid", "transfer_flag_invalid",
})

ME_HEADER = ("計算対象", "日付", "内容", "金額(円)", "保有金融機関", "大項目", "中項目", "メモ", "振替", "ID")
_ME_INCOME_CATEGORY = "収入"

MAPPING_FIELDS = ("date", "description", "amount", "deposit", "withdrawal", "account", "category", "memo")
_MONEYTREE_ALIASES: dict[str, tuple[str, ...]] = {
    "date": ("日付", "取引日"),
    "description": ("摘要", "内容", "説明"),
    "amount": ("金額",),
    "deposit": ("入金額",),
    "withdrawal": ("出金額",),
    "account": ("口座", "口座名", "金融機関"),
    "category": ("カテゴリ", "カテゴリー"),
    "memo": ("メモ",),
}

_ROW_NAMESPACE = uuid5(NAMESPACE_URL, "aoitalk:personal-finance:import-row:v1")
_DATE_RE = re.compile(r"^(?P<y>\d{4})\s*[-/.年]\s*(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})\s*日?$")
_AMOUNT_RE = re.compile(r"^(?P<sign>[+\-])?(?P<num>\d{1,3}(?:,\d{3})+|\d+)$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


@dataclass(frozen=True)
class StatementRow:
    line_no: int
    byte_start: int
    byte_end: int
    cells: Mapping[str, str]
    occurred_on: str | None
    kind: str | None
    amount_minor: int | None
    signed_amount: int | None
    currency: str
    account_alias: str | None
    category: str | None
    description: str | None
    memo: str | None
    external_id: str | None
    flags: tuple[str, ...]
    review_reasons: tuple[str, ...]
    identity_key: str = ""


@dataclass(frozen=True)
class ParsedStatement:
    provider: str
    encoding: str
    headers: tuple[str, ...]
    column_map: Mapping[str, str]
    rows: tuple[StatementRow, ...] = ()
    needs_mapping: bool = False
    missing_fields: tuple[str, ...] = field(default=())


def statement_row_ref(owner_user_id: UUID, provider: str, account_alias: str | None, identity_key: str) -> UUID:
    """本人・取込元・口座・行の同一性から決まる参照。再取込でも同じ値になる。"""

    return uuid5(_ROW_NAMESPACE, f"{owner_user_id}|{provider}|{account_alias or ''}|{identity_key}")


def identity_token(identity_key: str) -> str:
    """出現番号を除いた同一性。外部IDだけの鍵はそのまま。"""

    token, separator, _number = identity_key.rpartition("|#")
    return token if separator else identity_key


def _occurrence_number(identity_key: str) -> tuple[str, int] | None:
    token, separator, number = identity_key.rpartition("|#")
    if not separator or not number.isdecimal():
        return None
    return token, int(number)


def _rightmost_prefix_overlap(prior: Sequence[str], new: Sequence[str]) -> tuple[int, int]:
    """新しい並びの先頭が、既存の並びの連続したどこかに一致する最長の長さと、その最も後ろの位置。

    明細の再出力は、前の期間の末尾に続くことが多い。同じ長さなら後ろの位置を採るので、
    先頭だけが欠ける再取込が、残っている別の行の出現番号を奪わない。
    """

    if not prior or not new:
        return 0, -1
    best_length, best_start = 0, -1
    low, high = 1, min(len(prior), len(new))
    while low <= high:
        length = (low + high) // 2
        found = _rightmost_window(prior, new[:length])
        if found >= 0:
            best_length, best_start = length, found
            low = length + 1
        else:
            high = length - 1
    return best_length, best_start


def _rightmost_window(prior: Sequence[str], window: Sequence[str]) -> int:
    """``window`` と完全一致する ``prior`` の開始位置のうち、最も後ろのもの。無ければ -1。"""

    length = len(window)
    size = len(prior)
    if length == 0 or length > size:
        return -1
    modulus_a, modulus_b, base = 1_000_000_007, 1_000_000_009, 911382323
    prior_codes = [int.from_bytes(hashlib.sha256(token.encode("utf-8")).digest()[:8], "big") for token in prior]
    window_codes = [int.from_bytes(hashlib.sha256(token.encode("utf-8")).digest()[:8], "big") for token in window]

    def mixed(codes: Sequence[int]) -> tuple[int, int]:
        hash_a = hash_b = 0
        for code in codes:
            hash_a = (hash_a * base + code) % modulus_a
            hash_b = (hash_b * base + code) % modulus_b
        return hash_a, hash_b

    target = mixed(window_codes)
    power_a = pow(base, length - 1, modulus_a)
    power_b = pow(base, length - 1, modulus_b)
    hash_a, hash_b = mixed(prior_codes[:length])
    found = -1
    if (hash_a, hash_b) == target and list(prior[:length]) == list(window):
        found = 0
    for start in range(1, size - length + 1):
        leaving = prior_codes[start - 1]
        entering = prior_codes[start + length - 1]
        hash_a = ((hash_a - leaving * power_a) * base + entering) % modulus_a
        hash_b = ((hash_b - leaving * power_b) * base + entering) % modulus_b
        if (hash_a, hash_b) == target and list(prior[start:start + length]) == list(window):
            found = start
    return found


def align_overlapping_identity_keys(new_keys: Sequence[str], prior_keys: Sequence[str]) -> list[str]:
    """重なる期間の再取込で、同じ行は同じ同一性を引き継ぎ、ずれて見えている別の行は引き継がない。

    外部IDだけの鍵はファイル内の出現番号を持たないので、そのまま使う。出現番号つきの鍵は、
    新しいファイルの先頭が既存の並びと連続して一致する範囲だけ既存の鍵を使う。一致しない行は、
    既存の出現番号の続きを振り、別の取引の番号を上書きしない。
    """

    new_list = list(new_keys)
    prior_list = list(prior_keys)
    length, start = _rightmost_prefix_overlap(
        [identity_token(key) for key in prior_list],
        [identity_token(key) for key in new_list],
    )
    highest: dict[str, int] = {}
    for key in prior_list:
        occurred = _occurrence_number(key)
        if occurred is not None:
            token, number = occurred
            highest[token] = max(highest.get(token, 0), number)
    aligned = list(new_list)
    for offset in range(length):
        aligned[offset] = prior_list[start + offset]
        occurred = _occurrence_number(aligned[offset])
        if occurred is not None:
            token, number = occurred
            highest[token] = max(highest.get(token, 0), number)
    for index in range(length, len(aligned)):
        occurred = _occurrence_number(new_list[index])
        if occurred is None:
            continue
        token, _number = occurred
        number = highest.get(token, 0) + 1
        highest[token] = number
        aligned[index] = f"{token}|#{number}"
    return aligned


def assign_row_identity_keys(
    rows: Sequence[StatementRow], prior_by_account: Mapping[str, Sequence[str]]
) -> list[str]:
    """口座ごとに重なりを揃える。別口座の同じ摘要は同じ行にしない。"""

    groups: dict[str, list[int]] = {}
    for index, row in enumerate(rows):
        groups.setdefault(row.account_alias or "", []).append(index)
    assigned = [row.identity_key for row in rows]
    for account, indexes in groups.items():
        aligned = align_overlapping_identity_keys(
            [rows[index].identity_key for index in indexes],
            prior_by_account.get(account, ()),
        )
        for index, key in zip(indexes, aligned):
            assigned[index] = key
    return assigned


def _normalize_header(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def decode_statement(data: bytes) -> tuple[str, int]:
    """``(encoding, 先頭の BOM のバイト数)``。UTF-8 を厳格に試し、だめなら cp932。"""

    if data.startswith(b"\xef\xbb\xbf"):
        try:
            data[3:].decode("utf-8")
        except UnicodeDecodeError:
            raise FinanceInputError("statement_encoding_unsupported") from None
        return "utf-8-sig", 3
    for encoding in ("utf-8", "cp932"):
        try:
            data.decode(encoding)
        except UnicodeDecodeError:
            continue
        return encoding, 0
    raise FinanceInputError("statement_encoding_unsupported")


def codec_of(encoding: str) -> str:
    return "utf-8" if encoding == "utf-8-sig" else encoding


def _records(data: bytes, encoding: str, bom: int):
    """CSV の論理行ごとに ``(物理行番号, バイト開始, バイト終了, セル)`` を返す。"""

    raw_lines = data[bom:].splitlines(keepends=True)
    offsets = [bom]
    for line in raw_lines:
        offsets.append(offsets[-1] + len(line))
    codec = codec_of(encoding)
    reader = csv.reader((line.decode(codec) for line in raw_lines), strict=True)
    consumed = 0
    while True:
        try:
            cells = next(reader)
        except StopIteration:
            return
        except csv.Error:
            raise FinanceInputError("statement_malformed_csv") from None
        start, consumed = consumed, reader.line_num
        if not cells or all(not cell.strip() for cell in cells):
            continue
        end = offsets[consumed]
        # 出典の範囲には行末の改行を含めない。
        while end > offsets[start] and data[end - 1:end] in (b"\n", b"\r"):
            end -= 1
        yield start + 1, offsets[start], end, cells


def _clean(value: str | None) -> str:
    return _CONTROL_RE.sub(" ", value or "").strip()


def _bounded(value: str, limit: int, reason: str, reasons: list[str]) -> str | None:
    if not value:
        return None
    if len(value) > limit:
        reasons.append(reason)
        return value[:limit].strip()
    return value


def _parse_date(value: str, reasons: list[str]) -> str | None:
    match = _DATE_RE.match(unicodedata.normalize("NFKC", value).strip())
    if match:
        try:
            return date(int(match["y"]), int(match["m"]), int(match["d"])).isoformat()
        except ValueError:
            pass
    reasons.append("date_invalid")
    return None


def parse_signed_yen(value: str) -> int | None:
    """符号つきの円の整数。小数・指数・曖昧な表記は ``None``。"""

    text = unicodedata.normalize("NFKC", value or "").strip()
    text = text.replace("−", "-").replace("¥", "").replace("円", "").strip()
    match = _AMOUNT_RE.match(text.replace(" ", ""))
    if not match:
        return None
    amount = int(match["num"].replace(",", ""))
    if amount > MAX_AMOUNT_MINOR:
        return None
    return -amount if match["sign"] == "-" else amount


def _account(value: str, default: str | None, reasons: list[str]) -> str | None:
    alias = _clean(value) or _clean(default)
    if not alias:
        reasons.append("account_missing")
        return None
    if len(alias) > MAX_ACCOUNT_ALIAS_LENGTH:
        reasons.append("account_too_long")
        return None
    return alias


def _me_row(cells: Mapping[str, str], reasons: list[str], flags: list[str], default_account: str | None) -> dict:
    calc = _clean(cells.get("計算対象"))
    if calc == "0":
        flags.append(FLAG_CALC_EXCLUDED)
    elif calc != "1":
        reasons.append("calc_flag_invalid")
    transfer = _clean(cells.get("振替"))
    if transfer == "1":
        flags.append(FLAG_TRANSFER)
    elif transfer != "0":
        reasons.append("transfer_flag_invalid")
    occurred_on = _parse_date(cells.get("日付", ""), reasons)
    signed = parse_signed_yen(cells.get("金額(円)", ""))
    major, minor = _clean(cells.get("大項目")), _clean(cells.get("中項目"))
    kind = None
    if signed is None:
        reasons.append("amount_invalid")
    elif signed == 0:
        reasons.append("amount_zero")
    elif signed < 0:
        kind = "expense"
    elif major == _ME_INCOME_CATEGORY:
        kind = "income"
    else:
        # 収入以外の分類の入金は返金の可能性がある。種類は本人が選ぶ。
        reasons.append("refund_suspected")
    category = "/".join(part for part in (major, minor) if part)
    return {
        "occurred_on": occurred_on,
        "kind": kind,
        "signed_amount": signed,
        "account_alias": _account(cells.get("保有金融機関", ""), default_account, reasons),
        "category": _bounded(category, MAX_CATEGORY_LENGTH, "category_truncated", reasons),
        "description": _bounded(_clean(cells.get("内容")), MAX_DESCRIPTION_LENGTH, "description_truncated", reasons),
        "memo": _bounded(_clean(cells.get("メモ")), MAX_MEMO_LENGTH, "memo_truncated", reasons),
        "external_id": _clean(cells.get("ID")) or None,
    }


def _moneytree_row(
    cells: Mapping[str, str], column_map: Mapping[str, str], reasons: list[str], flags: list[str],
    default_account: str | None,
) -> dict:
    def cell(name: str) -> str:
        header = column_map.get(name)
        return cells.get(header, "") if header else ""

    occurred_on = _parse_date(cell("date"), reasons)
    signed: int | None = None
    if column_map.get("amount"):
        signed = parse_signed_yen(cell("amount"))
        if signed is None:
            reasons.append("amount_invalid")
    else:
        deposit_text, withdrawal_text = _clean(cell("deposit")), _clean(cell("withdrawal"))
        deposit = parse_signed_yen(deposit_text) if deposit_text else 0
        withdrawal = parse_signed_yen(withdrawal_text) if withdrawal_text else 0
        if deposit is None or withdrawal is None or deposit < 0 or withdrawal < 0:
            reasons.append("amount_invalid")
        elif deposit and withdrawal:
            reasons.append("amount_ambiguous")
        else:
            signed = deposit if deposit else -withdrawal
    kind = None
    if signed == 0:
        reasons.append("amount_zero")
    elif signed is not None:
        kind = "income" if signed > 0 else "expense"
    category = _clean(cell("category"))
    if category == "振替":
        flags.append(FLAG_TRANSFER)
    return {
        "occurred_on": occurred_on,
        "kind": kind,
        "signed_amount": signed,
        "account_alias": _account(cell("account"), default_account, reasons),
        "category": _bounded(category, MAX_CATEGORY_LENGTH, "category_truncated", reasons),
        "description": _bounded(_clean(cell("description")), MAX_DESCRIPTION_LENGTH, "description_truncated", reasons),
        "memo": _bounded(_clean(cell("memo")), MAX_MEMO_LENGTH, "memo_truncated", reasons),
        "external_id": None,
    }


def _moneytree_mapping(
    headers: Sequence[str], column_map: Mapping[str, str] | None, default_account: str | None
) -> tuple[dict[str, str], tuple[str, ...]]:
    mapping: dict[str, str] = {}
    for name, aliases in _MONEYTREE_ALIASES.items():
        found = next((alias for alias in aliases if alias in headers), None)
        if found:
            mapping[name] = found
    for name, header in (column_map or {}).items():
        if name not in MAPPING_FIELDS or not isinstance(header, str):
            raise FinanceInputError("statement_column_map_invalid")
        normalized = _normalize_header(header)
        if not normalized:
            mapping.pop(name, None)
            continue
        if normalized not in headers:
            raise FinanceInputError("statement_column_map_invalid")
        mapping[name] = normalized
    # 本人が入金・出金の2列を指定したときは、自動で見つけた金額列を使わない。
    explicit = set(column_map or {})
    if explicit & {"deposit", "withdrawal"} and "amount" not in explicit:
        mapping.pop("amount", None)
    missing = []
    if "date" not in mapping:
        missing.append("date")
    if "amount" not in mapping and not ({"deposit", "withdrawal"} <= set(mapping)):
        missing.append("amount")
    if "account" not in mapping and not _clean(default_account):
        missing.append("account")
    return mapping, tuple(missing)


def _identity_keys(rows: list[dict]) -> list[str]:
    """行の同一性。外部IDがあればそれを、無ければ内容と同じ内容の出現回数を使う。"""

    external = Counter(row["external_id"] for row in rows if row["external_id"])
    seen: Counter = Counter()
    keys = []
    for row in rows:
        identity = row["external_id"]
        if identity and external[identity] == 1:
            keys.append(f"id|{identity}")
            continue
        base = f"id|{identity}" if identity else "row|{}|{}|{}".format(
            row["occurred_on"] or "", row["signed_amount"], normalize_text(row["description"]))
        seen[base] += 1
        keys.append(f"{base}|#{seen[base]}")
    return keys


def parse_statement(
    data: bytes,
    *,
    provider: str = PROVIDER_AUTO,
    column_map: Mapping[str, str] | None = None,
    default_account_alias: str | None = None,
) -> ParsedStatement:
    if provider not in (PROVIDER_AUTO, *PROVIDERS):
        raise FinanceInputError("statement_provider_unsupported")
    if not isinstance(data, bytes) or not data:
        raise FinanceInputError("statement_empty")
    if b"\x00" in data:
        raise FinanceInputError("statement_malformed_csv")
    encoding, bom = decode_statement(data)
    iterator = _records(data, encoding, bom)
    try:
        _line, _start, _end, header_cells = next(iterator)
    except StopIteration:
        raise FinanceInputError("statement_empty") from None
    headers = tuple(_normalize_header(cell) for cell in header_cells)
    if len(headers) > MAX_COLUMNS or len({h for h in headers if h}) != len([h for h in headers if h]):
        raise FinanceInputError("statement_header_invalid")

    is_me = len(headers) == len(ME_HEADER) and set(headers) == set(ME_HEADER)
    if provider == PROVIDER_ME and not is_me:
        raise FinanceInputError("statement_header_mismatch")
    resolved = PROVIDER_ME if (provider == PROVIDER_ME or (provider == PROVIDER_AUTO and is_me)) else PROVIDER_MONEYTREE
    mapping: dict[str, str] = {}
    if resolved == PROVIDER_MONEYTREE:
        mapping, missing = _moneytree_mapping(headers, column_map, default_account_alias)
        if missing:
            return ParsedStatement(
                provider=resolved, encoding=encoding, headers=headers, column_map=mapping,
                needs_mapping=True, missing_fields=missing,
            )

    parsed: list[dict] = []
    for line_no, byte_start, byte_end, cells in iterator:
        if len(parsed) >= MAX_STATEMENT_ROWS:
            raise FinanceInputError("statement_too_many_rows")
        reasons: list[str] = []
        flags: list[str] = []
        if len(cells) != len(headers):
            reasons.append("column_mismatch")
        values = {header: (cells[index] if index < len(cells) else "") for index, header in enumerate(headers)}
        if resolved == PROVIDER_ME:
            row = _me_row(values, reasons, flags, default_account_alias)
        else:
            row = _moneytree_row(values, mapping, reasons, flags, default_account_alias)
        row.update(line_no=line_no, byte_start=byte_start, byte_end=byte_end, cells=values,
                   reasons=reasons, flags=flags)
        parsed.append(row)
    if not parsed:
        raise FinanceInputError("statement_empty")

    duplicated = {
        value for value, count in Counter(r["external_id"] for r in parsed if r["external_id"]).items()
        if count > 1
    }
    rows = []
    for row, identity_key in zip(parsed, _identity_keys(parsed)):
        reasons = row["reasons"]
        if row["external_id"] in duplicated:
            reasons.append("duplicate_external_id")
        signed = row["signed_amount"]
        rows.append(StatementRow(
            line_no=row["line_no"], byte_start=row["byte_start"], byte_end=row["byte_end"],
            cells=row["cells"], occurred_on=row["occurred_on"], kind=row["kind"],
            amount_minor=abs(signed) if signed else None, signed_amount=signed, currency="JPY",
            account_alias=row["account_alias"], category=row["category"],
            description=row["description"], memo=row["memo"], external_id=row["external_id"],
            flags=tuple(dict.fromkeys(row["flags"])), review_reasons=tuple(dict.fromkeys(reasons)),
            identity_key=identity_key,
        ))
    return ParsedStatement(
        provider=resolved, encoding=encoding, headers=headers, column_map=mapping, rows=tuple(rows),
    )
