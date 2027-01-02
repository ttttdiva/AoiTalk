"""Shared Google Drive OAuth and bounded v3 reads for owner-bound connections.

Each feature keeps its own connection table, state prefix, scope and tokens.
OAuth state is random, one-time, owner-bound and short-lived.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urlparse
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..api.public_base_path import normalize_public_base_path
from ..security.field_crypto import decrypt_text_if_needed, encrypt_text

SCOPE_READONLY = "https://www.googleapis.com/auth/drive.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_URL = "https://www.googleapis.com/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"
MAX_LIST_PAGES = 250
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


class DriveError(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code = code
        self.status = status
        super().__init__(code)


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def valid_drive_id(value: Any) -> bool:
    return isinstance(value, str) and _SAFE_ID.fullmatch(value) is not None


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


class GoogleDriveConnector:
    """OAuth lifecycle and read helpers over one owner-keyed connection model."""

    model: Any
    state_prefix: str
    scope = SCOPE_READONLY
    new_row_values: dict[str, Any] = {}

    def __init__(self, session_factory, *, transport=None):
        self.session_factory = session_factory
        self.transport = transport

    def _request_scope(self, row, scope: str | None) -> str:
        """Scope to request; a connector with a choice remembers it on the row."""
        return self.scope

    def _pending_scope(self, row) -> str:
        return self.scope

    def _granted_scope(self, row) -> str:
        return self.scope

    def _connected(self, row, account: str, scope: str) -> None:
        """Reset feature state when a (possibly different) account is connected."""

    @property
    def credentials(self):
        # Reuse the Calendar *client configuration*, never its tokens.
        # A dedicated client requires its own complete configuration. A redirect
        # alone may override the reused Calendar client's registered callback.
        client_id, secret, redirect = tuple(os.getenv("GOOGLE_DRIVE_" + key, "").strip()
                          for key in ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI"))
        if client_id or secret:
            return client_id, secret, redirect
        calendar_id, calendar_secret, calendar_redirect = tuple(
            os.getenv("GOOGLE_CALENDAR_" + key, "").strip()
            for key in ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI"))
        return calendar_id, calendar_secret, redirect or calendar_redirect

    @property
    def configured(self) -> bool:
        client_id, secret, redirect = self.credentials
        try:
            parsed = urlparse(redirect)
            base_path = normalize_public_base_path()
            callback_paths = {"/api/google-calendar/oauth/callback",
                              "/api/personal-health-drive/oauth/callback"}
            callback_paths |= {base_path + path for path in callback_paths}
            return bool(client_id and secret and parsed.netloc and
                        (parsed.scheme == "https" or (parsed.scheme == "http" and
                         parsed.hostname in {"localhost", "127.0.0.1", "::1"})) and
                        parsed.path in callback_paths and
                        not parsed.query and not parsed.fragment and not parsed.username)
        except ValueError:
            return False

    def _client(self):
        return httpx.AsyncClient(timeout=20.0, follow_redirects=False, transport=self.transport)

    async def _connection(self, session, owner, *, lock=False):
        stmt = select(self.model).where(self.model.user_id == owner)
        if lock:
            stmt = stmt.with_for_update()
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _get_or_create(self, session, owner):
        row = await self._connection(session, owner, lock=True)
        if row is None:
            row = self.model(user_id=owner, enabled=False, sync_status="idle", **self.new_row_values)
            session.add(row)
            try:
                await session.flush()
            except IntegrityError:
                await session.rollback()
                row = await self._connection(session, owner, lock=True)
                if row is None:
                    raise DriveError("connection_retry", 409) from None
        return row

    def _token_aad(self, owner: UUID, field: str) -> str:
        return f"{self.model.__tablename__}.{field}:{owner}"

    def _read_token(self, row, field):
        return decrypt_text_if_needed(getattr(row, field), aad=self._token_aad(row.user_id, field))

    def _write_token(self, row, field, value):
        setattr(row, field, encrypt_text(value, aad=self._token_aad(row.user_id, field)))

    async def authorize(self, owner: UUID, *, scope: str | None = None) -> str:
        if not self.configured:
            raise DriveError("oauth_not_configured", 503)
        client_id, _, redirect = self.credentials
        state = self.state_prefix + secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        async with await self.session_factory() as session:
            row = await self._get_or_create(session, owner)
            row.oauth_state_hash = _digest(state)
            row.oauth_expires_at = utc_now() + timedelta(minutes=10)
            self._write_token(row, "oauth_verifier", verifier)
            scope = self._request_scope(row, scope)
            await session.commit()
        return AUTH_URL + "?" + urlencode({
            "client_id": client_id, "redirect_uri": redirect,
            "response_type": "code", "scope": scope, "access_type": "offline",
            "prompt": "consent", "include_granted_scopes": "false", "state": state,
            "code_challenge": _pkce_challenge(verifier), "code_challenge_method": "S256",
        })

    async def _token_request(self, grant: dict) -> dict:
        if not self.configured:
            raise DriveError("oauth_not_configured", 503)
        client_id, secret, _ = self.credentials
        try:
            async with self._client() as client:
                res = await client.post(TOKEN_URL, data={
                    "client_id": client_id, "client_secret": secret, **grant,
                })
            if res.status_code != 200:
                error = res.json().get("error", "")
                raise DriveError("reauthorization_required" if error == "invalid_grant" else "oauth_token_failed", 502)
            data = res.json()
            if not isinstance(data.get("access_token"), str) or not data["access_token"]:
                raise DriveError("oauth_token_failed", 502)
            return data
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise DriveError("google_unavailable", 502) from None

    async def _get(self, token: str, path: str, params: dict) -> dict:
        try:
            async with self._client() as client:
                res = await client.get(DRIVE_URL + path, params=params,
                                       headers={"Authorization": "Bearer " + token})
            if res.status_code != 200:
                raise DriveError("drive_permission_or_api_disabled" if res.status_code == 403
                                       else "reauthorization_required" if res.status_code == 401
                                       else "drive_unavailable", 502)
            data = res.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (httpx.HTTPError, ValueError, TypeError):
            raise DriveError("drive_unavailable", 502) from None

    async def callback(self, owner: UUID, *, code: str | None, state: str | None, error: str | None):
        if not state or not state.startswith(self.state_prefix) or len(state) > 150:
            raise DriveError("invalid_oauth_state")
        async with await self.session_factory() as session:
            row = await self._connection(session, owner, lock=True)
            if (row is None or not row.oauth_state_hash or not row.oauth_expires_at or
                row.oauth_expires_at < utc_now() or
                not secrets.compare_digest(row.oauth_state_hash, _digest(state))):
                raise DriveError("invalid_oauth_state")
            verifier = self._read_token(row, "oauth_verifier")
            row.oauth_state_hash = row.oauth_verifier = row.oauth_expires_at = None
            if error or not code or not verifier:
                await session.commit()
                raise DriveError("oauth_not_completed")
            # No fallback to a different account's old refresh token.
            tokens = await self._token_request({
                "code": code, "grant_type": "authorization_code",
                "redirect_uri": self.credentials[2], "code_verifier": verifier,
            })
            scope = self._pending_scope(row)
            if scope not in str(tokens.get("scope", "")).split() or not tokens.get("refresh_token"):
                raise DriveError("offline_drive_consent_required")
            about = await self._get(tokens["access_token"], "/about", {"fields": "user(permissionId,emailAddress)"})
            google_user = about.get("user") or {}
            account = google_user.get("permissionId")
            if not valid_drive_id(account):
                raise DriveError("google_account_unknown", 502)
            self._connected(row, account, scope)
            row.account_id = account
            row.email = str(google_user.get("emailAddress") or "")[:255] or None
            self._write_token(row, "access_token", tokens["access_token"])
            self._write_token(row, "refresh_token", tokens["refresh_token"])
            row.expires_at = utc_now() + timedelta(seconds=max(0, min(int(tokens.get("expires_in") or 0), 86400) - 60))
            row.enabled = False
            row.sync_status = "idle"
            await session.commit()

    async def _access(self, row):
        token = self._read_token(row, "access_token")
        if token and row.expires_at and row.expires_at > utc_now():
            return token
        refresh = self._read_token(row, "refresh_token")
        if not refresh:
            raise DriveError("reauthorization_required", 409)
        data = await self._token_request({"grant_type": "refresh_token", "refresh_token": refresh})
        if data.get("scope") and self._granted_scope(row) not in str(data["scope"]).split():
            raise DriveError("reauthorization_required", 409)
        self._write_token(row, "access_token", data["access_token"])
        if data.get("refresh_token"):
            self._write_token(row, "refresh_token", data["refresh_token"])
        row.expires_at = utc_now() + timedelta(seconds=max(0, min(int(data.get("expires_in") or 0), 86400) - 60))
        return data["access_token"]

    async def _list(self, token, query, *, fields="id,name,mimeType", page_budget=None):
        page = None
        seen = set()
        page_budget = page_budget if page_budget is not None else [MAX_LIST_PAGES]
        while True:
            if page_budget[0] <= 0:
                raise DriveError("drive_listing_limit", 502)
            page_budget[0] -= 1
            params = {"q": query, "fields": f"nextPageToken,incompleteSearch,files({fields})",
                      "pageSize": 100, "orderBy": "modifiedTime desc", "spaces": "drive"}
            if page:
                params["pageToken"] = page
            data = await self._get(token, "/files", params)
            if data.get("incompleteSearch"):
                raise DriveError("incomplete_drive_listing", 502)
            for item in data.get("files") or []:
                if isinstance(item, dict) and valid_drive_id(item.get("id")):
                    yield item
            page = data.get("nextPageToken")
            if not page:
                return
            if page in seen:
                raise DriveError("drive_pagination_loop", 502)
            seen.add(page)
