"""Slack DM transport for GPT dots. Tokens never enter handles or diagnostics."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from filelock import FileLock

from src.runtime_paths import HOME_ROOT

_ID = re.compile(r"[A-Z][A-Z0-9]+\Z")


def _data_root() -> Path:
    root = Path(os.environ.get("AOITALK_DATA_DIR") or HOME_ROOT / "data")
    if not root.is_absolute():
        root = HOME_ROOT / root
    return root.resolve() / "gpt_dots"


def readiness_state() -> dict[str, Any]:
    try:
        value = json.loads((_data_root() / "readiness.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def record_readiness(target: str, team_id: str, channel: str, ready: bool, bot_id: str = "", *, event: str = "", fingerprint: str | None = None) -> None:
    """Store the check and preserve send history for the same destination. ``event="retry"`` forgets a silence."""
    root = _data_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / "readiness.json"
    temporary = root / ("readiness-" + uuid.uuid4().hex + ".tmp")
    with FileLock(str(root / "readiness.lock")):
        previous = readiness_state()
        same = previous.get("target") == target and previous.get("bot_id") == bot_id
        last_success = previous.get("last_success_at") if same else None
        silent = previous.get("silent_at") if same and event != "retry" else None
        now = datetime.now(timezone.utc).isoformat()
        if event == "success":
            last_success = now
        try:
            fingerprint = fingerprint or hashlib.sha256(os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "").encode()).hexdigest()
            temporary.write_text(json.dumps({"target": target, "team_id": team_id, "channel": channel, "bot_id": bot_id,
                "token_hash": fingerprint, "ready": bool(ready), "checked": time.time(),
                "last_success_at": last_success, "silent_at": silent,
                "asked": previous.get("asked") if silent else None}), encoding="utf-8")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _inline(part: dict[str, Any]) -> str:
    kind = part["type"]
    if kind == "text":
        return f"`{part['text']}`" if (part.get("style") or {}).get("code") else part["text"]
    if kind == "link":
        return part["url"]
    if kind == "emoji":
        return "".join(chr(int(code, 16)) for code in part["unicode"].split("-")) if part.get("unicode") else f":{part['name']}:"
    if kind == "user":
        return f"<@{part['user_id']}>"
    raise ValueError(kind)


def written(message: dict[str, Any]) -> str:
    """The words of a message, with its lines. For a formatted message Slack's own ``text`` runs all lines into one."""
    try:
        found: list[str] = []
        for block in message["blocks"]:
            for part in {"rich_text": block["elements"]}[block["type"]]:
                kind = part["type"]
                if kind == "rich_text_list":
                    first = int(part.get("offset") or 0) + 1
                    found += [f"{'  ' * int(part.get('indent') or 0)}{f'{number}.' if part.get('style') == 'ordered' else '-'} "
                              + "".join(map(_inline, item["elements"])) for number, item in enumerate(part["elements"], first)]
                    continue
                text = "".join(map(_inline, part["elements"]))
                found.append({"rich_text_section": text, "rich_text_preformatted": f"```\n{text}\n```",
                              "rich_text_quote": "> " + text.replace("\n", "\n> ")}[kind])
        return "\n".join(line.rstrip("\n") for line in found) or str(message.get("text") or "")
    except (KeyError, TypeError, ValueError, AttributeError):  # Another kind of message. Its plain text has to do.
        return str(message.get("text") or "")


#: Slack takes a message whether or not the dot still listens there. After a request without a single word back,
#: it gets no work until it answers a tiny question, or for this long.
SILENCE_SECONDS = 86400.0
_ASK_AGAIN = 3600.0
_heard_at = 0.0


def note_answer(heard: bool, since: float | None = None) -> None:
    """Remember whether the dot answers at all. A request from ``since`` was only lost if it said something elsewhere later."""
    global _heard_at
    root = _data_root()
    if heard:
        _heard_at = time.time()
        if not readiness_state().get("silent_at"):
            return
    elif since is not None and _heard_at > since:
        return
    _save(silent_at=None if heard else time.time(), asked=None)


def _save(**values: Any) -> None:
    root = _data_root()
    temporary = root / ("readiness-" + uuid.uuid4().hex + ".tmp")
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / "readiness.lock")):
        try:
            temporary.write_text(json.dumps({**readiness_state(), **values}), encoding="utf-8")
            os.replace(temporary, root / "readiness.json")
        finally:
            temporary.unlink(missing_ok=True)


def silent_since(target: str, bot_id: str) -> float | None:
    state = readiness_state()
    at = state.get("silent_at")
    if not at or state.get("target") != target or state.get("bot_id") != bot_id or time.time() - float(at) >= SILENCE_SECONDS:
        return None
    return float(at)


def tagged(kind: str, text: str) -> str:
    """What every message of AoiTalk to GPT dots starts with. The dot was told on 2027-01-01 to look for this tag."""
    return f"[AOITALK {kind}] AoiTalkからの依頼です。{text}"


async def ask_the_silent(question: str) -> bool:
    """Ask a dot that let a request go by something tiny, once an hour. True: it has answered, so it gets work again."""
    state = readiness_state()
    channel, bot, asked = str(state.get("channel") or ""), str(state.get("bot_id") or ""), state.get("asked")
    if not state.get("silent_at") or not state.get("ready") or not channel or not bot:
        return False
    transport, deadline = SlackDMTransport(os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "")), asyncio.get_running_loop().time() + 60
    if asked and any(str(item.get("bot_id") or "") == bot for item in await transport.messages(channel, asked, deadline=deadline)):
        note_answer(True)
        return True
    if not asked or time.time() - float(asked) >= _ASK_AGAIN:
        peer = await transport.peer_user(channel, deadline=deadline)
        _save(asked=await transport.post(channel, (f"<@{peer}> " if peer else "") + tagged("確認", question), deadline=deadline))
    return False


def readiness_cached(target: str, bot_id: str = "") -> bool:
    """Read the saved check without initiating any network work."""
    if not os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "").startswith("xoxp-"):
        return False
    try:
        value = readiness_state()
        age = time.time() - float(value.get("checked", 0))
        fingerprint = hashlib.sha256(os.getenv("GPT_DOTS_SLACK_USER_TOKEN", "").encode()).hexdigest()
        return (value.get("target") == target and value.get("bot_id") == bot_id and bool(bot_id)
                and value.get("token_hash") == fingerprint
                and value.get("ready") is True and 0 <= age < 86400
                and _ID.fullmatch(str(value.get("team_id") or "")) is not None
                and re.fullmatch(r"D[A-Z0-9]+", str(value.get("channel") or "")) is not None)
    except (OSError, ValueError, TypeError):
        return False


REQUIRED_SCOPES = frozenset({"chat:write", "im:history"})
OPTIONAL_FILE_SCOPES = frozenset({"files:read", "files:write"})


class SlackError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SlackThreadMissing(SlackError):
    """Slack rejected a reply because the previous thread is gone."""


class SlackDMTransport:
    def __init__(self, token: str, *, base_url: str = "https://slack.com/api/", client: httpx.AsyncClient | None = None):
        self.token = token
        self.base_url = base_url.rstrip("/") + "/"
        self.client = client

    async def _request(self, method: str, payload: dict[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        if not self.token.startswith("xoxp-"):
            raise SlackError("authentication", "Slack User OAuth Token を設定してください。")
        own = self.client is None
        client = self.client or httpx.AsyncClient(timeout=30)
        try:
            while True:
                try:
                    # These Slack methods require form-encoded arguments.
                    kwargs = {"data": payload} if method in {"conversations.info", "conversations.replies", "files.getUploadURLExternal"} else {"json": payload}
                    response = await client.post(self.base_url + method, headers={"Authorization": "Bearer " + self.token}, **kwargs)
                except httpx.HTTPError:
                    raise SlackError("unavailable", "Slack に接続できません。") from None
                if response.status_code == 429:
                    try:
                        delay = max(0.0, float(response.headers.get("Retry-After", "3")))
                    except ValueError:
                        delay = 3.0
                    if deadline is None or asyncio.get_running_loop().time() + delay >= deadline:
                        raise SlackError("rate_limited", "Slack の利用制限が続いています。")
                    await asyncio.sleep(delay)
                    continue
                if response.status_code >= 500:
                    raise SlackError("unavailable", "Slack が利用できません。")
                try:
                    result = response.json()
                except ValueError:
                    raise SlackError("unavailable", "Slack の応答が不正です。") from None
                if not result.get("ok"):
                    error = str(result.get("error", "unknown_error"))
                    if error in {"invalid_auth", "not_authed", "token_revoked", "account_inactive", "missing_scope", "not_allowed_token_type"}:
                        scope = str(result.get("needed") or "")
                        raise SlackError("authentication", "Slack の認証または権限が不足しています。" + (" 必要な scope: " + scope if scope else ""))
                    if payload.get("thread_ts") and error in {"thread_not_found", "message_not_found", "channel_not_found", "thread_locked"}:
                        raise SlackThreadMissing("unavailable", "Slack の前のスレッドに返信できません。")
                    raise SlackError("unavailable", "Slack API エラー: " + re.sub(r"[^a-z_0-9]", "", error))
                result["_scopes"] = response.headers.get("X-OAuth-Scopes", "")
                return result
        finally:
            if own:
                await client.aclose()

    async def check(self, target: str) -> dict[str, Any]:
        auth = await self._request("auth.test", {})
        scopes = {s.strip() for s in auth.get("_scopes", "").split(",") if s.strip()}
        required = REQUIRED_SCOPES | ({"im:write"} if str(target).startswith("U") else set())
        missing = required - scopes
        if missing:
            raise SlackError("authentication", "不足している scope: " + ", ".join(sorted(missing)))
        channel = await self.open(target)
        return {"channel": channel, "user_id": auth.get("user_id"), "team_id": auth.get("team_id"), "team_name": auth.get("team"),
                "missing_optional_scopes": sorted(OPTIONAL_FILE_SCOPES - scopes)}

    async def open(self, target: str, *, deadline: float | None = None) -> str:
        target = str(target or "").strip()
        if re.fullmatch(r"D[A-Z0-9]+", target):
            await self._request("conversations.history", {"channel": target, "limit": 1}, deadline=deadline)
            return target
        if not re.fullmatch(r"U[A-Z0-9]+", target):
            raise SlackError("authentication", "dots の Slack メンバー ID（U）または DM チャンネル ID（D）を設定してください。Bot ID（B）は別欄に入力してください。")
        result = await self._request("conversations.open", {"users": target}, deadline=deadline)
        return str(result["channel"]["id"])

    async def post(self, channel: str, text: str, *, thread_ts: str | None = None, deadline: float | None = None) -> str:
        payload = {"channel": channel, "text": text, "unfurl_links": False, "unfurl_media": False}
        if thread_ts is not None:
            payload["thread_ts"] = thread_ts
        result = await self._request("chat.postMessage", payload, deadline=deadline)
        if not result.get("ts"):
            raise SlackError("unavailable", "Slack の送信を確認できませんでした。")
        return str(result["ts"])

    async def react(self, channel: str, ts: str, name: str = "+1", *, deadline: float | None = None) -> None:
        """Add a reaction (the owner's approval when the peer asks for :+1:). An existing one is fine."""
        try:
            await self._request("reactions.add", {"channel": channel, "timestamp": ts, "name": name}, deadline=deadline)
        except SlackError as exc:
            if "already_reacted" not in str(exc):
                raise

    async def peer_user(self, channel: str, *, deadline: float | None = None) -> str:
        try:
            result = await self._request("conversations.info", {"channel": channel}, deadline=deadline)
            return str((result.get("channel") or {}).get("user") or "")
        except SlackError as error:
            if error.code == "authentication":
                raise
            return ""

    async def upload_text(self, channel: str, text: str, *, filename: str = "request.txt", thread_ts: str | None = None,
                          deadline: float | None = None) -> None:
        data = text.encode("utf-8")
        uploaded = await self._request("files.getUploadURLExternal", {"filename": filename, "length": len(data)}, deadline=deadline)
        async with httpx.AsyncClient(timeout=30) as client:
            try:
                response = await client.post(uploaded["upload_url"], content=data)
                response.raise_for_status()
            except httpx.HTTPError:
                raise SlackError("unavailable", "Slack への依頼ファイルの送信に失敗しました。") from None
        payload = {"files": [{"id": uploaded["file_id"], "title": filename}], "channel_id": channel}
        if thread_ts is not None:
            payload["thread_ts"] = thread_ts
        await self._request("files.completeUploadExternal", payload, deadline=deadline)

    async def messages(self, channel: str, ts: str, *, deadline: float) -> list[dict[str, Any]]:
        """What came after ``ts``, there and in its thread. ``text`` holds the words with their lines."""
        messages: dict[str, dict[str, Any]] = {}
        cursor = ""
        while True:
            payload: dict[str, Any] = {"channel": channel, "oldest": ts, "inclusive": False, "limit": 200}
            if cursor:
                payload["cursor"] = cursor
            page = await self._request("conversations.history", payload, deadline=deadline)
            for item in page.get("messages", []):
                messages[str(item.get("ts", ""))] = item
            cursor = str((page.get("response_metadata") or {}).get("next_cursor") or "")
            if not cursor:
                break
        await self._replies(channel, ts, messages, deadline)
        return sorted(({**item, "text": written(item)} for item in messages.values()), key=lambda m: float(m.get("ts", "0")))

    async def _replies(self, channel: str, ts: str, messages: dict[str, dict[str, Any]], deadline: float) -> None:
        cursor = ""
        while True:
            payload = {"channel": channel, "ts": ts, "limit": 200}
            if cursor:
                payload["cursor"] = cursor
            page = await self._request("conversations.replies", payload, deadline=deadline)
            for item in page.get("messages", []):
                if float(item.get("ts", "0")) > float(ts):
                    # A reply can omit thread_ts in a partial API projection.
                    # Its source endpoint still establishes the thread identity.
                    messages[str(item["ts"])] = {**item, "thread_ts": ts}
            cursor = str((page.get("response_metadata") or {}).get("next_cursor") or "")
            if not cursor:
                break

    async def download(self, url: str) -> bytes:
        # Slack private file URLs must never redirect the bearer token to a third party.
        from urllib.parse import urlparse
        host = urlparse(url).hostname or ""
        api_host = urlparse(self.base_url).hostname
        if urlparse(url).scheme != "https" or not (host == "slack.com" or host.endswith(".slack.com") or host == api_host):
            raise SlackError("unavailable", "添付ファイルの URL が不正です。")
        own = self.client is None
        client = self.client or httpx.AsyncClient(timeout=30, follow_redirects=False)
        try:
            response = await client.get(url, headers={"Authorization": "Bearer " + self.token}, follow_redirects=False)
            if response.status_code != 200:
                raise SlackError("unavailable", "添付ファイルを取得できません。")
            return response.content
        except httpx.HTTPError:
            raise SlackError("unavailable", "添付ファイルを取得できません。") from None
        finally:
            if own:
                await client.aclose()
