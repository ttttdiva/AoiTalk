"""Private challenge state and same-host Windows Job verification."""

import asyncio
import copy
import ctypes
import hashlib
import ipaddress
import os
import secrets
from datetime import datetime, timedelta

import psutil

from src.memory.models.shared_resources import Resource, ResourceEvent, ResourceRequest
from . import process_tree


def peer_process(request):
    """Identify the client endpoint from the OS TCP table, never forwarded headers."""
    peer, server = request.client, request.scope.get("server")
    if not peer or not server or not ipaddress.ip_address(peer.host).is_loopback:
        raise ValueError("local TCP peer required")
    matches = set()
    for connection in psutil.net_connections(kind="tcp"):
        if (
            connection.pid
            and connection.status == psutil.CONN_ESTABLISHED
            and connection.laddr.port == peer.port
            and connection.raddr
            and connection.raddr.port == server[1]
            and ipaddress.ip_address(connection.laddr.ip).is_loopback
            and ipaddress.ip_address(connection.raddr.ip).is_loopback
        ):
            matches.add(connection.pid)
    if len(matches) != 1:
        raise ValueError("peer process unavailable")
    return matches.pop()


def _peer(request):
    p = psutil.Process(peer_process(request))
    if p.username().casefold() != psutil.Process().username().casefold():
        raise ValueError("peer owner mismatch")
    return {"pid": p.pid, "create_time": p.create_time()}


def _valid(row, principal):
    now = datetime.utcnow()
    return (
        row is not None
        and row.owner == principal
        and row.state == "held"
        and row.acquired_at is not None
        and row.expires_at is not None
        and row.expires_at > now
    )


def _empty_challenge_job(challenge):
    """Require OS proof that an expired, unregistered job cannot still run."""
    try:
        name = challenge["name"]
        if (not name.startswith("Local\\AoiTalkResource-") or
            len(name) != len("Local\\AoiTalkResource-") + 64 or
            any(c not in "0123456789abcdef" for c in name[-64:])):
            return False
        k = process_tree._kernel()
        ctypes.set_last_error(0)
        handle = k.OpenJobObjectW(0x0004, False, name)
        if not handle:
            return ctypes.get_last_error() == 2
        try:
            limits = process_tree._query(k, handle, 9, process_tree._Extended())
            accounting = process_tree._query(k, handle, 1, process_tree._Basic())
            return (bool(limits.basic.flags & 0x2000) and
                    not limits.basic.flags & (0x800 | 0x1000) and
                    accounting.active == 0 and not process_tree._job_pids(k, handle, 16))
        finally:
            k.CloseHandle(handle)
    except (OSError, ValueError, KeyError, TypeError):
        return False


async def challenge(runtime, hold_id, principal, request):
    peer = await asyncio.to_thread(_peer, request)
    scope = process_tree._scope()
    async with runtime._session() as session:
        await runtime.service._lock(session)
        row = await session.get(ResourceRequest, hold_id)
        if row is None or row.owner != principal:
            raise KeyError(hold_id)
        if not _valid(row, principal):
            raise ValueError("hold unavailable")
        resources = [await session.get(Resource, n["resource_id"]) for n in row.needs]
        if any(
            r is None
            or not (
                r.kind in ("cpu", "ram", "desktop", "browser")
                or (r.kind == "device" and r.id.startswith("device:"))
            )
            for r in resources
        ):
            raise ValueError("unsupported resource")
        evidence = dict(row.evidence or {})
        previous = evidence.get("observer_challenge") or {}
        if previous:
            if (
                previous.get("peer") == peer
                and previous.get("scope") == scope
                and previous.get("owner") == principal
                and not previous.get("identity")
                and not previous.get("fenced")
                and previous.get("nonce")
                and datetime.fromisoformat(previous["expires"]) > datetime.utcnow()
            ):
                return {
                    "nonce": previous["nonce"],
                    "job_name": previous["name"],
                    "expires_at": previous["expires"],
                }
            if not (
                previous.get("peer") == peer
                and previous.get("scope") == scope
                and previous.get("owner") == principal
                and previous.get("generation") == row.acquired_at.isoformat()
                and previous.get("resources") == [r.id for r in resources]
                and not previous.get("identity")
                and not previous.get("fenced")
                and datetime.fromisoformat(previous["expires"]) <= datetime.utcnow()
                and await asyncio.to_thread(_empty_challenge_job, previous)
            ):
                raise ValueError("observer already requested")
        if evidence.get("resources"):
            raise ValueError("observer already requested")
        nonce = secrets.token_urlsafe(32)
        name = "Local\\AoiTalkResource-" + secrets.token_hex(32)
        expires = min(row.expires_at, datetime.utcnow() + timedelta(seconds=60))
        evidence["observer_challenge"] = {
            "nonce_hash": hashlib.sha256(nonce.encode()).hexdigest(),
            "nonce": nonce,
            "name": name,
            "expires": expires.isoformat(),
            "owner": principal,
            "generation": row.acquired_at.isoformat(),
            "resources": [r.id for r in resources],
            "scope": scope,
            "peer": peer,
        }
        row.evidence = evidence
        await session.commit()
        return {"nonce": nonce, "job_name": name, "expires_at": expires.isoformat()}


async def attach(runtime, hold_id, principal, request, nonce, pid, create_time):
    peer = await asyncio.to_thread(_peer, request)
    async with runtime._session() as session:
        await runtime.service._lock(session)
        row = await session.get(ResourceRequest, hold_id)
        if row is None or row.owner != principal:
            raise KeyError(hold_id)
        evidence = dict(row.evidence or {})
        challenge = evidence.get("observer_challenge") or {}
        digest = hashlib.sha256(nonce.encode()).hexdigest()
        if not secrets.compare_digest(digest, challenge.get("nonce_hash", "")):
            raise ValueError("invalid challenge")
        identity = challenge.get("identity")
        if identity:
            if (
                identity["pid"] == pid
                and identity["create_time"] == create_time
                and challenge["peer"] == peer
            ):
                return {"attached": True}
            raise ValueError("challenge already used")
        if (
            not _valid(row, principal)
            or challenge.get("fenced")
            or challenge.get("owner") != principal
            or challenge.get("generation") != row.acquired_at.isoformat()
            or challenge.get("resources") != [n["resource_id"] for n in row.needs]
            or challenge.get("scope") != process_tree._scope()
            or challenge.get("peer") != peer
            or datetime.fromisoformat(challenge["expires"]) <= datetime.utcnow()
        ):
            raise ValueError("challenge expired or scope changed")
        saved = copy.deepcopy(challenge)
        await session.commit()

    def verify():
        root = psutil.Process(pid)
        if (
            abs(root.create_time() - create_time) > 0.001
            or root.username().casefold()
            != psutil.Process(peer["pid"]).username().casefold()
        ):
            raise ValueError("root identity mismatch")
        if peer["pid"] not in [p.pid for p in root.parents()]:
            raise ValueError("root is not peer child")
        return process_tree.verify_active_job(
            saved["name"], pid, create_time, saved["scope"]
        )

    identity = await asyncio.to_thread(verify)
    async with runtime._session() as session:
        await runtime.service._lock(session)
        row = await session.get(ResourceRequest, hold_id)
        evidence = dict(row.evidence or {}) if row else {}
        challenge = evidence.get("observer_challenge") or {}
        if (
            not _valid(row, principal)
            or challenge != saved
            or challenge.get("fenced")
            or datetime.fromisoformat(challenge["expires"]) <= datetime.utcnow()
        ):
            raise ValueError("challenge changed during verification")
        resources = dict(evidence.get("resources", {}))
        for rid in challenge["resources"]:
            entry = dict(resources.get(rid, {}))
            entry["owned_jobs"] = [*entry.get("owned_jobs", []), identity]
            resources[rid] = entry
            session.add(
                ResourceEvent(
                    request_id=hold_id,
                    event="owned_tree_started",
                    data={"resource_id": rid, "identity": identity},
                )
            )
        challenge["identity"] = identity
        evidence["observer_challenge"] = challenge
        evidence["resources"] = resources
        row.evidence = evidence
        await session.commit()
        return {"attached": True}
