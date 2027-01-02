"""What a member is called on every screen: モデル名(プロバイダー名), with (Free) after a route that costs nothing."""
from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
import re
from typing import Any

from src.memory.models import ChatMember

LEAD = "AoiDots"
#: By provider or executor. Several routes of one service share its name.
PROVIDERS = {
    "claude-cli": "Claude Code", "claude-code": "Claude Code", "codex-cli": "Codex", "codex": "Codex",
    "antigravity-cli": "Antigravity", "antigravity": "Antigravity", "gemini-web": "Gemini Web",
    "gemini": "Gemini API", "gemini-free": "Gemini API", "routing-profile": "Gemini API", "pool": "Gemini API",
    "sakana-web": "Sakana Web", "sakana-code": "Sakana Code", "grok-cli": "Grok Build", "grok": "Grok Build",
    "grok-bot": "Grok Bot", "muse-remote": "Muse", "muse": "Muse", "claude-duet": "Claude Duet", "gpt-dots": "GPT dots",
    "cue": "Cue", "pickle": "Pickle", "mistral-vibe-cli": "Mistral Vibe", "mistral-vibe": "Mistral Vibe",
    "mistral": "Mistral API", "opencode-free-cli": "OpenCode", "opencode-free": "OpenCode", "opencode-go": "OpenCode Go",
    "openai": "OpenAI API", "anthropic": "Claude API", "kimi": "Kimi API", "deepseek": "DeepSeek API",
    "deepinfra": "DeepInfra", "hiapi": "HiAPI", "openrouter": "OpenRouter",
    "openai-compatible-local": "ローカル", "local-llm": "ローカル", "local": "ローカル",
    "kilo": "Kilo", "blockrun": "BlockRun", "ovh": "OVH", "groq": "Groq", "zai": "Z.AI", "cloudflare": "Cloudflare",
    "nvidia-nim": "NVIDIA", "vercel-gateway": "Vercel", "vercel-credits": "Vercel", "cohere": "Cohere", "requesty": "Requesty",
}
#: What stands for whatever model the service picks itself.
_UNNAMED = frozenset({"gpt-dots", "grok-bot", "muse-chat", "claude-duet", "cue", "pickle", "openrouter/free"})
#: Used through a subscription, whatever tier the ledger puts it in.
_SUBSCRIBED = frozenset({"gpt-dots", "muse-remote", "muse"})
_FREE = frozenset({"gemini-free", "routing-profile", "pool", "opencode-free-cli", "opencode-free", "cue", "pickle",
                   "sakana-web", "sakana-code"})


def _key(value: Any) -> str:
    return str(value or "").replace("_", "-")


@lru_cache(maxsize=512)
def model(provider: str, ident: str) -> str:
    """The name of a model without its maker, effort or price: Opus 5.6, Gemini 4 Neon."""
    from src.jobs.model_catalog import model_catalog
    from src.llm.free_cloud_providers import PROVIDERS as CLOUDS

    if not ident or ident in _UNNAMED:
        return ""
    if cloud := CLOUDS.get(provider):
        if label := next((item.label for item in cloud.models if item.id == ident), None):
            return label.split("（")[0]
    base = re.sub(r"-(?:free|minimal|low|medium|high|xhigh|max)$", "", ident.rsplit("/", 1)[-1].lower())
    catalog = model_catalog()
    found = catalog.get(ident.rsplit("/", 1)[-1].lower()) or catalog.get(base)
    text = found["label"].split("（")[0] if found else re.sub(r"(?<=\d)-(?=\d\b)", ".", base).replace("-", " ")
    words = [re.sub(r"^(?:[A-Z]?\d+b|Nvfp\d+)$", lambda m: m[0].upper(), word[:1].upper() + word[1:]).replace("Deepseek", "DeepSeek")
             for word in text.split() if word != "it"]
    return " ".join(words).removeprefix("Claude ")


def free(provider: str, billing: str | None = None) -> bool:
    from src.jobs.provider_plans import is_free_plan
    from src.llm.free_cloud_providers import PROVIDER_IDS

    if provider in _SUBSCRIBED or billing == "paid":
        return False
    return (billing == "free"
            or is_free_plan(provider)
            or (billing is None and (provider in _FREE or provider in PROVIDER_IDS)))


def named(provider: str, ident: str | None = None, billing: str | None = None) -> str:
    provider = _key(provider)
    title, service = model(provider, ident or ""), PROVIDERS.get(provider, provider)
    return (f"{title}({service})" if title else service) + ("(Free)" if free(provider, billing) else "")


def shown(row: ChatMember) -> str:
    """The route it really used decides. Before the first one, who was asked for."""
    if row.kind == "aoidots":
        return LEAD
    if row.kind == "window":
        return row.options.get("label") or row.handle
    provider, ident, billing = _key(row.assignee), row.wanted_model, None
    head, _, rest = (ident or "").partition("/")
    if not provider and _key(head) in PROVIDERS:
        provider, ident = _key(head), rest
    route = row.route or {}
    used = _key(route.get("provider") or route.get("executor"))
    # Somebody else may have been asked for since. Then the old route says nothing about who comes next.
    if used and (not provider or PROVIDERS.get(provider, provider) == PROVIDERS.get(used, used)) and (
            not ident or model(used, ident) == model(used, route.get("model") or "")):
        provider, ident, billing = used, route.get("model"), (route.get("options") or {}).get("billing")
    if provider:
        return named(provider, ident, billing)
    return model("", ident) if ident else row.options.get("label") or row.handle


def labels(members: Iterable[ChatMember]) -> dict[Any, str]:
    """By member id. The second one of a name gets a number behind it."""
    seen: dict[str, int] = {}
    result = {}
    for row in sorted(members, key=lambda m: (m.created_at is None, m.created_at, m.id)):
        text = shown(row)
        seen[text] = seen.get(text, 0) + 1
        result[row.id] = f"{text} {seen[text]}" if seen[text] > 1 else text
    return result
