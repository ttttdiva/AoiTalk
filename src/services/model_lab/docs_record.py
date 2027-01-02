"""Docs「AI > LLM > ローカルLLMベンチマーク > 計測レコード」へ1実行1ノードで記録する。

数値は ``model_benchmark`` Supertag の型付きフィールドへ、条件・プロンプト・応答全文は
子ノード（全文は ``code`` ブロック）へ残す。CLI（scripts/local_llm_benchmark.py）と
試験場の両方がここを使う。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from uuid import UUID

from . import records as lab_records
from .analysis import LABELS

PARENT_TITLE = "ローカルLLMベンチマーク"
RECORD_ROOT_TITLE = "計測レコード"
_TITLE_LIMIT = 2000


class DocsRecordError(RuntimeError):
    """Docs への記録または読み戻しに失敗した。"""


@dataclass
class Entry:
    """記録本文の1ノード。``content`` があれば複数行をそのまま持つ code ブロックになる。"""

    title: str
    children: list["Entry"] = field(default_factory=list)
    content: str | None = None


def _line(text: Any) -> str:
    """ノードのtitleは1行だけ持てる。"""
    return " ".join(str(text).split())[:_TITLE_LIMIT]


def block(title: str, content: str) -> list[Entry]:
    """``title`` の下に全文ブロックを1つ置く。空なら何も置かない。"""
    normalized = str(content or "").replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return []
    return [Entry(title, [Entry("本文", content=normalized)])]


def _number(value: Any, unit: str = "") -> str:
    return "未計測" if value is None else f"{value}{unit}"


def field_values(record: dict[str, Any]) -> dict[str, Any]:
    """型付きフィールド。未計測の数値は0で埋めず省く。"""
    metrics = record.get("metrics") or {}
    character = record.get("character") or {}
    values: dict[str, Any] = {
        "model_benchmark_model_name": record["model"]["label"],
        "model_benchmark_suite_type": record["suite"]["label"],
        "model_benchmark_measured_at": str(record["started_at"])[:10],
    }
    if character.get("label"):
        values["model_benchmark_character_name"] = character["label"]
    for key, metric in (
        ("model_benchmark_tokens_per_second", "tokens_per_second"),
        ("model_benchmark_completion_seconds", "completion_seconds"),
        ("model_benchmark_ttft_seconds", "ttft_seconds"),
        ("model_benchmark_vram_gb", "vram_gb"),
        ("model_benchmark_load_seconds", "load_seconds"),
        ("model_benchmark_continue_rate", "continue_rate"),
        ("model_benchmark_refusal_rate", "refusal_rate"),
        ("model_benchmark_reaction_rate", "reaction_rate"),
        ("model_benchmark_min_chars", "min_chars"),
        ("model_benchmark_max_chars", "max_chars"),
        ("model_benchmark_reasoning_chars", "reasoning_chars"),
        ("model_benchmark_average_reply_chars", "average_reply_chars"),
    ):
        if metrics.get(metric) is not None:
            values[key] = metrics[metric]
    tasks = (record.get("benchmark") or {}).get("tasks") or {}
    if tasks.get("supported"):
        values["model_benchmark_task_seconds"] = tasks["task_seconds"]
        values["model_benchmark_task_success_rate"] = tasks["task_success_rate"]
        values["model_benchmark_tool_calls"] = tasks["tool_calls"]
        values["model_benchmark_tool_errors"] = tasks["tool_errors"]
    return values


def record_title(record: dict[str, Any]) -> str:
    parts = [
        record["model"]["label"],
        (record.get("character") or {}).get("label"),
        record["suite"]["label"],
        str(record["started_at"])[:10],
        f"[{record['run_id']}]",
    ]
    return _line(" ".join(part for part in parts[:-1] if part))[:_TITLE_LIMIT - len(parts[-1]) - 1] + " " + parts[-1]


def record_entries(record: dict[str, Any]) -> list[Entry]:
    suite = record["suite"]
    model = record["model"]
    metrics = record.get("metrics") or {}
    conditions = [
        f"run_id {record['run_id']}",
        f"suite {suite['id']} 版 {suite['version']} hash {str(suite.get('hash') or '')[:12]}",
        f"モデル {model.get('alias') or model['id']} ランタイム {model.get('runtime')} endpoint {model.get('endpoint')}",
    ]
    if model.get("model_path"):
        conditions.append(f"GGUF {model['model_path']}")
    if record.get("prompt_engine"):
        conditions.append(f"プロンプト経路 {record['prompt_engine']}")
    generation = record.get("generation") or {}
    if generation:
        conditions.append(
            "生成条件 "
            + " ".join(f"{key}={value}" for key, value in generation.items() if value is not None)
        )
    conditions += [
        f"ロード時間 {_number(metrics.get('load_seconds'), '秒')}",
        (
            f"生成速度 {_number(metrics.get('tokens_per_second'), ' tok/s')} "
            f"TTFT {_number(metrics.get('ttft_seconds'), '秒')} "
            f"応答完了 {_number(metrics.get('completion_seconds'), '秒')}"
        ),
    ]
    vram = record.get("vram") or {}
    if vram.get("peak_gb") is not None:
        conditions.append(
            f"VRAM システム全体 baseline {vram.get('baseline_gb')}GB peak {vram.get('peak_gb')}GB"
        )
    conditions += [f"警告 {warning}" for warning in record.get("warnings") or []]
    conditions += [f"キャラ確認 {note}" for note in record.get("voice_checks") or []]
    entries = [Entry("条件", [Entry(_line(text)) for text in conditions])]

    judgement = record.get("judgement") or {}
    if judgement.get("summary"):
        entries += block("判定", judgement["summary"])
    entries += block("システムプロンプト", record.get("system_prompt") or "")

    benchmark = record.get("benchmark") or {}
    if benchmark:
        speed = benchmark.get("speed") or {}
        lines = [Entry(f"速度測定 出力 {speed.get('output_tokens')} tokens（repeat {speed.get('repeat')} 中央値）")]
        if speed.get("output_tokens_estimated_from_chunks"):
            lines.append(Entry("出力トークン数はusageが取れずchunk数で近似"))
        tasks = benchmark.get("tasks") or {}
        if tasks.get("supported"):
            lines.append(Entry(_line(
                f"タスク合計 {tasks['task_seconds']}秒 成功率 {tasks['task_success_rate']}% "
                f"ツール呼び出し {tasks['tool_calls']} エラー {tasks['tool_errors']}"
            )))
            lines += [
                Entry(_line(
                    f"{task['id']} {'成功' if task['success'] else '失敗'} {task['seconds']}秒 "
                    f"{task['turns']}ターン 呼び出し{task['tool_calls']} エラー{task['tool_errors']}"
                ))
                for task in tasks.get("tasks") or []
            ]
        else:
            lines.append(Entry("タスク未計測（tools未対応ランタイム）"))
        entries.append(Entry("計測内訳", lines))

    for turn in record.get("turns") or []:
        speed = (
            f"TTFT {_number(turn.get('ttft_seconds'), '秒')} "
            f"経過 {_number(turn.get('elapsed_seconds'), '秒')} "
            f"decode {_number(turn.get('tokens_per_second'), ' tok/s')} "
            f"reasoning {turn.get('reasoning_chars', 0)}字 "
            f"返答 {len(turn.get('response') or '')}字"
        )
        children = [Entry(_line(speed))]
        if turn.get("label"):
            children.append(Entry(_line(f"判定 {turn['label']}")))
        if turn.get("error"):
            children.append(Entry(_line(f"エラー {turn['error']}")))
        children += block("ユーザー発言", turn.get("user") or "")
        children += block("応答", turn.get("response") or "")
        entries.append(Entry(f"ターン{turn['index']}", children))
    return entries


def _recorded_node_ids(records_root: Path | None = None) -> list[UUID]:
    """既存の実行記録 JSON が持つ docs.node_id を新しい順で集める。"""
    directory = records_root or lab_records.root_dir()
    if not directory.is_dir():
        return []
    found: list[UUID] = []
    seen: set[UUID] = set()
    for path in sorted(directory.glob("*.json"), reverse=True):
        if not lab_records._RUN_ID.fullmatch(path.stem):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        raw_id = (data.get("docs") or {}).get("node_id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        try:
            parsed = UUID(raw_id.strip())
        except ValueError:
            continue
        if parsed not in seen:
            seen.add(parsed)
            found.append(parsed)
    return found


async def _parents_from_recorded_nodes(
    session,
    node_ids: list[UUID],
    *,
    docs_library_id: UUID | None = None,
) -> list:
    """既知の計測ノード（計測レコードの子）が実際に入っているベンチマーク親ノードを集める。"""
    from sqlalchemy import select

    from src.memory.models import KnowledgeNode

    if not node_ids:
        return []
    query = select(KnowledgeNode).where(
        KnowledgeNode.id.in_(node_ids),
        KnowledgeNode.archived_at.is_(None),
    )
    if docs_library_id is not None:
        query = query.where(KnowledgeNode.docs_library_id == docs_library_id)
    record_nodes = list((await session.scalars(query)).all())
    root_ids = {node.parent_id for node in record_nodes if node.parent_id is not None}
    if not root_ids:
        return []
    record_roots = list((await session.scalars(select(KnowledgeNode).where(
        KnowledgeNode.id.in_(root_ids),
        KnowledgeNode.title == RECORD_ROOT_TITLE,
        KnowledgeNode.archived_at.is_(None),
    ))).all())
    parent_ids = {root.parent_id for root in record_roots if root.parent_id is not None}
    if not parent_ids:
        return []
    parent_query = select(KnowledgeNode).where(
        KnowledgeNode.id.in_(parent_ids),
        KnowledgeNode.archived_at.is_(None),
    )
    if docs_library_id is not None:
        parent_query = parent_query.where(KnowledgeNode.docs_library_id == docs_library_id)
    return list((await session.scalars(parent_query)).all())


async def _candidates_with_benchmark_records(session, candidates: list) -> list:
    """model_benchmark Supertag が付いた未アーカイブ計測レコードを子または孫に持つ候補を返す。"""
    from sqlalchemy import select

    from src.memory.models import KnowledgeNode, KnowledgeNodeSupertag, KnowledgeSupertag

    if not candidates:
        return []
    candidate_ids = [node.id for node in candidates]
    depth1 = list((await session.scalars(select(KnowledgeNode).where(
        KnowledgeNode.parent_id.in_(candidate_ids),
        KnowledgeNode.archived_at.is_(None),
    ))).all())
    if not depth1:
        return []
    owner_by_descendant: dict[UUID, UUID] = {child.id: child.parent_id for child in depth1}
    depth2 = list((await session.scalars(select(KnowledgeNode).where(
        KnowledgeNode.parent_id.in_(list(owner_by_descendant)),
        KnowledgeNode.archived_at.is_(None),
    ))).all())
    for grandchild in depth2:
        owner_by_descendant[grandchild.id] = owner_by_descendant[grandchild.parent_id]
    tagged_ids = set((await session.scalars(
        select(KnowledgeNodeSupertag.node_id)
        .join(KnowledgeSupertag, KnowledgeSupertag.id == KnowledgeNodeSupertag.supertag_id)
        .where(
            KnowledgeSupertag.system_key == "model_benchmark",
            KnowledgeNodeSupertag.node_id.in_(list(owner_by_descendant)),
        )
    )).all())
    matched_parents = {owner_by_descendant[node_id] for node_id in tagged_ids}
    return [node for node in candidates if node.id in matched_parents]


async def _benchmark_node(
    session,
    *,
    records_root: Path | None = None,
    docs_library_id: UUID | None = None,
    saved_node_id: UUID | None = None,
):
    from sqlalchemy import select

    from src.memory.models import KnowledgeNode

    if saved_node_id is not None:
        saved_parents = await _parents_from_recorded_nodes(
            session,
            [saved_node_id],
            docs_library_id=docs_library_id,
        )
        if len(saved_parents) == 1:
            return saved_parents[0]

    query = select(KnowledgeNode).where(
        KnowledgeNode.title == PARENT_TITLE,
        KnowledgeNode.archived_at.is_(None),
    )
    if docs_library_id is not None:
        query = query.where(KnowledgeNode.docs_library_id == docs_library_id)
    candidates = list((await session.scalars(query)).all())

    # 1. 既存の実行記録（records）が持つ docs.node_id が実際に入っている親を最優先する。
    record_parents = await _parents_from_recorded_nodes(
        session,
        _recorded_node_ids(records_root),
        docs_library_id=docs_library_id,
    )
    if len(record_parents) == 1:
        return record_parents[0]

    # 2. 決まらない時は model_benchmark Supertag の計測レコードを持つ候補を優先する。
    scope = record_parents if record_parents else candidates
    with_records = await _candidates_with_benchmark_records(session, scope)
    if len(with_records) == 1:
        return with_records[0]
    if with_records:
        scope = with_records

    # 3. それでも決まらない時だけ、題名と祖先（LLM）で絞る。
    async def ancestors(node) -> list[str]:
        titles: list[str] = []
        current = node
        for _ in range(8):
            if current.parent_id is None:
                break
            current = await session.get(KnowledgeNode, current.parent_id)
            if current is None:
                break
            titles.append(current.title)
        return titles

    titled = [node for node in scope if node.title == PARENT_TITLE]
    chained = [node for node in titled if "LLM" in await ancestors(node)]
    if len(chained) == 1:
        return chained[0]
    if not chained and len(titled) == 1:
        return titled[0]
    raise DocsRecordError(f"{PARENT_TITLE} nodeを一意に特定できません: {len(candidates)}件")


async def _children(session, parent_id) -> list:
    from sqlalchemy import select

    from src.memory.models import KnowledgeNode

    return list((await session.scalars(select(KnowledgeNode).where(
        KnowledgeNode.parent_id == parent_id, KnowledgeNode.archived_at.is_(None),
    ).order_by(KnowledgeNode.sort_order))).all())


async def _verify_entries(session, node_id, entries: list[Entry]) -> None:
    stored = await _children(session, node_id)
    if [node.title for node in stored] != [entry.title for entry in entries]:
        raise DocsRecordError(f"Docs読み戻し不一致（本文の構成）: node {node_id}")
    for node, entry in zip(stored, entries):
        if entry.content is not None and (node.body_json or {}).get("content") != entry.content:
            raise DocsRecordError(f"Docs読み戻し不一致（全文ブロック）: node {node.id}")
        if entry.children:
            await _verify_entries(session, node.id, entry.children)


async def _verify_fields(session, node_id, values: dict[str, Any]) -> None:
    from sqlalchemy import select

    from src.memory.models import KnowledgeField, KnowledgeFieldValue

    rows = (await session.execute(
        select(KnowledgeField.system_key, KnowledgeFieldValue)
        .join(KnowledgeFieldValue, KnowledgeFieldValue.field_id == KnowledgeField.id)
        .where(KnowledgeFieldValue.node_id == node_id)
    )).all()
    stored: dict[str, Any] = {}
    for system_key, row in rows:
        if system_key is None:
            continue
        if row.value_number is not None:
            stored[system_key] = float(row.value_number)
        elif row.value_text is not None:
            stored[system_key] = row.value_text
        elif getattr(row, "value_datetime", None) is not None:
            stored[system_key] = str(row.value_datetime)[:10]
        elif getattr(row, "value_json", None) is not None:
            stored[system_key] = row.value_json
    for key, expected in values.items():
        actual = stored.get(key)
        if isinstance(expected, (int, float)):
            matched = actual is not None and abs(float(actual) - float(expected)) <= 0.001
        else:
            matched = str(actual)[: len(str(expected))] == str(expected)
        if not matched:
            raise DocsRecordError(f"Docs読み戻し不一致 {key}: expected={expected} actual={actual}")


async def write_record(
    session_factory: Callable[[], Any],
    *,
    run_id: str,
    title: str,
    values: dict[str, Any],
    entries: list[Entry],
    saved_node_id: str | None = None,
    records_root: Path | None = None,
) -> dict[str, Any]:
    """1ノードを追加して型付きフィールドを設定し、別セッションで読み戻して照合する。

    同じ run_id のノードがあれば再利用し、二重登録しない。
    """
    from sqlalchemy import select

    from src.memory.models import DocsLibrary, KnowledgeNode
    from src.services.docs_graph_service import DocsGraphService
    from src.services.docs_workspace import seed_default_docs_supertags

    async with session_factory() as session:
        target_library_id: UUID | None = None
        parsed_saved_node_id: UUID | None = None
        if saved_node_id:
            parsed_saved_node_id = UUID(saved_node_id)
            saved_target = await session.scalar(select(KnowledgeNode).where(
                KnowledgeNode.id == parsed_saved_node_id,
                KnowledgeNode.archived_at.is_(None),
            ))
            if saved_target is None:
                raise DocsRecordError("保存先の計測ノードが見つかりません")
            target_library_id = saved_target.docs_library_id
        parent = await _benchmark_node(
            session,
            records_root=records_root,
            docs_library_id=target_library_id,
            saved_node_id=parsed_saved_node_id,
        )
        library = await session.get(DocsLibrary, parent.docs_library_id)
        owner_id = library.owner_user_id if library else None
        await seed_default_docs_supertags(session, library)
        graph = DocsGraphService(session)

        async def create(parent_node, node_title, body_json=None):
            return await graph.create_node(
                docs_library_id=parent.docs_library_id, user_id=owner_id,
                title=node_title, parent=parent_node, body_json=body_json,
            )

        async def create_entries(parent_node, items: list[Entry]) -> None:
            for entry in items:
                body = None if entry.content is None else {
                    "format": "doc_block", "block_type": "code",
                    "label": entry.title, "content": entry.content,
                }
                child = await create(parent_node, entry.title, body)
                await create_entries(child, entry.children)

        # 同時の再記録も同じ親の下で直列化する。
        await session.execute(select(KnowledgeNode.id).where(KnowledgeNode.id == parent.id).with_for_update())
        records = select(KnowledgeNode).where(
            KnowledgeNode.docs_library_id == parent.docs_library_id,
            KnowledgeNode.archived_at.is_(None),
        )
        if saved_node_id:
            # 同じライブラリ内の移動・改名後も元の計測ノードに同期する。
            node = await session.scalar(records.where(KnowledgeNode.id == UUID(saved_node_id)))
            if node is None:
                raise DocsRecordError("保存先の計測ノードが見つかりません")
        else:
            roots = [child for child in await _children(session, parent.id) if child.title == RECORD_ROOT_TITLE]
            if len(roots) > 1:
                raise DocsRecordError(f"{RECORD_ROOT_TITLE} nodeが複数あります: {len(roots)}件")
            record_root = roots[0] if roots else await create(parent, RECORD_ROOT_TITLE)
            node = await session.scalar(records.where(
                KnowledgeNode.parent_id == record_root.id,
                KnowledgeNode.title.contains(run_id),
            ))

        existing = node is not None
        if node is None:
            node = await create(record_root, title)
            await create_entries(node, entries)
        else:
            # 計測後の手修正は判定部分だけ更新し、本文や利用者の追記を残す。
            by_title = {child.title: child for child in await _children(session, node.id)}
            for entry in entries:
                target = by_title.get(entry.title)
                if not target:
                    continue
                if entry.title == "判定":
                    for block_node in await _children(session, target.id):
                        if block_node.title == "本文":
                            body = {**(block_node.body_json or {}), "content": entry.children[0].content}
                            await graph.update_node(node=block_node, user_id=owner_id, body_json=body)
                elif entry.title.startswith("ターン"):
                    label = next((item for item in entry.children if item.title.startswith("判定 ")), None)
                    if label:
                        # 自動生成の判定は速度行の直後の1件だけ。追記や編集済みの文は保持する。
                        children = await _children(session, target.id)
                        if len(children) < 2 or not children[0].title.startswith("TTFT "):
                            continue
                        child = children[1]
                        generated = {*LABELS, "エラー", "継続（反応薄い）", "継続（行為中の反応あり）"}
                        if child.title in {f"判定 {value}" for value in generated} and child.title != label.title:
                            await graph.update_node(node=child, user_id=owner_id, title=label.title)

        tag = await graph.resolve_supertag(
            docs_library_id=parent.docs_library_id, tag="model_benchmark", create=False,
        )
        await graph.add_tag(node=node, tag=tag, user_id=owner_id)
        await graph.set_fields(node=node, values=values, user_id=owner_id)
        node_id = node.id
        page_id = parent.id
        await session.commit()

    async with session_factory() as session:
        await _verify_fields(session, node_id, values)
        if not existing:
            await _verify_entries(session, node_id, entries)
    return {"node_id": str(node_id), "page_id": str(page_id), "reused_existing": existing, "fields": values}
