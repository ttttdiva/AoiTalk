"""One non-renewable Sakana Code launch grant shared by both models."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re
import sqlite3
import time
import uuid

import httpx

from src.security.field_crypto import decrypt_text, encrypt_text
from src.services.agent_storage import data_root
from src.services.sakana_code_cli import cli_available

API = "https://api.sakana.ai/v1"
MODELS = ("fugu-max", "sakana-namazu")
LIMIT = 9_500_000
MARGIN = 500_000
MAX_OUTPUT = 8192
# Rounded up over both published price schedules, no cache discount.
INPUT_RATE = 2
OUTPUT_RATE = 6


class CreditUnavailable(Exception):
    pass


def _path():
    return data_root() / "provider_usage" / "sakana-code.sqlite3"


@contextmanager
def _transaction(*, create=False):
    path = _path()
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        raise CreditUnavailable("Sakana Code の付与記録がありません。")
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        yield db


def _read(db):
    row = db.execute("SELECT * FROM grant_state WHERE id=1").fetchone()
    if not row:
        raise CreditUnavailable("Sakana Code 未接続")
    return row


@dataclass(frozen=True)
class ConsoleGrant:
    """Operator observation from the signed-in Console's key and billing pages."""
    masked_key: str
    granted_on: date
    expires_on: date
    grant_micros: int
    purchased_micros: int
    auto_recharge: bool

    def verify(self, key: str) -> datetime:
        zone = timezone(timedelta(hours=9))
        today = datetime.now(zone).date()
        expiry = datetime.combine(self.expires_on, datetime.min.time(), zone)
        if (not re.fullmatch(r"fish_[a-zA-Z0-9]{4}\.\.\.[a-zA-Z0-9]{4}", self.masked_key)
                or self.masked_key != key[:9] + "..." + key[-4:]
                or self.granted_on != today or not 28 <= (self.expires_on - today).days <= 31
                or self.grant_micros != LIMIT + MARGIN or type(self.purchased_micros) is not int
                or self.purchased_micros != 0 or self.auto_recharge is not False
                or _balance(key, console_verified=True) != self.grant_micros):
            raise CreditUnavailable("公式の付与明細と API キー・残高が一致しません。")
        return expiry


_CONSOLE = "console-v1:"


def _aad(owner, expiry):
    return f"sakana_code:console-v1:{owner}:{int(expiry)}"


def _key(row):
    if row["secret"].startswith(_CONSOLE):
        return decrypt_text(row["secret"][len(_CONSOLE):], aad=_aad(row["owner"], row["expiry"]))
    return decrypt_text(row["secret"], aad="sakana_code:" + row["owner"])


def bind_grant(owner_user_id: str, api_key: str, expires_at: datetime | ConsoleGrant):
    """Bind a CLI receipt or independently verified console grant exactly once."""
    console = isinstance(expires_at, ConsoleGrant)
    if console:
        expires_at = expires_at.verify(api_key)
    if (not owner_user_id.strip() or not api_key.strip() or expires_at.tzinfo is None
            or not time.time() < expires_at.timestamp() <= time.time() + 32 * 86400):
        raise CreditUnavailable("付与情報を確認できません。")
    if console:
        secret = _CONSOLE + encrypt_text(api_key, aad=_aad(owner_user_id, expires_at.timestamp()))
    else:
        secret = encrypt_text(api_key, aad="sakana_code:" + owner_user_id)
    with _transaction(create=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS grant_state(
            id INTEGER PRIMARY KEY CHECK(id=1), owner TEXT NOT NULL, secret TEXT NOT NULL,
            expiry REAL NOT NULL, remaining INTEGER NOT NULL CHECK(remaining BETWEEN 0 AND 9500000),
            observed REAL, balance INTEGER, fugu_bound INTEGER, namazu_bound INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS holds(
            id TEXT PRIMARY KEY, amount INTEGER NOT NULL, model TEXT NOT NULL)""")
        if db.execute("SELECT 1 FROM grant_state").fetchone():
            raise CreditUnavailable("登録済みの付与枠は上書きできません。")
        db.execute("INSERT INTO grant_state(id,owner,secret,expiry,remaining) VALUES(1,?,?,?,?)",
                   (owner_user_id, secret, expires_at.timestamp(), LIMIT))
    refresh_balance()


def _fetch(key, endpoint):
    res = httpx.get(f"{API}/{endpoint}", headers={"Authorization": f"Bearer {key}",
                    "X-Sakana-Include-Model-Metadata": "true"}, timeout=8, trust_env=False)
    res.raise_for_status()
    return res.json()


def _balance(key, *, console_verified=False):
    usage = _fetch(key, "usage")
    plan = usage.get("pay_as_you_go")
    # The documented CLI response only reports a total. Never infer its
    # origin from that amount. Explicit contrary or partial data still blocks.
    if not isinstance(plan, dict):
        raise CreditUnavailable("残高不明")
    total_only = console_verified and set(plan) == {"available_amount_micro_usd"}
    if not total_only and (plan.get("auto_recharge_enabled") is not False
                           or type(plan.get("purchased_amount_micro_usd")) is not int
                           or plan["purchased_amount_micro_usd"] != 0
                           or plan.get("launch_grant_only") is not True):
        raise CreditUnavailable("初回付与専用・自動購入なしを確認できません。")
    amount = plan.get("available_amount_micro_usd")
    if usage.get("billing_mode") != "payasyougo" or type(amount) is not int or not 0 <= amount <= LIMIT + MARGIN:
        raise CreditUnavailable("専用の付与残高を確認できません。")
    return amount


def _observe(key, row):
    models = _fetch(key, "models")["data"]
    bounds = {}
    for model in MODELS:
        windows = [m.get("context_window") for m in models if m.get("id") == model]
        if len(windows) == 1 and type(windows[0]) is int and 0 < windows[0] <= 2_000_000:
            bounds[model] = windows[0] * INPUT_RATE + MAX_OUTPUT * OUTPUT_RATE
    amount = _balance(key, console_verified=row["secret"].startswith(_CONSOLE))
    with _transaction() as db:
        current = _read(db)
        if current["secret"] != row["secret"]:
            raise CreditUnavailable("登録情報が変わりました。")
        previous = current["balance"]
        if previous is not None and amount > previous:
            raise CreditUnavailable("残高が増加したため付与分を識別できません。")
        db.execute("""UPDATE grant_state SET balance=?, observed=?, fugu_bound=?, namazu_bound=?,
            remaining=min(remaining,?) WHERE id=1""",
                   (amount, time.time(), bounds.get(MODELS[0]), bounds.get(MODELS[1]), max(0, amount - MARGIN)))
    return amount, bounds


def refresh_balance():
    if not _path().is_file():
        return
    try:
        with _transaction() as db:
            row = _read(db)
        if row["expiry"] > time.time() and row["remaining"]:
            _observe(_key(row), row)
    except Exception:
        try:
            with _transaction() as db:
                db.execute("UPDATE grant_state SET observed=NULL")
        except (sqlite3.Error, CreditUnavailable):
            pass


def _iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value else None


def sakana_code_quota(config):
    result = dict(limit_usd=LIMIT / 1e6, available_usd=None, observed_at=None,
                  expires_at=None, admissible=False, reason="Sakana Code の付与未確認")
    try:
        with _transaction() as db:
            row = _read(db)
        now = time.time()
        result.update(observed_at=_iso(row["observed"]), expires_at=_iso(row["expiry"]))
        if now + 900 >= row["expiry"]:
            result.update(reason="付与期限切れ、または終了間近", available_usd=0)
        elif not row["observed"] or not 0 <= now - row["observed"] < 900:
            result.update(reason="最新の付与残高が不明です。")
        else:
            result.update(available_usd=row["remaining"] / 1e6)
            result["models"] = [m for m, bound in zip(MODELS, (row["fugu_bound"], row["namazu_bound"]))
                                if bound and row["remaining"] >= bound]
            if not row["fugu_bound"] and not row["namazu_bound"]:
                result.update(reason="モデルの入力上限を確認できません。")
            elif not result["models"]:
                result.update(reason="送信に必要な付与残高が不足しています。")
            elif not cli_available():
                result.update(reason="Sakana Code CLI 未導入")
            else:
                result.update(admissible=True, reason="Sakana Code 初回付与分")
    except (CreditUnavailable, sqlite3.Error, OSError, ValueError):
        pass
    return result


def sakana_code_ready(config, model=None):
    state = sakana_code_quota(config)
    return state["admissible"] and (model is None or model in state["models"])


def reserve(owner, model, max_cost=None, max_tokens=None):
    if model not in MODELS:
        raise CreditUnavailable("対象外のモデルです。")
    with _transaction() as db:
        row = _read(db)
        if row["owner"] != str(owner) or row["expiry"] <= time.time() + 900:
            raise CreditUnavailable("所有者または期限を確認できません。")
    key = _key(row)
    amount, bounds = _observe(key, row)
    if model not in bounds:
        raise CreditUnavailable("入力上限が不明です。")
    output = min(MAX_OUTPUT, max_tokens if max_tokens is not None else MAX_OUTPUT)
    if output <= 0:
        raise CreditUnavailable("出力予算がありません。")
    bound = bounds[model] - (MAX_OUTPUT - output) * OUTPUT_RATE
    if max_cost is not None and bound > max_cost:
        raise CreditUnavailable("工程の予算を超過します。")
    receipt = uuid.uuid4().hex
    with _transaction() as db:
        current = _read(db)
        if (current["secret"] != row["secret"] or current["expiry"] <= time.time() + 900
                or not current["observed"]):
            raise CreditUnavailable("付与情報が変わりました。")
        room = min(current["remaining"], max(0, amount - MARGIN))
        if room >= bound:
            db.execute("UPDATE grant_state SET remaining=?", (room - bound,))
            db.execute("INSERT INTO holds VALUES(?,?,?)", (receipt, bound, model))
            return key, receipt, output
    raise CreditUnavailable("安全に予約できる付与残高が不足しています。")


def settle(receipt, input_tokens, output_tokens):
    if any(type(v) is not int or v < 0 for v in (input_tokens, output_tokens)):
        raise CreditUnavailable("利用量が不明です。")
    cost = input_tokens * INPUT_RATE + output_tokens * OUTPUT_RATE
    with _transaction() as db:
        hold = db.execute("SELECT amount FROM holds WHERE id=?", (receipt,)).fetchone()
        if not hold or cost > hold["amount"]:
            raise CreditUnavailable("予約と利用量が一致しません。")
        db.execute("DELETE FROM holds WHERE id=?", (receipt,))
        db.execute("""UPDATE grant_state SET remaining=min(remaining+?,max(0,balance-?))""", (hold["amount"] - cost, MARGIN))
