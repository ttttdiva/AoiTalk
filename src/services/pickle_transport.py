"""Pickle's private Google Sheets task queue; no desktop or Android runtime."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import os
import re
import time
from urllib.parse import quote
from uuid import uuid4

import httpx

from src.jobs.types import FailureClass
from src.security.field_crypto import decrypt_text_if_needed, encrypt_text, is_encrypted_value
from src.services.agent_storage import data_root
from src.services.remote_agent_channel import RemoteAgentError, RemoteDispatchRejected, RemoteMessageTooLong

SCOPE = "https://www.googleapis.com/auth/drive.file"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
HEADERS = ["Id", "Task", "Status", "Category", "Reply", "Result", "CreatedAt"]
CATEGORY = "aoitalk"
CELL_LIMIT = 45000
_ID = re.compile(r"[A-Za-z0-9_-]{1,255}")
_MARKER = re.compile(r"[a-f0-9]{32}")
_AAD = "pickle.sheets.refresh_token"


def google_client() -> tuple[str, str, str]:
    own = tuple(os.getenv("PICKLE_GOOGLE_" + k, "").strip()
                for k in ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI"))
    if own[0] or own[1]:
        return own
    shared = tuple(os.getenv("GOOGLE_CALENDAR_" + k, "").strip()
                   for k in ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI"))
    return shared[0], shared[1], own[2] or shared[2]


def connection_path():
    return data_root() / "agents" / "pickle" / "connection.json"


def connection():
    try:
        value = json.loads(connection_path().read_text(encoding="utf-8"))
        client_id, secret, _ = google_client()
        if (not isinstance(value, dict) or not client_id or not secret
                or value.get("client_id") != client_id
                or not isinstance(value.get("sheet_id"), str)
                or not _ID.fullmatch(value["sheet_id"])
                or not isinstance(value.get("refresh_token"), str)
                or not is_encrypted_value(value["refresh_token"])):
            return None
        return value
    except (OSError, ValueError, TypeError):
        return None


def save_connection(sheet_id: str, refresh_token: str, *, verified: bool = False) -> None:
    client_id, secret, _ = google_client()
    if not client_id or not secret or not _ID.fullmatch(sheet_id) or not refresh_token:
        raise ValueError("Invalid Pickle connection")
    encrypted = encrypt_text(refresh_token, aad=_AAD)
    if not is_encrypted_value(encrypted):
        raise RuntimeError("Pickle credential encryption unavailable")
    path = connection_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".connection-{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps({"sheet_id": sheet_id, "client_id": client_id,
                                   "refresh_token": encrypted,
                                   "verified": verified}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def pickle_connection_stamp():
    try:
        return str(connection_path().stat().st_mtime_ns)
    except OSError:
        return ""


def pickle_target(config=None) -> str:
    value = connection()
    return value["sheet_id"] if value else ""


def pickle_ready(config=None) -> bool:
    value = connection()
    return bool(value and value.get("verified") is True and value.get("revoked") is not True)


def mark_revoked() -> None:
    """Record a dead refresh token so the route stops being selected and
    OAuth setup may reconnect instead of refusing as already connected."""
    value = connection()
    if not value or value.get("revoked") is True:
        return
    value = {**value, "verified": False, "revoked": True}
    path = connection_path()
    tmp = path.with_name(f".connection-{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def task_id(marker: str) -> str:
    if not _MARKER.fullmatch(marker):
        raise RemoteAgentError(FailureClass.INVALID_OUTPUT, "Invalid Pickle task marker")
    return "aoitalk-" + marker


def _task_cells(prompt: str, marker: str) -> tuple[str, list[tuple[str, str]]]:
    """The queue monitor can read preceding rows for this attempt, never other Jobs."""
    if len(prompt) <= CELL_LIMIT and len(prompt.encode("utf-16-le")) <= 2 * CELL_LIMIT:
        return prompt, []
    ref, _, rest = prompt.partition("\n")
    attempt, separator, body = rest.partition("\n")
    if not separator or not re.fullmatch(r"AoiTalk attempt: [A-Za-z0-9_-]{1,255}", attempt) or len(prompt) > 768_000:
        raise RemoteMessageTooLong(FailureClass.CONTEXT_LENGTH, "Pickle task exceeds Sheets transfer capacity")
    # Status, category and ID all exclude these rows from the pending-task monitor.
    # Keep each code point whole, including non-BMP text that takes two UTF-16 units.
    prefix = f"context-{marker}-"
    header = attempt + "\n"
    width = CELL_LIMIT - len(header)
    pages = []
    start = 0
    while start < len(body):
        part = body[start:start + width]
        if len(part.encode("utf-16-le")) > width * 2:
            part = part[:width // 2]
        pages.append((prefix + str(len(pages) + 1), header + part))
        start += len(part)
    task = (f"{ref}\n{attempt}\nRead the preceding context rows with IDs {prefix}1 through "
            f"{prefix}{len(pages)} in numeric order for this attempt only. Remove the first "
            "line (attempt reference) from each Task cell and join the remaining text without "
            "separators. Follow that complete assignment. If any part is missing, report failure. "
            "Write your result only in this pending task row.")
    return task, pages


def _error(status: int, *, auth: bool = False) -> RemoteAgentError:
    if auth or status in (401, 403):
        kind = FailureClass.AUTHENTICATION
    elif status == 429:
        kind = FailureClass.RATE_LIMITED
    else:
        kind = FailureClass.UNAVAILABLE
    return RemoteAgentError(kind, f"Pickle Sheets request failed (HTTP {status})")


class PickleTransport:
    """Each turn is a durable, uniquely identified row in a dedicated sheet."""

    def __init__(self, sheet_id: str, *, http=None, refresh_token=None, client_config=None):
        if not _ID.fullmatch(sheet_id):
            raise RemoteAgentError(FailureClass.AUTHENTICATION, "Invalid Pickle sheet ID")
        self.sheet_id = sheet_id
        self.http = http
        self.refresh_token = refresh_token
        self.client_config = client_config
        self.access_token = ""
        self.expires = 0.0
        self.last_poll = {}
        self.claimed_marker = None

    @asynccontextmanager
    async def session(self, deadline: float):
        yield

    def _request(self, method, url, **kwargs):
        try:
            if self.http is not None:
                return self.http.request(method, url, **kwargs)
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                return client.request(method, url, **kwargs)
        except httpx.HTTPError:
            # An append whose response is lost must never be automatically replayed.
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Pickle Sheets request outcome unavailable") from None

    def _access(self):
        if self.access_token and time.monotonic() < self.expires:
            return self.access_token
        refresh = self.refresh_token
        if refresh is None:
            value = connection()
            if not value or value["sheet_id"] != self.sheet_id:
                raise RemoteAgentError(FailureClass.AUTHENTICATION, "Pickle Sheets connection not configured")
            try:
                refresh = decrypt_text_if_needed(value["refresh_token"], aad=_AAD)
            except Exception:
                raise RemoteAgentError(FailureClass.AUTHENTICATION, "Pickle Sheets credential unavailable") from None
        client_id, secret, _ = self.client_config or google_client()
        if not client_id or not secret or not refresh:
            raise RemoteAgentError(FailureClass.AUTHENTICATION, "Pickle Sheets authorization required")
        response = self._request("POST", TOKEN_URL, data={
            "client_id": client_id, "client_secret": secret,
            "grant_type": "refresh_token", "refresh_token": refresh,
        })
        if response.status_code != 200:
            if response.status_code == 400:
                try:
                    dead = response.json().get("error") == "invalid_grant"
                except ValueError:
                    dead = False
                if dead and self.refresh_token is None:
                    mark_revoked()
            raise _error(response.status_code, auth=response.status_code == 400)
        try:
            data = response.json()
            token = data["access_token"]
            if not isinstance(token, str) or not token:
                raise ValueError
            if data.get("scope") and SCOPE not in data["scope"].split():
                raise RemoteAgentError(FailureClass.AUTHENTICATION, "Pickle Sheets scope not authorized")
            self.access_token = token
            self.expires = time.monotonic() + max(0, min(int(data.get("expires_in", 3600)), 86400) - 60)
            return token
        except (KeyError, TypeError, ValueError):
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Invalid Google token response") from None

    def _values(self, method, range_name, *, suffix="", params=None, body=None):
        url = f"{SHEETS_URL}/{self.sheet_id}/values/{quote(range_name, safe='')}{suffix}"
        for i in range(3 if method == "GET" else 1):
            try:
                token = self._access()
            except RemoteAgentError as exc:
                if suffix == ":append":
                    raise RemoteDispatchRejected(exc.failure, str(exc)) from exc
                raise
            response = self._request(method, url, params=params, json=body,
                                     headers={"Authorization": "Bearer " + token})
            if response.status_code == 200:
                try:
                    value = response.json()
                    if not isinstance(value, dict):
                        raise ValueError
                    return value
                except ValueError:
                    raise RemoteAgentError(FailureClass.UNAVAILABLE, "Invalid Google Sheets response") from None
            if method == "GET" and response.status_code in (429, 500, 502, 503, 504) and i < 2:
                time.sleep(2 ** i)
                continue
            error = _error(response.status_code)
            if suffix == ":append" and response.status_code in {400, 401, 403, 404, 413, 422, 429}:
                raise RemoteDispatchRejected(error.failure, str(error))
            raise error

    def _rows(self):
        data = self._values("GET", "Tasks!A:G", params={"valueRenderOption": "UNFORMATTED_VALUE"})
        rows = data.get("values", [])
        if not isinstance(rows, list) or not rows or rows[0][:7] != HEADERS:
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Pickle queue header is missing or changed")
        return rows[1:]

    def _find(self, marker, *, pages=None):
        ident = task_id(marker)
        rows = self._rows()
        matches = [(i, list(row) + [""] * max(0, 7 - len(row)))
                   for i, row in enumerate(rows, 2)
                   if isinstance(row, list) and row and row[0] == ident]
        if len(matches) > 1:
            raise RemoteAgentError(FailureClass.INVALID_OUTPUT, "Duplicate Pickle task identity")
        if matches and matches[0][1][3] != CATEGORY:
            raise RemoteAgentError(FailureClass.INVALID_OUTPUT, "Pickle task category changed")
        if pages is not None:
            existing = [row[:4] for row in rows if isinstance(row, list) and row
                        and str(row[0]).startswith(f"context-{marker}-")]
            expected = [[key, text, "context", "aoitalk-context"] for key, text in pages]
            if existing != (expected if matches else []):
                raise RemoteAgentError(FailureClass.INVALID_OUTPUT, "Pickle task context missing or changed")
        return matches[0] if matches else None

    def preflight(self):
        self._rows()

    def send(self, prompt: str, attachments=()):
        ref = prompt.splitlines()[0] if prompt else ""
        if not ref.startswith("AoiTalk task reference: "):
            raise RemoteDispatchRejected(FailureClass.INVALID_OUTPUT, "Missing Pickle task reference")
        marker = ref.removeprefix("AoiTalk task reference: ")
        ident = task_id(marker)
        if attachments:
            if any(not isinstance(item.get("content"), str) for item in attachments):
                raise RemoteDispatchRejected(FailureClass.TOOL_DENIED, "Pickle Sheets supports text attachments only")
            prompt += "\n\nJob text attachments (JSON):\n" + json.dumps(attachments, ensure_ascii=False)
        prompt, pages = _task_cells(prompt, marker)
        try:
            old = self._find(marker, pages=pages)
        except RemoteAgentError as exc:
            # Pre-append lookup failed. An identity conflict could still mean
            # the marker already exists and requires reconciliation.
            if exc.failure == FailureClass.INVALID_OUTPUT:
                raise
            raise RemoteDispatchRejected(exc.failure, str(exc)) from exc
        if old:
            if old[1][1] != prompt:
                raise RemoteAgentError(FailureClass.INVALID_OUTPUT, "Pickle task identity reused for different input")
            return
        created = datetime.now(timezone.utc).isoformat()
        values = [[key, text, "context", "aoitalk-context", "", "", created] for key, text in pages]
        values.append([ident, prompt, "pending", CATEGORY, "", "", created])
        self._values("POST", "Tasks!A:G", suffix=":append",
                     params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                     body={"values": values})

    def result(self, marker: str):
        now = time.monotonic()
        if now - self.last_poll.get(marker, -1e9) < 15:
            return None
        self.last_poll[marker] = now
        match = self._find(marker)
        if not match:
            return None
        _, row = match
        status = str(row[2]).strip().lower()
        if status == "running":
            self.claimed_marker = marker
            return None
        if status == "pending":
            return None
        if status == "cancelled":
            raise RemoteAgentError(FailureClass.CANCELLED, "Pickle task cancelled")
        if status == "failed":
            raise RemoteAgentError(FailureClass.UNAVAILABLE, "Pickle worker reported failure")
        if status == "quota_exhausted":
            raise RemoteAgentError(FailureClass.QUOTA_EXHAUSTED, "Pickle daily allowance exhausted")
        if status != "done" or not isinstance(row[5], str) or not row[5].strip():
            raise RemoteAgentError(FailureClass.INVALID_OUTPUT, "Pickle task returned invalid terminal data")
        return row[5]

    def cancel(self, marker):
        match = self._find(marker)
        if match and str(match[1][2]).strip().lower() == "pending":
            # A worker may claim the row between lookup and cancellation.
            # Match the pending value on the server instead of overwriting C.
            url = f"{SHEETS_URL}/{self.sheet_id}"
            headers = {"Authorization": "Bearer " + self._access()}
            metadata = self._request("GET", url, headers=headers,
                                     params={"fields": "sheets(properties(sheetId,title))"})
            if metadata.status_code != 200:
                raise _error(metadata.status_code)
            try:
                tab = next(sheet["properties"]["sheetId"] for sheet in metadata.json()["sheets"]
                           if sheet["properties"]["title"] == "Tasks")
            except (KeyError, TypeError, ValueError, StopIteration):
                raise RemoteAgentError(FailureClass.UNAVAILABLE, "Pickle queue tab missing") from None
            cell = {"sheetId": tab, "startRowIndex": match[0] - 1, "endRowIndex": match[0],
                    "startColumnIndex": 2, "endColumnIndex": 3}
            change = {"find": "pending", "replacement": "cancelled", "matchEntireCell": True,
                      "range": cell}
            response = self._request("POST", url + ":batchUpdate", headers=headers,
                                     json={"requests": [{"findReplace": change}]})
            if response.status_code != 200:
                raise _error(response.status_code)
