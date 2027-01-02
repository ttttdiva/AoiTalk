"""What the host adds to a Vellium turn just before the reply (Vellium 49be0c0
characterEngine/{embeddings,retrieval,pipeline}.ts): the meaning similarity of the
speaker's memories and, in advanced mode, the provisional reaction to the new message.

Both are optional. When the shared EmbeddingGemma 2 is off, busy or slow the words,
people and importance still rank the memories, and a failed estimate keeps the stored mood.
Vectors stay in this process only; the memories themselves are the encrypted records.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import replace
import hashlib
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: embeddings.ts: text sent per memory and new vectors made inside one reply.
_TEXT_CHARS, _NEW_PER_REPLY = 2000, 24
#: A reply waits this long for vectors. The work goes on and serves the next reply.
_REPLY_WAIT = 4.0
_CACHE_ROWS = 20_000
_DUPLICATE = 0.96

_vectors: OrderedDict[str, Any] = OrderedDict()
_tasks: set[asyncio.Task] = set()


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _keep(work) -> asyncio.Task:
    task = asyncio.create_task(work, name="vellium-recall")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def _shared_embedding():
    from ...rag.config import get_rag_config
    from ...rag.embedding import get_embedding

    return get_embedding(get_rag_config().embedding)


async def _enabled() -> bool:
    from ..embedding_feature import runtime_embedding_enabled_async

    return await runtime_embedding_enabled_async()


async def _embed(texts: list[str], limit: int | None = None) -> None:
    """Make the vectors that are not in memory yet."""
    import numpy as np

    missing = [text for text in dict.fromkeys(texts) if text.strip() and _hash(text) not in _vectors][:limit]
    if not missing:
        return
    made = await _shared_embedding().embed([text[:_TEXT_CHARS] for text in missing])
    if len(made) != len(missing):
        return
    for text, vector in zip(missing, made, strict=True):
        _vectors[_hash(text)] = np.asarray(vector, dtype=np.float32)
    while len(_vectors) > _CACHE_ROWS:
        _vectors.popitem(last=False)


def _vector(text: str):
    key = _hash(text)
    if key in _vectors:
        _vectors.move_to_end(key)
        return _vectors[key]
    return None


async def similarity(query: str, memories: list[dict]) -> dict[str, float]:
    """retrieveMemories: memory ID -> cosine with the query, for the memories that have a vector."""
    import numpy as np

    rows = [(row["id"], row["content"]) for row in memories if row.get("status") in ("active", "contested")]
    if not rows or not query.strip() or not await _enabled():
        return {}
    asked = await _shared_embedding().embed_query(query[:_TEXT_CHARS])
    if not asked:
        return {}
    texts = [text for _, text in rows]
    await _embed(texts, _NEW_PER_REPLY)
    if any(_hash(text) not in _vectors for text in texts):
        _keep(_quietly(_embed(texts)))
    asked = np.asarray(asked, dtype=np.float32)
    return {key: float(np.dot(asked, vector)) for key, text in rows if (vector := _vector(text)) is not None}


async def _quietly(work) -> None:
    try:
        await work
    except Exception as error:
        logger.info("記憶のベクトルを作れませんでした (%s)", type(error).__name__)


async def _within(seconds: float, work, empty):
    """The result if it is ready in time. A late one still finishes for the next reply."""
    task = _keep(work)
    try:
        return await asyncio.wait_for(asyncio.shield(task), seconds)
    except TimeoutError:
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        logger.info("記憶の意味検索が間に合わないため、言葉の一致で選びます")
    except Exception as error:
        logger.info("記憶の意味検索を使えません (%s)", type(error).__name__)
    return empty


async def similar_pairs(view, engine: dict) -> list[list[str]]:
    """consolidation.ts deduplicateMemories: pairs of memories whose vectors say the same thing.

    Stored with the accepted batch, so every later replay folds the same memories.
    Only asked for when the speaker's memory is nearly full, as upstream upkeep runs then.
    """
    import numpy as np

    memories = [row for row in view["data"]["memories"] if row.get("status") in ("active", "contested")]
    if not engine["consolidationEnabled"] or len(memories) <= engine["memoryCapacity"] * 0.85:
        return []
    try:
        if not await _enabled():
            return []
        texts = [row["content"] for row in memories]
        await _embed(texts)
        known = [(row["contentHash"], vector) for row in memories
                 if row.get("contentHash") and (vector := _vector(row["content"])) is not None]
        if len(known) < 2:
            return []
        table = np.stack([vector for _, vector in known])
        close = np.argwhere(np.triu(table @ table.T, 1) >= _DUPLICATE)
        return sorted({(known[i][0], known[j][0]) for i, j in close if known[i][0] != known[j][0]})
    except Exception as error:
        logger.info("記憶の重複を意味で比べられません (%s)", type(error).__name__)
        return []


async def _reaction(plan: dict, config: Any, owner: str, model: str, seconds: float) -> dict | None:
    from .analysis import analysis_route, infer_records
    from .observations import REACTION, layout, maintenance

    try:
        route = analysis_route(config, model)
        async with asyncio.timeout(seconds):
            return await infer_records(
                config, route, plan["user"], owner=owner, max_tokens=plan["maxTokens"],
                read=lambda text: maintenance(text, REACTION),
                system=plan["system"] + layout(REACTION) + "\nExample: reaction: happiness=0.3 | 0.5",
            )
    except Exception as error:
        logger.info("返事の前の気持ちを見積もれないため、保存済みの気持ちを使います (%s)", type(error).__name__)
        return None


def _config(client: Any) -> Any:
    if (config := getattr(client, "config", None)) is not None:
        return config
    from ..aoidots_kanban import find_kanban

    board = find_kanban()
    return board.config if board is not None else None


async def enrich(turn, *, client: Any = None, reaction: bool = True):
    """The same turn with the recalled memories and the mood this reply should see."""
    view = turn.view
    if view is None:
        return turn
    first = turn.outcome
    added: dict[str, Any] = {}
    if first["engine"]["weights"]["semantic"] > 0 and first["retrieval"] is not None:
        found = _within(_REPLY_WAIT, similarity(view.request["transcript"]["query"], first["data"]["memories"]), {})
    else:
        found = asyncio.sleep(0, {})
    plan = first.get("reaction") if reaction else None
    config = _config(client) if plan else None
    if plan and config is not None:
        estimate = _reaction(plan, config, turn.person.owner_id, turn.analysis_model,
                             first["engine"]["preAnalysisTimeoutMs"] / 1000)
    else:
        estimate = asyncio.sleep(0, None)
    semantic, felt = await asyncio.gather(found, estimate)
    if semantic:
        added["semantic"] = semantic
    if felt:
        added["reaction"] = felt
    if not added:
        return turn
    result = replace(view, request={**view.request, **added}).run()
    return replace(turn, notes=result["context"]["text"], retrieval=result.get("retrieval"))
