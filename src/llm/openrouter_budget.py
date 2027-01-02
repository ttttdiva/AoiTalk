"""Per-wire OpenRouter free admission shared by sync, async and pooled callers.

Each dispatch spends exactly one request, including errors and timeouts. The
Free Team lease controls candidate selection, while this ledger fences actual
HTTP attempts (including additional tool rounds) across processes and keys.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
import sqlite3
import time
import uuid

import httpx

from src.services.agent_storage import data_root
from src.services.free_team_defaults import (
    OPENROUTER_FREE_DAILY_LIMIT, OPENROUTER_SAFETY_MARGIN_REQUESTS,
)
from src.services.free_team_provider_observer import KEY_ENDPOINT, ObservationError, parse_key_payload

BASE = KEY_ENDPOINT.removesuffix("/key")
RPM = 20
_FREE = re.compile(r"(?:openrouter/free|[A-Za-z0-9._-]+/[A-Za-z0-9._-]+:free)")
_FIELDS = frozenset("""
model messages stream stream_options temperature top_p top_k min_p max_tokens
max_completion_tokens frequency_penalty presence_penalty repetition_penalty
seed stop logprobs top_logprobs response_format tools tool_choice parallel_tool_calls
reasoning reasoning_effort include_reasoning provider usage user n
""".split())


def _validate(request, model, key):
    if (request.method != "POST" or str(request.url) != BASE + "/chat/completions"
            or not key or request.headers.get_list("authorization") != ["Bearer " + key]
            or not _FREE.fullmatch(model or "")):
        raise ValueError
    body = json.loads(request.content)
    if (not isinstance(body, dict) or body.keys() - _FIELDS or body.get("model") != model
            or body.get("n", 1) != 1):
        raise ValueError
    provider = body.get("provider")
    if (not isinstance(provider, dict)
            or provider.keys() - {"allow_fallbacks", "max_price", "zdr", "data_collection",
                                  "require_parameters", "only", "order"}
            or provider.get("allow_fallbacks") is not False
            or provider.get("max_price") != dict.fromkeys(("prompt", "completion", "image", "request"), 0)):
        raise ValueError
    for tool in body.get("tools") or []:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            raise ValueError
    for message in body["messages"]:
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            if not isinstance(content, list) or any(part.get("type") != "text" for part in content):
                raise ValueError
    # Forward no caller-supplied routing, payment, plugin or override headers.
    return httpx.Request("POST", request.url, json=body, extensions=request.extensions,
                         headers={"Authorization": "Bearer " + key, "Accept-Encoding": "identity"})


def _observe(key):
    # Key spending limits do not describe the account balance. Both official
    # resources must be readable with this credential; never try another key.
    with httpx.Client(timeout=4, trust_env=False, follow_redirects=False,
                      headers={"Authorization": "Bearer " + key, "Cache-Control": "no-cache"}) as client:
        credit = client.get(BASE + "/credits").raise_for_status().json()["data"]
        total, spent = (Decimal(str(credit[k])) for k in ("total_credits", "total_usage"))
        if not (total.is_finite() and spent.is_finite() and total >= spent >= 0):
            raise ValueError
        return parse_key_payload(client.get(KEY_ENDPOINT).raise_for_status().json())


def _path():
    return data_root() / "agents" / "internal" / "openrouter-requests.sqlite3"


def _reserve(binding, snapshot, started):
    """Reconcile observed increments once; ambiguous attempts stay charged.

    A key rotation never resets the host's counters. An observed increment can
    overlap only a completed success on the same credential, never a concurrent
    reservation or an uncertain send. Keep a sliding minute across UTC midnight.
    """
    path = _path()
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS attempts(
            id TEXT PRIMARY KEY, stamp REAL, binding TEXT, units INTEGER, confirmed REAL, synced INTEGER)""")
        db.execute("""CREATE TABLE IF NOT EXISTS observations(
            day INTEGER, binding TEXT, used INTEGER, PRIMARY KEY(day,binding))""")
        now = time.time()
        day = int(now // 86400)
        if not 0 <= now - started <= 10 or day != int(started // 86400):
            raise ValueError
        boundary = day * 86400
        db.execute("DELETE FROM attempts WHERE stamp < ?", (min(now - 60, boundary),))
        db.execute("DELETE FROM observations WHERE day < ?", (day,))
        previous = db.execute("SELECT used FROM observations WHERE day=? AND binding=?",
                              (day, binding)).fetchone()
        used = int(snapshot["used"])
        delta = used - (previous[0] if previous else 0)
        if delta < 0:
            # Just after midnight UTC the provider may still tell yesterday's count. Its new day counts from here.
            db.execute("DELETE FROM attempts WHERE binding=? AND synced=1 AND confirmed IS NULL", (binding,))
            delta = used
        if delta:
            matched = db.execute("""UPDATE attempts SET synced=1 WHERE id IN (
                SELECT id FROM attempts WHERE binding=? AND synced=0 AND stamp>=?
                AND confirmed<=? ORDER BY confirmed LIMIT ?)""",
                (binding, boundary, started, delta)).rowcount
            if delta > matched:
                db.execute("INSERT INTO attempts VALUES (?,?,?,?,NULL,1)",
                           (uuid.uuid4().hex, now, binding, delta - matched))
        db.execute("INSERT OR REPLACE INTO observations VALUES (?,?,?)", (day, binding, used))
        minute, daily = db.execute("""SELECT
            COALESCE(SUM(CASE WHEN stamp>? THEN units ELSE 0 END),0),
            COALESCE(SUM(CASE WHEN stamp>=? THEN units ELSE 0 END),0) FROM attempts""",
            (now - 60, boundary)).fetchone()
        cap = min(OPENROUTER_FREE_DAILY_LIMIT, snapshot["limit"]) - OPENROUTER_SAFETY_MARGIN_REQUESTS
        if daily >= cap:
            return None, math.ceil(boundary + 86400 - now)
        if minute >= RPM:
            return None, 60
        ident = uuid.uuid4().hex
        db.execute("INSERT INTO attempts VALUES (?,?,?,?,NULL,0)", (ident, now, binding, 1))
        return ident, None


def _confirm(ident):
    # A post-send accounting error must never cause a replay. The reservation
    # already counts in full and remains uncertain if this update fails.
    try:
        with closing(sqlite3.connect(_path(), timeout=3)) as db, db:
            db.execute("UPDATE attempts SET confirmed=? WHERE id=? AND confirmed IS NULL",
                       (time.time(), ident))
    except (sqlite3.Error, OSError):
        return


def _admit(request, config, model, key):
    try:
        wire = _validate(request, model, key)
    except (ValueError, TypeError, AttributeError, KeyError):
        return httpx.Response(403, request=request, json={"error": {"message": "OpenRouter free route required"}})
    try:
        started = time.time()
        snapshot = _observe(key)
        ident, retry = _reserve(hashlib.sha256(key.encode()).hexdigest(), snapshot, started)
    except (ValueError, InvalidOperation, KeyError, TypeError, OSError, sqlite3.Error,
            httpx.HTTPError, ObservationError):
        return httpx.Response(503, request=request, json={"error": {"message": "OpenRouter free quota unverified"}})
    if not ident:
        return httpx.Response(429, request=request, headers={"Retry-After": str(retry)},
                              json={"error": {"message": "OpenRouter free quota exhausted"}})
    return wire, ident


class FreeTransport(httpx.HTTPTransport):
    def __init__(self, config, model, key):
        super().__init__(retries=0, limits=httpx.Limits(max_keepalive_connections=0))
        self.args = config, model, key

    def handle_request(self, request):
        request.read()
        admitted = _admit(request, *self.args)
        if isinstance(admitted, httpx.Response):
            return admitted
        wire, ident = admitted
        response = super().handle_request(wire)
        if response.is_success:
            _confirm(ident)
        return response


class AsyncFreeTransport(httpx.AsyncHTTPTransport):
    def __init__(self, config, model, key):
        super().__init__(retries=0, limits=httpx.Limits(max_keepalive_connections=0))
        self.args = config, model, key

    async def handle_async_request(self, request):
        await request.aread()
        admitted = await asyncio.to_thread(_admit, request, *self.args)
        if isinstance(admitted, httpx.Response):
            return admitted
        wire, ident = admitted
        response = await super().handle_async_request(wire)
        if response.is_success:
            await asyncio.to_thread(_confirm, ident)
        return response


def async_client(config, model, key):
    return httpx.AsyncClient(transport=AsyncFreeTransport(config, model, key),
                             follow_redirects=False, timeout=httpx.Timeout(600, connect=5))
