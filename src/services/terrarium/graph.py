"""The work chat owns the turn. KT owns the live graph, including every edit."""
import asyncio
import json
import re
from urllib.parse import quote

import httpx
import yaml

from . import server


def _part(value):
    if not isinstance(value, str) or not value or value in (".", "..") or "/" in value or "\\" in value:
        raise ValueError("対象が正しくありません")
    return quote(value, safe="")


def _fields(row, names):
    return {k: row[k] for k in names.split() if k in row}


def _node(c):
    node = _fields(c, "creature_id name is_root is_privileged parent_creature_id running killed paused "
                      "is_processing status listen_channels send_channels model llm_name context_limit context_tokens")
    node.update(turn=_fields(c.get("turn") or {}, "state"),
                helpers=_fields(c.get("helpers") or {}, "subagents commands"),
                spawn=_fields(c.get("spawn") or {}, "limit first ratio generation"),
                token_usage=_fields(c.get("token_usage") or {}, "total"),
                tools=[None] * len(c.get("tools") or []),
                subagents=[s for s in c.get("subagents") or [] if isinstance(s, str)])
    return node


async def _resolve(host, conversation, saved_name, member):
    folder = host.folder(conversation)
    link = folder / "link.json"
    missing = LookupError("稼働中のセッションが見つかりません")
    if not link.exists() or not (host.home / "run/web.json").exists():
        raise missing
    saved = json.loads(link.read_text("utf8"))
    if saved.get("session") != saved_name:
        raise missing
    await host.start()
    row = await host.row(saved_name)
    if not row or not row["is_live"] or row["saved_name"] != saved_name:
        raise missing
    sid = row["runtime_id"]
    raw = next((g for g in (await host.api("runtime/graph"))["graphs"] if g["graph_id"] == sid), None)
    if not raw or raw.get("session_name") != saved_name or raw.get("members") or raw.get("is_cluster"):
        raise missing
    graph = _verified(raw, conversation)
    if not graph:
        raise missing
    # Team.prepare pinned these to the owner's selected routes for this turn.
    presets = {}
    for level in ("standard", "light", "hard"):
        model = saved.get("presets", {}).get(level, {}).get("model")
        if model and model.partition("/")[2] == f"{level}-{member.hex[:12]}":
            presets[level] = model
    return graph, presets


def _verified(raw, conversation):
    nodes = [_node(c) for c in raw["creatures"]]
    root = next((c for c in nodes if c["name"] == "coder-" + conversation and c["is_root"]), None)
    if not root or any(c["name"].startswith("coder-") and c != root for c in nodes):
        return None
    return dict(graph_id=raw["graph_id"], name=raw["name"], kind=raw["kind"], has_root=raw["has_root"],
                root_id=root["creature_id"], creatures=nodes,
                channels=[_fields(c, "name description creator closed message_count") for c in raw["channels"]],
                output_edges=[_fields(e, "from to to_creature_id edge_id id with_content prompt")
                              for e in raw["output_edges"]])


async def teams(host, sessions):
    """One runtime snapshot for the whole chat. Never start a host or open a session for the overview."""
    if not sessions or not host.ready:
        return {}
    opened, snapshot = await asyncio.gather(host.api("sessions/open"), host.api("runtime/graph"))
    live = {r["saved_name"]: r["runtime_id"] for r in opened if r.get("is_live")}
    graphs = {g["graph_id"]: g for g in snapshot["graphs"]}
    found = {}
    limit = asyncio.Semaphore(4)

    async def one(key, target):
        name = target.saved_name
        raw = graphs.get(live.get(name))
        if not raw or raw.get("session_name") != name or raw.get("members") or raw.get("is_cluster"):
            return
        try:
            if host.session_of(target.conversation) != name:
                return
            graph = _verified(raw, target.conversation)
            if not graph or len({c["creature_id"] for c in graph["creatures"]}) != len(graph["creatures"]):
                return
            found[key] = graph
            # `subagents` names are tools, not instances. Only the run index has job identities.
            async with limit, asyncio.timeout(3):
                listing = await host.api(f"sessions/{_part(name)}/subagents")
            if listing.get("session_name") == name:
                graph["runs"] = [_fields(r, "parent name run job_id success") for r in listing["runs"]
                                 if not r.get("member_sid")]
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            return  # Missing graph / missing runs are distinct, never interpreted as zero helpers.

    await asyncio.gather(*(one(key, target) for key, target in sessions.items()))
    return found


async def _command_host(host, graph):
    for node in graph["creatures"]:
        if node.get("is_privileged"):
            cid = _part(node["creature_id"])
            commands = await host.api(f"sessions/{_part(graph['graph_id'])}/creatures/{cid}/command-inventory")
            if any(c.get("name") == "aoitalk-parent" for c in commands["commands"]):
                return cid
    return None


async def _recent(host, graph):
    # Only short plain-text utterances. Never forward tool arguments, prompts,
    # attachments, raw history records, configuration or the MCP credential.
    base = f"sessions/{_part(graph['graph_id'])}/creatures/"
    limit = asyncio.Semaphore(4)

    async def read(key, channel=False):
        try:
            async with limit:
                page = await host.api(base + _part("ch:" + key if channel else key) + "/history", limit=12)
        except httpx.HTTPStatusError:
            return []
        lines = []
        for event in page.get("messages" if channel else "events", []):
            if not channel and event.get("type") != "assistant_message":
                continue
            content = (event if channel else event.get("message") or {}).get("content")
            if not isinstance(content, str) or not content.strip():
                continue
            content = content.replace(host.endpoint.token, "…")
            lines.append({"channel" if channel else "creature": key,
                          "sender": event.get("sender", "") if channel else names[key],
                          "content_preview": content[:500], "timestamp": event.get("timestamp") or event.get("ts")})
        return lines[-5:]

    names = {n["creature_id"]: n["name"] for n in graph["creatures"]}
    pages = await asyncio.gather(*(read(cid) for cid in names),
                                 *(read(c["name"], True) for c in graph["channels"] if c.get("message_count")))
    return [message for page in pages for message in page]


async def snapshot(host, conversation, saved_name, member):
    graph, presets = await _resolve(host, conversation, saved_name, member)
    messages, caller = await asyncio.gather(_recent(host, graph), _command_host(host, graph))
    graph["can_parent"] = bool(caller)
    return dict(graph=graph, levels=list(presets), messages=messages)


async def mutate(host, conversation, saved_name, member, session_id, action, args, *, authorize=None):
    handle = host.live.get(conversation)
    if not handle:
        raise ValueError("担当が作業を終えました")
    async with handle[2]:
        graph, presets = await _resolve(host, conversation, saved_name, member)
        prefix = f"sessions/{_part(session_id)}/creatures/"
        if (host.live.get(conversation) is not handle or session_id != graph["graph_id"]
                or handle[1] != prefix + "coder-" + conversation):
            raise ValueError("担当が変わりました")
        # Host.follow also writes progress to ChatMember under this lock. Take
        # the chat row locks second, and only for the actual KT mutation.
        if authorize:
            async with authorize():
                if host.live.get(conversation) is not handle:
                    raise ValueError("担当が変わりました")
                return await _apply(host, conversation, graph, presets, action, args)
        return await _apply(host, conversation, graph, presets, action, args)


async def _check_removal(host, conversation, base, nodes, target, subtree):
    # Removing an active node can erase the last usage/refusal before Team.collect
    # sees it. Inspect its cursor without advancing it. Host.follow owns settlement.
    team = host.live_teams.get(conversation)
    if not team:
        raise ValueError("この担当の記録を確認できません")
    removed = {target}
    if subtree:
        while more := {cid for cid, c in nodes.items() if c.get("parent_creature_id") in removed} - removed:
            removed.update(more)
    for cid in removed:
        node = nodes[cid]
        if node.get("is_processing") or node["turn"].get("state") in ("running", "waiting") or node["is_root"]:
            raise ValueError("作業中の担当を先に止めてください")
        events, _ = await host.history(base + _part(cid), team.after.get(cid))
        if any(e["type"] in ("token_usage", "processing_error", "assistant_message") for e in events):
            raise ValueError("担当の記録を反映しています。少し待ってからやり直してください")


async def _apply(host, conversation, graph, presets, action, args):
    sid, root = _part(graph["graph_id"]), graph["root_id"]
    base = f"sessions/{sid}/creatures/"
    topology = f"sessions/topology/{sid}/"
    wiring = f"sessions/wiring/{sid}/creatures/"
    nodes = {c["creature_id"]: c for c in graph["creatures"]}
    channels = {c["name"] for c in graph["channels"]}

    def field(key, size=256, *, empty=False):
        value = args.get(key, "")
        if not isinstance(value, str) or len(value) > size or not (empty or value.strip()):
            raise ValueError("入力を確認してください")
        return value

    def node(key="creature", *, child=False):
        cid = field(key)
        if cid not in nodes or child and cid == root:
            raise ValueError("この担当は指定できません")
        return cid

    def channel(value):
        if not isinstance(value, str) or value not in channels:
            raise ValueError("チャンネルが見つかりません")
        return value

    def new_name():
        name = field("name", 100).strip()
        if (not re.fullmatch(r"[\w.-]+", name) or name.startswith(("coder-", ".")) or name == "root"
                or name in nodes or any(c["name"] == name for c in nodes.values()) or name in channels):
            raise ValueError("別の名前を指定してください")
        return name

    async def send(url, method="POST", **data):
        await host.api(url, method, **data)
        return {"ok": True}

    if action == "add":
        model = presets.get(field("level"))
        if not model:
            raise ValueError("この作業で選出されたモデルがありません")
        memberships = {}
        for key in ("listen", "send"):
            values = args.get(key + "Channels", [])
            if not isinstance(values, list):
                raise ValueError("接続先が正しくありません")
            memberships[key + "_channels"] = [channel(v) for v in values]
        config = yaml.safe_load((host.folder(conversation) / "config.yaml").read_text("utf8"))
        plugins = config.setdefault("plugins", [])
        if not any(p["name"] == "aoitalk_graph" for p in plugins):
            plugins.append(server.graph_plugin())
        added = await host.api(f"sessions/active/{sid}/creatures", "POST", name=new_name(),
                               config_yaml=yaml.safe_dump(config), llm=model, **memberships)
        return {"creature_id": added["creature_id"]}
    if action == "parent":
        child, parent = node("child", child=True), node("parent")
        caller = await _command_host(host, graph)
        if not caller:
            raise ValueError("このセッションでは親を変更できません")
        result = await host.api(base + caller + "/command", "POST", command="aoitalk-parent",
                                args=json.dumps(dict(graph_id=sid, root=root, child=child, parent=parent)))
        if not result.get("success"):
            raise ValueError("親子関係を変更できませんでした")
        return {"ok": True}
    if action in ("stop", "start", "interrupt", "remove"):
        cid = _part(node(child=True))
        if action == "remove":
            subtree = args.get("subtree") is True
            await _check_removal(host, conversation, base, nodes, node(child=True), subtree)
            suffix = "?subtree=true" if subtree else ""
            return await send(f"sessions/active/{sid}/creatures/{cid}{suffix}", "DELETE")
        return await send(base + cid + "/" + action)
    if action == "channel":
        return await send(topology + "channels", name=new_name(), channel_type="broadcast",
                          description=field("description", 1000, empty=True))
    if action in ("deleteChannel", "updateChannel", "send"):
        path = topology + "channels/" + _part(channel(field("channel")))
        if action == "deleteChannel":
            return await send(path, "DELETE")
        if action == "updateChannel" and isinstance(args.get("closed"), bool):
            return await send(path, "PATCH", closed=args["closed"])
        if action == "send":
            # KT treats @mentions from "human" as calls to account-wide managers.
            return await send(path + "/send", sender="AoiTalk", content=field("content", 8000),
                              message_id=field("message_id"))
    if action in ("wire", "unwire") and args.get("direction") in ("listen", "send"):
        return await send(topology + f"creatures/{_part(node())}/wire", "POST" if action == "wire" else "DELETE",
                          channel=channel(field("channel")), direction=args["direction"])
    if action == "connect" and node("sender") != node("receiver"):
        return await send(topology + "connect", sender=node("sender"), receiver=node("receiver"),
                          channel_type="broadcast")
    if action == "output" and node("to") != node():
        # The official reverse and payload toggles submit an explicit null template.
        prompt = None if args.get("prompt") is None else field("prompt", 4000, empty=True) or None
        return await send(wiring + _part(node()) + "/outputs", to=node("to"), with_content=args.get("with_content") is not False,
                          prompt=prompt, prompt_format="simple", allow_self_trigger=False)
    if action == "deleteOutput":
        cid, edge = node(), field("edge")
        if any(e["from"] == cid and (e.get("edge_id") or e.get("id")) == edge for e in graph["output_edges"]):
            return await send(wiring + _part(cid) + "/outputs/" + _part(edge), "DELETE")
    raise ValueError("このグラフでは使えない操作です")
