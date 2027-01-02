"""窓口・通常の会話・仕事の担当と KT の会話を一対一に結ぶ。"""
import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager, nullcontext
import contextvars
from dataclasses import dataclass, field
import json
import logging
from typing import Any
import uuid

import httpx
import websockets

from ..aoidots_files import inline_images
from ..aoidots_relay import route_key, told_failure
from . import server
from .endpoint import Endpoint, definitions, save
from .models import selector

# 背景ジョブだけが残った回の再照合。1回の上限と、次に見るまでの秒数。
LOOK_TIMEOUT, LOOK_AGAIN = 2, 5


def content(text, images):
    if not images:
        return text
    parts = [{"type": "image_url", "image_url": {"url": image["data"]}} for image in inline_images(images)]
    return [{"type": "text", "text": text}, *parts] if parts else text


class RuntimeUnavailable(RuntimeError):
    """KT が起動せず、まだ送信していない。"""


class ReceiptPending(RuntimeError):
    """同じ実行の照合を待つ。モデルの失敗や再投入にはしない。"""


def _root(row, session, prefix):
    _, runtime, _, who = prefix.split("/")
    if (row and row.get("is_live") and row.get("saved_name") == session
            and row.get("runtime_id") == runtime and not row.get("last_known")):
        roots = [c for c in row["creatures"] if c["name"] == who]
        if len(roots) == 1:
            return roots[0]
    raise ReceiptPending("KT の実行セッションを照合できません。")


def _terminal(row, root):
    """セッション全体の turn は最後に終わった子のものでもある。"""
    turn = row.get("turn") or {}
    own = root.get("turn") or {}
    if (row.get("waiting") or row.get("asks") or turn.get("outage")
            or any(c.get("is_processing") or (c.get("turn") or {}).get("state") in ("running", "waiting")
                   for c in row["creatures"])):
        return None
    states = ("completed", "failed", "interrupted", "stopped")
    if turn.get("state") in states and own.get("state") in states:
        return (root["creature_id"], own.get("number"), own.get("started_at"), own.get("ended_at"),
                own["state"], turn["state"], turn.get("creature"), turn.get("number"), turn.get("ended_at"))


class RuntimeTurnError(RuntimeError):
    """答えが出る前に止まった回。表示済みの文章と実行した道具も引き継ぐ。"""

    def __init__(self, message: str, *, visible: bool = False, acted: bool = False,
                 used: Sequence[dict[str, Any]] = (), said: str = "", usage: dict[str, Any] | None = None):
        super().__init__(message)
        self.usage = usage or {}
        self.visible, self.acted = visible, acted
        self.used = [dict(item) for item in used]
        self.said = said
        self._aoitalk_output_already_emitted = visible or acted


@dataclass
class RuntimeReply:
    text: str
    session: str
    status: str
    usage: dict[str, Any] = field(default_factory=dict)


@asynccontextmanager
async def updates(url):
    """一度に届いた更新はまとめる。接続の切れ目も同じ履歴位置から拾う。"""
    changed = asyncio.Event()

    async def watch():
        while True:
            try:
                async with websockets.connect(url, max_size=None) as socket:
                    changed.set()
                    async for _ in socket:
                        changed.set()
            except (OSError, websockets.WebSocketException):
                await asyncio.sleep(1)

    listener = asyncio.create_task(watch())
    try:
        yield changed
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)


class Host:
    def __init__(self, config, owner, home=server.HOME, *, endpoint=None):
        self.owner, self.home = uuid.UUID(str(owner)), home
        self.endpoint = endpoint or Endpoint(home, config)
        self.client = None
        self.ready = False
        self.lock = self.endpoint.lock
        self.live = {}
        self.live_teams = {}
        self.desk_tools = None
        self.conversations = {}

    async def api(self, resource, method="GET", **body):
        while True:
            client = self.client
            try:
                response = await client.request(method, "/api/" + resource,
                                                **({"params": body} if method == "GET" else {"json": body}))
                return response.raise_for_status().json()
            except httpx.TransportError:
                # 履歴の取得と同一 event_id の送信は、接続が切れても同じ回で続ける。
                if method != "GET" and not resource.endswith("/input"):
                    raise
                if self.client is client:
                    self.client = await server.connect(self.home, self.endpoint.settings, self.owner)
                    await client.aclose()

    async def start(self):
        if self.ready:
            return
        async with self.lock:
            if self.client is None:
                await self.endpoint.start()
                self.client = await server.connect(self.home, self.endpoint.settings, self.owner)
                try:
                    for name, kind in (("aoitalk-chat", "openai"), ("aoitalk-responses", "codex")):
                        await self.api("settings/backends", "POST", name=name, backend_type=kind,
                                       base_url=self.endpoint.url + "/v1")
                        await self.api("settings/keys", "POST", provider=name, key=self.endpoint.token)
                    self.ready = True
                except BaseException:
                    await self.client.aclose()
                    self.client = None
                    raise

    async def close(self):
        if self.client:
            await self.client.aclose()
        await self.endpoint.close()

    def folder(self, conversation):
        return self.home / "creatures" / self.owner.hex / str(uuid.UUID(conversation))

    def session_of(self, conversation):
        path = self.folder(conversation) / "link.json"
        return json.loads(path.read_text("utf8"))["session"] if path.exists() else None

    def refusal(self, route, since):
        relay = self.endpoint.relays.get(f"{self.owner.hex}-{route_key(route)}")
        if relay and relay.refused and relay.refused[0] >= since:
            return told_failure(relay.refused[1])

    async def row(self, name):
        return next((r for r in await self.api("sessions/open")
                     if r["saved_name"] == name or r["config_name"] == name), None)

    async def open(self, conversation, route, cwd, read_only, path, team, input_id, desk, binding=None):
        folder = self.folder(conversation)
        link = folder / "link.json"
        saved = json.loads(link.read_text("utf8")) if link.exists() else {}
        who = "coder-" + conversation
        if desk:
            who, saved = desk.session(conversation, saved)
        row = await self.row(saved.get("session", who))
        if binding and binding.get("native_session_id"):
            if saved.get("session") != binding["native_session_id"] or not row or row["saved_name"] != saved["session"]:
                raise ReceiptPending("KT の保存先が変わりました。")
            if binding.get("input_id") and saved.get("input") not in (binding["input_id"], input_id):
                raise ReceiptPending("KT の会話は別の入力に進みました。")
            if binding.get("input_id") == input_id and (saved.get("input") != input_id
                    or row["runtime_id"] != binding["runtime_id"] or not row["is_live"]):
                raise ReceiptPending("KT の入力または実行世代が変わりました。")
        if row and not row["is_live"]:
            await self.api(f"sessions/{row['saved_name']}/resume", "POST")
            row = await self.row(row["saved_name"])
        current = next((c.get("llm_name") for c in row["creatures"] if c["name"] == who), None) if row else None
        model = await selector(self, route, current=current)
        if team:
            await team.prepare(self, link, saved, input_id)
        if not row:
            if saved.get("session"):
                raise LookupError("KT の会話を開けません。")
            server.creature(folder, self.endpoint.url + path, self.endpoint.token, read_only, team and team.name("standard"),
                            desk.prompt if desk else None, member=team.tag if team and not desk else None)
            await self.api("sessions/active/creature", "POST", config_path=str(folder), name=who, pwd=cwd, llm=model)
            row = await self.row(who)
        prefix = f"sessions/{row['runtime_id']}/creatures/{who}"
        if read_only:
            # KT が自動で付ける画面操作や別の担当を起動する道具も、共有先には貸さない。
            readers = {"read", "glob", "grep", "web_search", "web_fetch", "mcp_list", "mcp_call"}
            for tool in (await self.api(prefix + "/modules"))["modules"]:
                if tool["type"] == "tool" and tool["enabled"] and tool["name"] not in readers:
                    await self.api(prefix + f"/modules/tool/{tool['name']}/toggle", "POST", enabled=False)
        if cwd and row["pwd"] != cwd:
            await self.api(prefix + "/working-dir", "PUT", path=cwd)
        if current != model and saved.get("session"):
            await self.api(prefix + "/model", "POST", model=model)
        saved["session"] = row["saved_name"]
        return prefix, link, saved, row

    async def seen(self, route, native_session, folder, input_ids):
        result = dict.fromkeys(input_ids, "unsure")
        if not native_session.get("kt"):
            return result
        try:
            await self.start()
            conversation = native_session["conversation"]
            saved = json.loads((self.folder(conversation) / "link.json").read_text("utf8"))
            row = await self.row(saved["session"])
            if not row or not row["is_live"]:
                return result
            prefix = f"sessions/{row['runtime_id']}/creatures/coder-{conversation}"
            events, _ = await self.history(prefix, saved.get("after"))
            read = {e.get("pending_id") for e in events}
            if saved.get("retry") and any(e["type"] == "processing_start" for e in events):
                read.add(saved["input"])
            return {key: "read" if key in read else "unsure" for key in input_ids}
        except (OSError, httpx.HTTPError):
            return result

    async def _end_jobs(self, row, *, interrupt=False):
        # interrupt では背景に回った道具が親子それぞれに残る。
        async def end(prefix):
            try:
                jobs = await self.api(prefix + "/jobs")
            except httpx.HTTPError as exc:
                report(exc)
                jobs = []
            for job in jobs:
                try:
                    await self.api(prefix + f"/tasks/{job['job_id']}/stop", "POST")
                except httpx.HTTPError as exc:
                    report(exc)
            if interrupt:
                await self.api(prefix + "/interrupt", "POST")

        def report(exc):
            # 終了済みなら 404。後片付けの失敗で完了した依頼をやり直さない。
            if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 404:
                logging.getLogger(__name__).warning("KT のジョブを停止できませんでした (%s)", type(exc).__name__)

        await asyncio.gather(*(end(f"sessions/{row['runtime_id']}/creatures/{c['creature_id']}")
                               for c in row["creatures"]))

    async def idle(self, conversation):
        """先頭の担当の命令が終わった時点で、背景の道具も子の作業も残っていないか。確かめられない時は、残っていると見なす。"""
        try:
            row = await self.row(self.session_of(conversation))
            if not row or not row["is_live"]:
                return False
            for creature in row["creatures"]:
                working = (creature.get("turn") or {}).get("state") in ("running", "waiting")
                if working and creature["name"] != "coder-" + conversation:
                    return False
                if await self.api(f"sessions/{row['runtime_id']}/creatures/{creature['creature_id']}/jobs"):
                    return False
            return True
        except httpx.HTTPError:
            return False

    async def _still(self, prefix, after):
        """回が閉じ、新しい記録もなく、ジョブだけが残っているか。確かめられなければ空集合。"""
        # self.api は切断時に接続を作り直して待ち続ける。ここでは今の接続で1回だけ読む。
        try:
            async with asyncio.timeout(LOOK_TIMEOUT):
                response = await self.client.request("GET", "/api/" + prefix + "/history",
                                                     params={"after": after} if after else {}, timeout=LOOK_TIMEOUT)
            now = response.raise_for_status().json()
            page, jobs = now["history_page"], now["live_job_ids"]
            if (now["events"] == [] and now["is_processing"] is False
                    and page["has_newer"] is False and page["reset_required"] is False
                    and isinstance(jobs, list) and all(isinstance(job, str) and job for job in jobs)):
                return frozenset(jobs)
        except Exception:  # 通信、JSON、形のどの異常も、実行の失敗にはしない。
            pass
        return frozenset()

    async def _retire(self, prefix, jobs):
        """Only the observed jobs belong to the closed turn. Their results can wake KT again."""
        for resource in [*(f"{prefix}/tasks/{key}/stop" for key in jobs), prefix + "/interrupt"]:
            try:
                async with asyncio.timeout(LOOK_TIMEOUT):
                    await self.api(resource, "POST")
            except (TimeoutError, httpx.HTTPError) as exc:
                if not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code != 404:
                    logging.getLogger(__name__).warning("KT の終了済みの回を片付けられませんでした (%s)", type(exc).__name__)

    async def cancel_conversation(self, conversation):
        path = self.folder(conversation) / "link.json"
        if not path.exists() and not self.client:
            return False
        await self.start()
        saved = json.loads(path.read_text("utf8")) if path.exists() else {}
        who = saved.get("who", "coder-" + conversation)
        name, stopped, quiet = saved.get("session", who), False, 0
        # 止めたジョブの結果も KT が担当へ届け、担当はその続きを始める。続きが来なくなるまで止める。
        while quiet < 2 and (row := await self.row(name)) and row["is_live"]:
            if not stopped or row["turn"]["state"] == "running":
                await self._end_jobs(row, interrupt=True)
                stopped, quiet = True, 0
            else:
                quiet += 1
            await asyncio.sleep(.5)
        return stopped

    async def deliver(self, handle, input_id, message):
        conversation, prefix, lock = handle
        async with lock:
            if self.live.get(conversation) is not handle:
                return "unread"
            await self.api(prefix + "/input", "POST", content=message, event_id=input_id)
            return "unsure"  # KT が次の手で読んだときに通知する。

    async def history(self, prefix, after, *, tail=None):
        events = []
        before = None
        while True:
            params = {"before": before} if before else {"after": after} if after else {}
            data = await self.api(prefix + "/history", **params)
            page = data["history_page"]
            if tail is not None:
                if page.get("reset_required") is not False or data.get("session_id") != prefix.split("/")[1]:
                    raise ReceiptPending("KT の履歴位置を照合できません。")
                if not before:
                    tail.clear()
                    tail.update(data)
            batch = []
            for event in data["events"]:
                if event.get("_history_truncated") and event["type"] == "assistant_message":
                    event = (await self.api(prefix + "/history/detail", stream="events",
                                            ref=event["_history_detail"], history_id=page["history_id"]))["record"]
                batch.append(event)
            if tail is not None and (before or not after) and page.get("has_older"):
                # A first input may have no baseline cursor. KT defaults to the LAST page.
                events[:0] = batch
                before = page["before"]
                continue
            if before:
                return batch + events, tail["history_page"]["after"]
            events.extend(batch)
            after = page["after"] or after
            if not page["has_newer"]:
                return events, after

    async def turn(self, conversation, text, route, *, input_id, on_event=None, on_input=None,
                   cwd=None, tools=(), read_only=False, retry=False, team=None, images=(), desk=None, binding=None):
        path = "/mcp/" + conversation
        ep = self.endpoint
        ep.turns[path] = contextvars.copy_context(), (
            tools if desk else await definitions(ep.settings, self.owner, tools))
        try:
            await self.start()
            if read_only:
                team = None
            if team:
                if not cwd and not desk:
                    folder = self.home / "work" / self.owner.hex / "cards" / team.tag
                    folder.mkdir(parents=True, exist_ok=True)
                    cwd = str(folder)
                await team.choose(route)
            # 窓口は会話ごとに直列化済み。別の担当の起動を待たない。
            async with nullcontext() if desk else self.lock:
                prefix, link, saved, row = await self.open(conversation, route, cwd, read_only, path, team, input_id, desk, binding)
            tail = {} if binding is not None else None
            if binding is not None:
                _root(row, saved["session"], prefix)
            if saved.get("input") != input_id:
                previous, after = await self.history(prefix, saved.get("after"), tail=tail)
                saved.update(input=input_id, retry=retry, after=after)
                if desk:
                    received = [e["pending_id"] for e in previous if e.get("pending_id")]
                    saved.update(desk.link, received=saved.get("received", []) + received if retry else [])
                if team:
                    await team.begin(prefix, row)
                save(link, saved)
                events = []
            else:
                events, after = await self.history(prefix, saved["after"], tail=tail)
            session = saved["session"]
            retry = saved.get("retry", retry)
            if binding is not None and binding.get("input_id") == input_id:
                # /input (or /go-on) already returned. A reconnect only reads its receipt.
                pass
            elif retry:
                if not any(e["type"] == "processing_start" for e in events):
                    turn = next(c["turn"] for c in row["creatures"] if c["name"] == prefix.rsplit("/", 1)[-1]) or {}
                    if turn.get("state") not in ("running", "waiting"):
                        if not (await self.api(prefix + "/go-on", "POST"))["going"]:
                            events, after = await self.history(prefix, saved["after"])
                            if not any(e["type"] == "processing_start" for e in events):
                                raise RuntimeTurnError("中断された回が見つかりません。")
            elif not any(e.get("pending_id") == input_id for e in events):
                if desk:
                    text = desk.content(text)
                await self.api(prefix + "/input", "POST", content=content(text, images), event_id=input_id)
            handle = self.live[conversation] = (conversation, prefix, asyncio.Lock())
            if team and not desk:
                self.live_teams[conversation] = team
            if desk:
                desk.received = set(saved.get("received", ())) | {e["pending_id"] for e in events if e.get("pending_id")}
            if on_input:
                native = {"kt": True, "conversation": conversation, "native_session_id": session, "cwd": cwd}
                if binding is not None:
                    native.update(input_id=input_id, runtime_id=row["runtime_id"])
                    binding.update(native)
                await on_input({"type": "live", "handle": handle, "native_session": native})
            cleanup = None
            if team and not desk and cwd:
                from ..card_programs import ToolCleanup
                card = team.card.id.hex[:12]
                cleanup = ToolCleanup(team.tag, cwd,
                    aliases={card, f"{card}-{team.tag[:6]}"},
                    external={(team.card.owner_id.hex, card)})
                team.tool_cleanup = cleanup
            return await self.follow(handle, session, events, after, input_id, retry, on_event, on_input, team, desk,
                                     cleanup=cleanup, link=link if binding is not None else None)
        finally:
            ep.turns.pop(path, None)
            self.live.pop(conversation, None)
            self.live_teams.pop(conversation, None)

    async def follow(self, handle, session, events, after, input_id, retry, on_event, on_input, team, desk, *,
                     cleanup=None, link=None):
        conversation, prefix, lock = handle
        usage, calls, answer, error, began = {}, {}, "", None, False
        work = link is not None
        received, answered, last_id = retry or not work, False, -1
        generation = {}
        saw_start = False
        tail = {} if work else None
        closed, look, clock = False, 0, asyncio.get_running_loop().time
        background = None

        url = str(self.client.base_url).replace("http:", "ws:").rstrip("/") + "/ws/" + prefix + "/chat"
        async with updates(url) as changed:
            while True:
                for e in events:
                    kind = e["type"]
                    if work and isinstance(key := e.get("event_id"), int):
                        if key <= last_id:
                            continue
                        last_id = key
                    if kind == "processing_start":
                        saw_start = True
                    if not received:
                        if kind not in ("user_input", "user_input_injected") or e.get("pending_id") != input_id:
                            continue
                        # A new attempt can join KT between two tool rounds, AFTER processing_start.
                        received = began = True
                    if work:
                        if kind in ("processing_start", "user_input", "user_input_injected"):
                            generation = {k: e[k] for k in ("turn_index", "branch_id") if e.get(k) is not None}
                        elif any(e.get(k, v) != v for k, v in generation.items()):
                            continue
                    if cleanup:
                        await cleanup.event("root", e)
                    if kind in ("user_input", "user_input_injected"):
                        closed = False
                        if work:
                            answer, answered, error = "", False, None
                        if e.get("pending_id") and on_input:
                            if await on_input({"type": "read", "input_id": e["pending_id"]}) is False and work:
                                raise ReceiptPending("別の回の入力を検出しました。")
                    if kind == "processing_start":
                        if retry and not began and on_input:
                            await on_input({"type": "read", "input_id": input_id})
                        began, closed, error, answer = True, False, None, ""
                        background, answered = None, False
                    elif work and kind == "assistant_round_start":
                        answer, answered = "", False
                    elif kind == "assistant_message":
                        # A previous tool round's narration is not a final answer.
                        answer = e["message"].get("content") or ""
                        answered = not e["message"].get("tool_calls")
                    elif kind in ("processing_error", "turn_error"):
                        error = e
                    elif kind == "processing_end":
                        closed = True
                        if error and (error.get("stopped") or error.get("error_type") == "CompactError"):
                            error = None
                    elif kind == "token_usage":
                        for name, value in (("requests", 1), ("input_tokens", e["prompt_tokens"]),
                                            ("output_tokens", e["completion_tokens"]), ("cached_input_tokens", e["cached_tokens"])):
                            usage[name] = usage.get(name, 0) + (value or 0)
                        usage.update(dict.fromkeys(("requests_known", "input_known", "output_known", "cached_known"), True))
                        if on_event:
                            await on_event("session.usage", usage.copy())
                    elif kind == "text_chunk" and on_event:
                        await on_event("message.delta", {"text": e["content"], "at": e.get("ts")})
                    elif kind in ("tool_call", "subagent_call") and on_event:
                        job = e.get("call_id") or e.get("job_id")
                        name, args = e["name"], e.get("args") or e.get("task")
                        if name == "mcp_call" and isinstance(args, dict) and args.get("tool"):
                            name, args = args["tool"], args.get("args", {})
                        calls[job] = {"name": name, "args": args, "tool_call_id": job}
                        await on_event("tool.start", {**calls[job], "at": e.get("ts")})
                    elif kind in ("tool_result", "subagent_result", "background_result") and on_event:
                        job = e.get("call_id") or e.get("job_id")
                        if call := calls.pop(job, None):
                            await on_event("tool.complete", {**call, "result": e.get("output") or e.get("error"),
                                                             "is_error": bool(e.get("error") or e.get("exit_code")),
                                                             "at": e.get("ts")})
                # 完了通知の直後にも、裏に回った仕事や別の担当から結果が届く。
                if began and (not changed.is_set() or work and closed):
                    async with lock:
                        row = await self.row(session)
                        if work:
                            root = _root(row, session, prefix)
                            saved = json.loads(link.read_text("utf8"))
                            if (self.live.get(conversation) is not handle or saved.get("input") != input_id
                                    or saved.get("session") != session):
                                raise ReceiptPending("KT の入力先が交代しました。")
                        state = (row["turn"] or {}).get("state")
                        terminal = state in ("completed", "failed", "interrupted", "stopped")
                        if work:
                            terminal = closed and _terminal(row, root)
                        if terminal:
                            await asyncio.sleep(.1)
                            events, after = await self.history(prefix, after, tail=tail)
                            if events:
                                continue
                            row = await self.row(session)
                            if work:
                                root = _root(row, session, prefix)
                                terminal = (terminal == _terminal(row, root) and tail.get("is_processing") is False
                                            and tail.get("live_job_ids") == [] and not tail.get("questions")
                                            and tail.get("creature_id") in (root["creature_id"], root["name"]))
                        if team:
                            events, switched = await team.collect(prefix, row, on_event)
                            if events or switched:
                                continue
                        # KT reports running even after processing_end while background jobs remain.
                        # Recheck the cursor inside the delivery lock. Never cut off a newer turn or a helper.
                        # A turn that closed without a final answer waits for its jobs: KT wakes it with their
                        # results. Only an answer or a failure can make what is left over of no more use.
                        draining = frozenset()
                        if (closed and saw_start and not desk and (not work or answered or error)
                                and state == "running" and not row["turn"].get("outage")
                                and not row.get("waiting") and not row.get("asks")
                                and not any(c.get("is_processing") for c in row["creatures"])
                                and clock() >= look and not any(
                                    c["name"] != prefix.rsplit("/", 1)[-1] and
                                    (c.get("turn") or {}).get("state") in ("running", "waiting")
                                    for c in row["creatures"])):
                            look = clock() + LOOK_AGAIN
                            jobs = await self._still(prefix, after)
                            if jobs and not error and (work or answer.strip()):
                                # A normal reply can precede a background result. Leave it alone while
                                # the job set or its output changes, then confirm the history cursor again.
                                # A sub-agent shows no output before its end: standing still says nothing of it.
                                try:
                                    async with asyncio.timeout(LOOK_TIMEOUT):
                                        pending = await self.api(prefix + "/jobs")
                                    if any(j["job_type"] == "subagent" for j in pending):
                                        pending = []
                                    snapshot = {j["job_id"]: (j.get("start_time"), j.get("output_bytes")) for j in pending}
                                except (TimeoutError, httpx.HTTPError, KeyError, TypeError):
                                    snapshot = {}
                                if snapshot != background or set(snapshot) != jobs:
                                    background, jobs = snapshot, frozenset()
                                elif await self._still(prefix, after) != jobs:
                                    jobs = frozenset()
                            if not changed.is_set():
                                draining = jobs
                        if draining or terminal and (row["turn"] or {}).get("state") == state:
                            self.live.pop(conversation, None)
                            if draining:
                                # Stopping a background job can itself wake KT. Quiesce this conversation
                                # before handing the same workspace to a subsequent attempt.
                                await self._retire(prefix, draining)
                                state = "failed" if error else "completed"
                            elif work:
                                if root["turn"]["state"] != "completed":
                                    state = root["turn"]["state"]
                            elif not desk:
                                await self._end_jobs(row)
                            if error or state == "failed":
                                exc = RuntimeTurnError((error or {}).get("error") or "KT の実行に失敗しました。",
                                                       said=answer, usage=usage)
                                exc.refusal = (error or {}).get("refusal")
                                exc.returns_at = (error or {}).get("returns_at")
                                raise exc
                            if work and state == "completed" and not answered:
                                return RuntimeReply("", session, "missing", usage)
                            return RuntimeReply(answer, session, "complete" if state == "completed" else "interrupted", usage)
                # 接続中も復帰時も同じ履歴位置から読む。ソケットは更新を知らせる。
                try:
                    await asyncio.wait_for(changed.wait(), 1)
                    changed.clear()
                except TimeoutError:
                    pass
                events, after = await self.history(prefix, after, tail=tail)
