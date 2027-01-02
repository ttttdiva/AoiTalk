r"""Make ローカルLLMベンチマーク a model_benchmark Supertag app page.

The page body used to start with 15 text bullets whose titles embedded the
measured numbers (``Basalt NVFP4（手動実測）— 465.64 tok/s / ...``). The
numbers are canonical in the typed model_benchmark fields, so:

- record titles drop the ``— <numbers>`` suffix (plain model/run names),
- the page gets ``display_props.supertag_app = "model_benchmark"`` so Web
  and mobile render the record table + generation-speed chart at the top
  of the page body (SupertagAppPanel) instead of the bullet list.

Field values are not touched. Idempotent. Default mode is read-only
dry-run. Apply with:

    venv\Scripts\python.exe scripts\migrations\embed_model_benchmark_app.py --apply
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
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
)

PAGE_ID = "eec02a89-3980-445e-ab78-c77032d1f7e7"
_TITLE_SUFFIX = re.compile(r"\s*[—–-]\s*約?\d.*$")


def plain_title(title: str) -> str:
    """Drop the embedded-numbers suffix from a benchmark record title."""
    plain = _TITLE_SUFFIX.sub("", title or "").strip()
    return plain or (title or "").strip()


async def migrate(*, apply: bool) -> dict[str, Any]:
    manager = DatabaseManager(existing_only=True)
    report: dict[str, Any] = {"apply": apply, "renamed": [], "records": 0}
    async with manager.SessionLocal() as session:
        page = await session.get(KnowledgeNode, PAGE_ID)
        if page is None:
            raise RuntimeError(f"benchmark page not found: {PAGE_ID}")
        report["page"] = {"id": str(page.id), "title": page.title}

        tag = (
            await session.scalars(
                select(KnowledgeSupertag).where(
                    KnowledgeSupertag.system_key == "model_benchmark",
                    KnowledgeSupertag.docs_library_id == page.docs_library_id,
                )
            )
        ).first()
        if tag is None:
            raise RuntimeError("model_benchmark supertag not found in page library")

        # Records are the tagged descendants (page > 計測レコード > records).
        descendants: list[KnowledgeNode] = []
        frontier = [page.id]
        for _ in range(3):
            children = list(
                (
                    await session.scalars(
                        select(KnowledgeNode).where(
                            KnowledgeNode.parent_id.in_(frontier),
                            KnowledgeNode.archived_at.is_(None),
                        )
                    )
                ).all()
            )
            if not children:
                break
            descendants.extend(children)
            frontier = [child.id for child in children]
        tagged_ids = set(
            (
                await session.scalars(
                    select(KnowledgeNodeSupertag.node_id).where(
                        KnowledgeNodeSupertag.supertag_id == tag.id,
                        KnowledgeNodeSupertag.node_id.in_([n.id for n in descendants]),
                    )
                )
            ).all()
        )
        records = [node for node in descendants if node.id in tagged_ids]
        report["records"] = len(records)

        for record in records:
            values = list(
                (
                    await session.scalars(
                        select(KnowledgeFieldValue).where(
                            KnowledgeFieldValue.node_id == record.id
                        )
                    )
                ).all()
            )
            new_title = plain_title(record.title)
            entry = {
                "node_id": str(record.id),
                "old_title": record.title,
                "new_title": new_title,
                "field_values": len(values),
            }
            report["renamed"].append(entry)
            if apply and new_title != record.title:
                if record.body_text == record.title:
                    record.body_text = new_title
                record.title = new_title

        props = dict(page.display_props or {})
        report["display_props_before"] = props
        if props.get("supertag_app") != "model_benchmark":
            props["supertag_app"] = "model_benchmark"
            if apply:
                page.display_props = props
        report["display_props_after"] = props

        if apply:
            await session.commit()
        else:
            await session.rollback()
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(migrate(apply=args.apply)), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
