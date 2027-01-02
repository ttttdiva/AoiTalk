"""KT が使うモデル中継と、実行中の担当に貸す道具。"""
import asyncio
from contextlib import nullcontext
import contextvars
from dataclasses import asdict
import json
import secrets
import socket

from mcp import types
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
import uvicorn

from src.jobs.types import RouteEntry
from .. import aoidots_pc_tools as pc
from ..aoidots_relay import RelayRefusal, make_relay, _sse, route_key
from ..turn_context import get_turn_context, set_turn_tool_call_id


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, default=str), "utf8")
    tmp.replace(path)


def responses(data):
    """秘匿処理後に一括で届く Responses にも、KT が本文を読む delta を付ける。"""
    if data.count(b"\n\n") < 2:
        return data
    frames = []
    for line in data.splitlines():
        if not line:
            continue
        event = json.loads(line.removeprefix(b"data: "))
        if event["type"] == "response.output_item.done" and event["item"]["type"] == "message":
            for index, part in enumerate(event["item"]["content"]):
                if part["type"] == "output_text":
                    frames.append(_sse({"type": "response.output_text.delta", "delta": part["text"],
                                        "item_id": event["item"]["id"], "output_index": event["output_index"],
                                        "content_index": index, "sequence_number": len(frames)}))
        frames.append(_sse({**event, "sequence_number": len(frames)}))
    return b"".join(frames)


async def definitions(config, owner, names):
    from src.llm.runtime_tool_registry import build_runtime_tool_registry
    from ..aoidots_kanban import get_kanban
    from ..chats.tools import chat_tool

    current = get_turn_context()
    if not current.card_id or not current.attempt_id or current.user_id != str(owner):
        return {}
    tools = {}
    if "chat" in names:
        tools["chat"] = chat_tool(owner)
    borrowed = set(names) & {*pc.READ, *pc.named(pc.GROUPS)}
    if borrowed:
        card = await get_kanban().get(owner, current.card_id)
        if card.status == "running":
            allowed = borrowed & {*pc.READ, *pc.named(card.options.get("tools") or ())}
            tools.update((t.name, t) for t in await asyncio.to_thread(pc.definitions, allowed, owner, card.id))
    from ..shared_resources import workspaces
    if workspaces.TOOL in names:
        from uuid import UUID
        runtime = get_kanban().engine.server.get_shared_resource_runtime()
        ref = workspaces.WorkspaceReference(UUID(str(owner)), UUID(str(current.card_id)))
        async with runtime._session() as db:
            try:
                scope = await ref.scope(db, current.attempt_id)
            except workspaces.WorkspaceError:
                scope = None
        if scope and (allowed := await workspaces.selection(runtime, ref, scope['member'])):
            tools[workspaces.TOOL] = workspaces.definition(owner, current.card_id, current.attempt_id, allowed)
    if records := set(names) - borrowed - {"chat", workspaces.TOOL}:
        registry = await asyncio.to_thread(build_runtime_tool_registry, config)
        tools.update((name, tool) for name in records if (tool := registry.get(name)))
    return tools


class Endpoint(uvicorn.Server):
    # シグナルと終了の時機は AoiTalk が決める。
    capture_signals = nullcontext

    def __init__(self, home, config):
        super().__init__(uvicorn.Config(self.http, interface="asgi3", lifespan="off", ws="none",
                                        access_log=False, log_config=None))
        self.home, self.settings = home, config
        self.relays, self.turns = {}, {}
        self.lock = asyncio.Lock()
        self.task = None
        mcp = Server("AoiTalk")
        self.manager = StreamableHTTPSessionManager(mcp, stateless=True, json_response=True)

        @mcp.list_tools()
        async def listing():
            _, tools = self.turns[mcp.request_context.request.url.path]
            return [types.Tool(name=t.name, description=t.description, inputSchema=t.to_json_schema())
                    for t in tools.values()]

        @mcp.call_tool()
        async def call(name, arguments):
            context, tools = self.turns[mcp.request_context.request.url.path]
            ctx = context.copy()
            ctx.run(set_turn_tool_call_id, str(mcp.request_context.request_id))

            async def execute():
                tool = tools[name]
                if name in (*pc.READ, *pc.named(pc.GROUPS)):
                    # 一覧を渡した後にも貸し出しは終了し得る。
                    owner = get_turn_context().user_id
                    tool = (await definitions(self.settings, owner, [name]))[name]
                return await tool.execute_async(**arguments)

            result = await asyncio.create_task(execute(), context=ctx)
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
            return [types.TextContent(type="text", text=text)]

    async def start(self):
        if self.task:
            return
        self.home.mkdir(parents=True, exist_ok=True)
        path = self.home / "endpoint.json"
        state = json.loads(path.read_text("utf8")) if path.exists() else {}
        sock = socket.socket()
        sock.bind(("127.0.0.1", state.get("port", 0)))
        port = sock.getsockname()[1]
        self.url, self.token = f"http://127.0.0.1:{port}", state.get("token") or secrets.token_hex(32)
        if not state:
            save(path, {"port": port, "token": self.token})
        self.routes = self.home / "routes"
        self.routes.mkdir(exist_ok=True)
        self.saved = {p.stem: p for p in self.routes.glob("*.json")}

        async def run():
            async with self.manager.run():
                await self.serve(sockets=[sock])

        self.task = asyncio.create_task(run(), context=contextvars.Context())
        while not self.started:
            if self.task.done():
                await self.task
            await asyncio.sleep(.01)

    async def close(self):
        if self.task:
            self.should_exit = True
            await self.task

    def lookup(self, key):
        if key not in self.relays and key in self.saved:
            saved = json.loads(self.saved[key].read_text("utf8"))
            self.relays[key] = make_relay(self.settings, saved["owner"], RouteEntry(**saved["route"]))
        return self.relays.get(key)

    def register(self, owner, route):
        key = f"{owner.hex}-{route_key(route)}"
        relay = self.lookup(key)
        if not relay or relay.route != route:
            self.relays[key] = relay = make_relay(self.settings, owner, route)
            self.saved[key] = self.routes / f"{key}.json"
            save(self.saved[key], {"owner": str(owner), "route": asdict(route)})
        return relay

    async def http(self, scope, receive, send):
        request = Request(scope, receive)
        path = request.url.path
        if not secrets.compare_digest(request.headers.get("authorization", ""), "Bearer " + self.token):
            response = Response(status_code=401)
        elif path in self.turns:
            return await self.manager.handle_request(scope, receive, send)
        elif path == "/v1/models":
            models = {key.split("-")[-1] for key in self.saved}
            response = JSONResponse({"object": "list", "data": [{"id": key, "object": "model"} for key in models]})
        elif path in ("/v1/chat/completions", "/v1/responses") and request.method == "POST":
            body = await request.json()
            owner = body.pop("aoitalk_owner", "")
            if relay := self.lookup(f"{owner}-{body.get('model')}"):
                body["model"] = relay.model
                started = False

                async def emit(data):
                    nonlocal started
                    if not started:
                        mime = b"text/event-stream" if body.get("stream") else b"application/json"
                        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", mime)]})
                        started = True
                    if path == "/v1/responses" and body.get("stream"):
                        data = responses(data)
                    await send({"type": "http.response.body", "body": data, "more_body": True})

                try:
                    await relay.send(json.dumps(body).encode(), emit)
                    return await send({"type": "http.response.body", "body": b""})
                except RelayRefusal as refusal:
                    if started:
                        return await send({"type": "http.response.body", "body": b"data: " + json.dumps(refusal.payload()).encode() + b"\n\n"})
                    # 中継が断った経路はカンバンで替える。中継自体の不通だけ KT が待つ。
                    response = JSONResponse(refusal.payload(), status_code=402)
            else:
                response = Response(status_code=404)
        else:
            response = Response(status_code=404)
        await response(scope, receive, send)
