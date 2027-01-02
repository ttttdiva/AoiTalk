"""会話とカードの経路を KT のモデル名にし、同じ会話の各担当を追う。"""
import asyncio
from datetime import datetime, timezone
import re

from .. import aoidots_choice, aoidots_local
from ..aoidots_relay import ON_RUNTIME, route_key, under_policy
from .endpoint import save


def codex_limit(refusal, returns_at):
    from src.jobs.quota_status import parse_quota_reset_at

    said = refusal.get("said") or "Codex usage limit"
    facts = {"provider_quota_blocked": "codex", "diagnostic": said}
    reset = datetime.fromisoformat(returns_at) if returns_at else parse_quota_reset_at(said, datetime.now(timezone.utc))
    if reset:
        facts["quota_reset_at"] = reset.isoformat()
    return {"failure_class": "quota_exhausted", "error": said, "result": facts}


def record_codex_limit(route, error):
    """ジョブを作らない会話もカードと同じ復旧時刻を選出に反映する。"""
    from src.jobs.quota_status import record_route_exhaustion

    refusal = getattr(error, "refusal", None) or {}
    if route.executor != "codex" or refusal.get("kind") != "limit":
        return False
    facts = codex_limit(refusal, getattr(error, "returns_at", None))
    record_route_exhaustion("codex", route.model, billing=route.options.get("billing"),
                            scope=route.options.get("quota_scope"), error=facts["error"], result=facts["result"])
    return True


async def selector(host, route, *, name=None, current=None):
    """Codex は KT が契約に直接接続する。組み込みモデルの設定に、選んだ推論の強さと契約の文脈長を重ねる。"""
    if route.executor == "codex":
        from ..llm_model_catalog import codex_cli_account_models

        model = "codex/" + (name or f"{route.model}-{route.effort or 'default'}")
        if current != model:
            preset = next(p for p in await host.api("settings/models")
                          if p["provider"] == "codex" and p["name"] == route.model)
            window = next((m.get("context_length") for m in codex_cli_account_models() or () if m["id"] == route.model), None)
            await host.api("settings/profiles", "POST", **{**preset, "name": model.partition("/")[2],
                           "reasoning_effort": route.effort or preset["reasoning_effort"],
                           **({"max_context": window, "context_window": window} if window else {})})
        return model
    relay = host.endpoint.register(host.owner, route)
    provider = "aoitalk-responses" if relay.api_mode == "codex_responses" else "aoitalk-chat"
    name = name or re.sub(r"[^a-zA-Z0-9_.-]", "-", f"{route.provider}-{relay.model}-{host.owner.hex[:8]}-{relay.key}")
    model = f"{provider}/{name}"
    if current != model:
        await host.api("settings/profiles", "POST", provider=provider, name=name, model=relay.key,
                       extra_body={"aoitalk_owner": host.owner.hex},
                       reasoning_effort=route.effort or "", takes=["image"] if relay.sees else [],
                       **({"max_context": relay.context_length, "context_window": relay.context_length}
                          if relay.context_length else {}))
    return model


class Team:
    def __init__(self, board, card, member):
        self.board, self.card, self.tag = board, card, member.hex[:12]

    def name(self, level):
        # KT のプリセットは全会話で共有。並行するカードの選出で上書きさせない。
        return f"{level}-{self.tag}"

    async def choose(self, root):
        from ..outbound_privacy_service import current_effective_privacy_mode

        mode = current_effective_privacy_mode(self.board.config)

        async def candidates(level):
            found = await self.board._routes(str(self.card.owner_id), "work", level, part=True,
                folder=self.card.folder, on_runtime=mode != "direct", local=root.executor == aoidots_local.EXECUTOR)
            return [under_policy(r, mode) for r in found.entries if r.executor in ON_RUNTIME]

        levels = aoidots_choice.DIFFICULTIES
        self.routes = dict(zip(levels, await asyncio.gather(*(candidates(level) for level in levels))))

    async def prepare(self, host, link, saved, input_id):
        self.host, self.link, self.saved = host, link, saved
        if saved.get("input") == input_id:
            self.after = saved.get("children", {}).copy()
            return
        presets = saved.setdefault("presets", {})
        for level, routes in self.routes.items():
            old = presets.get(level)
            if old and routes and old["key"] == route_key(routes[0]):
                continue
            model = await selector(host, routes[0], name=self.name(level)) if routes else None
            if old and old["model"] != model:
                await host.api("settings/profiles/" + old["model"], "DELETE")
                del presets[level]
            if model:
                presets[level] = {"key": route_key(routes[0]), "model": model}

    def children(self, prefix, row):
        base, root = prefix.rsplit("/", 1)
        for child in row["creatures"]:
            if child["name"] != root:
                yield base + "/" + child["creature_id"], child

    async def begin(self, prefix, row):
        # 再接続時は全員分を同じ開始位置から再集計する。
        self.after = {c["creature_id"]: (await self.host.history(url, None))[1]
                      for url, c in self.children(prefix, row)}
        self.saved.update(children=self.after.copy(), tried={})

    async def collect(self, prefix, row, on_event):
        usage, switched = [], False
        for url, child in self.children(prefix, row):
            key = child["creature_id"]
            events, self.after[key] = await self.host.history(url, self.after.get(key))
            usage.extend(e for e in events if e["type"] == "token_usage")
            for e in events:
                if cleanup := getattr(self, "tool_cleanup", None):
                    await cleanup.event(key, e)
                refused = e.get("refusal") or {}
                if refused.get("provider") == "codex" and refused.get("kind") == "limit":
                    from src.jobs.quota_status import record_exhausted_until

                    facts = codex_limit(refused, e.get("returns_at"))["result"]
                    if reset := facts.get("quota_reset_at"):
                        record_exhausted_until("codex", datetime.fromisoformat(reset))
                if on_event and e["type"] in ("assistant_message", "processing_error"):
                    model = refused.get("model") or child["model"]
                    relay = self.host.endpoint.lookup(f"{self.host.owner.hex}-{model}")
                    model = relay.model if relay else model
                    await on_event("tool.complete", {"name": f"担当 {child['name']}：{model}",
                        "result": e.get("error") or e.get("message", {}).get("content"), "is_error": bool(e.get("error")),
                        "at": e.get("ts")})
            turn = child.get("turn") or {}
            if turn.get("state") == "failed" and turn.get("cut_off"):
                switched |= await self.advance(url, child)
        return usage, switched

    async def advance(self, url, child):
        key, model = child["creature_id"], child["llm_name"]
        levels = self.saved.setdefault("levels", {})
        level = levels.setdefault(key, next((k for k in self.routes if self.name(k) in model), "standard"))
        tried = self.saved.setdefault("tried", {}).setdefault(key, [])
        if child["model"] not in tried:
            tried.append(child["model"])
            save(self.link, self.saved)
        for route in self.routes[level]:
            if (route.model if route.executor == "codex" else route_key(route)) in tried:
                continue
            async with self.host.lock:
                target = await selector(self.host, route)
            await self.host.api(url + "/model", "POST", model=target)
            return (await self.host.api(url + "/go-on", "POST"))["going"]
        return False
