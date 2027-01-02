"""Vercel zero-price and monthly-credit admission at the HTTP boundary.

The provider's API-key budget is a soft cap. Reserve a conservative maximum
before every positive-price request in a host-wide durable ledger. Only
generation receipts or explicit pre-dispatch rejections set individual costs.
Later consistent team snapshots can cover completed, unlinked calls in aggregate.
No top-ups, payment actions, or provider/model fallback overrides are sent.
"""
from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
import json
import re
import sqlite3
import time
import uuid
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

BASE = "https://ai-gateway.vercel.sh/v1"
LIMIT_MICROS = 5_000_000
# A fixed, non-user probe. A free-tier-specific refusal is affirmative
# account evidence. Success, generic 403s and unknown responses prove nothing.
_TIER_PROBE = "subquadratic/subq-savant-1.4"
# A free-tier refusal costs nothing. Vercel prices the probe model since
# 2026-12, so accept at most $1 per million tokens: if a paid account answered
# it, the 4-token probe would cost under $0.00002.
_TIER_PROBE_MAX_RATE = Decimal("0.000001")
WINDOW_SECONDS = 30 * 86400
# Even confirmed generation charges can lag behind the team-wide /credits view.
SETTLEMENT_GRACE_SECONDS = 120
UNLINKED_GRACE_SECONDS = 3600
GENERATION_ID = re.compile(r"gen_[A-Za-z0-9_-]{1,120}\Z")
TEXT_FIELDS = frozenset({
    "model", "messages", "tools", "tool_choice", "parallel_tool_calls",
    "response_format", "stream", "stream_options", "max_tokens",
    "max_completion_tokens", "temperature", "top_p", "frequency_penalty",
    "presence_penalty", "stop", "seed", "reasoning_effort", "reasoning",
    "include_reasoning", "user", "n", "logprobs", "top_logprobs", "store",
})
_INPUT_KEYS = ("prompt", "input_cache_read", "input_cache_write")
_OUTPUT_KEYS = ("completion",)
_OTHER_PRICE_KEYS = {"image", "image_output", "web_search", "internal_reasoning"}
_KNOWN_PRICE_KEYS = set(_INPUT_KEYS + _OUTPUT_KEYS) | {
    name + "_tiers" for name in _INPUT_KEYS + _OUTPUT_KEYS
} | _OTHER_PRICE_KEYS | {"discount", "peak_pricing"}


def money(value: Any) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError("missing decimal")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("invalid decimal") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("invalid decimal")
    return amount


def micros(amount: Decimal, *, floor: bool = False) -> int:
    return int((amount * Decimal(1_000_000)).to_integral_value(
        rounding=ROUND_FLOOR if floor else ROUND_CEILING))


def _credit_scope(request: httpx.Request) -> str:
    """The Gateway authenticates /credits at team scope but omits its team ID.

    Bind observations to the exact key, and share one durable host-wide cap
    across keys. Never take a caller's team header as an account identity.
    """
    from .provider_extensions import key_fingerprint

    scheme, _, key = request.headers["authorization"].partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        raise ValueError("missing Vercel key")
    return key_fingerprint(key)


def _pin_scope(con, scope: str, stamp: float, observed: float) -> None:
    if not scope or not 0 <= stamp - observed <= 30:
        raise ValueError("stale Vercel credit observation")
    con.execute("INSERT OR IGNORE INTO credit_owner VALUES (1,?)", (scope,))
    if con.execute("SELECT scope FROM credit_owner").fetchone() != (scope,):
        raise ValueError("unrelated Vercel credit observation")


def _db_path() -> Path:
    from src.services.agent_storage import data_root
    return data_root() / "agents" / "internal" / "vercel-credit-budget.sqlite3"


@contextmanager
def _connect():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    con.execute("""
        CREATE TABLE IF NOT EXISTS reservations (
          id TEXT PRIMARY KEY, model TEXT NOT NULL, created REAL NOT NULL,
          reserved INTEGER NOT NULL, generation TEXT, actual INTEGER, settled REAL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS observation (
          id INTEGER PRIMARY KEY CHECK (id=1), balance INTEGER, observed REAL NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS credit_observations (
          observed REAL PRIMARY KEY, balance INTEGER NOT NULL, total_used INTEGER NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS credit_owner (
          id INTEGER PRIMARY KEY CHECK (id=1), scope TEXT NOT NULL
        )
    """)
    # Keep the old observation table and INSERT shape compatible with an old
    # process during deployment; columns are added under the same write lock.
    with closing(con), con:
        con.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in con.execute("PRAGMA table_info(reservations)")}
        for name, definition in (
            ("finished", "REAL"), ("uncertain", "INTEGER NOT NULL DEFAULT 0"),
            ("balance_accounted_at", "REAL"), ("coverage_confirmed_at", "REAL"),
        ):
            if name not in columns:
                con.execute(f"ALTER TABLE reservations ADD COLUMN {name} {definition}")
        con.commit()
        yield con


def _record_credit_observation(con, balance: int, total_used: int, observed: float) -> tuple[int, int, float]:
    """Never let an older, racing GET replace a newer account observation."""
    if balance < 0 or total_used < 0:
        raise ValueError("invalid credit observation")
    last = con.execute(
        "SELECT balance,total_used,observed FROM credit_observations ORDER BY observed DESC LIMIT 1"
    ).fetchone()
    if last is not None and observed <= last[2]:
        return tuple(last)
    if last is not None and total_used < last[1]:
        # A different account or a regressing lifetime counter cannot safely
        # establish a new budget baseline.
        raise ValueError("Vercel lifetime spend regressed")
    con.execute("INSERT INTO credit_observations VALUES (?,?,?)", (observed,balance,total_used))
    con.execute("INSERT OR REPLACE INTO observation VALUES (1,?,?)", (balance,observed))
    # Keep the observation at or immediately before the rolling boundary as
    # a conservative lower baseline, plus the newer observations.
    anchor = con.execute("SELECT MAX(observed) FROM credit_observations WHERE observed <= ?",
                         (observed-WINDOW_SECONDS,)).fetchone()[0]
    if anchor is not None:
        con.execute("DELETE FROM credit_observations WHERE observed < ?", (anchor,))
    return balance,total_used,observed


def _confirm_aggregate_coverage(con, balance: int, total: int, observed: float) -> None:
    """Avoid double withholding after two consistent, post-completion reads.

    A scoped live reservation has just verified the free tier. Neither time
    alone nor a single balance can release a hold. Keep receipt-bearing calls
    pending for reconciliation and never assign an inferred individual cost.
    The old explicit legacy_ids migration recorded balance_accounted_at for
    pre-finished-schema rows only. Never infer completion for a live request.
    """
    anchor = con.execute(
        "SELECT MAX(observed) FROM credit_observations WHERE observed <= ? "
        "AND total_used <= ? AND balance >= ? AND ABS(balance+total_used-?) <= 1",
        (observed - SETTLEMENT_GRACE_SECONDS, total, balance, balance + total),
    ).fetchone()[0]
    if anchor is None:
        return
    con.execute(
        "UPDATE reservations SET coverage_confirmed_at=? WHERE actual IS NULL "
        "AND generation IS NULL AND coverage_confirmed_at IS NULL AND ("
        "finished <= ? OR (finished IS NULL AND balance_accounted_at <= ? "
        "AND created <= balance_accounted_at - ? AND created < "
        "(SELECT MIN(created) FROM reservations WHERE finished IS NOT NULL) "
        "AND EXISTS (SELECT 1 FROM credit_observations WHERE observed=balance_accounted_at)))",
        (observed, anchor - UNLINKED_GRACE_SECONDS, anchor, UNLINKED_GRACE_SECONDS),
    )


def _usage(con, stamp: float, observation: tuple[int, int, float] | None = None):
    start = stamp - WINDOW_SECONDS
    # A legacy marker alone never removes an unconfirmed hold.
    known, pending, recent = con.execute(
        "SELECT COALESCE(SUM(COALESCE(actual,0)),0), "
        "COALESCE(SUM(CASE WHEN actual IS NULL AND coverage_confirmed_at IS NULL THEN reserved ELSE 0 END),0), "
        "COALESCE(SUM(CASE WHEN actual IS NOT NULL AND settled >= ? THEN actual ELSE 0 END),0) "
        "FROM reservations WHERE created >= ? OR actual IS NULL OR settled >= ?",
        ((observation[2] if observation else stamp)-SETTLEMENT_GRACE_SECONDS, start, start),
    ).fetchone()
    if observation is None:
        return known+pending, pending+recent, None
    _, total, observed = observation
    baseline = con.execute(
        "SELECT total_used FROM credit_observations WHERE observed <= ? ORDER BY observed DESC LIMIT 1",
        (stamp-WINDOW_SECONDS,),
    ).fetchone()
    # A lifetime counter minus an older observation bounds actual rolling
    # spend from above, including all account usage (even unlinked failures).
    actual_upper = max(0,total-(baseline[0] if baseline else 0))
    return max(known,actual_upper+recent)+pending, pending+recent, actual_upper


def record_credit_snapshot(balance: int, total_used: int, observed: float) -> None:
    """Record the team observation without releasing any generation hold."""
    with _connect() as con:
        con.execute("BEGIN IMMEDIATE")
        _record_credit_observation(con, balance, total_used, observed)


def _read_credits(credits: dict) -> tuple[int, int]:
    # /credits alone cannot distinguish a paid balance of exactly $5 from
    # this month's free allowance. Refuse unrecognized funding instruments.
    if set(credits) - {"balance", "total_used", "token_pass"} or credits.get("token_pass") is not None:
        raise ValueError("unknown Vercel credit source")
    balance = money(credits.get("balance"))
    if balance > 5:
        raise ValueError("Vercel balance exceeds monthly allowance")
    return micros(balance, floor=True), micros(money(credits.get("total_used")))


async def refresh_credit_balance(config: Any) -> bool:
    """Refresh only a verified team's ledger, without sending a generation or settling holds."""
    from .provider_extensions import available, configured_key

    provider = "vercel-credits"
    if not available(config, provider):
        return False
    key = configured_key(config, provider)
    try:
        request = httpx.Request("GET", BASE + "/credits", headers={"Authorization": "Bearer " + key})
        scope = _credit_scope(request)
        observed = time.time()
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
            credits = await _get_json(client.send, request, "/credits")
        balance, used = _read_credits(credits)
        if not available(config, provider) or configured_key(config, provider) != key:
            return False

        def persist() -> None:
            with _connect() as con:
                con.execute("BEGIN IMMEDIATE")
                _pin_scope(con, scope, time.time(), observed)
                if _record_credit_observation(con, balance, used, observed) != (balance, used, observed):
                    raise ValueError("superseded credit observation")

        await asyncio.to_thread(persist)
        return True
    except (ValueError, TypeError, KeyError, ArithmeticError, httpx.HTTPError, OSError, sqlite3.Error):
        return False


def mark_finished(ident: str, *, uncertain: bool = False, now: float | None = None) -> None:
    with _connect() as con:
        con.execute(
            "UPDATE reservations SET finished=?,uncertain=MAX(uncertain,?) WHERE id=? AND finished IS NULL",
            (time.time() if now is None else now,int(uncertain),ident),
        )


def reserve(model: str, amount: int, balance: int, *, now: float | None = None,
            total_used: int | None = None, observed_at: float | None = None,
            scope: str | None = None) -> str | None:
    """Enforce the shared grant and the official balance under one write lock."""
    if amount <= 0 or amount > LIMIT_MICROS or balance < 0:
        return None
    with _connect() as con:
        con.execute("BEGIN IMMEDIATE")
        stamp = time.time() if now is None else now
        if scope is not None:
            if total_used is None or observed_at is None or balance > LIMIT_MICROS:
                raise ValueError("invalid credit observation")
            _pin_scope(con, scope, stamp, observed_at)
        elif con.execute("SELECT 1 FROM credit_owner").fetchone():
            raise ValueError("missing credit scope")
        observation = None
        if total_used is not None:
            observation = _record_credit_observation(
                con,balance,total_used,stamp if observed_at is None else observed_at)
            if scope and (observation[2] != observed_at or observation[1] != total_used or observation[0] != balance):
                return None
            balance = observation[0]
            if scope:
                _confirm_aggregate_coverage(con, *observation)
        else:
            # Compatibility for local/offline callers; live dispatch always
            # provides the authoritative lifetime-spend observation.
            observation = con.execute(
                "SELECT balance,total_used,observed FROM credit_observations ORDER BY observed DESC LIMIT 1"
            ).fetchone()
            if observation is None:
                con.execute("INSERT OR REPLACE INTO observation VALUES (1,?,?)", (balance,stamp))
            else:
                balance = min(balance,observation[0])
        used,pending,_ = _usage(con,stamp,observation)
        if used + amount > LIMIT_MICROS or pending + amount > min(balance, LIMIT_MICROS):
            return None
        ident = uuid.uuid4().hex
        con.execute("INSERT INTO reservations(id,model,created,reserved) VALUES (?,?,?,?)",
                    (ident, model, stamp, amount))
        return ident


def attach_generation(ident: str, generation: str) -> None:
    if not GENERATION_ID.fullmatch(generation):
        return
    with _connect() as con:
        con.execute("BEGIN IMMEDIATE")
        linked = con.execute("SELECT id FROM reservations WHERE generation=?", (generation,)).fetchone()
        if linked and linked[0] != ident:
            # One receipt cannot release two independent attempts.
            con.execute("UPDATE reservations SET uncertain=1 WHERE id=?", (ident,))
            return
        con.execute("UPDATE reservations SET generation=? WHERE id=? AND generation IS NULL",
                    (generation, ident))


def outstanding(scope: str | None = None) -> list[tuple[str, str, str]]:
    with _connect() as con:
        if scope:
            con.execute("BEGIN")
            if con.execute("SELECT scope FROM credit_owner").fetchone() != (scope,):
                # Never reconcile receipts through a different key.
                return []
        return con.execute(
            "SELECT id,model,generation FROM reservations WHERE actual IS NULL AND generation IS NOT NULL "
            "ORDER BY created LIMIT 16",
        ).fetchall()


def settle(ident: str, generation: str, model: str, actual: int) -> None:
    if actual < 0:
        return
    with _connect() as con:
        con.execute(
            "UPDATE reservations SET actual=?,settled=? WHERE id=? AND generation=? AND model=? AND actual IS NULL",
            (actual, time.time(), ident, generation, model))


def budget_status() -> dict[str, Any]:
    """Secret-free local budget display; no network or inferred reset date."""
    try:
        with _connect() as con:
            observation = con.execute(
                "SELECT balance,total_used,observed FROM credit_observations ORDER BY observed DESC LIMIT 1"
            ).fetchone()
            used,pending,provider_used = _usage(con,time.time(),observation)
            observed = ((observation[0],observation[2]) if observation else
                        con.execute("SELECT balance,observed FROM observation WHERE id=1").fetchone())
            covered = con.execute(
                "SELECT COUNT(*) FROM reservations WHERE actual IS NULL AND (balance_accounted_at IS NOT NULL OR coverage_confirmed_at IS NOT NULL)"
            ).fetchone()[0]
        usd = lambda value: str(Decimal(value)/Decimal(1_000_000))
        return {"balance_usd": usd(observed[0]) if observed else None,
                "used_or_reserved_usd": usd(used), "limit_usd": "5",
                "grant_ends_at": None, "evidence_expires_at": None,
                "pending_usd": usd(pending),
                "available_usd": usd(max(0,min(LIMIT_MICROS-used,observed[0]-pending))) if observed else None,
                "provider_spend_upper_usd": usd(provider_used) if provider_used is not None else None,
                "accounted_unknown_cost_count": covered,
                "balance_observed_at": observed[1] if observed else None}
    except (OSError, sqlite3.Error):
        return {"balance_usd": None, "used_or_reserved_usd": None, "limit_usd": "5"}


def _rate(price: dict, name: str, *, required: bool = False) -> Decimal:
    values = [money(price[name])] if name in price else []
    tiers = price.get(name+"_tiers", [])
    if not isinstance(tiers, list):
        raise ValueError("invalid tier pricing")
    values.extend(money(tier["cost"]) for tier in tiers)
    if not values and required:
        raise ValueError("missing token pricing")
    return max(values, default=Decimal(0))


def endpoint_bound(model: Any, endpoints: Any, output: int) -> tuple[bool, int]:
    """Check every advertised serving price, including tiers/cache/peak rates.

    Reserve full-context input (including cache-write premium), bounded output,
    a surcharge margin, and a fixed cushion. Unknown pricing is not free.
    """
    if not isinstance(endpoints, list) or not endpoints:
        raise ValueError("no pricing endpoints")
    zero = True
    worst = Decimal(0)
    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            raise ValueError("invalid endpoint")
        price = endpoint.get("pricing")
        if not isinstance(price, dict) or set(price)-_KNOWN_PRICE_KEYS:
            raise ValueError("unknown pricing")
        # We only send text and caller-defined function tools. Refuse separate
        # metered modalities/features instead of trying to estimate those fees.
        if any(money(price[name]) != 0 for name in _OTHER_PRICE_KEYS if name in price):
            raise ValueError("additional metered feature")
        prompt = _rate(price, "prompt", required=True)
        cached = _rate(price, "input_cache_read")
        write = _rate(price, "input_cache_write")
        completion = _rate(price, "completion", required=True)
        peak = price.get("peak_pricing")
        multiplier = max(Decimal(1), money(peak["multiplier"])) if peak is not None else Decimal(1)
        ctx = endpoint.get("context_length")
        max_out = endpoint.get("max_completion_tokens")
        if type(ctx) is not int or ctx <= 0 or type(max_out) is not int or max_out <= 0:
            raise ValueError("unknown context/output bound")
        # Reserve full context and the provider's documented maximum output as
        # a backstop even if a particular backend ignores a requested cap.
        estimate = multiplier * (
            max(ctx, model.context) * (max(prompt,cached) + write)
            + max(max_out, output) * completion
        )
        zero &= not any((prompt,cached,write,completion))
        worst = max(worst, estimate)
    return zero, 0 if zero else micros(worst * Decimal("1.10") + Decimal("0.002"))


def _check_body(body: dict, model: Any) -> int:
    if set(body)-TEXT_FIELDS or body.get("n",1) not in (1,None):
        raise ValueError("unsupported metered option")
    if not isinstance(body.get("messages"),list):
        raise ValueError("messages required")
    for msg in body["messages"]:
        if not isinstance(msg,dict):
            raise ValueError("invalid message")
        content = msg.get("content")
        if isinstance(content,list):
            if any(not isinstance(part,dict) or part.get("type") != "text" or
                   not isinstance(part.get("text"),str) for part in content):
                raise ValueError("nontext input")
        elif content is not None and not isinstance(content,str):
            raise ValueError("nontext input")
    for tool in body.get("tools") or []:
        if not isinstance(tool,dict) or tool.get("type") != "function" or not isinstance(tool.get("function"),dict):
            raise ValueError("provider-side tools prohibited")
    a,b = body.get("max_tokens"),body.get("max_completion_tokens")
    if a is not None and b is not None:
        raise ValueError("multiple token limits")
    limit = a if a is not None else b
    if limit is None:
        limit=model.output
        body.pop("max_completion_tokens",None)
        body["max_tokens"]=limit
    if type(limit) is not int or not 0 < limit <= model.output:
        raise ValueError("output exceeds route cap")
    return limit


async def _get_json(send, original: httpx.Request, path: str, *, auth: bool = True) -> Any:
    headers={"Accept":"application/json", "User-Agent":"AoiTalk/1.0", "Cache-Control":"no-cache"}
    if auth:
        headers["Authorization"]=original.headers["authorization"]
    req=httpx.Request("GET", BASE+path, headers=headers, extensions=original.extensions)
    resp=await send(req)
    try:
        await resp.aread()
        if resp.status_code != 200:
            raise ValueError("Vercel metadata unavailable")
        data=resp.json()
        if not isinstance(data,dict):
            raise ValueError("Vercel metadata invalid")
        return data
    finally:
        await resp.aclose()


async def _live_endpoints(send, request: httpx.Request, model: Any) -> Any:
    quote = await _get_json(send, request, "/models/" + model.id + "/endpoints", auth=False)
    details = quote.get("data")
    if not isinstance(details, dict) or details.get("id") != model.id:
        raise ValueError("model price identity mismatch")
    return details.get("endpoints")


async def _live_quote(send, request: httpx.Request, model: Any, output: int) -> tuple[bool, int]:
    return endpoint_bound(model, await _live_endpoints(send, request, model), output)


async def _require_free_tier(send, request: httpx.Request) -> None:
    """Check the same credential immediately before reserving a priced call.

    Vercel ends the free tier upon the first purchase. The tier probe must
    stay negligibly priced across all serving endpoints, even on a paid team.
    It receives no user data, tools, team overrides or fallback options.
    """
    probe = SimpleNamespace(id=_TIER_PROBE, context=1)
    endpoints = await _live_endpoints(send, request, probe)
    endpoint_bound(probe, endpoints, 4)  # unknown prices and metered extras are refused
    def _peak(endpoint):
        peak = endpoint["pricing"].get("peak_pricing")
        return max(Decimal(1), money(peak["multiplier"])) if peak is not None else Decimal(1)
    if any(_rate(endpoint["pricing"], name) * _peak(endpoint) > _TIER_PROBE_MAX_RATE
           for endpoint in endpoints for name in _INPUT_KEYS + _OUTPUT_KEYS):
        raise ValueError("Vercel tier probe is no longer negligibly priced")
    req = httpx.Request(
        "POST", BASE + "/chat/completions",
        headers={"Authorization": request.headers["authorization"], "Accept-Encoding": "identity"},
        extensions=request.extensions,
        json={"model": _TIER_PROBE, "max_tokens": 4,
              "messages": [{"role": "user", "content": "Reply OK."}]},
    )
    response = await send(req)
    try:
        if response.status_code == 403:
            await response.aread()
            payload = response.json()
            error = payload.get("error") if isinstance(payload, dict) else None
            if (isinstance(error, dict) and error.get("type") == "no_providers_available"
                    and isinstance(error.get("message"), str)
                    and error["message"].startswith("Free tier users do not have access to this model.")):
                return
        raise ValueError("Vercel free tier not established")
    finally:
        await response.aclose()


async def _reconcile(send, request: httpx.Request, scope: str) -> None:
    for ident,model,gen in await asyncio.to_thread(outstanding, scope):
        if not GENERATION_ID.fullmatch(gen):
            continue
        try:
            result=await _get_json(send,request,"/generation?id="+gen)
            data=result.get("data") or {}
            if data.get("id")!=gen or data.get("model")!=model or data.get("is_byok") is not False:
                continue
            actual=micros(money(data.get("total_cost")))
            await asyncio.to_thread(settle,ident,gen,model,actual)
        except (ValueError,KeyError,TypeError,httpx.HTTPError):
            # Pending charges stay reserved; absence/lag is not proof of zero.
            continue


def _generation(data: Any) -> str | None:
    if not isinstance(data,dict):
        return None
    error=data.get("error")
    metadata=error.get("metadata") if isinstance(error,dict) else None
    # A refused generation may report its ID in the structured error rather
    # than at the top level. Only accept explicit generation identifiers.
    for obj in (data,error,metadata):
        if isinstance(obj,dict):
            for field in ("id","generationId","generation_id"):
                value=obj.get(field)
                if isinstance(value,str) and GENERATION_ID.fullmatch(value):
                    return value
    return None


def _budget_rejection(data: Any, status: int) -> bool:
    # Gateway checks this budget before dispatch. A generic 402 or 429 may
    # have reached an upstream provider and is NOT a zero-cost receipt.
    if status != 402 or not isinstance(data,dict):
        return False
    error=data.get("error")
    return isinstance(error,dict) and any(
        error.get(field)=="quota_for_entity_exceeded" for field in ("type","code"))


def _release_budget_rejection(ident: str) -> None:
    with _connect() as con:
        con.execute("UPDATE reservations SET actual=0,settled=? WHERE id=? "
                    "AND actual IS NULL AND generation IS NULL",(time.time(),ident))


class ReceiptStream(httpx.AsyncByteStream):
    """Forward streaming bytes unchanged; capture the response's generation ID."""
    def __init__(self, stream, ident: str):
        self.stream=stream
        self.ident=ident
        self.buf=b""
        self.found=False
        self.oversized_line=False
        self.complete=False

    async def _capture(self, data: bytes) -> None:
        try:
            val=_generation(json.loads(data))
        except (ValueError,UnicodeError):
            return
        if val:
            await asyncio.to_thread(attach_generation,self.ident,val)
            self.found=True

    async def __aiter__(self):
        async for chunk in self.stream:
            # An ordinary EOF can truncate a successful HTTP response.
            # Track the final SSE marker separately from the first receipt ID.
            for part in chunk.splitlines(keepends=True):
                if not self.oversized_line:
                    if len(self.buf) + len(part) <= 262144:
                        self.buf += part
                    else:
                        self.oversized_line = True
                if not part.endswith((b"\r", b"\n")):
                    continue
                line = self.buf.strip()
                if not self.oversized_line and line.startswith(b"data:"):
                    payload = line[5:].strip()
                    if payload == b"[DONE]":
                        self.complete = True
                    elif not self.found:
                        await self._capture(payload)
                self.buf = b""
                self.oversized_line = False
            yield chunk
        await asyncio.to_thread(mark_finished, self.ident, uncertain=not self.complete)

    async def aclose(self):
        try:
            await self.stream.aclose()
        finally:
            await asyncio.to_thread(mark_finished,self.ident,uncertain=not self.complete)


async def guarded_send(provider: str, model: Any, body: dict, request: httpx.Request, send) -> httpx.Response:
    """The same checks protect setup probes and every actual generation."""
    def error(status: int, message: str) -> httpx.Response:
        return httpx.Response(status,request=request,json={"error":{"message":message}})
    if model is None or model.id != body.get("model") or str(request.url)!=BASE+"/chat/completions" or request.method!="POST":
        return error(400,"Vercel model or endpoint not permitted")
    if not request.headers.get("authorization"):
        return error(403,"Vercel key missing")
    try:
        # Copy so callers can safely reuse their payload.
        body=dict(body)
        output=_check_body(body,model)
    except (ValueError,TypeError):
        return error(400,"Vercel request exceeds permitted text-only options")
    try:
        zero, amount = await _live_quote(send, request, model, output)
    except (ValueError,TypeError,KeyError,ArithmeticError,httpx.HTTPError):
        return error(503,"Vercel current model pricing could not be verified")
    ident=None
    observed_at = None
    if provider=="vercel-gateway":
        if not zero:
            return error(402,"Vercel model is no longer zero-price")
    elif provider=="vercel-credits":
        if zero:
            return error(400,"Use the zero-price Vercel route")
        try:
            from .provider_extensions import allowed_model_ids
            if model.id not in allowed_model_ids(provider):
                return error(400, "Vercel model outside monthly route")
            scope = _credit_scope(request)
            await _reconcile(send, request, scope)
            observed_at = time.time()
            balance, total_used = _read_credits(await _get_json(send, request, "/credits"))
            if amount > balance:
                return error(402, "Vercel credit balance insufficient")
            await _require_free_tier(send, request)
            ident = await asyncio.to_thread(reserve, model.id, amount, balance,
                                            total_used=total_used, observed_at=observed_at, scope=scope)
        except (ValueError,TypeError,KeyError,ArithmeticError,httpx.HTTPError,OSError,sqlite3.Error):
            return error(503,"Vercel credit budget could not be verified")
        if not ident:
            return error(402,"Vercel $5 credit budget or balance exhausted")
    else:
        return error(400,"Unknown Vercel billing route")
    # Never forward a caller-provided team override, BYOK key or gateway option.
    headers = httpx.Headers({name: request.headers[name] for name in
                             ("authorization", "user-agent", "accept") if name in request.headers})
    headers["Accept-Encoding"]="identity"
    req=httpx.Request("POST",str(request.url),headers=headers,json=body,extensions=request.extensions)
    if ident and (observed_at is None or not 0 <= time.time() - observed_at <= 30):
        await asyncio.to_thread(_release_budget_rejection, ident)
        return error(503, "Vercel credit observation expired before dispatch")
    try:
        response=await send(req)
    except BaseException:
        if ident:
            await asyncio.to_thread(mark_finished,ident,uncertain=True)
        raise
    if ident:
        # Capture buffered replies and explicit HTTP refusals before handing
        # them to the SDK. An SDK error path can otherwise discard a receipt.
        # A streaming success still captures the ID as bytes pass through.
        if response.is_stream_consumed or response.status_code >= 400 or body.get("stream") is not True:
            uncertain = True
            try:
                if not response.is_stream_consumed:
                    await response.aread()
                data=response.json()
                uncertain = (not response.is_success or not isinstance(data, dict)
                             or "error" in data or not isinstance(data.get("choices"), list))
                gen=_generation(data)
                if gen:
                    await asyncio.to_thread(attach_generation,ident,gen)
                elif _budget_rejection(data,response.status_code):
                    await asyncio.to_thread(_release_budget_rejection,ident)
            except (ValueError,TypeError,httpx.HTTPError):
                # Invalid/interrupted replies remain pending until receipt reconciliation.
                pass
            finally:
                await asyncio.to_thread(mark_finished,ident,
                                        uncertain=uncertain or not response.is_stream_consumed)
        elif isinstance(response.stream,httpx.AsyncByteStream):
            response.stream=ReceiptStream(response.stream,ident)
        else:
            await asyncio.to_thread(mark_finished,ident,uncertain=True)
    return response
