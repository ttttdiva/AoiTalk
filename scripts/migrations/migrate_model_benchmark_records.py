r"""Attach the model_benchmark Supertag to existing benchmark records.

Records under AI > LLM > ローカルLLMベンチマーク > 計測レコード carry the
実験 Supertag with モデル / 結果 text fields in a fixed format
(``生成速度=465.64 tok/s; 応答完了=0.646秒; TTFT=0.097秒; VRAM=22.6 GiB``).
This parses that format into the typed model_benchmark fields
(モデル名 / 生成速度 / 応答完了時間 / VRAM使用量 / TTFT / 計測日時) so the
dashboard can chart 生成速度 by モデル名. The 実験 tag and its text fields
are left untouched. VRAM ranges (``24.2〜24.9``) become their midpoint.
計測日時 has no source value, so the record's creation date is used.

Default mode is read-only dry-run. Apply with:

    venv\Scripts\python.exe scripts\migrations\migrate_model_benchmark_records.py --apply

Idempotent: re-running rewrites the same typed values.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from src.memory.database import DatabaseManager  # noqa: E402
from src.memory.models import (  # noqa: E402
    DocsLibrary,
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
)
from src.services.docs_graph_service import DocsGraphService  # noqa: E402
from src.services.docs_workspace import seed_default_docs_supertags  # noqa: E402

_NUM = r"(\d+(?:\.\d+)?)"
_PATTERNS = {
    "model_benchmark_tokens_per_second": re.compile(rf"生成速度=約?{_NUM}"),
    "model_benchmark_completion_seconds": re.compile(rf"応答完了={_NUM}"),
    "model_benchmark_ttft_seconds": re.compile(rf"TTFT={_NUM}"),
}
_VRAM_RE = re.compile(rf"VRAM=約?{_NUM}(?:〜{_NUM})?")


def parse_result_text(text: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for key, pattern in _PATTERNS.items():
        match = pattern.search(text or "")
        if match:
            values[key] = float(match.group(1))
    vram = _VRAM_RE.search(text or "")
    if vram:
        low = float(vram.group(1))
        high = float(vram.group(2)) if vram.group(2) else low
        values["model_benchmark_vram_gb"] = round((low + high) / 2, 3)
    return values


async def migrate(*, apply: bool) -> dict[str, Any]:
    manager = DatabaseManager(existing_only=True)
    report: dict[str, Any] = {"apply": apply, "records": []}
    async with manager.SessionLocal() as session:
        roots = list(
            (
                await session.scalars(
                    select(KnowledgeNode).where(
                        KnowledgeNode.title == "計測レコード",
                        KnowledgeNode.archived_at.is_(None),
                    )
                )
            ).all()
        )
        targets = []
        for root in roots:
            chain, cur = [], root
            for _ in range(8):
                if cur.parent_id is None:
                    break
                cur = await session.get(KnowledgeNode, cur.parent_id)
                if cur is None:
                    break
                chain.append(cur.title)
            if "ローカルLLMベンチマーク" in chain:
                targets.append(root)
        if len(targets) != 1:
            raise RuntimeError(f"計測レコード root not unique: {len(targets)}")
        root = targets[0]
        library = await session.get(DocsLibrary, root.docs_library_id)
        owner_id = library.owner_user_id if library else None

        # Ensure the minimized model_benchmark seed (prunes retired fields).
        await seed_default_docs_supertags(session, library)
        graph = DocsGraphService(session)
        tag = await graph.resolve_supertag(
            docs_library_id=root.docs_library_id, tag="model_benchmark", create=False
        )
        fields = list(
            (
                await session.scalars(
                    select(KnowledgeField)
                    .where(KnowledgeField.supertag_id == tag.id)
                    .order_by(KnowledgeField.sort_order)
                )
            ).all()
        )
        report["tag_id"] = str(tag.id)
        report["fields"] = [f.system_key for f in fields]
        report["pinned_field_ids"] = [str(p) for p in (tag.pinned_field_ids or [])]

        children = list(
            (
                await session.scalars(
                    select(KnowledgeNode)
                    .where(
                        KnowledgeNode.parent_id == root.id,
                        KnowledgeNode.archived_at.is_(None),
                    )
                    .order_by(KnowledgeNode.sort_order, KnowledgeNode.created_at)
                )
            ).all()
        )
        for child in children:
            rows = list(
                (
                    await session.scalars(
                        select(KnowledgeFieldValue).where(
                            KnowledgeFieldValue.node_id == child.id
                        )
                    )
                ).all()
            )
            text_by_name: dict[str, str] = {}
            for row in rows:
                field = await session.get(KnowledgeField, row.field_id)
                if field is not None and row.value_text:
                    text_by_name[field.name] = row.value_text
            values: dict[str, Any] = {}
            if text_by_name.get("モデル"):
                values["model_benchmark_model_name"] = text_by_name["モデル"]
            values.update(parse_result_text(text_by_name.get("結果", "")))
            if child.created_at is not None:
                values["model_benchmark_measured_at"] = child.created_at.date().isoformat()
            report["records"].append(
                {"node_id": str(child.id), "title": child.title, "values": values}
            )
            if apply:
                await graph.add_tag(node=child, tag=tag, user_id=owner_id)
                await graph.set_fields(node=child, values=values, user_id=owner_id)
        if apply:
            await session.commit()
        else:
            await session.rollback()
    report["count"] = len(report["records"])
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(migrate(apply=args.apply)), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
