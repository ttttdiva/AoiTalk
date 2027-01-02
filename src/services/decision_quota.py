"""Gemini Decision request reservations, shared across local AoiTalk processes."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .agent_storage import data_root

_PACIFIC = ZoneInfo("America/Los_Angeles")
_LOW_PRIORITY = {"search_rank"}
_TRANSIENT = {"http_5xx", "timeout", "invalid_response"}
AUTH_WARNING = "Gemini Decision のキーが拒否されています"
_log = logging.getLogger(__name__)


class QuotaDenied(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _midnights(now: float) -> tuple[float, float]:
    start = datetime.fromtimestamp(now, _PACIFIC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


class DecisionQuotaLedger:
    """Count attempts at dispatch. Keep estimates if the response never arrives."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        clock=time.time,
        notify=_log.warning,
        rpm: int = 180,
        tpm: int = 45_000,
        rpd: int = 9_000,
    ):
        self.path = path or data_root() / "provider_usage" / "gemini-decision.sqlite3"
        self.clock = clock
        self.notify = notify
        self.rpm, self.tpm, self.rpd = rpm, tpm, rpd

    @contextmanager
    def _transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS requests(
                id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT, shape TEXT,
                started REAL, tokens INTEGER, outcome TEXT, finished REAL)""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS by_time ON requests(project, started)"
            )
            db.execute("""CREATE TABLE IF NOT EXISTS holds(
                project TEXT, scope TEXT, until REAL, PRIMARY KEY(project, scope))""")
            db.execute("""CREATE TABLE IF NOT EXISTS refusals(
                project TEXT, day REAL, reason TEXT, n INTEGER, last REAL,
                PRIMARY KEY(project, day, reason))""")
            yield db

    @staticmethod
    def _counts(db, project, now):
        start, _ = _midnights(now)
        return db.execute(
            """SELECT count(*) FILTER (WHERE started>=?),
            count(*) FILTER (WHERE started>?), coalesce(sum(tokens) FILTER (WHERE started>?),0)
            FROM requests WHERE project=? AND started>=?""",
            (start, now - 60, now - 60, project, min(start, now - 60)),
        ).fetchone()

    @staticmethod
    def _refused(db, project, now, reason):
        db.execute(
            """INSERT INTO refusals VALUES(?,?,?,1,?)
            ON CONFLICT(project,day,reason) DO UPDATE SET n=n+1,last=excluded.last""",
            (project, _midnights(now)[0], reason, now),
        )

    def reserve(
        self, api_key: str, purpose: str, shape: str, estimated_tokens: int
    ) -> int:
        project = _digest(api_key)[:8]
        scope = _digest(purpose + "\0" + shape)
        with self._transaction() as db:
            now = self.clock()
            start, _ = _midnights(now)
            db.execute("DELETE FROM holds WHERE until<=?", (now,))
            db.execute("DELETE FROM requests WHERE started<?", (min(start, now - 300),))
            db.execute("DELETE FROM refusals WHERE day<?", (start,))
            if db.execute(
                "SELECT 1 FROM holds WHERE project=? AND scope IN ('all','auth',?)",
                (project, scope),
            ).fetchone():
                code = "skipped_cooldown"
            else:
                daily, rpm, tpm = self._counts(db, project, now)
                factor = 9 if purpose in _LOW_PRIORITY else 10
                if (
                    daily >= self.rpd
                    or (rpm + 1) * 10 > self.rpm * factor
                    or (tpm + estimated_tokens) * 10 > self.tpm * factor
                ):
                    code = "skipped_quota"
                else:
                    return db.execute(
                        """INSERT INTO requests(project,shape,started,tokens)
                        VALUES(?,?,?,?)""",
                        (project, scope, now, estimated_tokens),
                    ).lastrowid
            self._refused(db, project, now, code)
        raise QuotaDenied(code)

    def finish(
        self,
        token: int,
        outcome: str,
        input_tokens: int | None = None,
        retry_after: float | None = None,
        daily: bool = False,
    ) -> None:
        warn = False
        if outcome not in _TRANSIENT | {
            "ok",
            "http_400_blocked",
            "http_400_invalid",
            "http_401",
            "http_403",
            "http_429",
        }:
            outcome = "invalid_response"
        with self._transaction() as db:
            now = self.clock()
            row = db.execute(
                "SELECT project,shape FROM requests WHERE id=? AND outcome IS NULL",
                (token,),
            ).fetchone()
            if not row:
                return
            project, shape = row
            db.execute(
                """UPDATE requests SET tokens=coalesce(?,tokens),outcome=?,finished=?
                WHERE id=?""",
                (input_tokens, outcome, now, token),
            )
            if outcome == "ok":
                return
            self._refused(db, project, now, outcome)
            scope = "all"
            if outcome in {"http_401", "http_403"}:
                scope = "auth"
                warn = not db.execute(
                    "SELECT 1 FROM holds WHERE project=? AND scope='auth' AND until>?",
                    (project, now),
                ).fetchone()
                until = now + 3600
            elif outcome == "http_429":
                until = _midnights(now)[1] if daily else now + 60
                if retry_after is not None and retry_after > 0:
                    until = max(until if daily else now, now + retry_after)
            elif outcome == "http_400_invalid":
                scope = shape
                until = now + 600
                _log.error("Gemini Decision: http_400_invalid")
            elif outcome in _TRANSIENT:
                recent = db.execute(
                    """SELECT outcome FROM requests WHERE project=? AND finished>=?
                    ORDER BY finished DESC,id DESC LIMIT 3""",
                    (project, now - 300),
                ).fetchall()
                if len(recent) < 3 or not all(x[0] in _TRANSIENT for x in recent):
                    return
                until = now + 600
            else:
                return
            db.execute(
                """INSERT INTO holds VALUES(?,?,?) ON CONFLICT(project,scope)
                DO UPDATE SET until=max(until,excluded.until)""",
                (project, scope, until),
            )
        if warn:
            self.notify(AUTH_WARNING)

    def snapshot(self, api_key: str) -> dict:
        project = _digest(api_key)[:8]
        now = self.clock()
        start, reset = _midnights(now)
        counts, holds, refusals = (0, 0, 0), {}, []
        if self.path.is_file():
            with self._transaction() as db:
                counts = self._counts(db, project, now)
                holds = dict(
                    db.execute(
                        "SELECT scope,until FROM holds WHERE project=? AND until>?",
                        (project, now),
                    )
                )
                refusals = db.execute(
                    """SELECT reason,n,last FROM refusals
                    WHERE project=? AND day=? ORDER BY last DESC""",
                    (project, start),
                ).fetchall()
        return dict(counts=counts, reset=reset, holds=holds, refusals=refusals)
