"""Cross-process usage, quota reservation and cooldown state (SQLite, WAL).

Every cloud attempt is recorded at dispatch time, before the request leaves the
process, so a crash or a lost response still counts and can never be repeated
for the same ``request_id`` (OpenAI is metered).
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

_TRANSIENT = ("timeout", "http_5xx", "invalid_response", "http_529", "transport_failed")
_NOT_BILLED = (
    "http_400_invalid", "http_401", "http_403", "http_404", "http_422", "http_429",
    "http_5xx", "http_529", "skipped_privacy", "blocked", "refused", "invalid_request",
)
_PACIFIC_OFFSET = timedelta(hours=-8)


class QuotaDenied(Exception):
    def __init__(self, code: str, category: str = "quota") -> None:
        super().__init__(code)
        self.code = code
        self.category = category


@dataclass(frozen=True)
class QuotaPolicy:
    kind: str = "none"  # none | gemini | openai
    rpm: int = 0
    tpm: int = 0
    rpd: int = 0
    free_daily_tokens: int = 0
    allow_paid: bool = False
    paid_daily_request_cap: int = 0


def _pacific_day_start(now: float) -> float:
    # Pacific midnight without zoneinfo (not guaranteed on every Windows Python).
    # DST shifts the reset by one hour for part of the year, which only makes the
    # local count slightly more conservative than Google's; it is never looser.
    shifted = datetime.fromtimestamp(now, timezone.utc) + _PACIFIC_OFFSET
    start = shifted.replace(hour=0, minute=0, second=0, microsecond=0)
    return (start - _PACIFIC_OFFSET).timestamp()


def _utc_day_start(now: float) -> float:
    return datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _next_reset(provider: str, now: float) -> float:
    start = _pacific_day_start(now) if provider == "gemini" else _utc_day_start(now)
    return start + 86_400


class Ledger:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self.clock = clock

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3, isolation_level=None)) as db:
            try:
                db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """CREATE TABLE IF NOT EXISTS usage(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, request_id TEXT,
                    app_id TEXT, started REAL NOT NULL, tokens INTEGER NOT NULL, paid INTEGER NOT NULL DEFAULT 0,
                    outcome TEXT, finished REAL)"""
                )
                db.execute("CREATE INDEX IF NOT EXISTS usage_by_time ON usage(provider, started)")
                db.execute(
                    """CREATE UNIQUE INDEX IF NOT EXISTS usage_openai_request ON usage(request_id)
                    WHERE provider='openai' AND request_id IS NOT NULL"""
                )
                db.execute(
                    """CREATE TABLE IF NOT EXISTS holds(
                    provider TEXT PRIMARY KEY, until REAL NOT NULL, reason TEXT NOT NULL)"""
                )
                yield db
                db.execute("COMMIT")
            except BaseException:
                try:
                    db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    # -- cooldown -----------------------------------------------------------------

    def hold_remaining(self, provider: str) -> tuple[float, str]:
        """Seconds still held and the reason code, or ``(0, "")``. Read-only and fail-open."""
        try:
            if not self.path.is_file():
                return 0.0, ""
            with closing(sqlite3.connect(self.path, timeout=1)) as db:
                row = db.execute("SELECT until, reason FROM holds WHERE provider=?", (provider,)).fetchone()
        except sqlite3.Error:
            return 0.0, ""
        if not row:
            return 0.0, ""
        remaining = row[0] - self.clock()
        return (remaining, row[1]) if remaining > 0 else (0.0, "")

    def hold(self, provider: str, seconds: float, reason: str) -> None:
        try:
            with self._transaction() as db:
                self._set_hold(db, provider, self.clock() + seconds, reason)
        except sqlite3.Error:
            pass

    @staticmethod
    def _set_hold(db: sqlite3.Connection, provider: str, until: float, reason: str) -> None:
        db.execute(
            """INSERT INTO holds(provider, until, reason) VALUES(?,?,?)
            ON CONFLICT(provider) DO UPDATE SET
              reason=CASE WHEN excluded.until>=until THEN excluded.reason ELSE reason END,
              until=max(until, excluded.until)""",
            (provider, until, reason),
        )

    # -- reservation ----------------------------------------------------------------

    def begin(
        self,
        provider: str,
        request_id: str,
        app_id: str,
        estimate: int,
        policy: QuotaPolicy,
    ) -> tuple[int, str]:
        """Reserve one attempt. Returns ``(token, billing)``; ``billing`` is free/paid/none."""
        now = self.clock()
        billing = "none"
        with self._transaction() as db:
            db.execute("DELETE FROM usage WHERE started<?", (now - 3 * 86_400,))
            db.execute("DELETE FROM holds WHERE until<=?", (now,))
            if policy.kind != "none":
                held = db.execute("SELECT reason FROM holds WHERE provider=?", (provider,)).fetchone()
                if held:
                    category = {"quota_exhausted": "quota", "denied": "denied"}.get(held[0], "cooldown")
                    raise QuotaDenied("cooldown", category)
            if policy.kind == "gemini":
                self._check_gemini(db, now, estimate, policy)
            elif policy.kind == "openai":
                billing = self._check_openai(db, now, estimate, policy, request_id)
            try:
                cursor = db.execute(
                    "INSERT INTO usage(provider, request_id, app_id, started, tokens, paid) VALUES(?,?,?,?,?,?)",
                    (provider, request_id or None, app_id, now, estimate, 1 if billing == "paid" else 0),
                )
            except sqlite3.IntegrityError:
                raise QuotaDenied("openai_request_already_sent", "unavailable") from None
            return int(cursor.lastrowid), billing

    @staticmethod
    def _check_gemini(db: sqlite3.Connection, now: float, estimate: int, policy: QuotaPolicy) -> None:
        start = _pacific_day_start(now)
        daily, per_minute, tokens = db.execute(
            """SELECT count(*) FILTER (WHERE started>=?), count(*) FILTER (WHERE started>?),
            coalesce(sum(tokens) FILTER (WHERE started>?),0) FROM usage
            WHERE provider='gemini' AND started>=?""",
            (start, now - 60, now - 60, min(start, now - 60)),
        ).fetchone()
        if daily >= policy.rpd or per_minute + 1 > policy.rpm or tokens + estimate > policy.tpm:
            raise QuotaDenied("quota_exhausted")

    @staticmethod
    def _check_openai(
        db: sqlite3.Connection, now: float, estimate: int, policy: QuotaPolicy, request_id: str
    ) -> str:
        if request_id:
            sent = db.execute(
                "SELECT 1 FROM usage WHERE provider='openai' AND request_id=?", (request_id,)
            ).fetchone()
            if sent:
                raise QuotaDenied("openai_request_already_sent", "unavailable")
        start = _utc_day_start(now)
        used_tokens, paid_requests = db.execute(
            """SELECT coalesce(sum(tokens) FILTER (WHERE paid=0),0), count(*) FILTER (WHERE paid=1)
            FROM usage WHERE provider='openai' AND started>=?""",
            (start,),
        ).fetchone()
        if policy.free_daily_tokens > 0 and used_tokens + estimate <= policy.free_daily_tokens:
            return "free"
        if policy.allow_paid and policy.paid_daily_request_cap > 0:
            if paid_requests < policy.paid_daily_request_cap:
                return "paid"
            raise QuotaDenied("quota_exhausted")
        raise QuotaDenied("quota_exhausted" if policy.free_daily_tokens > 0 else "not_allowed", "quota" if policy.free_daily_tokens > 0 else "denied")

    def finish(
        self,
        provider: str,
        token: int,
        outcome: str,
        *,
        tokens: int | None = None,
        retry_after: float = 0.0,
        daily: bool = False,
    ) -> None:
        now = self.clock()
        try:
            with self._transaction() as db:
                row = db.execute("SELECT 1 FROM usage WHERE id=? AND outcome IS NULL", (token,)).fetchone()
                if not row:
                    return
                if tokens is not None:
                    actual = tokens
                elif outcome in _NOT_BILLED:
                    actual = 0
                else:
                    actual = None
                db.execute(
                    "UPDATE usage SET outcome=?, finished=?, tokens=coalesce(?, tokens) WHERE id=?",
                    (outcome, now, actual, token),
                )
                if outcome == "ok":
                    return
                until, reason = self._hold_for(db, provider, outcome, now, retry_after, daily)
                if until:
                    self._set_hold(db, provider, until, reason)
        except sqlite3.Error:
            return

    @staticmethod
    def _hold_for(
        db: sqlite3.Connection, provider: str, outcome: str, now: float, retry_after: float, daily: bool
    ) -> tuple[float, str]:
        if outcome in ("http_401", "http_403"):
            return now + 3600, "denied"
        if outcome == "http_404":
            return now + 3600, "unavailable"
        if outcome == "quota_insufficient":
            return _next_reset(provider, now), "quota_exhausted"
        if outcome in ("http_429", "http_529"):
            until = _next_reset(provider, now) if daily else now + 60
            if retry_after > 0:
                until = max(until if daily else now, now + min(retry_after, 3600))
            return until, "quota_exhausted" if daily or outcome == "http_429" else "cooldown"
        if outcome in _TRANSIENT or outcome == "torchcast_not_running":
            if outcome == "torchcast_not_running":
                return now + 30, "not_running"
            rows = db.execute(
                """SELECT outcome FROM usage WHERE provider=? AND finished>=?
                ORDER BY finished DESC, id DESC LIMIT 3""",
                (provider, now - 300),
            ).fetchall()
            if len(rows) == 3 and all(r[0] in _TRANSIENT for r in rows):
                return now + 600, "cooldown"
        return 0.0, ""

    # -- inspection -----------------------------------------------------------------

    def snapshot(self) -> dict:
        if not self.path.is_file():
            return {"holds": {}, "today": {}}
        now = self.clock()
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db:
                holds = {
                    p: {"seconds": round(u - now), "reason": r}
                    for p, u, r in db.execute("SELECT provider, until, reason FROM holds WHERE until>?", (now,))
                }
                today = {
                    p: {"requests": n, "tokens": t}
                    for p, n, t in db.execute(
                        "SELECT provider, count(*), coalesce(sum(tokens),0) FROM usage WHERE started>=? GROUP BY provider",
                        (_utc_day_start(now),),
                    )
                }
        except sqlite3.Error:
            return {"holds": {}, "today": {}, "error": "ledger_unreadable"}
        return {"holds": holds, "today": today}
