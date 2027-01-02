"""Read-only Google Drive OAuth, Health Sync folder discovery, and incremental import.

Tokens and raw exports use the existing field encryption. OAuth state is random,
one-time, owner-bound and short-lived. No Drive access is performed by the AI.
"""
from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import io
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import delete, func, or_, select, tuple_

from ..memory.models.conversations import ConversationParticipant, ConversationSession
from ..memory.models.health_drive import GoogleDriveHealthConnection as Connection
from ..memory.models.health_drive import GoogleDriveHealthExport as Export
from ..security.field_crypto import decrypt_text_if_needed, encrypt_text
from .google_drive_oauth import (
    DRIVE_URL, FOLDER_MIME, MAX_LIST_PAGES, SCOPE_READONLY, DriveError, GoogleDriveConnector,
    valid_drive_id as _valid_id,
)
from .health_sync_csv import (
    HEALTH_METRICS, JST, HealthCsvError, parse_health_export, summarize_health, summarize_periods,
)

logger = logging.getLogger(__name__)
STATE_PREFIX = "health-drive."
SCOPE = SCOPE_READONLY
HEALTH_FOLDER = re.compile(r"^Health Sync(?:$|[ _-])", re.IGNORECASE)
CSV_MIMES = {"text/csv", "text/plain", "application/octet-stream", "application/vnd.ms-excel"}
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_DOWNLOADS = 30
MAX_FOLDERS = 200
MAX_SUMMARY_FILES = 1500
MAX_SUMMARY_BYTES = 32 * 1024 * 1024
MAX_SUMMARY_ROWS = 400_000


DriveHealthError = DriveError


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _export_aad(owner: UUID, account: str, file_id: str, version: str) -> str:
    return f"google_drive_health_exports.payload:{owner}:{account}:{file_id}:{version}"


def decode_export(export: Export) -> bytes:
    encoded = decrypt_text_if_needed(
        export.payload,
        aad=_export_aad(export.user_id, export.account_id, export.file_id, export.version),
    )
    return base64.b64decode(encoded or "", validate=True)


def _parse_modified(value: Any) -> datetime:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError
        return result.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, TypeError, OverflowError):
        raise DriveHealthError("invalid_drive_metadata", 502) from None


def _extract_csv_headers(payload: bytes) -> list[str]:
    """Return sanitized CSV header column names only (never values)."""
    try:
        text = payload.decode("utf-8-sig")
        headers = next(csv.reader(io.StringIO(text), strict=True), ())
    except (UnicodeError, csv.Error):
        return []
    return [str(h).strip()[:64] for h in headers if str(h).strip()][:30]


def _serialize_complete_scan(
    account_id: str,
    folder_ids: list[str],
    synced_at: datetime,
    versions: list[tuple[str, str]],
) -> str:
    return json.dumps(
        {
            "account_id": account_id,
            "folder_ids": list(folder_ids),
            "synced_at": synced_at.replace(tzinfo=timezone.utc).isoformat(),
            "versions": [[fid, ver] for fid, ver in versions],
        },
        separators=(",", ":"),
    )


def _deserialize_complete_scan(
    raw: str | None,
    *,
    account_id: str,
    folder_ids: list[str],
) -> tuple[str, tuple[tuple[str, str], ...]] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("account_id") != account_id or list(data.get("folder_ids") or []) != list(folder_ids):
        return None
    synced_at = data.get("synced_at")
    versions_raw = data.get("versions")
    if not isinstance(synced_at, str) or not isinstance(versions_raw, list):
        return None
    versions: list[tuple[str, str]] = []
    for item in versions_raw:
        if isinstance(item, (list, tuple)) and len(item) == 2 and all(isinstance(x, str) for x in item):
            versions.append((item[0], item[1]))
        else:
            return None
    return synced_at, tuple(versions)


class GoogleDriveHealthService(GoogleDriveConnector):
    model = Connection
    state_prefix = STATE_PREFIX
    new_row_values = {"folder_ids": []}

    def __init__(self, session_factory, *, transport=None):
        super().__init__(session_factory, transport=transport)
        # History has no folder column. Never fall back to all account exports
        # when the current folder scan is absent, partial or no longer valid.
        self._scans: dict[UUID, tuple] = {}

    def _connected(self, row, account: str, scope: str) -> None:
        if row.account_id != account:
            row.folder_ids = []
            row.last_sync_at = row.last_attempt_at = None
            row.last_complete_scan = None
        self._scans.pop(row.user_id, None)

    async def settings(self, owner: UUID) -> dict:
        async with await self.session_factory() as session:
            row = await self._connection(session, owner)
            count = 0
            if row and row.account_id:
                count = (await session.execute(select(func.count(func.distinct(Export.file_id))).where(
                    Export.user_id == owner, Export.account_id == row.account_id))).scalar_one()
            return {
                "configured": self.configured,
                "connected": bool(row and row.refresh_token),
                "email": row.email if row else None,
                "folder_ids": list(row.folder_ids or []) if row else [],
                "enabled": bool(row and row.enabled),
                "imported_files": int(count),
                "last_sync_at": row.last_sync_at.replace(tzinfo=timezone.utc).isoformat() if row and row.last_sync_at else None,
                "sync_status": row.sync_status if row else "idle",
            }

    async def _require_private_chat(self, actor: UUID, session_id: UUID, *, transaction=None) -> None:
        from ..memory.models.agent_identity import Agent
        from .agent_private_provisioning import is_default_chat_agent
        from .conversation_agent_service import implicit_default_chat_agent_id

        chat = ConversationSession
        participant = ConversationParticipant
        other = select(participant.id).where(
            participant.session_id == chat.id,
            participant.status != "left",
            ~or_(participant.participant_type == "character",
                 (participant.participant_type == "user") & (participant.participant_id == str(actor))),
        ).exists()
        query = select(
            chat.id, chat.agent_id, chat.context, Agent.created_by, Agent.idempotency_key,
        ).select_from(chat).outerjoin(Agent, Agent.id == chat.agent_id).where(
            chat.id == session_id, chat.user_id == str(actor), chat.deleted_at.is_(None),
            chat.is_group_chat.is_(False), chat.project_id.is_(None), chat.app_id.is_(None), ~other,
        )
        if transaction is None:
            async with await self.session_factory() as session:
                row = (await session.execute(query)).one_or_none()
        else:
            # Serialize sharing changes against this write. The optional agent is
            # an outer join, so PostgreSQL must only lock the conversation row.
            row = (await transaction.execute(query.with_for_update(of=chat))).one_or_none()
        if row is None or row.id != session_id:
            raise DriveHealthError("health_reference_denied", 403)
        # The marker distinguishes an implicit provision from an explicit bind.
        # Independently verify the persisted agent belongs to this owner.
        if row.agent_id is not None and (
            implicit_default_chat_agent_id(row.agent_id, row.context) is None
            or not is_default_chat_agent(row, actor)
        ):
            raise DriveHealthError("health_reference_denied", 403)

    async def private_chat_summary(self, *, actor: UUID, session_id: UUID, metric: str,
                                   period: str, start=None, end=None) -> dict:
        await self._require_private_chat(actor, session_id)
        result = await self.chat_summary(owner=actor, actor=actor, allowed_metrics=frozenset({metric}),
                                         period=period, start=start, end=end)
        # Membership may have changed while parsing exports off the event loop.
        await self._require_private_chat(actor, session_id)
        return result

    async def chat_summary(self, *, owner: UUID, actor: UUID, allowed_metrics: frozenset[str],
                           period="day", start=None, end=None) -> dict:
        """Internal only. The caller supplies the private chat's authorized metrics."""
        if (not isinstance(owner, UUID) or actor != owner or not isinstance(allowed_metrics, frozenset)
                or not allowed_metrics or not allowed_metrics <= HEALTH_METRICS):
            raise DriveHealthError("health_reference_denied", 403)
        return await self.summary(owner, period=period, start=start, end=end, metrics=allowed_metrics)

    async def summary(self, owner: UUID, *, period="day", start=None, end=None, metrics=HEALTH_METRICS) -> dict:
        now = datetime.now(JST)
        try:
            last = date.fromisoformat(end) if end is not None else now.date()
            first = date.fromisoformat(start) if start is not None else last - timedelta(days=29)
            summarize_periods([], period=period, start=first, end=last, now=now)
        except (TypeError, ValueError, OverflowError):
            raise DriveHealthError("invalid_health_range", 422) from None

        synced_at = None

        def result(status, rows=None, skipped=0, coverage=None, conflicts=None, unknown_columns=None):
            return {"status": status, "period": period, "start": first.isoformat(),
                    "end": last.isoformat(), "skipped_files": skipped, "rows": rows or [],
                    "coverage": coverage or [], "conflict_metrics": conflicts or [],
                    "synced_at": synced_at, "unknown_columns": unknown_columns or []}

        async with await self.session_factory() as session:
            row = await self._connection(session, owner)
            if not row or not row.refresh_token or not row.account_id:
                return result("disconnected")
            if not row.enabled or not row.folder_ids:
                return result("disabled")
            scan = self._scans.get(owner)
            scan_from_memory = False
            is_stale = False
            if (scan and row.sync_status == "ok"
                    and scan[:3] == (row.account_id, tuple(row.folder_ids), row.last_sync_at)):
                scan_from_memory = True
                versions = scan[3]
                synced_at = row.last_sync_at.replace(tzinfo=timezone.utc).isoformat()
            else:
                persisted = _deserialize_complete_scan(
                    getattr(row, "last_complete_scan", None),
                    account_id=row.account_id,
                    folder_ids=list(row.folder_ids),
                )
                if persisted is None:
                    return result("partial")
                synced_at, versions = persisted
                is_stale = True
            if len(versions) > MAX_SUMMARY_FILES:
                return result("limit")
            data_size = skipped = record_count = 0
            unknown_cols: set[str] = set()
            snapshots = []
            for index in range(0, len(versions), 8):
                batch = versions[index:index + 8]
                exports = (await session.execute(select(Export).where(
                    Export.user_id == owner, Export.account_id == row.account_id,
                    tuple_(Export.file_id, Export.version).in_(batch),
                ))).scalars().all()
                if len(exports) != len(batch):
                    return result("partial")
                for export in exports:
                    try:
                        payload = decode_export(export)
                    except Exception:
                        raise DriveHealthError("health_history_unavailable", 503) from None
                    data_size += len(payload)
                    if data_size > MAX_SUMMARY_BYTES:
                        return result("limit")
                    try:
                        parsed = await asyncio.to_thread(parse_health_export, payload, metrics)
                    except HealthCsvError:
                        skipped += 1
                        for col in _extract_csv_headers(payload):
                            if len(unknown_cols) < 30:
                                unknown_cols.add(col)
                        continue
                    snapshots.append((export.modified_at.replace(tzinfo=timezone.utc), parsed))
                    record_count += len(parsed)
                    if record_count > MAX_SUMMARY_ROWS:
                        return result("limit")
        if scan_from_memory and self._scans.get(owner) is not scan:
            return result("partial")
        sorted_unknown = sorted(unknown_cols)
        if skipped and skipped == len(versions):
            return result("unknown_csv", skipped=skipped, unknown_columns=sorted_unknown)
        rows, coverage, conflicts = await asyncio.to_thread(
            summarize_health, snapshots, metrics=metrics, period=period, start=first, end=last, now=now)
        if scan_from_memory and self._scans.get(owner) is not scan:
            return result("partial")
        if conflicts:
            status = "conflict"
        elif is_stale:
            status = "stale"
        elif skipped:
            status = "partial"
        else:
            status = "ok" if rows else "empty"
        return result(status, rows, skipped, coverage, conflicts, sorted_unknown)

    async def _folders(self, token):
        query = f"trashed = false and 'me' in owners and mimeType = '{FOLDER_MIME}' and name contains 'Health Sync'"
        found = []
        async for item in self._list(token, query):
            name = item.get("name")
            if item.get("mimeType") == FOLDER_MIME and isinstance(name, str) and HEALTH_FOLDER.match(name):
                found.append({"id": item["id"], "name": name[:255]})
                if len(found) > MAX_FOLDERS:
                    raise DriveHealthError("too_many_health_folders", 409)
        return sorted(found, key=lambda item: (item["name"], item["id"]))

    async def folders(self, owner):
        async with await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if row is None or not row.refresh_token:
                raise DriveHealthError("not_connected", 409)
            token = await self._access(row)
            found = await self._folders(token)
            await session.commit()
            return found

    async def configure(self, owner, *, folder_ids, enabled):
        ids = list(dict.fromkeys(folder_ids))
        if len(ids) > MAX_FOLDERS or not all(_valid_id(x) for x in ids):
            raise DriveHealthError("invalid_folder_selection")
        if enabled and not ids:
            raise DriveHealthError("select_health_folders")
        async with await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if not row or not row.refresh_token:
                raise DriveHealthError("not_connected", 409)
            if ids:
                available = {item["id"] for item in await self._folders(await self._access(row))}
                if not set(ids) <= available:
                    raise DriveHealthError("invalid_folder_selection")
            if list(row.folder_ids or []) != ids:
                row.last_complete_scan = None
            self._scans.pop(owner, None)
            row.folder_ids = ids
            row.enabled = enabled
            row.last_attempt_at = None
            await session.commit()
        return await self.settings(owner)

    async def _download(self, token, file_id):
        try:
            async with self._client() as client:
                async with client.stream("GET", DRIVE_URL + "/files/" + file_id,
                                         params={"alt": "media"},
                                         headers={"Authorization": "Bearer " + token}) as res:
                    if res.status_code != 200:
                        raise DriveHealthError("drive_download_failed", 502)
                    data = bytearray()
                    async for chunk in res.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_FILE_BYTES:
                            raise DriveHealthError("export_too_large", 409)
                    return bytes(data)
        except httpx.HTTPError:
            raise DriveHealthError("drive_download_failed", 502) from None

    async def _import(self, session, row, token, versions):
        available = {item["id"] for item in await self._folders(token)}
        if not set(row.folder_ids or []) <= available or not row.folder_ids:
            raise DriveHealthError("health_folder_missing", 409)
        # Only traverse explicitly selected, owned folders; never follow shortcuts.
        queue = list(row.folder_ids)
        visited = set()
        seen_files = set()
        existing = set((await session.execute(select(Export.file_id, Export.version).where(
            Export.user_id == row.user_id, Export.account_id == row.account_id))).all())
        page_budget = [MAX_LIST_PAGES]
        downloaded = 0
        partial = False
        while queue:
            folder = queue.pop(0)
            if folder in visited:
                continue
            visited.add(folder)
            if len(visited) > MAX_FOLDERS:
                raise DriveHealthError("too_many_health_folders", 409)
            query = f"trashed = false and 'me' in owners and '{folder}' in parents"
            async for item in self._list(token, query,
                fields="id,name,mimeType,version,modifiedTime,size,md5Checksum", page_budget=page_budget):
                file_id = item["id"]
                mime = item.get("mimeType")
                name = item.get("name")
                if mime == FOLDER_MIME:
                    queue.append(file_id)
                    continue
                if file_id in seen_files or not isinstance(name, str) or not name.lower().endswith(".csv") or mime not in CSV_MIMES:
                    continue
                seen_files.add(file_id)
                version = str(item.get("version") or "")
                if not version.isdecimal() or len(version) > 80:
                    raise DriveHealthError("invalid_drive_metadata", 502)
                versions.append((file_id, version))
                if (file_id, version) in existing:
                    continue
                if downloaded >= MAX_DOWNLOADS:
                    partial = True
                    continue
                try:
                    size = int(item.get("size") or 0)
                except (TypeError, ValueError):
                    raise DriveHealthError("invalid_drive_metadata", 502) from None
                if size > MAX_FILE_BYTES:
                    raise DriveHealthError("export_too_large", 409)
                data = await self._download(token, file_id)
                checksum = item.get("md5Checksum")
                if len(data) != size or not isinstance(checksum, str) or hashlib.md5(data, usedforsecurity=False).hexdigest() != checksum:
                    # A changing export is retried on the next sweep.
                    raise DriveHealthError("export_changed_during_download", 409)
                session.add(Export(user_id=row.user_id, account_id=row.account_id,
                    file_id=file_id, version=version, name=name[:255],
                    modified_at=_parse_modified(item.get("modifiedTime")),
                    payload=encrypt_text(base64.b64encode(data).decode(),
                        aad=_export_aad(row.user_id, row.account_id, file_id, version))))
                existing.add((file_id, version))
                downloaded += 1
        return not partial

    async def sync(self, owner, *, scheduled=False):
        async with await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if not row or not row.refresh_token or not row.folder_ids or not row.enabled:
                if scheduled:
                    return
                raise DriveHealthError("sync_not_enabled", 409)
            if scheduled and row.last_attempt_at and row.last_attempt_at > _now() - timedelta(minutes=15):
                return
            row.last_attempt_at = _now()
            try:
                token = await self._access(row)
                versions = []
                complete = await self._import(session, row, token, versions)
                row.sync_status = "ok" if complete else "partial"
                if complete:
                    row.last_sync_at = _now()
                    row.last_complete_scan = _serialize_complete_scan(
                        row.account_id, list(row.folder_ids or []), row.last_sync_at, versions
                    )
                else:
                    # Continue on the next worker sweep, not another 15 minutes.
                    row.last_attempt_at = _now() - timedelta(minutes=15)
                scan = (row.account_id, tuple(row.folder_ids), row.last_sync_at, tuple(versions))
                await session.commit()
                if complete:
                    self._scans[owner] = scan
                else:
                    self._scans.pop(owner, None)
            except DriveHealthError as exc:
                await session.rollback()
                row = await self._connection(session, owner, lock=True)
                if row and row.enabled:
                    row.last_attempt_at = _now()
                    row.sync_status = exc.code
                    await session.commit()
                if not scheduled:
                    raise
        return await self.settings(owner)

    async def disconnect(self, owner, *, delete_history=False):
        async with await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if row:
                row.access_token = row.refresh_token = row.expires_at = None
                row.oauth_state_hash = row.oauth_verifier = row.oauth_expires_at = None
                row.enabled = False
                row.folder_ids = []
                row.sync_status = "idle"
                row.last_complete_scan = None
            self._scans.pop(owner, None)
            if delete_history:
                await session.execute(delete(Export).where(Export.user_id == owner))
                if row:
                    row.last_sync_at = row.last_attempt_at = None
            await session.commit()
        return await self.settings(owner)

    async def due_owners(self):
        async with await self.session_factory() as session:
            return list((await session.execute(select(Connection.user_id).where(
                Connection.enabled.is_(True), Connection.refresh_token.is_not(None),
                or_(Connection.last_attempt_at.is_(None),
                    Connection.last_attempt_at <= _now() - timedelta(minutes=15)),
            ).order_by(Connection.last_attempt_at.asc().nullsfirst()).limit(20))).scalars())


class GoogleDriveHealthWorker:
    """Server lifecycle worker; only explicitly enabled connections are polled."""
    def __init__(self, service):
        self.service = service
        self.task = None

    async def start(self):
        if self.service.configured and self.task is None:
            self.task = asyncio.create_task(self._run(), name="health-drive-sync")

    async def stop(self):
        if _ACTIVE_HEALTH_SERVICE is self.service:
            set_active_health_service(None)
        task, self.task = self.task, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self):
        while True:
            try:
                for owner in await self.service.due_owners():
                    try:
                        await self.service.sync(owner, scheduled=True)
                    except Exception as exc:
                        logger.warning("Health Drive sync failed (%s)", type(exc).__name__)
            except Exception as exc:
                logger.warning("Health Drive worker unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(60)


_ACTIVE_HEALTH_SERVICE: GoogleDriveHealthService | None = None


def set_active_health_service(service: GoogleDriveHealthService | None) -> None:
    """Register the process-wide health service instance for normal-chat tool reads."""
    global _ACTIVE_HEALTH_SERVICE
    _ACTIVE_HEALTH_SERVICE = service


def get_active_health_service() -> GoogleDriveHealthService | None:
    return _ACTIVE_HEALTH_SERVICE
