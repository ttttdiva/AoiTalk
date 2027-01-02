"""Muse reset coordination; callers must supply the shared admission and storage ports.

The caller supplies file, store and admission ports. File replacement requires
cooperating writers to hold the same admission lock and preserves security metadata.
The lock cannot control unrelated external Muse applications or file writers.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import re
from typing import Any, AsyncContextManager, Mapping, Protocol

from .muse_http_auth import AuthClient, CookieJar
from .muse_existing_auth import MuseExistingAuthState, _cookie_header


class ResetConflict(Exception):
    """A safe, value-free indication that reset cannot proceed."""


@dataclass(frozen=True)
class FileSnapshot:
    """Private file-port state, including any opaque compare token."""

    auth: MuseExistingAuthState = field(repr=False)
    token: Any = field(repr=False)
    cookie_bytes: bytes = field(repr=False)


class ResetPorts(Protocol):
    """All file compare operations must cover config, cookie and security metadata.

    A ResetConflict from replace_file guarantees that no replacement occurred;
    other exceptions may indicate an unknown file outcome. False from the DB
    CAS guarantees that the target update did not commit.
    """
    def exclusive(self) -> AsyncContextManager[None]: ...
    async def read_target(self) -> Mapping[str, Any]: ...
    async def has_active_or_queued_work(self) -> bool: ...
    async def read_file(self, target: Mapping[str, Any]) -> FileSnapshot: ...
    async def assigned_vm(self, snapshot: FileSnapshot) -> str: ...
    async def replace_file(self, before: FileSnapshot, vm_id: str) -> FileSnapshot: ...
    async def rollback_file(self, before: FileSnapshot, written: FileSnapshot) -> bool: ...
    async def compare_and_swap_target(
        self, before: Mapping[str, Any], after: Mapping[str, Any]
    ) -> bool: ...


async def official_assigned_vm(snapshot: FileSnapshot) -> str:
    """Use only the existing dedicated cookie and the official auth chain."""
    cookie = CookieJar.parse(_cookie_header(snapshot.cookie_bytes.decode("utf-8")))
    client = AuthClient(cookie)
    try:
        return (await client.authenticate()).vm_id
    finally:
        await client.close()


def _matches(target: Mapping[str, Any], auth: MuseExistingAuthState) -> bool:
    return (
        target.get("state_root") == str(auth.state_root)
        and target.get("vm_id") == auth.vm_id
        and target.get("node_id") == auth.node_id
        and target.get("auth_fingerprint") == auth.auth_fingerprint
        and isinstance(target.get("credential_ref"), str)
        and bool(target["credential_ref"])
    )


async def reset_current_vm(ports: ResetPorts, *, owner_id: str, dry_run: bool = False) -> dict[str, str]:
    """Coordinate reset without moving existing bindings, jobs, or credentials.

    Only a definitive CAS rejection permits rollback; an exception may mean a
    committed DB transaction and therefore leaves the file in place. Readback
    determines whether such an outcome is known or remains uncertain.
    """
    async with ports.exclusive() as section:
        def uncertain():
            if hasattr(section, "mark_uncertain"):
                section.mark_uncertain()
            return {"status": "uncertain"}
        target = copy.deepcopy(dict(await ports.read_target()))
        if target.get("allowed_owner_ids") != [owner_id]:
            raise PermissionError("Muse sole owner required")
        if await ports.has_active_or_queued_work():
            raise ResetConflict("Muse work is active or queued")
        before = await ports.read_file(target)
        if not _matches(target, before.auth):
            raise ResetConflict("Muse target changed")
        vm_id = await ports.assigned_vm(before)
        if not isinstance(vm_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", vm_id):
            raise ResetConflict("Muse assignment unavailable")
        if target != dict(await ports.read_target()) or before != await ports.read_file(target):
            raise ResetConflict("Muse target changed")
        if vm_id == before.auth.vm_id:
            return {"status": "unchanged"}
        if dry_run:
            return {"status": "ready"}
        try:
            written = await ports.replace_file(before, vm_id)
        except ResetConflict:
            raise
        except Exception:
            return uncertain()
        if (written.auth.vm_id != vm_id or written.auth.node_id != before.auth.node_id
                or written.auth.cookie_path != before.auth.cookie_path
                or written.auth.state_root != before.auth.state_root
                or written.cookie_bytes != before.cookie_bytes):
            # A file port that cannot prove what it wrote must not trigger a DB write.
            try:
                rolled_back = await ports.rollback_file(before, written)
            except Exception:
                rolled_back = False
            if not rolled_back:
                return uncertain()
            raise ResetConflict("Muse file changed")
        updated = copy.deepcopy(target)
        updated["vm_id"] = vm_id
        updated["auth_fingerprint"] = written.auth.auth_fingerprint
        try:
            committed = await ports.compare_and_swap_target(target, updated)
        except Exception:
            try:
                current = dict(await ports.read_target())
                file_now = await ports.read_file(updated)
                if current == updated and file_now == written:
                    return {"status": "updated"}
            except Exception:
                pass
            return uncertain()
        if not committed:
            try:
                rolled_back = await ports.rollback_file(before, written)
            except Exception:
                rolled_back = False
            if not rolled_back:
                return uncertain()
            raise ResetConflict("Muse target changed")
        try:
            if dict(await ports.read_target()) == updated and await ports.read_file(updated) == written:
                return {"status": "updated"}
        except Exception:
            pass
        return uncertain()
