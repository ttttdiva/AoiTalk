"""One-time OAuth setup through the existing AoiTalk callback.

The local setup command owns authorization initiation. The HTTP callback only
consumes a matching, unexpired PKCE-bound state; no additional listener or
existing Calendar/Health credential is used.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4

import httpx

from src.security.field_crypto import decrypt_text_if_needed, encrypt_text, is_encrypted_value
from src.services.pickle_transport import (
    HEADERS, SCOPE, SHEETS_URL, TOKEN_URL, connection, connection_path,
    google_client, save_connection,
)

STATE_PREFIX = "pickle-sheets."
CALLBACK_PATH = "/api/google-calendar/oauth/callback"
_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_AAD = "pickle.sheets.pending.pkce"
_STATE_TTL = 1800
_lock = threading.Lock()


class PickleOAuthError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _pending_path() -> Path:
    return connection_path().with_name("oauth-pending.json")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _configured():
    client_id, secret, redirect = google_client()
    try:
        uri = urlsplit(redirect)
        valid = (client_id and secret and uri.scheme == "http"
                 and uri.hostname == "127.0.0.1" and uri.port
                 and uri.path == CALLBACK_PATH
                 and not uri.query and not uri.fragment and not uri.username)
    except ValueError:
        valid = False
    if not valid:
        raise PickleOAuthError("oauth_callback_not_configured", 503)
    return client_id, secret, redirect


def _reconnectable() -> bool:
    value = connection()
    return not value or value.get("revoked") is True


def begin_authorization() -> str:
    client_id, _, redirect = _configured()
    if not _reconnectable():
        raise PickleOAuthError("queue_already_connected", 409)
    state = STATE_PREFIX + secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    encrypted = encrypt_text(verifier, aad=_AAD)
    if not is_encrypted_value(encrypted):
        raise PickleOAuthError("credential_encryption_unavailable", 503)
    path = _pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {"state_hash": _digest(state), "client_id": client_id, "redirect": redirect,
             "verifier": encrypted, "expires_at": time.time() + _STATE_TTL}
    with _lock:
        tmp = path.with_name(f".oauth-pending-{uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(value), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return _AUTH_URL + "?" + urlencode({
        "client_id": client_id, "redirect_uri": redirect,
        "response_type": "code", "scope": SCOPE, "access_type": "offline",
        "prompt": "consent", "include_granted_scopes": "false", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })


def _consume(state: str, redirect: str, client_id: str) -> str:
    if not isinstance(state, str) or not state.startswith(STATE_PREFIX) or len(state) > 150:
        raise PickleOAuthError("invalid_oauth_state")
    path = _pending_path()
    with _lock:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(value, dict) or value["expires_at"] < time.time()
                    or value["client_id"] != client_id or value["redirect"] != redirect
                    or not hmac.compare_digest(value["state_hash"], _digest(state))
                    or not is_encrypted_value(value["verifier"])):
                raise ValueError
            verifier = decrypt_text_if_needed(value["verifier"], aad=_AAD)
            if not verifier:
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError):
            raise PickleOAuthError("invalid_or_expired_oauth_state") from None
        # A valid state is consumed exactly once, even if Google returns an error.
        path.unlink()
    return verifier


def complete_authorization(*, request_url: str, state: str, code: str | None,
                           error: str | None, transport=None) -> str:
    client_id, secret, redirect = _configured()
    expected = urlsplit(redirect)
    actual = urlsplit(request_url)
    if (actual.scheme, actual.hostname, actual.port, actual.path) != (
            expected.scheme, expected.hostname, expected.port, expected.path):
        raise PickleOAuthError("invalid_oauth_callback_origin")
    verifier = _consume(state, redirect, client_id)
    if error or not isinstance(code, str) or not code or len(code) > 4096:
        raise PickleOAuthError("google_consent_not_completed")
    if not _reconnectable():
        raise PickleOAuthError("queue_already_connected", 409)
    try:
        with httpx.Client(timeout=25, follow_redirects=False, transport=transport) as http:
            res = http.post(TOKEN_URL, data={
                "code": code, "client_id": client_id, "client_secret": secret,
                "redirect_uri": redirect, "grant_type": "authorization_code",
                "code_verifier": verifier,
            })
            if res.status_code != 200:
                raise PickleOAuthError("google_token_exchange_failed", 502)
            tokens = res.json()
            if (SCOPE not in str(tokens.get("scope", "")).split()
                    or not tokens.get("refresh_token") or not tokens.get("access_token")):
                raise PickleOAuthError("offline_drive_file_consent_required")
            headers = {"Authorization": "Bearer " + tokens["access_token"]}
            res = http.post(SHEETS_URL, headers=headers, json={
                "properties": {"title": "AoiTalk Pickle Queue"},
                "sheets": [{"properties": {"title": "Tasks",
                                           "gridProperties": {"frozenRowCount": 1}}}],
            })
            if res.status_code != 200:
                raise PickleOAuthError(f"google_sheets_create_http_{res.status_code}", 502)
            sheet_id = res.json()["spreadsheetId"]
            # Record the dedicated connection before header initialization so
            # a partial setup can be repaired without creating another sheet.
            save_connection(sheet_id, tokens["refresh_token"], verified=False)
            res = http.put(f"{SHEETS_URL}/{sheet_id}/values/{quote('Tasks!A1:G1', safe='')}",
                           headers=headers, params={"valueInputOption": "RAW"},
                           json={"values": [HEADERS]})
            if res.status_code != 200:
                raise PickleOAuthError(f"queue_header_initialize_http_{res.status_code}", 502)
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise PickleOAuthError("google_oauth_or_sheets_unavailable", 502) from None
    return sheet_id