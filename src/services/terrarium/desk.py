"""窓口と通常の会話。カードと同じ KT に、会話の文脈と AoiTalk の道具を渡す。"""
import asyncio
from datetime import UTC, datetime
import json
import logging
from types import SimpleNamespace
import uuid

from ..aoidots_handover import _mark, _missed, result_text
from ..aoidots_relay import route_key, under_policy
from ..turn_context import get_turn_context, override_turn_context, reset_turn_context
from . import RuntimeTurnError, RuntimeUnavailable, server
from .endpoint import save
from .models import Team


def tools(config, owner):
    from src.llm.runtime_tool_registry import build_runtime_tool_registry
    from ..aoidots_own_tools import HOST_TOOLS, own_tools

    registry = build_runtime_tool_registry(config)
    found = {name: tool for name in HOST_TOOLS if (tool := registry.get(name))}
    found.update((tool.name, tool) for tool in own_tools(SimpleNamespace(config=config, owner=owner)))
    return found


def pending(owner, conversation, message):
    """再起動時は、選出順が変わっていても元の依頼を受け取ったモデルに戻る。"""
    path = server.HOME / "creatures" / uuid.UUID(str(owner)).hex / str(uuid.UUID(conversation)) / "link.json"
    if path.exists():
        saved = json.loads(path.read_text("utf8"))
        if saved.get("message") == message:
            return saved.get("route")


def interrupted(owner, conversation, run_id):
    """再起動で切れた返事が KT に渡した入力の番号。まだ渡していなければ None。"""
    path = server.HOME / "creatures" / uuid.UUID(str(owner)).hex / str(uuid.UUID(conversation)) / "link.json"
    if path.exists():
        message = str(json.loads(path.read_text("utf8")).get("message") or "")
        return message if message.startswith(f"{run_id}:") else None


class Desk:
    def __init__(self, prompt, notes, history, images, message, route, retry):
        self.prompt, self.notes, self.history, self.images = prompt, notes, history, images
        self.link = {"message": message, "route": route, "prompt": _mark(prompt)}
        self.retry = retry
        self.received = set()

    def session(self, conversation, saved):
        same = self.retry or self.link["message"] == saved.get("message")
        between = [] if same else _missed(saved, self.history) if saved.get("seen") else self.history
        who = saved.get("who", "desk-" + conversation)
        if not same and (between is None or saved and saved.get("prompt") != self.link["prompt"]):
            # 過去の発言やキャラクターが変わった会話は、現在の記録から開き直す。
            who, saved, between = "desk-" + uuid.uuid4().hex, {}, self.history
        self.link["who"] = who
        self.between = between
        return who, saved

    def content(self, text):
        from ..aoidots_cli_desk import _recent

        record = "\n".join(f"{item['role']}: {item['content']}" for item in _recent(self.between))
        return "\n\n".join(filter(None, (self.notes, record, text)))


async def turn(owner, conversation, text, route, *, input_id, prompt, notes, history, on_event,
               steering=None, active=None, images=(), retry=False, selected=None):
    from ..aoidots_kanban import find_kanban
    from ..outbound_privacy_service import current_effective_privacy_mode

    board = find_kanban()
    if board is None:
        raise RuntimeUnavailable("KT の接続を準備中です。")
    desk = Desk(prompt, notes, history, images, input_id, selected, retry)
    # 再接続時にプライバシー設定が変わっていても、元の発言の番号で照合する。
    desk.input_id = input_id + ":" + route_key(route)
    mode = current_effective_privacy_mode(board.config)
    if route.executor == "codex" and mode != "direct":
        # カードと同じく、秘匿処理を要する会話は中継を通せる経路に限る。
        from ..agent_route_fallback_policy import RoutePreflightFailure
        raise RoutePreflightFailure("provider_unavailable")
    route = under_policy(route, mode)
    here = asyncio.get_running_loop()
    loop = board._loop_task.get_loop() if board._loop_task else here

    def back(callback):
        async def invoke(*args):
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(callback(*args), here))
        return invoke if callback and loop is not here else callback

    work = _run(board, owner, conversation, text, route, desk, back(on_event), back(steering), active)
    if loop is here:
        return await work
    return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(work, loop))


async def _run(board, owner, conversation, text, route, desk, on_event, steering, active):
    host = board.host(owner)
    message = desk.link["message"]
    sent, used = [], {}
    watcher = handle = None

    async def event(kind, data):
        if kind == "message.delta":
            sent.append(data["text"])
        elif kind == "tool.start":
            used[data["tool_call_id"]] = {"tool": data["name"], "what": str(data["args"]),
                                          "ok": False, "result": "終わったかどうか不明"}
        elif kind == "tool.complete":
            call = used.setdefault(data.get("tool_call_id") or len(used), {"tool": data["name"]})
            call.update(ok=not data["is_error"], result=result_text(data["result"]))
        if on_event:
            await on_event(kind, data)

    async def steer():
        while True:
            if active:
                await active.steer_event.wait()
                if active.stop_requested:
                    return
                addition, cid, mid = active.pending_steers[0]
                ident = mid or cid or uuid.uuid4().hex
                if ident not in desk.received and await host.deliver(handle, ident, addition) == "unread":
                    return
                active.accept_steer()
            else:
                await asyncio.sleep(1)
                async with handle[2]:
                    if host.live.get(conversation) is not handle:
                        return
                    for addition in await steering():
                        await host.api(handle[1] + "/input", "POST", content=addition, event_id=uuid.uuid4().hex)

    async def notice(data):
        nonlocal watcher, handle
        if data["type"] == "live":
            handle = data["handle"]
            if active or steering:
                watcher = asyncio.create_task(steer())

    async with host.conversations.setdefault(conversation, asyncio.Lock()):
        token = override_turn_context(user_id=str(owner), session_id=conversation,
                                      message_id=get_turn_context().message_id or message)
        try:
            try:
                if host.desk_tools is None:
                    _, host.desk_tools = await asyncio.gather(host.start(), asyncio.to_thread(tools, board.config, host.owner))
                else:
                    await host.start()
            except Exception as exc:
                raise RuntimeUnavailable("KT を起動できませんでした。") from exc
            folder = host.home / "work" / host.owner.hex / str(uuid.UUID(conversation))
            folder.mkdir(parents=True, exist_ok=True)
            team = Team(board, SimpleNamespace(owner_id=host.owner, folder=str(folder)), uuid.UUID(conversation))
            since = datetime.now(UTC).replace(tzinfo=None)
            reply = await host.turn(conversation, text, route, input_id=desk.input_id,
                                    on_event=event, on_input=notice, tools=host.desk_tools, desk=desk,
                                    cwd=str(folder), retry=desk.retry, team=team, images=desk.images)
            path = host.folder(conversation) / "link.json"
            link = json.loads(path.read_text("utf8"))
            last = active.consumed_steers[-1] if active and active.consumed_steers else text
            link["seen"] = [_mark(last), _mark(reply.text)]
            save(path, link)
            return reply
        except asyncio.CancelledError:
            # 窓口の停止は AoiDotsDesk.stop_turn、通常会話の停止は生成タスクのキャンセルで届く。
            if active is None and not board.closing and handle:
                await host.cancel_conversation(conversation)
            raise
        except RuntimeTurnError as exc:
            relay = host.endpoint.relays.get(f"{host.owner.hex}-{route_key(route)}")
            cause = relay.refused if relay else None
            exc.acted, exc.visible = bool(used), bool(sent)
            exc._aoitalk_output_already_emitted = exc.acted or exc.visible
            exc.used, exc.said = list(used.values()), exc.said or "".join(sent)
            if cause and cause[0] >= since:
                raise exc from cause[1]
            raise
        finally:
            reset_turn_context(token)
            if watcher:
                watcher.cancel()
                result, = await asyncio.gather(watcher, return_exceptions=True)
                if isinstance(result, Exception):
                    logging.getLogger(__name__).warning("KT への追記を保留しました (%s)", type(result).__name__)
