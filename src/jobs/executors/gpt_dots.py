"""Requests to the owner's GPT dot, each at the top of its Slack conversation.

The dot works elsewhere and reaches this PC through its own Home MCP Gateway connection. Nobody sees its work from
here, so the thread is the whole record: it holds the request, what the dot says on the way, and its report, which
ends with the mark of this request. After a restart of AoiTalk the same thread is listened to again; nothing is
sent twice.

The dot looks at Slack at :29 and :59, and only for new messages at the top. More work for the same card therefore
gets a message of its own that names the thread before it.
"""
from __future__ import annotations

from src.runtime_paths import HOME_ROOT
from .base import NextTurn

import asyncio
import logging
import os
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
import uuid

from src.services import aoidots_pc_tools
from src.services.slack_dm_transport import SlackDMTransport, SlackError, note_answer, record_readiness, tagged

from ..response_timeout import response_timeout_seconds, timeout_result
from ..types import (ArtifactRef, AttemptHandle, AttemptInput, AttemptProgress, AttemptResult, ExecutorCapabilities,
                     FailureClass, ProgressCallback, RouteEntry, SideEffects, Usage)
from .remote_workspace import _workspace_block
from .tool_bridge import read_only_chat

logger = logging.getLogger(__name__)

#: Slack cuts a longer message into several, and only the first one names the dot.
_ONE_MESSAGE = 3500
#: Silence is the sign of trouble, not the length of the work. This only ends a dot that keeps saying it goes on.
_LONGEST = 3 * 3600.0
#: What the first line of a report says when it is none. Asked for in RULES.
_SPENT, _UNFINISHED = "利用上限", "未完了"
#: ChatGPT itself says so in a line of its own, in place of a first word of the dot.
_LIMIT = re.compile(r"\byou(?:'ve|’ve| have)? (?:reached|hit|exceeded)\b.{0,60}\blimit", re.IGNORECASE)
#: Slack cuts a long report into messages that follow each other at once.
_SAME_BREATH = Decimal(3)
_ASKS_LEAVE = re.compile(r":\+1:|👍|(?:よい|良い|いい)ですか")

RULES = """【進め方】
- chat の道具はここにはありません。say・decide・ask に当たることは、このスレッドの返事と最後の報告に書いてください。
- Codex や ChatGPT の別の作業は始めず、自分(と自分の補助エージェント)で進めてください。
- 途中で許可や返事を待たないでください。ここでは答えられません。許可が要ると思った操作は行わず、できる所まで進めてください。
- 返事はすべてこのスレッドに書いてください。受け取ったら、まず一言ください。その後は、長くても10分に1回、どこまで進んだかを一言ください。
- 終わったら、最後の報告を書き、その最後の行に {mark} とだけ書いてください。
- 最後まで終えられなかった時は、報告の1行目に「""" + _UNFINISHED + """」とだけ書き、できた所と残りを続けてください。時間の制限で切れるビルドや試験は、job_start で裏で流し、終わりまで待って結果を見てから報告してください。それでも確かめきれない点だけが残る時は、終えたものとして、その点を報告に書いてください。1日の利用上限で作業できない時は、1行目に「""" + _SPENT + """」とだけ書いてください。どちらも、最後の行は同じ {mark} です。"""
_NO_LEAVE = "ここでは許可を出せません。許可の要る操作は行わずに、できる所まで進めて、残りを報告に書いてください。"
_STILL_THERE = ("進み具合を一言ください。もう終わっている時は、最後の報告をここに書き、最後の行に {mark} とだけ書いてください。"
                "{minutes:g}分以内に返事が無ければ、この依頼を取り下げて別の担当に渡します。")
_WITHDRAWN = "この依頼は取り下げました。作業を止めて、これ以上ファイルを変えないでください。返事も要りません。"


def _later(ts: Any, origin: Any) -> bool:
    try:
        return Decimal(str(ts)) > Decimal(str(origin))
    except (InvalidOperation, ValueError):
        return False


def _joined(said: list[tuple[str, str]]) -> str:
    """The last thing it said, with what Slack cut off in front of it."""
    first = len(said) - 1
    while first > 0 and Decimal(said[first][0]) - Decimal(said[first - 1][0]) <= _SAME_BREATH:
        first -= 1
    return "\n".join(text for _, text in said[first:])


def _nonce(mark: str) -> str:
    return mark.removeprefix("[[AOITALK_DONE:").removesuffix("]]")


class GptDotsExecutor(NextTurn):
    id = "gpt_dots"

    def __init__(self, context: Any):
        self.context = context

    def capabilities(self, route: RouteEntry) -> ExecutorCapabilities:
        return ExecutorCapabilities(tools="none", resumable=True, sandbox=False, workspace_write=True, usage_reporting=False,
                                    quota_scope="gpt_dots:slack", billing="subscription", structured_output=False, job_tools="none")

    def _config(self) -> dict[str, Any]:
        getter = getattr(self.context.config, "get", None)
        config = getter("gpt_dots", {}) if callable(getter) else {}
        return dict(config) if isinstance(config, Mapping) else {}

    async def start(self, attempt: AttemptInput) -> AttemptHandle:
        if read_only_chat(attempt):
            return AttemptHandle(attempt.attempt_id, self.id, {"read_only": True})
        mark = f"[[AOITALK_DONE:{secrets.token_hex(6)}]]"
        previous = attempt.resume_handle or {}
        if not previous.get("over"):
            previous = {}
        parts = [tagged("続き", "前の依頼の続きです。") if previous else tagged("依頼", ""), attempt.metadata.get("work_name")]
        if previous:
            parts.append(f"前の依頼と報告は、この会話の ts {previous['ts']} のスレッドにあります。")
        else:
            parts.extend([attempt.system_prompt, *(f"【{doc.title}】\n{doc.text}" for doc in attempt.documents)])
        parts.append("【依頼】\n" + attempt.instruction)
        if not previous and attempt.interrupted_summary:
            parts.append("【中断前の状況】\n" + attempt.interrupted_summary)
        place = _workspace_block(attempt, named_connector=False)
        tools = "\n".join(f"- {label}: Home MCP Gateway の {', '.join(names)}" for label, names in aoidots_pc_tools.lent(attempt.tool_ids))
        if tools:
            tools += "\n始めたブラウザや処理は、終わる前に閉じてください。"
        parts.extend(f"【{title}】\n" + (block or "今回はありません。")
                     for title, block in (("作業場所", place), ("使ってよい PC の操作", tools)) if block or previous)
        parts.append(RULES.format(mark=mark))
        return AttemptHandle(attempt.attempt_id, self.id, {
            **({"channel": previous["channel"]} if previous else {}), "prompt": "\n\n".join(filter(None, parts)), "mark": mark, "job_id": attempt.job_id,
            "timeout_seconds": attempt.budget.timeout_seconds,
            "require_thread_attachments": attempt.metadata.get("require_thread_attachments") is True})

    async def wait(self, handle: AttemptHandle, *, on_progress: ProgressCallback) -> AttemptResult:
        return await self._run(handle, on_progress)

    async def resume(self, handle: AttemptHandle, attempt: AttemptInput, *, on_progress: ProgressCallback) -> AttemptResult:
        """Listen to the thread of a request that is already there."""
        if read_only_chat(attempt) and not handle.state.get("ts"):
            handle.state["read_only"] = True
        return await self._run(handle, on_progress)

    async def cancel(self, handle: AttemptHandle) -> None:
        """Tell the dot to stop. Another one may take over in the same folder."""
        if handle.state.get("ts") and not handle.state.get("over"):
            await self._say(self._transport(), handle.state, tagged("取下げ", _WITHDRAWN))

    @staticmethod
    def _transport() -> SlackDMTransport:
        return SlackDMTransport(os.getenv("GPT_DOTS_SLACK_USER_TOKEN", ""))

    async def _run(self, handle: AttemptHandle, progress: ProgressCallback) -> AttemptResult:
        # The same dict stays on the handle: a cancel has to know the thread.
        if handle.state.get("read_only"):
            return self._failed({}, FailureClass.UNAVAILABLE, "GPT dots の PC 接続を読み取り専用にできません。")
        state, transport = handle.state, self._transport()
        bot = str(self._config().get("bot_id") or "").strip()
        deadline = asyncio.get_running_loop().time() + (float(state.get("timeout_seconds") or 0) or _LONGEST)
        try:
            if not bot:
                raise SlackError("authentication", "GPT dots の Slack Bot ID を設定してください。")
            if state.get("sending") and not state.get("ts"):
                # A crash can leave a post in Slack before its timestamp reaches our run.
                sent = await self._receipt(transport, state, deadline)
                if not sent:
                    state.pop("sending")
                    return self._failed(state, FailureClass.UNAVAILABLE, "元の依頼が Slack の履歴にありません。")
                state.update(ts=sent, after=sent, sent_at=float(sent))
            if state.get("ts"):
                await progress(self._waiting(state))
            else:
                await self._send(transport, state, bot, progress, deadline)
            result = await self._listen(transport, state, bot, progress, deadline)
        except SlackError as error:
            result = self._failed(state, FailureClass(error.code), str(error))
            if state.get("sending") and not state.get("ts") and error.code != "authentication":
                return replace(result, evidence={"remote_turn_unresolved": True})
            if state.get("ts") and error.code != "authentication":
                # The dot goes on with it, so AoiTalk listens again instead of asking twice.
                return replace(result, resume_handle=dict(state), evidence={**result.evidence, "interrupted": True})
        if state.get("ts"):
            state["over"] = True
            return replace(result, resume_handle=dict(state))
        return result

    @staticmethod
    async def _receipt(transport, state, deadline):
        payload = {"channel": state["channel"], "limit": 200}
        if state.get("sending_at"):
            payload["oldest"] = str(state["sending_at"])
        while True:
            page = await transport._request("conversations.history", payload, deadline=deadline)
            for message in page.get("messages", ()):
                if message.get("user") == state["own_user"] and state["mark"] in (message.get("text") or ""):
                    return message["ts"]
            cursor = (page.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                return None
            payload["cursor"] = cursor

    async def _send(self, transport: SlackDMTransport, state: Any, bot: str, progress: ProgressCallback, deadline: float) -> None:
        target = str(self._config().get("target") or "")
        account = await transport._request("auth.test", {}, deadline=deadline)
        channel = state.get("channel") or await transport.open(target, deadline=deadline)
        peer = await transport.peer_user(channel, deadline=deadline)
        text = state.pop("prompt")
        # Saved before anything goes out: a crash in between must never send the request again.
        state.update(channel=channel, own_user=account.get("user_id"), peer=peer, sending=True, sending_at=time.time() - 60)
        await progress(AttemptProgress("GPT dots に送ります", side_effects=SideEffects.STARTED, resume_handle=dict(state), prompt_text=text))

        def note(ready: bool) -> None:
            try:
                record_readiness(target, str(account.get("team_id") or ""), channel, ready, bot, event="success" if ready else "")
            except OSError:
                logger.warning("The state of the GPT dots connection could not be stored")
        try:
            if len(text) > _ONE_MESSAGE:
                await transport.upload_text(channel, text, deadline=deadline)
                text = (text.partition("\n")[0] + "直前に送った request.txt を読んで、書いてあるとおりに進めてください。\n\n"
                        + RULES.format(mark=state["mark"]))
            sent = await transport.post(channel, (f"<@{peer}> " if peer else "") + text, deadline=deadline)
            state.update(ts=sent, after=sent, sent_at=time.time())
        except SlackError as error:
            if error.code == "authentication":
                note(False)
            raise
        note(True)
        await progress(self._waiting(state))

    @staticmethod
    def _waiting(state: Mapping[str, Any]) -> AttemptProgress:
        return AttemptProgress("GPT dots の返事を待っています", side_effects=SideEffects.STARTED, resume_handle=dict(state))

    async def _listen(self, transport: SlackDMTransport, state: Any, bot: str, progress: ProgressCallback, deadline: float) -> AttemptResult:
        clock, mark = asyncio.get_running_loop().time, state["mark"]
        after = state.get("after", state["ts"])
        most = response_timeout_seconds(self.id) or _LONGEST
        said: list[tuple[str, str]] = []
        files: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        # A restart of AoiTalk in between does not start its time over.
        heard = clock() - max(0.0, time.time() - float(state.get("sent_at") or time.time()))
        asked, pause = False, 3.0
        while True:
            for item in await transport.messages(state["channel"], state["ts"], deadline=deadline):
                ts, text = str(item.get("ts") or ""), str(item.get("text") or "")
                inside = str(item.get("thread_ts") or "") == str(state["ts"])
                # The dot also writes about its other work here. Outside the thread, only what quotes this request counts.
                if ts in seen or str(item.get("bot_id") or "") != bot or not _later(ts, after) or not (inside or _nonce(mark) in text):
                    continue
                if not seen:
                    self._note_answer(True)
                seen.add(ts)
                heard, asked, pause = clock(), False, 3.0
                if inside or not state.get("require_thread_attachments"):
                    files.update({str(file["id"]): file for file in item.get("files") or () if file.get("id")})
                done, text = mark in text, text.replace(mark, "").strip()
                if not said and len(text) < 400 and _LIMIT.search(text):
                    return self._failed(state, FailureClass.QUOTA_EXHAUSTED, "GPT dots の利用上限に達しました。", text)
                if text:
                    said.append((ts, text))
                    # Its words are all that is known of its work, so they stand in the log where others have their tools.
                    await progress(AttemptProgress("GPT dots が進めています", partial_output=text, side_effects=SideEffects.STARTED,
                                                   resume_handle=dict(state), transcript=(
                                                       {"kind": "message", "text": text}, {"kind": "tool_end", "tool": "返事", "target": text})))
                if done:
                    return await self._report(transport, state, _joined(said) if said else "", said, files)
                if _ASKS_LEAVE.search(text) and not state.get("refused_leave"):
                    state["refused_leave"] = True
                    await self._say(transport, state, tagged("連絡", _NO_LEAVE))
            now = clock()
            if now - heard >= most or now >= deadline:
                await self._say(transport, state, tagged("取下げ", _WITHDRAWN))
                if not seen:
                    self._note_answer(False, state.get("sent_at"))
                return timeout_result(now - heard, "\n\n".join(text for _, text in said), SideEffects.STARTED)
            if not asked and now - heard >= most / 2:
                asked = True
                await self._say(transport, state, tagged("催促", _STILL_THERE.format(mark=mark, minutes=most / 120)))
            await asyncio.sleep(min(pause, max(0.1, deadline - now)))
            pause = min(15.0, pause * 1.5)

    async def _report(self, transport: SlackDMTransport, state: Mapping[str, Any], text: str, said: list[tuple[str, str]],
                      files: Mapping[str, dict[str, Any]]) -> AttemptResult:
        first, _, rest = text.partition("\n")
        if first.strip("*「」。 ") == _SPENT:
            return self._failed(state, FailureClass.QUOTA_EXHAUSTED, "GPT dots の利用上限に達しました。", rest.strip())
        if first.strip("*「」。 ") == _UNFINISHED:
            return self._failed(state, FailureClass.INVALID_OUTPUT, "GPT dots が最後まで終えられませんでした。", rest.strip())
        return AttemptResult("succeeded", "\n\n".join(words for _, words in said), None, tuple(await self._attachments(transport, state, files)),
                             Usage(provider=self.id), SideEffects.STARTED, resume_handle=dict(state), final_message_text=text)

    async def _attachments(self, transport: SlackDMTransport, state: Mapping[str, Any], files: Mapping[str, dict[str, Any]]) -> list[ArtifactRef]:
        if not files:
            return []
        root = HOME_ROOT / "artifacts" / "agent_jobs" / str(uuid.UUID(str(state["job_id"]))) / "staging"
        root.mkdir(parents=True, exist_ok=True)
        found = []
        for file in files.values():
            path = root / uuid.uuid4().hex
            path.write_bytes(await transport.download(str(file.get("url_private_download") or file.get("url_private") or "")))
            found.append(ArtifactRef("file", Path(str(file.get("name") or "attachment")).name, path=str(path),
                                     metadata={"staging_owned": True, "gpt_dots_staging": True}))
        return found

    @staticmethod
    async def _say(transport: SlackDMTransport, state: Mapping[str, Any], text: str) -> None:
        """A word in the thread. The request itself does not depend on it."""
        try:
            await transport.post(state["channel"], (f"<@{state['peer']}> " if state.get("peer") else "") + text, thread_ts=state["ts"],
                                 deadline=asyncio.get_running_loop().time() + 30)
        except SlackError:
            logger.warning("A word to GPT dots could not be sent", exc_info=True)

    @staticmethod
    def _note_answer(heard: bool, since: float | None = None) -> None:
        try:
            note_answer(heard, since)
        except OSError:
            logger.warning("Whether GPT dots answers could not be stored")

    def _failed(self, state: Mapping[str, Any], failure: FailureClass, message: str, text: str = "") -> AttemptResult:
        sent = SideEffects.STARTED if state.get("sending") else SideEffects.NONE
        return AttemptResult("failed", text, None, (), Usage(provider=self.id), sent, failure, message, dict(state))
