"""Authenticated AoiTalk client and Personal Clip Intake MCP adapter.

All configuration comes from operator-owned local environment/files, never a
URL, command, or credential supplied by content or a model tool argument.
Personal Clip Intake requests authenticate via ``POST /api/auth/login/mobile``
and send only the interactive access JWT (no cookies) to
``/api/personal/clip-intake/*`` so they pass ``require_personal_owner``.
"""
from __future__ import annotations

import base64
import binascii
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import ipaddress
import json
import math
import mimetypes
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

from dotenv import dotenv_values
import httpx

from .paths import CONFIG_ROOT, PACKAGE_ROOT

PLUGIN_ROOT = PACKAGE_ROOT
# Retain the historical setting symbol for client modules and contract tests.
# Its meaning is now the standalone plugin root, never the 80 checkout.
GATEWAY_ROOT = CONFIG_ROOT
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
REQUEST_TIMEOUT = 5.0
# A fresh Gateway session may need to wait for the server's login handler
# during Job restoration. Keep connection, pool and write limits unchanged.
LOGIN_TIMEOUT = httpx.Timeout(REQUEST_TIMEOUT, read=15.0)
INTAKE_TIMEOUT = httpx.Timeout(REQUEST_TIMEOUT, read=120.0, write=30.0)
SEARCH_TIMEOUT = httpx.Timeout(REQUEST_TIMEOUT, read=30.0)

MAX_RETRY_AFTER_SECONDS = 86400
MAX_INLINE_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 200_000
MAX_NOTE_CHARS = 4_000
INTAKE_STATUSES = {"needs_review", "routed", "duplicate", "corrected", "failed", "processing"}

MESSAGES = {
    "attachment_too_large": "添付ファイルの上限は1ファイル10 MiBです。",
    "configuration_error": "AoiTalkの接続設定・認証情報をローカルの.envで確認してください。",
    "invalid_input": "入力内容・UUID・ファイル形式・件数上限の指定を確認してください。",
    "authentication_failed": ".envの認証情報でログインできません。現在のパスワードと一致するか確認してください。",
    "password_reset_required": "AoiTalk側で初回パスワード変更を完了してから再実行してください。",
    "permission_denied": "AoiTalk側のアクセス権限を確認してください。権限の回避は行いません。",
    "not_found": "指定した記録・APIが見つかりません。IDと接続先を確認してください。",
    "conflict": "AoiTalkが競合を返しました。対象の状態を確認してください。",
    "rate_limited": "AoiTalkがリクエストを制限しています。時間を置いて再試行してください。",
    "server_error": "AoiTalkのAPIがエラーを返しました。AoiTalk側のログを確認してください。",
    "connection_error": "AoiTalkへ接続できません。起動状態と接続先を確認してください。",
    "request_timeout": "AoiTalk APIの応答がタイムアウトしました。",
    "invalid_response": "AoiTalkの応答を検証できません。保存完了とは扱いません。",
}


def parse_retry_after(value: Any, now: datetime | None = None) -> int | None:
    """Return whole seconds from a bounded delta-seconds or HTTP-date header, else None."""
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        seconds = int(value)
    else:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            return None
        seconds = math.ceil((when - (now or datetime.now(timezone.utc))).total_seconds())
        seconds = max(0, seconds)
    return seconds if seconds <= MAX_RETRY_AFTER_SECONDS else None


class ClipError(Exception):
    def __init__(self, code: str, http_status: int | None = None, retry_after: int | None = None,
                 local_hold: int | None = None):
        super().__init__(MESSAGES[code])
        self.code = code
        self.http_status = http_status
        self.retry_after = retry_after  # server-advertised delay only
        self.local_hold = local_hold  # Gateway-internal cooldown remaining; server delay unknown


class ResponseTooLarge(ClipError):
    """Keep the public error code, but distinguish the byte cap from bad JSON."""


@dataclass(frozen=True)
class Settings:
    base_url: str
    username: str = field(repr=False)
    password: str = field(repr=False)
    target_node_id: str | None = None


def _uuid(value: Any, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if isinstance(value, str) and not value.strip() and optional:
        return None
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise ClipError("invalid_input") from None


def _safe_file_name(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 255:
        raise ClipError("invalid_input")
    if (value in {".", ".."} or "/" in value or "\\" in value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ClipError("invalid_input")
    return value


def _mime(value: str | None, file_name: str) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        value = mimetypes.guess_type(file_name)[0] or "application/octet-stream"
    if (not isinstance(value, str) or len(value) > 128
            or re.fullmatch(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*",
                            value.strip(), re.IGNORECASE) is None):
        raise ClipError("invalid_input")
    return value.strip().lower()


def _decode_base64(value: str) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise ClipError("invalid_input")
    cleaned = re.sub(r"\s+", "", value)
    if len(cleaned) > ((MAX_INLINE_UPLOAD_BYTES + 2) // 3) * 4 + 4:
        raise ClipError("attachment_too_large")
    try:
        blob = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError):
        raise ClipError("invalid_input") from None
    if not blob:
        raise ClipError("invalid_input")
    if len(blob) > MAX_INLINE_UPLOAD_BYTES:
        raise ClipError("attachment_too_large")
    return blob


def _bounded_int(value: Any, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ClipError("invalid_input")
    if not minimum <= value <= maximum:
        raise ClipError("invalid_input")
    return value


def _env_file(
    path: Path, *, required: bool = False, allowed_keys: set[str] | None = None
) -> dict[str, str]:
    try:
        if not path.is_file():
            if required:
                raise ClipError("configuration_error")
            return {}
        values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
        return {
            key: value
            for key, value in values.items()
            if value is not None and (allowed_keys is None or key in allowed_keys)
        }
    except (OSError, UnicodeError):
        raise ClipError("configuration_error") from None


def load_settings() -> Settings:
    # dotenv_values neither mutates os.environ nor expands ${...} in passwords.
    # AOITALK_PLUGIN_CONFIG_FILE selects the complete plugin configuration;
    # without it, the plugin-local .env is used. HOME_MCP_AOITALK_ENV_FILE is
    # only a source for the existing bootstrap identity below.
    config_path_value = os.environ.get("AOITALK_PLUGIN_CONFIG_FILE", "").strip()
    if config_path_value:
        config_path = Path(config_path_value).expanduser()
        if not config_path.is_absolute():
            config_path = GATEWAY_ROOT / config_path
        plugin_config = _env_file(config_path, required=True)
    else:
        plugin_config = _env_file(GATEWAY_ROOT / ".env")

    def option(name: str, default: str = "") -> str:
        return os.environ.get(name, plugin_config.get(name, default))

    path_value = option("HOME_MCP_AOITALK_ENV_FILE").strip()
    app: dict[str, str] = {}
    if path_value:
        path = Path(path_value).expanduser()
        if not path.is_absolute():
            path = GATEWAY_ROOT / path
        app = _env_file(
            path,
            allowed_keys={"AOITALK_BOOTSTRAP_ADMIN_USERNAME", "AOITALK_BOOTSTRAP_ADMIN_PASSWORD"},
        )
    explicit_username = option("AOITALK_BOOTSTRAP_ADMIN_USERNAME")
    explicit_password = option("AOITALK_BOOTSTRAP_ADMIN_PASSWORD")
    # Blank values in the distributed example are placeholders. Let the
    # explicit identity reference supply either field independently, while
    # preserving every non-empty plugin/environment value as the override.
    username = explicit_username if explicit_username else app.get(
        "AOITALK_BOOTSTRAP_ADMIN_USERNAME", ""
    )
    password = explicit_password if explicit_password else app.get(
        "AOITALK_BOOTSTRAP_ADMIN_PASSWORD", ""
    )
    if not username.strip() or not password:
        raise ClipError("configuration_error")
    raw_url = os.environ.get("HOME_MCP_AOITALK_URL", "").strip()
    if not raw_url:
        raw_url = plugin_config.get("HOME_MCP_AOITALK_URL", "").strip()
    if not raw_url:
        raw_url = "http://127.0.0.1:3000"
    raw_url = raw_url.rstrip("/")
    try:
        url = httpx.URL(raw_url)
        loopback = url.host == "localhost"
        try:
            loopback = loopback or ipaddress.ip_address(url.host).is_loopback
        except ValueError:
            pass
        if (url.scheme not in {"http", "https"} or not url.host or url.userinfo
                or url.query or url.fragment or url.path not in {"", "/"}
                or (url.scheme == "http" and not loopback)):
            raise ValueError("Invalid endpoint")
    except (ValueError, httpx.InvalidURL):
        raise ClipError("configuration_error") from None
    target = option("HOME_MCP_AOITALK_TARGET_NODE_ID").strip()
    try:
        target_id = _uuid(target) if target else None
    except ClipError:
        raise ClipError("configuration_error") from None
    return Settings(str(url).rstrip("/"), username.strip(), password, target_id)


def _error(exc: ClipError, **state: Any) -> dict[str, Any]:
    result = {"ok": False, "error": exc.code, "message": MESSAGES[exc.code], **state}
    if exc.http_status is not None:
        result["http_status"] = exc.http_status
    if exc.retry_after is not None:
        result["retry_after_seconds"] = exc.retry_after
    if exc.local_hold is not None:
        result["local_cooldown_seconds"] = exc.local_hold
    return result


def _redact_text(value: Any, settings: Settings) -> str:
    """The text as it is stored, without this plugin's own sign-in password."""
    if not isinstance(value, str):
        return ""
    return value.replace(settings.password, "[redacted]") if settings.password else value


def _safe_text(value: Any, settings: Settings, limit: int = 300) -> str:
    # Only selected display fields are returned; never echo raw HTTP/error bodies.
    value = _redact_text(value, settings)
    return "".join(c for c in value if c >= " ")[:limit]


def _safe_value(value: Any, settings: Settings, *, depth: int = 0) -> Any:
    if depth > 4:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _safe_text(value, settings, 500)
    if isinstance(value, list):
        return [_safe_value(item, settings, depth=depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        return {
            _safe_text(str(k), settings, 100): _safe_value(v, settings, depth=depth + 1)
            for k, v in list(value.items())[:50]
        }
    return _safe_text(str(value), settings, 200)


def _safe_intake_record(value: Any, settings: Settings) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ClipError("invalid_response")
    try:
        record_id = _uuid(value.get("id"))
    except ClipError:
        raise ClipError("invalid_response") from None
    out: dict[str, Any] = {
        "id": record_id,
        "status": _safe_text(value.get("status"), settings, 40),
        "route_kind": _safe_text(value.get("route_kind"), settings, 64),
        "sub_kind": _safe_text(value.get("sub_kind"), settings, 64),
        "destination_id": _safe_text(value.get("destination_id"), settings, 128),
        "destination_url": _safe_text(value.get("destination_url"), settings, 500),
        "destination_label": _safe_text(value.get("destination_label"), settings, 300),
        "reason": _safe_text(value.get("reason"), settings, 500),
        "review_reason": _safe_text(value.get("review_reason"), settings, 500),
        "item_kind": _safe_text(value.get("item_kind"), settings, 40),
        "original_sha256": _safe_text(value.get("original_sha256"), settings, 64),
        "original_filename": _safe_text(value.get("original_filename"), settings, 255),
        "original_mime": _safe_text(value.get("original_mime"), settings, 128),
        "original_url": _safe_text(value.get("original_url"), settings, 500),
        "source_label": _safe_text(value.get("source_label"), settings, 64),
    }
    if isinstance(value.get("confidence"), (int, float)) and not isinstance(value.get("confidence"), bool):
        out["confidence"] = round(float(value["confidence"]), 3)
    if isinstance(value.get("model_used"), str):
        out["model_used"] = _safe_text(value["model_used"], settings, 120)
    if isinstance(value.get("original_byte_size"), int) and not isinstance(value.get("original_byte_size"), bool):
        out["original_byte_size"] = value["original_byte_size"]
    if isinstance(value.get("duplicate_count"), int) and not isinstance(value.get("duplicate_count"), bool):
        out["duplicate_count"] = value["duplicate_count"]
    if isinstance(value.get("existing_status"), str):
        out["existing_status"] = _safe_text(value["existing_status"], settings, 40)
    if isinstance(value.get("destination_meta"), dict):
        out["destination_meta"] = _safe_value(value["destination_meta"], settings)
    if isinstance(value.get("task_candidates"), list):
        out["task_candidates"] = _safe_value(value["task_candidates"], settings)
    for ts_key in ("created_at", "updated_at"):
        if isinstance(value.get(ts_key), str):
            out[ts_key] = _safe_text(value[ts_key], settings, 64)
    return out


class Client:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None):
        self.settings = settings
        # A borrowed transport belongs to the Gateway auth owner; only owners close it.
        self.owns_http = http is None
        # Do not forward local passwords through proxy env variables or redirects.
        self.http = http or httpx.AsyncClient(base_url=settings.base_url, trust_env=False,
                                              follow_redirects=False, timeout=REQUEST_TIMEOUT)

    async def aclose(self) -> None:
        if self.owns_http:
            await self.http.aclose()

    def transport_error(self, exc: Exception) -> ClipError:
        return ClipError("connection_error")

    async def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with self.http.stream(method, path, **kwargs) as response:
                status = response.status_code
                if status not in {200, 201, 202}:
                    code = {400: "invalid_input", 401: "authentication_failed",
                            403: "permission_denied", 404: "not_found",
                            409: "conflict", 413: "attachment_too_large",
                            422: "invalid_input", 429: "rate_limited"}.get(status, "server_error")
                    if 300 <= status < 400:
                        code = "configuration_error"
                    raise ClipError(code, status, parse_retry_after(response.headers.get("retry-after"))
                                    if status == 429 else None)
                parts: list[bytes] = []
                size = 0
                async for part in response.aiter_bytes():
                    size += len(part)
                    if size > MAX_RESPONSE_BYTES:
                        raise ResponseTooLarge("invalid_response")
                    parts.append(part)
                data = json.loads(b"".join(parts))
                if not isinstance(data, dict):
                    raise ClipError("invalid_response")
                return data
        except (httpx.HTTPError, OSError) as exc:
            if isinstance(exc, httpx.ReadTimeout) and (
                path in {"/api/auth/login", "/api/auth/login/mobile"}
                or path.startswith("/api/personal/clip-intake")
            ):
                raise ClipError("request_timeout") from None
            raise self.transport_error(exc) from None
        except (ValueError, UnicodeError):
            raise ClipError("invalid_response") from None

    async def login(self) -> None:
        data = await self.request("POST", "/api/auth/login", timeout=LOGIN_TIMEOUT, json={
            "username": self.settings.username, "password": self.settings.password,
            "credential_source": "local",
        })
        user = data.get("user")
        if data.get("authenticated") is not True or not isinstance(user, dict) or not self.http.cookies:
            raise ClipError("authentication_failed")
        if user.get("password_reset_required") is True:
            raise ClipError("password_reset_required")
        self._rescope_session_cookies()

    async def login_mobile(self) -> str:
        """Authenticate via /api/auth/login/mobile and attach Bearer access JWT without cookies."""
        data = await self.request("POST", "/api/auth/login/mobile", timeout=LOGIN_TIMEOUT, json={
            "username": self.settings.username, "password": self.settings.password,
            "credential_source": "local",
        })
        if data.get("is_password_reset_required") is True:
            raise ClipError("password_reset_required")
        user = data.get("user")
        if isinstance(user, dict) and user.get("password_reset_required") is True:
            raise ClipError("password_reset_required")
        token = data.get("access_token")
        if not isinstance(token, str) or not token.strip() or "." not in token:
            raise ClipError("authentication_failed")
        clean_token = token.strip()
        # Personal intake accepts cookie-free interactive access JWTs; never send a cookie alongside Bearer.
        self.http.cookies.clear()
        self.http.headers["Authorization"] = f"Bearer {clean_token}"
        return clean_token

    def _rescope_session_cookies(self) -> None:
        """Send the session cookie to the loopback API root.

        With ``AOITALK_PUBLIC_BASE_PATH`` (e.g. ``/at``) AoiTalk scopes its
        cookie to the public browser prefix, while this client talks to the
        FastAPI root directly. The value is unchanged and stays in memory.
        """
        jar = self.http.cookies.jar
        for cookie in list(jar):
            if cookie.path in ("", "/"):
                continue
            jar.clear(cookie.domain, cookie.path, cookie.name)
            self.http.cookies.set(cookie.name, cookie.value, domain=cookie.domain, path="/")


@asynccontextmanager
async def _intake_client():
    client = Client(load_settings())
    try:
        await client.login_mobile()
        yield client
    finally:
        await client.aclose()


async def aoitalk_intake_connection() -> dict[str, Any]:
    """Check AoiTalk Personal Clip Intake authentication and read access; do not create records.

    Uses operator-configured .env credentials internally via /api/auth/login/mobile
    and reads GET /api/personal/clip-intake/records?limit=1.
    """
    try:
        async with _intake_client() as client:
            data = await client.request("GET", "/api/personal/clip-intake/records", params={"limit": 1})
            if not isinstance(data.get("records"), list) or not isinstance(data.get("counts"), dict):
                raise ClipError("invalid_response")
            counts = {
                _safe_text(k, client.settings, 40): int(v)
                for k, v in data["counts"].items()
                if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
            }
            return {
                "ok": True,
                "authenticated": True,
                "intake_api_accessible": True,
                "base_url": client.settings.base_url,
                "counts": counts,
                "worker_write_tested": False,
            }
    except ClipError as exc:
        return _error(exc)


CLIP_MIGRATION = (
    "旧クリップ操作は終了しました。保存は行っていません。"
    "tools/list で一覧を更新し、保存先の確認には aoitalk_intake_targets を使ってください。"
    "保存を依頼された場合のみ aoitalk_intake_submit(text=原文またはURL) を使い、"
    "送信済みか不明な場合は先に aoitalk_intake_records を確認してください。"
)


async def aoitalk_clip_prepare(
    source: str = "",
    upload_ids: list[str] | None = None,
    external_sources: list[dict[str, Any]] | None = None,
    prompt_ranges: list[dict[str, Any]] | None = None,
    tag_query: str = "",
    offset: int = 0,
) -> dict[str, Any]:
    """Deprecated, read-only migration notice. Use aoitalk_intake_targets to inspect destinations."""
    # A cached v5 prepare call never authorized a write. Ignore its untrusted inputs.
    return {"ok": False, "saved": False, "error": "clip_prepare_retired", "message": CLIP_MIGRATION}


async def aoitalk_intake_submit(
    text: str = "",
    file_name: str | None = None,
    file_base64: str | None = None,
    mime_type: str | None = None,
    note: str = "",
    source_label: str = "plugin",
) -> dict[str, Any]:
    """Submit text, URL, or a Base64-encoded file to AoiTalk's single Personal Clip Intake router.

    Sends POST /api/personal/clip-intake/ingest (JSON for text-only, multipart/form-data
    when a file is attached) with source_label='plugin' by default. AoiTalk classifies and
    routes the item into personal finance, people records, personal ledger/Docs, or Files,
    or holds it in needs_review without creating Inbox nodes.
    """
    try:
        if (not isinstance(text, str) or len(text) > MAX_TEXT_CHARS
                or not isinstance(note, str) or len(note) > MAX_NOTE_CHARS
                or not isinstance(source_label, str) or len(source_label) > 64):
            raise ClipError("invalid_input")
        normalized_text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        normalized_note = note.replace("\r\n", "\n").replace("\r", "\n").strip()
        label = source_label.strip() or "plugin"

        has_name = file_name is not None and file_name != ""
        has_data = file_base64 is not None and file_base64 != ""
        if has_name != has_data:
            raise ClipError("invalid_input")
        if not normalized_text and not has_data:
            raise ClipError("invalid_input")

        attachment: tuple[str, bytes, str] | None = None
        if has_data:
            safe_name = _safe_file_name(file_name or "")
            blob = _decode_base64(file_base64 or "")
            media_type = _mime(mime_type, safe_name)
            attachment = (safe_name, blob, media_type)

        async with _intake_client() as client:
            if attachment is not None:
                safe_name, blob, media_type = attachment
                form_data: dict[str, str] = {"source_label": label}
                if normalized_text:
                    form_data["text"] = normalized_text
                if normalized_note:
                    form_data["note"] = normalized_note
                data = await client.request(
                    "POST",
                    "/api/personal/clip-intake/ingest",
                    timeout=INTAKE_TIMEOUT,
                    data=form_data,
                    files=[("files", (safe_name, blob, media_type))],
                )
            else:
                body_text = f"{normalized_text}\n{normalized_note}".strip() if normalized_note else normalized_text
                data = await client.request(
                    "POST",
                    "/api/personal/clip-intake/ingest",
                    timeout=INTAKE_TIMEOUT,
                    json={"text": body_text, "source_label": label},
                )
            record = _safe_intake_record(data.get("record"), client.settings)
            raw_records = data.get("records")
            records = (
                [_safe_intake_record(item, client.settings) for item in raw_records[:32]]
                if isinstance(raw_records, list) else [record]
            )
            return {"ok": True, "record": record, "records": records}
    except ClipError as exc:
        return _error(exc)


async def aoitalk_intake_records(
    status: str = "",
    route_kind: str = "",
    q: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """List Personal Clip Intake ledger records (e.g., needs_review, routed, duplicate, corrected)."""
    try:
        if (not isinstance(status, str) or not isinstance(route_kind, str)
                or not isinstance(q, str) or len(route_kind) > 64 or len(q) > 500):
            raise ClipError("invalid_input")
        status_clean = status.strip()
        if status_clean and status_clean not in INTAKE_STATUSES:
            raise ClipError("invalid_input")
        bounded_limit = _bounded_int(limit, minimum=1, maximum=500)
        params: dict[str, Any] = {"limit": bounded_limit}
        if status_clean:
            params["status"] = status_clean
        if route_kind.strip():
            params["route_kind"] = route_kind.strip()
        if q.strip():
            params["q"] = q.strip()
        async with _intake_client() as client:
            data = await client.request(
                "GET",
                "/api/personal/clip-intake/records",
                timeout=SEARCH_TIMEOUT,
                params=params,
            )
            if not isinstance(data.get("records"), list) or not isinstance(data.get("counts"), dict):
                raise ClipError("invalid_response")
            records = [_safe_intake_record(item, client.settings) for item in data["records"][:bounded_limit]]
            counts = {
                _safe_text(k, client.settings, 40): int(v)
                for k, v in data["counts"].items()
                if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
            }
            return {"ok": True, "records": records, "counts": counts}
    except ClipError as exc:
        return _error(exc)


async def aoitalk_intake_correct(
    record_id: str,
    route_kind: str = "",
    sub_kind: str = "",
    note: str = "",
    receipt: dict[str, Any] | None = None,
    person: dict[str, str] | None = None,
    person_action: str = "",
    person_id: str | None = None,
    duplicate_confirmed: bool = False,
) -> dict[str, Any]:
    """Correct a misclassified or needs_review Personal Clip Intake record and record routing feedback."""
    try:
        validated_id = _uuid(record_id)
        validated_person_id = _uuid(person_id, optional=True)
        if (not isinstance(route_kind, str) or len(route_kind) > 64
                or not isinstance(sub_kind, str) or len(sub_kind) > 64
                or not isinstance(note, str) or len(note) > MAX_NOTE_CHARS
                or not isinstance(person_action, str) or len(person_action) > 64
                or not isinstance(duplicate_confirmed, bool)):
            raise ClipError("invalid_input")
        if receipt is not None and not isinstance(receipt, dict):
            raise ClipError("invalid_input")
        if person is not None:
            if not isinstance(person, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in person.items()
            ):
                raise ClipError("invalid_input")
        payload: dict[str, Any] = {
            "route_kind": route_kind.strip(),
            "sub_kind": sub_kind.strip(),
            "note": note.strip(),
            "person_action": person_action.strip(),
            "duplicate_confirmed": duplicate_confirmed,
        }
        if receipt is not None:
            payload["receipt"] = receipt
        if person is not None:
            payload["person"] = person
        if validated_person_id is not None:
            payload["person_id"] = validated_person_id

        async with _intake_client() as client:
            data = await client.request(
                "POST",
                f"/api/personal/clip-intake/records/{validated_id}/correct",
                timeout=INTAKE_TIMEOUT,
                json=payload,
            )
            record = _safe_intake_record(data.get("record"), client.settings)
            return {"ok": True, "record": record}
    except ClipError as exc:
        return _error(exc)


async def aoitalk_intake_targets() -> dict[str, Any]:
    """List Personal Clip Intake routing destinations and configured Docs targets (never includes Inbox or fallback)."""
    try:
        async with _intake_client() as client:
            data = await client.request("GET", "/api/personal/clip-intake/targets", timeout=SEARCH_TIMEOUT)
            raw_routes = data.get("routes")
            raw_docs = data.get("docs_targets")
            if not isinstance(raw_routes, list) or not isinstance(raw_docs, list):
                raise ClipError("invalid_response")
            return {
                "ok": True,
                "routes": [_safe_value(item, client.settings) for item in raw_routes[:32]],
                "docs_targets": [_safe_value(item, client.settings) for item in raw_docs[:100]],
                "fallback_policy": _safe_text(data.get("fallback_policy") or "needs_review", client.settings, 64),
            }
    except ClipError as exc:
        return _error(exc)


async def aoitalk_intake_retry(
    record_id: str,
    quality: str = "high",
    note: str = "",
) -> dict[str, Any]:
    """Re-classify and re-route an existing Personal Clip Intake record using its stored original."""
    try:
        validated_id = _uuid(record_id)
        if not isinstance(quality, str) or quality.strip() not in {"auto", "high"}:
            raise ClipError("invalid_input")
        if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
            raise ClipError("invalid_input")
        payload = {"quality": quality.strip(), "note": note.strip()}
        async with _intake_client() as client:
            data = await client.request(
                "POST",
                f"/api/personal/clip-intake/records/{validated_id}/retry",
                timeout=INTAKE_TIMEOUT,
                json=payload,
            )
            record = _safe_intake_record(data.get("record"), client.settings)
            return {"ok": True, "record": record}
    except ClipError as exc:
        return _error(exc)


async def aoitalk_intake_search(q: str, limit: int = 20) -> dict[str, Any]:
    """Search personal records via Personal Clip Intake."""
    try:
        if not isinstance(q, str) or not q.strip() or len(q.strip()) > 500:
            raise ClipError("invalid_input")
        bounded_limit = _bounded_int(limit, minimum=1, maximum=100)
        query = q.strip()
        async with _intake_client() as client:
            data = await client.request(
                "GET",
                "/api/personal/clip-intake/search",
                timeout=SEARCH_TIMEOUT,
                params={"q": query, "limit": bounded_limit},
            )
            raw_items = data.get("items")
            if raw_items is None:
                raw_items = data.get("results")
            if not isinstance(raw_items, list):
                raise ClipError("invalid_response")
            items = [_safe_value(item, client.settings) for item in raw_items[:bounded_limit]]
            result: dict[str, Any] = {"ok": True, "query": query, "items": items}
            if isinstance(data.get("counts"), dict):
                result["counts"] = _safe_value(data["counts"], client.settings)
            return result
    except ClipError as exc:
        return _error(exc)


READ_ONLY_TOOLS = {
    aoitalk_clip_prepare,
    aoitalk_intake_connection,
    aoitalk_intake_targets,
    aoitalk_intake_records,
    aoitalk_intake_search,
}

TOOLS = [
    aoitalk_clip_prepare,
    aoitalk_intake_connection,
    aoitalk_intake_targets,
    aoitalk_intake_submit,
    aoitalk_intake_records,
    aoitalk_intake_correct,
    aoitalk_intake_retry,
    aoitalk_intake_search,
]
