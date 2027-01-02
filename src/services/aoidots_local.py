"""Cards that a model of this PC does.

The owner chooses ローカル for a card, or its conversation or Project keeps everything on this PC. Where no local model
can work now, the card waits and says why. A card without the choice never gets a local model.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, nullcontext
import json
import logging
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger(__name__)

EXECUTOR, PROVIDER = "local_llm", "openai_compatible_local"
#: options of a card: a local model does it.
MARK = "local"
OFF = "ローカルLLMが無効のため、始められません。設定の「プロバイダー」で「ローカル」を有効にすると始まります。"
WAITS = "GPUの空きを待っています。"
#: It may stand on the board while the local models are switched off: a date put it there, and nobody would see a refusal.
WHEN_ON = "waits_for_switch"
#: How long one request waits for the GPU inside its turn. After that the card goes back in line.
_WAIT, _LOOK = 120, 5
#: Beside the weights: the conversation and the compute buffers, as measured. Basalt starts only with room for its whole
#: context and a reserve. A model that is larger than the card keeps the rest in RAM, so an empty card is enough for it.
_BESIDE_MB, _BASALT_BESIDE_MB, _EMPTY_MB = 2_000, 5_800, 26_000


def marked(card: Any) -> bool:
    return bool((card.options or {}).get(MARK))


def enabled(config: Any) -> bool:
    """The one switch: the provider ローカル in the settings."""
    from src.jobs.model_ledger import local_harness_visible

    return local_harness_visible(config)


def usable(config: Any, model: Any) -> bool:
    from src.jobs.model_ledger import local_model_enabled

    return local_model_enabled(config, PROVIDER, str(model))


def window(config: Any, model: str) -> int:
    """The context the model is started with."""
    from src.llm.basalt_profile import basalt_pack, basalt_pack_key

    if key := basalt_pack_key(model):
        return int(basalt_pack(key)["context_length"])
    from src.service_manager import _llama_cpp_settings

    return int(_llama_cpp_settings(config, model=model).get("context_size") or 0)


def _size_mb(model: str) -> int:
    from src.llm.basalt_profile import basalt_pack, basalt_pack_key

    if key := basalt_pack_key(model):
        return int(basalt_pack(key)["bytes"] / 1024 ** 2)
    from src.llm.openai_compatible_local_profiles import llama_cpp_model_profile

    return int((llama_cpp_model_profile(model) or {}).get("gguf_size_bytes") or 0) // 1024 ** 2


async def room(model: str) -> bool:
    """The same before a card starts. Until then it waits in line, where the owner sees what it waits for."""
    from .shared_resources import ticket_link

    return ticket_link._generation_runtime is None or await _room(ticket_link._generation_runtime, model)


#: How long ComfyUI must have had nothing to do before its models make way.
_IDLE = 300
#: Since when nothing has been seen there, and the last work after which its models were unloaded.
_COMFY: dict[str, Any] = {}


def _ended(history: Any) -> float:
    """When ComfyUI's newest work ended, as it says itself."""
    times = [detail["timestamp"] / 1000 for entry in history.values() for _name, detail in (entry.get("status") or {}).get("messages") or ()
             if isinstance(detail, dict) and detail.get("timestamp")]
    return max(times, default=0.0)


async def make_room(config: Any) -> str | None:
    """Unload the models that ComfyUI on this PC keeps after its work, for a card that waits for the GPU.

    Only while it has nothing running or in line, and has had nothing to do for some minutes. It is not stopped, its
    history stays, and it loads the models again for its next work. What was done, for the card's log.
    """
    import time

    import httpx

    from .shared_resources.comfyui import local_target

    settings = config.get("comfyui", {}) if hasattr(config, "get") else {}
    url = str((settings or {}).get("url") or "").rstrip("/")
    if not url or (settings or {}).get("enabled") is False or not local_target(url):
        return None
    try:
        async with httpx.AsyncClient(base_url=url, timeout=10, trust_env=False) as client:
            async def read(path: str) -> Any:
                return (await client.get(path)).raise_for_status().json()

            queue = await read("/queue")
            if queue["queue_running"] or queue["queue_pending"]:
                _COMFY.pop("idle", None)
                return None
            seen = _COMFY.setdefault("idle", time.time())
            last = _ended(await read("/history?max_items=1")) or seen
            if time.time() - last < _IDLE or _COMFY.get("unloaded") == last:
                return None
            before = (await read("/system_stats"))["devices"][0]["vram_free"]
            (await client.post("/free", json={"unload_models": True, "free_memory": True})).raise_for_status()
            _COMFY["unloaded"] = last
            for _ in range(10):
                await asyncio.sleep(1)
                if (after := (await read("/system_stats"))["devices"][0]["vram_free"]) - before > 512 * 1024 ** 2:
                    return f"使っていないComfyUIのモデルを下ろしました（空きVRAM {before / 1024 ** 3:.0f}GB → {after / 1024 ** 3:.0f}GB）"
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        logger.info("ComfyUI could not be asked for its GPU memory", exc_info=True)
    return None


def _needs_mb(model: str) -> int:
    from src.llm.basalt_profile import basalt_pack_key

    return min(_size_mb(model) + (_BASALT_BESIDE_MB if basalt_pack_key(model) else _BESIDE_MB), _EMPTY_MB)


def _up(model: str) -> bool:
    """Whether the broker has the model running. What it holds itself is not a lack of room for it."""
    from src.service_manager._shared_local_runtime import client

    try:
        return any(row.get("running") and row.get("profile_id") == model for row in client().status()["runtimes"])
    except Exception:  # No broker: nothing runs.
        return False


async def _room(runtime: Any, model: str) -> bool:
    """Whether the model is loaded, or fits beside what other programs hold. Our own idle models make way by themselves."""
    from sqlalchemy import select

    from src.memory.models.shared_resources import Resource

    if await asyncio.to_thread(_up, model):
        return True
    async with runtime._session() as db:
        found = [row.snapshot or {} for row in await db.scalars(select(Resource).where(Resource.kind == "gpu"))]
    if not found or any(row.get("resident_models") or "free_vram_mb" not in row for row in found):
        return True
    return max(row["free_vram_mb"] or 0 for row in found) >= _needs_mb(model)


@asynccontextmanager
async def _loaded(config: Any, model: str, owner: str) -> AsyncIterator[tuple[str, str]]:
    """The model's endpoint and name there, held for one answer. Whoever uses the GPU now is waited for, never stopped."""
    from src.service_manager import ensure_openai_compatible_local_server

    from .aoidots_relay import RelayRefusal
    from .shared_resources import ticket_link

    loop, link, runtime = asyncio.get_running_loop(), None, ticket_link._generation_runtime
    end = loop.time() + _WAIT
    if runtime is not None:
        while not await _room(runtime, model):
            if loop.time() > end:
                raise RelayRefusal(402, "route_unavailable", WAITS)
            await asyncio.sleep(_LOOK)
        try:
            async with asyncio.timeout_at(end):
                link = await ticket_link._open_generation_section(runtime, model, "user:" + owner, {"user_id": owner})
        except TimeoutError as exc:
            raise RelayRefusal(402, "route_unavailable", WAITS) from exc
    tickets: list[Any] = []

    def start() -> None:
        with ticket_link.carry(link) if link is not None else nullcontext():
            ensure_openai_compatible_local_server(config, model=model, acquire_generation_lease=True,
                                                  raise_on_launch_error=True, lease_tickets=tickets)

    async def give_back() -> None:
        # A start that nobody waits for any more still ends first: its ticket would hold the GPU for good.
        await asyncio.gather(work, return_exceptions=True)
        for ticket in tickets:
            await asyncio.to_thread(ticket.release)
        if link is not None and getattr(link, "_owned_scope", None) is not None:
            await link.finish()

    work = asyncio.create_task(asyncio.to_thread(start))
    try:
        try:
            await asyncio.shield(work)
        except Exception as exc:
            logger.warning("The local model %s did not start", model, exc_info=True)
            raise RelayRefusal(503, "local_model_unavailable", f"ローカルのモデルを起動できませんでした: {exc}"[:500]) from exc
        yield tickets[0].endpoint, tickets[0].alias
    finally:
        ending = asyncio.create_task(give_back())
        _ENDING.add(ending)
        ending.add_done_callback(_ENDING.discard)
        await asyncio.shield(ending)


_ENDING: set[asyncio.Task] = set()


async def send(relay: Any, payload: Mapping[str, Any], emit: Callable[[bytes], Awaitable[None]], progress: dict[str, Any]) -> Any:
    """One request of the runtime to the local model. It is loaded for it, and leaves the GPU after some idle minutes."""
    from src.jobs import local_runtime_release

    from .aoidots_relay import RelayRefusal

    config, model = relay.config, relay.model
    if not usable(config, model):
        raise RelayRefusal(402, "route_blocked", OFF)
    tracked = await local_runtime_release.note_attempt_started(config, PROVIDER, model)
    try:
        async with _loaded(config, model, relay.owner) as (endpoint, name):
            return await _answer(endpoint, {**payload, "model": name}, model, emit, progress)
    finally:
        if tracked:
            await local_runtime_release.note_attempt_finished(config, PROVIDER, model)


async def _answer(endpoint: str, body: dict[str, Any], model: str, emit: Callable[[bytes], Awaitable[None]],
                  progress: dict[str, Any]) -> Any:
    import httpx

    from .aoidots_relay import RelayRefusal, _sse

    streaming, usage = body.get("stream") is True, None
    if streaming:
        body["stream_options"] = {"include_usage": True}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=900), trust_env=False) as client, client.stream(
                "POST", endpoint.rstrip("/") + "/chat/completions", json=body) as answer:
            if answer.status_code != 200:
                said = (await answer.aread()).decode("utf8", "replace")
                try:
                    detail = json.loads(said)
                except ValueError:
                    detail = None
                raise RelayRefusal(answer.status_code, "provider_error", said[:2000], body=detail)
            if not streaming:
                value = json.loads(await answer.aread())
                progress["final"] = json.dumps({**value, "model": model}, ensure_ascii=False).encode()
                return SimpleNamespace(usage=value.get("usage"), model=model)
            ended = False
            async for line in answer.aiter_lines():
                if not line.startswith("data:"):
                    continue
                if (data := line[5:].strip()) == "[DONE]":
                    ended = True
                    break
                chunk = json.loads(data)
                usage = chunk.get("usage") or usage
                await emit(_sse({**chunk, "model": model} if "choices" in chunk else chunk))
            if not ended:
                raise httpx.ReadError("the answer broke off")
    except httpx.HTTPError as exc:
        # Nothing here has an allowance, so the runtime may send the same request again.
        raise RelayRefusal(503, "local_model_unavailable", f"ローカルのモデルとの接続が切れました: {type(exc).__name__}") from exc
    progress["final"] = b"data: [DONE]\n\n"
    return SimpleNamespace(usage=usage, model=model)
