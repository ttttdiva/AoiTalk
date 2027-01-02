"""Versioned benchmark evidence, isolated from the live routing score table.

A benchmark is explicitly prepared, executed through an existing harness, and
recorded from its actual Job attempt. Nothing here schedules model calls or
changes the owner's scores. Imported transcripts remain non-comparable.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import UUID, uuid4

from src import special_routes
from src.runtime_paths import SOURCE_ROOT
from . import benchmark_grading as grading

SUITE_PATH = SOURCE_ROOT / "resources" / "model-benchmarks" / "core-v1.json"
MIN_ANCHORS = 3
MIN_CASES_PER_TIER = 3
MAX_HISTORY = 30
ROUTE_KEYS = ("executor", "provider", "model", "effort")


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def load_suite(path=None):
    value = json.loads(Path(path or SUITE_PATH).read_text(encoding="utf-8"))
    cases = value["cases"]
    ids = [case["id"] for case in cases]
    if len(set(ids)) != len(ids) or not cases:
        raise ValueError("invalid benchmark case IDs")
    for case in cases:
        if case["tier"] not in grading.TIERS or not case["uses"] or case["kind"] not in {"fields", "expression"}:
            raise ValueError("invalid benchmark case")
    if value["grader_version"] != grading.VERSION:
        raise ValueError("unsupported grader version")
    value["description"] = special_routes.current().describe_benchmark(value["description"])
    return value


def supported_uses(suite=None):
    return sorted({use for case in (suite or load_suite())["cases"] for use in case["uses"]})


def _db_path():
    from src.services.agent_storage import data_root

    return data_root() / "agents" / "model_benchmarks" / "evidence.sqlite3"


def _uuid(value):
    return str(UUID(str(value)))


def route_identity(row, config=None):
    from .model_ledger import row_route
    from .harness_routes import executor_id_for_provider

    # Preparing is read-only with respect to harness selection. A disabled or
    # paused route cannot be started by this module.
    route = row_route(row, config)
    if not route or route.get("kind") != "llm" or not route.get("provider") or not route.get("model"):
        raise ValueError("a concrete, unpaused model route is required")
    return {
        "executor": executor_id_for_provider(route["provider"]),
        "provider": route["provider"], "model": route["model"],
        "effort": route.get("effort") or "",
    }


def make_prompt(run_id, suite, cases):
    lines = [
        "AoiTalk synthetic model benchmark / " + run_id,
        "この依頼は架空データの独立試験です。実環境・他ファイル・外部サイト・ツールにはアクセスしないでください。",
        "1問1行で回答します。未回答は省略できます。",
        "Suite: " + suite["suite_id"] + "/" + suite["version"],
    ]
    if any(case["kind"] == "fields" for case in cases):
        lines.append("設問ID: count=2 | ok=true | ids=A,B　配列はカンマ区切り、空配列は空、値なしはNone。")
    if any(case["kind"] == "expression" for case in cases):
        lines.extend([
            "Python式は「設問ID: x+1」の形で、設問に記載された変数を使います。",
            "式で使えるのはリテラル、四則演算(+,-,*,//,%)、比較、条件式、添字/スライス、内包表記、",
            "len,sum,min,max,abs,all,any,sorted,set,list,tuple,dict,bool,range,enumerate,zip。属性・import・外部呼出しは禁止。",
            "配列を求める設問はlist、辞書はdict、boolと整数は区別してください。",
        ])
    for case in cases:
        lines.append(f'[{case["id"]}] {case["title"]}: {case["prompt"]}'
                     + (" 変数: " + ", ".join(case["variables"]) if case["kind"] == "expression" else ""))
    return "\n".join(lines)


class BenchmarkStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else _db_path()

    @contextmanager
    def db(self, *, write=False):
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=10)
        elif self.path.exists():
            conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        else:
            yield None
            return
        conn.row_factory = sqlite3.Row
        try:
            if write:
                conn.execute("""CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, ledger_id TEXT NOT NULL,
                    use TEXT NOT NULL, suite_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL, manifest TEXT NOT NULL,
                    receipt TEXT, attempt_id TEXT UNIQUE, finished_at TEXT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS runs_ledger ON runs(ledger_id, created_at DESC)")
                conn.execute("CREATE INDEX IF NOT EXISTS runs_compare ON runs(use, suite_hash, finished_at DESC)")
            yield conn
            if write:
                conn.commit()
        finally:
            conn.close()

    def prepare(self, *, ledger_id, model_group, route, use, baseline, anchor=False, suite=None, max_tokens=12000, revision=None):
        suite = suite or load_suite()
        if use not in supported_uses(suite):
            raise ValueError("this use is not measured by the suite")
        if any(not isinstance(route.get(k), str) for k in ROUTE_KEYS) or not all(route[k] for k in ROUTE_KEYS[:3]):
            raise ValueError("concrete route identity required")
        if baseline is not None and (type(baseline) is not int or not 0 <= baseline <= 100):
            raise ValueError("invalid baseline")
        if anchor and (baseline is None or baseline <= 0):
            raise ValueError("an anchor needs a positive existing baseline")
        if type(max_tokens) is not int or not 1000 <= max_tokens <= 24000:
            raise ValueError("max_tokens must be 1000..24000")
        if revision is not None and (not isinstance(revision, str) or not revision.strip() or len(revision) > 160):
            raise ValueError("invalid model revision label")
        cases = [c for c in suite["cases"] if use in c["uses"]]
        run_id = str(uuid4())
        manifest = {
            "id": run_id, "ledger_id": ledger_id, "model_group": model_group, "use": use,
            "route": {k: route[k] for k in ROUTE_KEYS}, "baseline": baseline, "anchor": bool(anchor),
            "suite_id": suite["suite_id"], "version": suite["version"], "grader_version": suite["grader_version"],
            "suite_hash": digest(suite), "coverage_hash": digest(cases), "description": suite["description"],
            "model_revision": revision,
            "cases": cases, "created_at": utcnow(), "max_tokens": max_tokens,
        }
        manifest["prompt"] = make_prompt(run_id, suite, cases)
        manifest["prompt_hash"] = digest(manifest["prompt"])
        with self.db(write=True) as conn:
            conn.execute("INSERT INTO runs(id,ledger_id,use,suite_hash,created_at,manifest) VALUES(?,?,?,?,?,?)",
                         (run_id, ledger_id, use, manifest["suite_hash"], manifest["created_at"], canonical(manifest)))
        return manifest

    @staticmethod
    def unpack(row):
        if row is None:
            return None
        return {"manifest": json.loads(row["manifest"]),
                "receipt": json.loads(row["receipt"]) if row["receipt"] else None}

    def get(self, run_id):
        run_id = _uuid(run_id)
        with self.db() as conn:
            if conn is None:
                return None
            return self.unpack(conn.execute("SELECT manifest,receipt FROM runs WHERE id=?", (run_id,)).fetchone())

    def _complete(self, manifest, receipt, *, attempt_id=None):
        run_id = manifest["id"]
        with self.db(write=True) as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT receipt,attempt_id FROM runs WHERE id=?", (run_id,)).fetchone()
            if old is None:
                raise ValueError("benchmark session not found")
            if old["receipt"]:
                previous = json.loads(old["receipt"])
                if attempt_id and old["attempt_id"] == attempt_id:
                    return previous
                if previous.get("receipt_hash") == receipt.get("receipt_hash"):
                    return previous
                raise ValueError("benchmark receipt is immutable")
            try:
                updated = conn.execute(
                    "UPDATE runs SET receipt=?,attempt_id=?,finished_at=? WHERE id=? AND receipt IS NULL",
                    (canonical(receipt), attempt_id, receipt["finished_at"], run_id))
            except sqlite3.IntegrityError:
                raise ValueError("this Job attempt was already recorded") from None
            if updated.rowcount != 1:
                raise ValueError("benchmark receipt changed concurrently")
        return receipt

    def require_manifest(self, run_id):
        value = self.get(run_id)
        if value is None:
            raise ValueError("benchmark session not found")
        manifest = value["manifest"]
        if digest(manifest["cases"]) != manifest["coverage_hash"] or digest(manifest["prompt"]) != manifest["prompt_hash"]:
            raise ValueError("benchmark manifest integrity failure")
        if manifest["grader_version"] != grading.VERSION:
            raise ValueError("unsupported saved grader")
        return manifest

    def record_attempt(self, run_id, attempt):
        """Use a terminal, persisted AgentRun, not model-supplied self assessment."""
        from src.services.outbound_privacy_service import redact_secret_for_local_display

        manifest = self.require_manifest(run_id)
        attempt_id = _uuid(attempt.id)
        if not attempt.job_id or not attempt.work_item_attempt or not attempt.ended_at:
            raise ValueError("a terminal Job attempt is required")
        created_at = datetime.fromisoformat(manifest["created_at"])
        ended_at = attempt.ended_at.replace(tzinfo=timezone.utc) if attempt.ended_at.tzinfo is None else attempt.ended_at
        if ended_at < created_at:
            raise ValueError("attempt predates benchmark preparation")
        if manifest["prompt"] not in str(attempt.objective or ""):
            raise ValueError("attempt does not contain the original benchmark prompt")
        route_json = attempt.route_json if isinstance(attempt.route_json, Mapping) else {}
        result = attempt.result if isinstance(attempt.result, Mapping) else {}
        observed = {"executor": attempt.executor_id or "", "provider": attempt.provider or "",
                    "model": attempt.model or "", "effort": route_json.get("effort") or ""}
        status = str(attempt.status)
        if status not in ("succeeded", "failed", "cancelled"):
            raise ValueError("attempt is not terminal")
        # Only compare identical dispatched routes; a fallback is never
        # credited to the requested ledger row.
        mismatch = observed != manifest["route"]
        usage = result.get("usage") if isinstance(result.get("usage"), Mapping) else {}
        allowed_usage = {k: v for k, v in usage.items() if k in {
            "input_tokens", "output_tokens", "input_tokens_known", "output_tokens_known",
            "cost_micros", "cost_known", "cost_micros_known", "cached_input_tokens", "cached_input_tokens_known",
            "input_known", "output_known", "cached_known", "requests", "requests_known",
        } and (type(v) in (int, bool) or v is None)}
        evidence = {
            "attempt_id": attempt_id, "job_id": str(attempt.job_id), "observed_route": observed,
            "attempt_status": status, "failure_class": attempt.failure_class,
            "attempt_ended_at": ended_at.isoformat(),
            "usage": allowed_usage,
            "duration_seconds": max(0, (attempt.ended_at - attempt.started_at).total_seconds())
                                if attempt.started_at else None,
        }
        tool_activity = bool(result.get("tool_calls") or result.get("tool_denials"))
        if mismatch:
            state, reason = "excluded", "route_mismatch"
        elif tool_activity:
            state, reason = "excluded", "tool_activity"
        elif status != "succeeded" and attempt.failure_class != "invalid_output":
            state, reason = "excluded", "operational_failure"
        else:
            state, reason = "measured", None
        raw = result.get("text")
        if not isinstance(raw, str):
            raw = ""
        # Only retain the synthetic task response, never the whole Job log,
        # arbitrary context, tool arguments, or credentials.
        sanitized = redact_secret_for_local_display(raw[:grading.MAX_OUTPUT]) if state == "measured" else ""
        graded = grading.grade(manifest["cases"], raw) if state == "measured" else None
        if graded is not None:
            graded = redact_secret_for_local_display(graded)
        receipt = {
            "status": state, "reason": reason, "source": "job_attempt", "evidence": evidence,
            "result": graded, "output": sanitized, "finished_at": utcnow(),
        }
        receipt["receipt_hash"] = digest({k: v for k, v in receipt.items() if k != "finished_at"})
        return self._complete(manifest, receipt, attempt_id=attempt_id)

    def record_import(self, run_id, text):
        """External transcripts are useful history, but never calibration anchors."""
        from src.services.outbound_privacy_service import redact_secret_for_local_display

        manifest = self.require_manifest(run_id)
        if not isinstance(text, str) or len(text) > grading.MAX_OUTPUT:
            raise ValueError("imported answer is too large")
        receipt = {
            "status": "measured", "source": "imported", "reason": "unverified_source",
            "evidence": {}, "result": redact_secret_for_local_display(grading.grade(manifest["cases"], text)),
            "output": redact_secret_for_local_display(text), "finished_at": utcnow(),
        }
        receipt["receipt_hash"] = digest({k: v for k, v in receipt.items() if k != "finished_at"})
        return self._complete(manifest, receipt)

    def history(self, ledger_id, *, offset=0, limit=20):
        with self.db() as conn:
            if conn is None:
                return [], False
            rows = conn.execute("SELECT manifest,receipt FROM runs WHERE ledger_id=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                                (ledger_id, limit + 1, offset)).fetchall()
            return [self.unpack(r) for r in rows[:limit]], len(rows) > limit

    def peers(self, run):
        m = run["manifest"]
        with self.db() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT manifest,receipt FROM runs WHERE use=? AND suite_hash=? AND receipt IS NOT NULL ORDER BY finished_at DESC,id DESC",
                (m["use"], m["suite_hash"])).fetchall()
        # The newest eligible receipt per ledger ID is compared, not an
        # artificially cherry-picked best run. Different versions/coverage
        # remain separately visible in the history.
        out = {}
        for row in rows:
            item = self.unpack(row)
            if item["manifest"]["coverage_hash"] != m["coverage_hash"]:
                continue
            if comparable(item):
                out.setdefault(item["manifest"]["ledger_id"], item)
        return list(out.values())


def comparable(item):
    m, r = item["manifest"], item["receipt"]
    result = r.get("result") if r else None
    return bool(r and r["source"] == "job_attempt" and r["status"] == "measured"
                and not r.get("reason") and result and result["raw_score"] is not None
                and not result.get("unexpected_ids")
                and result["total"] == len(m["cases"])
                and all(result["tiers"][tier]["total"] >= MIN_CASES_PER_TIER for tier in grading.TIERS))


def calibration(item, peers):
    """Conservative, advisory interpolation against explicit, measured anchors.

    Never rescale against today's best model, extrapolate beyond the measured
    range, or treat a prior manual score as a benchmark result. No route write.
    """
    result = item["receipt"]["result"] if item["receipt"] else None
    if not comparable(item):
        return {"state": "not_comparable", "score": None, "range": None, "anchor_count": 0}
    anchors = {}
    for peer in peers:
        m = peer["manifest"]
        if any(m[key] != item["manifest"][key] for key in ("use", "suite_hash", "coverage_hash", "grader_version")):
            continue
        if m["model_group"] == item["manifest"]["model_group"] or not m["anchor"] or not comparable(peer):
            continue
        if m["baseline"] is None or m["baseline"] <= 0:
            continue
        anchors.setdefault(m["model_group"], (peer["receipt"]["result"]["raw_score"], m["baseline"]))
    points = sorted(anchors.values())
    info = {"state": "insufficient_anchors", "score": None, "range": None, "anchor_count": len(points)}
    if len(points) < MIN_ANCHORS:
        return info
    # If anchors disagree with their legacy baselines, display the evidence
    # instead of forcing the old ranking into the new measured ordering.
    if any(b[1] < a[1] or (a[0] == b[0] and a[1] != b[1]) for a, b in zip(points, points[1:])):
        return {**info, "state": "anchor_conflict"}
    if len({p[0] for p in points}) < MIN_ANCHORS:
        return {**info, "state": "anchor_no_resolution"}
    raw = result["raw_score"]
    lower = max((p for p in points if p[0] <= raw), default=None)
    upper = min((p for p in points if p[0] >= raw), default=None)
    if lower is None or upper is None:
        return {**info, "state": "outside_anchor_range"}
    estimate = lower[1] if lower[0] == upper[0] else lower[1] + (upper[1] - lower[1]) * (raw - lower[0]) / (upper[0] - lower[0])
    # Report a bracket and a coarse advisory score, not false precision.
    score = max(lower[1], min(upper[1], int(round(estimate / 5) * 5)))
    return {**info, "state": "advisory", "score": score, "range": [lower[1], upper[1]]}


def summary(item):
    m, r = item["manifest"], item["receipt"]
    result = r["result"] if r else None
    return {k: m[k] for k in ("id", "ledger_id", "use", "route", "baseline", "anchor",
                               "suite_id", "version", "suite_hash", "coverage_hash", "created_at", "model_revision")} | {
        "status": r["status"] if r else "prepared", "source": r["source"] if r else None,
        "reason": r["reason"] if r else None, "finished_at": r["finished_at"] if r else None,
        "raw_score": result["raw_score"] if result else None,
        "passed": result["passed"] if result else None, "total": len(m["cases"]),
        "tiers": result["tiers"] if result else {}, "comparable": comparable(item),
    }


def history_view(ledger_id, *, run_id=None, offset=0, limit=20, store=None):
    store = store or BenchmarkStore()
    limit = min(max(1, int(limit)), MAX_HISTORY)
    rows, more = store.history(ledger_id, offset=max(0, int(offset)), limit=limit)
    detail = None
    if run_id:
        item = store.get(run_id)
        if item is None or item["manifest"]["ledger_id"] != ledger_id:
            raise LookupError("benchmark result not found")
        m, r = item["manifest"], item["receipt"]
        peers = store.peers(item)
        detail = {**summary(item), "description": m["description"], "prompt": m["prompt"],
                  "evidence": r["evidence"] if r else {}, "output": r["output"] if r else "",
                  "result": r["result"] if r else None, "receipt_hash": r["receipt_hash"] if r else None,
                  "calibration": calibration(item, peers),
                  "peers": [summary(p) for p in peers if p["manifest"]["ledger_id"] != m["ledger_id"]]}
    return {"ledger_id": ledger_id, "supported_uses": supported_uses(), "runs": [summary(r) for r in rows],
            "has_more": more, "offset": max(0, int(offset)), "detail": detail}

