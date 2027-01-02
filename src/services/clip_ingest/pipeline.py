"""ClipIngest v5 pipeline: extract → dedupe → Jev → preview → recognition → compose → write.

``prepare`` performs no Docs writes (it may stage the selected preview image);
``finalize`` applies the plan in the caller's transaction.
"""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select

from ...utils.url_text import extract_urls, replace_urls
from ...memory.models.knowledge import (
    KnowledgeField,
    KnowledgeFieldValue,
    KnowledgeNode,
    KnowledgeNodeSupertag,
    KnowledgeSupertag,
)
from .compose import compose
from .contract import (
    is_redundant_text,
    normalize_newlines,
    normalize_url,
    redact_secret_urls,
    safe_source_url,
    source_lines,
    strip_field_label,
)
from .decide import STRONG_DIFFICULTY, decide
from .dedupe import DuplicateMatch, find_duplicate, is_legacy_source_heading
from .eligibility import field_spec, load_candidates
from .extract import (
    URL_BODY_LIMIT,
    Extraction,
    extract,
    preview_generation_metadata,
    text_prompt_spans,
    upload_info,
)
from .media import stage_preview
from .models import ClipIngestError, ClipIngestNeedsReviewError, ClipIngestResult, ClipTarget
from .targets import load_targets, resolve_explicit_target
from .writer import WritePlan, write

logger = logging.getLogger(__name__)

URL_FETCH_LIMIT = 20
FALLBACK_TITLE_LIMIT = 60

ReadScope = Callable[[], AbstractAsyncContextManager[Any]]
Generate = Callable[[str], Awaitable[str]]


@dataclass
class PreparedClip:
    """Ephemeral, scalar-only preparation output for ``finalize``."""

    write_plan: WritePlan
    uploads: list[Any]
    preview_upload_ids: list[str]
    fetch_results: list[Any]
    supplemental_sources: list[dict[str, Any]]
    attachment_evidence: list[dict[str, Any]]
    input_urls: list[str]
    decision_engine: str
    model_tier: str
    preview_used: bool
    supertag_name: str | None
    unconfirmed: list[str] = field(default_factory=list)

    @property
    def target_node_id(self) -> UUID:
        return self.write_plan.target.node_id

    @property
    def existing_topic_id(self) -> UUID | None:
        return self.write_plan.existing_topic_id


@dataclass
class _Existing:
    match: DuplicateMatch
    title: str
    lead: str
    texts: list[str]
    field_values: dict[str, str]
    tag: dict[str, Any] | None
    empty_fields: list[dict[str, Any]]
    shas: set[str]
    urls: set[str]
    updated_at: Any


def _strip_known(source: str, *, prompts: list[str], known_urls: set[str]) -> str:
    """Input minus exact known spans (spec 4.2-7 duplicates).

    Only URL tokens already stored on the topic and exact occurrences of
    known prompt / negative texts are removed.  A prompt that merely appears
    inside a longer sentence removes just that span, so the rest of the
    sentence still counts as new information.  Prompt labels left behind
    ("Negative prompt:") are dropped.  Whitespace / punctuation-only
    remainders count as empty.
    """

    def drop_known_url(url: str) -> str:
        try:
            known = normalize_url(url) in known_urls
        except ValueError:
            known = False
        return " " if known else url

    text = replace_urls(normalize_newlines(source), drop_known_url)
    for prompt in sorted({item.strip() for item in prompts if item and item.strip()}, key=len, reverse=True):
        text = text.replace(prompt, " ")
    lines = [strip_field_label(line) for line in source_lines(text)]
    residual = "\n".join(lines)
    return residual.strip() if re.sub(r"[\W_]+", "", residual) else ""


def _fallback_title(source: str, fetched: list[Any], uploads: list[dict[str, Any]]) -> str:
    text_lines = [line.strip() for line in source_lines(source) if line.strip()]
    non_url = [line for line in text_lines if not extract_urls(line) or _is_substantive_note(line)]
    if non_url:
        return non_url[0][:FALLBACK_TITLE_LIMIT]
    for item in fetched:
        if getattr(item, "success", False):
            title = str(getattr(item, "og_title", "") or getattr(item, "title", "")).strip()
            if title:
                return " ".join(title.split())[:FALLBACK_TITLE_LIMIT]
    if text_lines:
        return text_lines[0][:FALLBACK_TITLE_LIMIT]
    if uploads:
        return str(uploads[0].get("file_name") or "クリップ")[:FALLBACK_TITLE_LIMIT]
    return "クリップ"


async def _existing_snapshot(session: Any, match: DuplicateMatch) -> _Existing:
    from .writer import topic_url_rows

    topic = await session.get(KnowledgeNode, match.topic_id)
    child_rows = list(
        (
            await session.execute(
                select(KnowledgeNode)
                .where(KnowledgeNode.parent_id == match.topic_id, KnowledgeNode.archived_at.is_(None))
                .order_by(KnowledgeNode.sort_order)
            )
        ).scalars().all()
    )
    children = [row.title for row in child_rows[:60]]
    texts = [
        str(title)
        for title in children
        if title
        and not str(title).lower().startswith(("http://", "https://"))
        and not is_legacy_source_heading(title)
    ][:30]
    tag_rows = (
        await session.execute(
            select(KnowledgeSupertag)
            .join(KnowledgeNodeSupertag, KnowledgeNodeSupertag.supertag_id == KnowledgeSupertag.id)
            .where(KnowledgeNodeSupertag.node_id == match.topic_id)
        )
    ).scalars().all()
    tag: dict[str, Any] | None = None
    empty: list[dict[str, Any]] = []
    values: dict[str, str] = {}
    filled_rows = (
        await session.execute(
            select(KnowledgeFieldValue.field_id, KnowledgeFieldValue.value_text, KnowledgeField.name)
            .join(KnowledgeField, KnowledgeField.id == KnowledgeFieldValue.field_id)
            .where(KnowledgeFieldValue.node_id == match.topic_id)
        )
    ).all()
    filled = {str(field_id) for field_id, _text, _name in filled_rows}
    values = {str(name): str(text or "")[:300] for _field_id, text, name in filled_rows}
    if tag_rows:
        from ..docs_graph_service import DocsGraphService

        _effective, fields = await DocsGraphService(session).resolve_schema_for_tag_ids(
            docs_library_id=match.docs_library_id, tag_ids=[row.id for row in tag_rows]
        )
        unique = {str(item.id): item for item in fields.values()}
        empty = [field_spec(item) for key, item in unique.items() if key not in filled]
        first = tag_rows[0]
        tag = {
            "id": str(first.id),
            "name": str(first.name),
            "ai_instructions": str(first.ai_instructions or first.description or ""),
        }
    from .writer import _subtree_attachment_shas

    shas = await _subtree_attachment_shas(session, match.docs_library_id, match.topic_id)
    return _Existing(
        match=match,
        title=str(getattr(topic, "title", "") or ""),
        lead=str(getattr(topic, "description", "") or ""),
        texts=texts,
        field_values=values,
        tag=tag,
        empty_fields=empty,
        shas=shas,
        urls=await topic_url_rows(session, child_rows),
        updated_at=getattr(topic, "updated_at", None),
    )


def _compose_failure_detail(exc: Exception) -> str:
    """Which models failed and why, for the held intake record."""

    detail = getattr(exc, "safe_message", None) or f"{type(exc).__name__}: {exc}"
    return f"（{str(detail)[:700]}）"


class ClipIngestPipeline:
    """Orchestrates one ClipIngest request. Dependencies are injected."""

    def __init__(
        self,
        *,
        read_scope: ReadScope,
        url_ingest: Any,
        storage: Any,
        llm_light: Generate | None,
        llm_strong: Generate | None = None,
        jev: Any = None,
        research: Callable[[str, list[Any]], Awaitable[list[dict[str, Any]]]] | None = None,
        recognize: Callable[..., Awaitable[list[dict[str, Any]]]] | None = None,
        fetch_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self.read_scope = read_scope
        self.url_ingest = url_ingest
        self.storage = storage
        self.llm_light = llm_light
        self.llm_strong = llm_strong or llm_light
        self.jev = jev
        self.research = research
        self.recognize = recognize
        self.fetch_kwargs = dict(fetch_kwargs or {})

    async def _fetch(self, urls: list[str]) -> list[Any]:
        if not urls:
            return []
        return list(await self.url_ingest.fetch_all(urls[:URL_FETCH_LIMIT], **self.fetch_kwargs))

    async def _stage_preview(self, user_id: UUID, candidate: dict[str, Any]) -> Any | None:
        try:
            return await stage_preview(self.url_ingest, self.storage, user_id, candidate)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a preview is optional
            logger.info("ClipIngest preview skipped: %s", type(exc).__name__)
            return None

    async def prepare(
        self,
        *,
        user_id: UUID,
        source: str,
        uploads: list[Any],
        fetch_source: str | None = None,
        original_source: str | None = None,
        target_node_id: UUID | None = None,
        detail_level: str = "brief",
        quality: str = "auto",
        is_retry: bool = False,
        skip_image_recognition: bool = False,
        enable_external_research: bool = False,
    ) -> PreparedClip:
        detail_level = detail_level if detail_level in {"brief", "detailed"} else "brief"
        quality = quality if quality in {"auto", "high"} else "auto"
        source = normalize_newlines(source)
        uploads = list(uploads)
        if fetch_source is None:
            fetch_source = source
        initial = extract(fetch_source, uploads)
        fetched = await self._fetch(initial.urls)
        supplemental: list[dict[str, Any]] = []
        if enable_external_research and self.research is not None:
            supplemental = list(await self.research(redact_secret_urls(source), fetched) or [])
        # 展開で加わったリンクは別投稿の重複キーにしない。
        extraction = extract(original_source if original_source is not None else source, uploads, fetched)
        sources: dict[str, str] = {"source:0": source}
        url_sources = [item for item in fetched if getattr(item, "success", False)]
        for item in url_sources:
            body = str(getattr(item, "body", "") or "")[:URL_BODY_LIMIT]
            header = "\n".join(
                part
                for part in (
                    str(getattr(item, "og_title", "") or getattr(item, "title", "") or "").strip(),
                    str(getattr(item, "og_description", "") or "").strip(),
                )
                if part
            )
            sources[f"url:{len(sources) - 1}"] = (header + "\n" + body).strip() if header else body
        for entry in supplemental:
            if entry.get("evidence_sufficient") is True and str(entry.get("snippet") or "").strip():
                sources[f"url:{len(sources) - 1}"] = str(entry.get("snippet"))[:URL_BODY_LIMIT]
        for index, info in enumerate(extraction.uploads):
            text_content = info.get("text_content")
            if text_content:
                source_id = f"file:{index}"
                sources[source_id] = text_content
                info["text_source_id"] = source_id

        async with self.read_scope() as session:
            if target_node_id is not None:
                targets = [await resolve_explicit_target(session, user_id=user_id, target_node_id=target_node_id)]
            else:
                targets = await load_targets(session, user_id)
            duplicate = await find_duplicate(
                session,
                targets=targets,
                keys=extraction.keys,
                urls=[*extraction.urls, *_legacy_url_forms(extraction.urls)],
            )
            existing = await _existing_snapshot(session, duplicate) if duplicate else None
            tags_by_library: dict[str, list[dict[str, Any]]] = {}
            if existing is None:
                libraries: dict[Any, list[UUID]] = {}
                for target in targets:
                    libraries.setdefault(target.docs_library_id, []).append(target.node_id)
                for library_id, ids in libraries.items():
                    tags_by_library[str(library_id)] = await load_candidates(
                        session, library_id=library_id, target_ids=ids
                    )
        explicit = targets[0] if target_node_id is not None else None
        all_tags = [tag for tags in tags_by_library.values() for tag in tags]

        if existing is not None:
            return await self._prepare_duplicate(
                user_id=user_id,
                source=source,
                uploads=uploads,
                extraction=extraction,
                fetched=fetched,
                supplemental=supplemental,
                sources=sources,
                targets=targets,
                existing=existing,
                detail_level=detail_level,
                quality=quality,
                is_retry=is_retry,
                skip_image_recognition=skip_image_recognition,
            )

        decision = await decide(
            self.jev,
            source=source,
            fetched=fetched,
            uploads=extraction.uploads,
            previews=extraction.previews,
            targets=targets,
            tags=all_tags,
            explicit_target=explicit,
        )
        engine = decision.get("engine", "jev") if decision is not None else "folded"
        uploads_all = list(uploads)
        upload_infos = list(extraction.uploads)
        preview_ids: list[str] = []
        preview_metadata: dict[str, Any] = {}

        async def add_preview(preview_id: str) -> str | None:
            candidate = next((item for item in extraction.previews if item["id"] == preview_id), None)
            if candidate is None:
                return None
            staged = await self._stage_preview(user_id, candidate)
            if staged is None:
                return None
            uploads_all.append(staged)
            upload_infos.append(upload_info(staged, source="clip_preview"))
            preview_ids.append(str(staged.upload_id))
            preview_metadata.update(preview_generation_metadata(candidate))
            return str(staged.upload_id)

        if decision is not None and decision["preview"] != "none":
            await add_preview(decision["preview"])
        evidence = await self._recognize(source, uploads_all, upload_infos, skip_image_recognition)
        compose_uploads = _compose_uploads(upload_infos, evidence)
        strong = quality == "high" or (decision is not None and decision["difficulty"] >= STRONG_DIFFICULTY)
        needs_target_decision = (
            explicit is None
            and len(targets) > 1
            and (decision is None or not decision.get("target_id"))
        )
        folded = decision is None or needs_target_decision
        tag = None
        if decision is not None and decision["supertag_id"] != "none":
            tag = next((item for item in all_tags if item["id"] == decision["supertag_id"]), None)
        target_choices = [
            {"id": str(item.node_id), "label": item.label, "breadcrumb": item.breadcrumb, "routing_hint": item.routing_hint}
            for item in targets
        ]
        unconfirmed = [*_failed_notes(fetched), *_upload_text_notes(upload_infos)]
        tier = "strong" if strong else "light"
        try:
            generate = self.llm_strong if strong else self.llm_light
            if generate is None:
                raise ClipIngestNeedsReviewError(
                    "文章生成LLMが設定されていないため、Docsへ原文保存せず受付台帳の「要確認」に保留しました",
                    review_reason="llm_compose_failed",
                )
            result = await compose(
                generate,
                sources=sources,
                uploads=compose_uploads,
                detail_level=detail_level,
                tag=tag if not folded else None,
                candidate_tags=all_tags if folded else None,
                targets=target_choices if folded and explicit is None and len(targets) > 1 else None,
                previews=[
                    {"id": item["id"], "host": urlsplit(item["url"]).hostname or "", "kind": item["kind"]}
                    for item in extraction.previews
                ]
                if folded and not any(info["is_image"] for info in upload_infos)
                else None,
                folded=folded,
            )
            output = result.output
        except asyncio.CancelledError:
            raise
        except ClipIngestNeedsReviewError:
            raise
        except Exception as exc:  # noqa: BLE001 - Do not save raw text to Docs/Inbox; hold in intake needs_review
            logger.warning("ClipIngest compose failed; holding in needs_review: %s", type(exc).__name__)
            raise ClipIngestNeedsReviewError(
                "文章生成LLMを利用できなかったため、Docsへ原文保存せず受付台帳の「要確認」に保留しました"
                + _compose_failure_detail(exc),
                review_reason="llm_compose_failed",
            ) from exc
        else:
            folded_decision = output.get("decision") if folded else None

        chosen_target: ClipTarget | None = explicit
        chosen_tag_id = "none"
        if decision is not None and decision.get("target_id"):
            chosen_target = chosen_target or next(
                (item for item in targets if str(item.node_id) == str(decision["target_id"])),
                None,
            )
            chosen_tag_id = decision["supertag_id"]
        if folded_decision is not None:
            if chosen_target is None and folded_decision.get("target_id"):
                chosen_target = next(
                    (item for item in targets if str(item.node_id) == str(folded_decision.get("target_id"))),
                    None,
                )
            if chosen_tag_id == "none":
                chosen_tag_id = folded_decision.get("supertag_id") or "none"
            preview_choice = folded_decision.get("preview") or "none"
            if preview_choice != "none" and not any(info["is_image"] for info in upload_infos):
                staged_id = await add_preview(preview_choice)
                if staged_id:
                    output["items"].append({"type": "image", "upload_id": staged_id, "caption": ""})
        if chosen_target is None and len(targets) == 1:
            chosen_target = targets[0]
        if chosen_target is None:
            raise ClipIngestNeedsReviewError(
                "適切なDocs保存先を判定できなかったため、Docsへ保存せず受付台帳の「要確認」に保留しました",
                review_reason="unclassified_docs_target",
            )
        chosen_tag = next(
            (
                item
                for item in tags_by_library.get(str(chosen_target.docs_library_id), [])
                if item["id"] == chosen_tag_id
            ),
            None,
        )
        field_specs = {item["id"]: item for item in (chosen_tag or {}).get("fields", [])}
        filtered_fields = {key: value for key, value in (output.get("fields") or {}).items() if key in field_specs}
        items = _preserve_originals(
            items=list(output.get("items") or []),
            lead=output.get("lead") or "",
            fields=filtered_fields,
            field_specs=field_specs,
            sources=sources,
            upload_infos=upload_infos,
            source=source,
            mode="create",
        )
        generation = _first_generation_metadata(upload_infos) or preview_metadata
        plan = WritePlan(
            target=chosen_target,
            mode="create",
            title=output.get("title") or _fallback_title(source, fetched, upload_infos),
            lead=output.get("lead") or "",
            items=items,
            urls=_url_rows(extraction.urls, fetched),
            sources=sources,
            fields=filtered_fields,
            field_specs=field_specs,
            supertag_id=chosen_tag["id"] if chosen_tag else None,
            keys=set(extraction.keys),
            upload_info={info["upload_id"]: info for info in upload_infos},
            evidence={str(item.get("upload_id")): item for item in evidence},
            generation_metadata=generation,
            source_refs=_source_refs(extraction.urls, fetched, supplemental, upload_infos),
        )
        return PreparedClip(
            write_plan=plan,
            uploads=uploads_all,
            preview_upload_ids=preview_ids,
            fetch_results=fetched,
            supplemental_sources=supplemental,
            attachment_evidence=evidence,
            input_urls=list(extraction.urls),
            decision_engine=engine,
            model_tier=tier,
            preview_used=bool(preview_ids),
            supertag_name=chosen_tag["name"] if chosen_tag else None,
            unconfirmed=unconfirmed,
        )

    async def _recognize(
        self,
        source: str,
        uploads: list[Any],
        infos: list[dict[str, Any]],
        skip: bool,
    ) -> list[dict[str, Any]]:
        if not uploads:
            return []
        skip_ids = {info["upload_id"] for info in infos if info.get("generation_metadata")}
        if self.recognize is None:
            return [upload.to_evidence_dict(recognition_status="skipped") for upload in uploads]
        return list(
            await self.recognize(
                source=redact_secret_urls(source),
                uploads=uploads,
                skip_image_recognition=skip,
                skip_upload_ids=skip_ids,
            )
        )

    async def _prepare_duplicate(
        self,
        *,
        user_id: UUID,
        source: str,
        uploads: list[Any],
        extraction: Extraction,
        fetched: list[Any],
        supplemental: list[dict[str, Any]],
        sources: dict[str, str],
        targets: list[ClipTarget],
        existing: _Existing,
        detail_level: str,
        quality: str,
        is_retry: bool = False,
        skip_image_recognition: bool,
    ) -> PreparedClip:
        target = next(
            (item for item in targets if str(item.node_id) == str(existing.match.target_id)), targets[0]
        )
        infos = list(extraction.uploads)
        new_infos = [info for info in infos if info["sha256"] not in existing.shas]
        prompts = []
        for info in infos:
            metadata = info.get("generation_metadata") or {}
            prompts.extend(str(metadata.get(key) or "") for key in ("prompt", "negative"))
        # Extraction emits a text key only as the sole key of a plain clip.
        # With no URLs, this match can only have come from that exact hash.
        exact_text_duplicate = not extraction.urls and not infos and len(extraction.keys) == 1 and any(
            kind == "text" for kind, _ in extraction.keys
        )
        residual = "" if exact_text_duplicate else _strip_known(source, prompts=prompts, known_urls=existing.urls)
        evidence: list[dict[str, Any]] = []
        unconfirmed = [*_failed_notes(fetched), *_upload_text_notes(new_infos)]
        engine, tier = "none", "none"
        output: dict[str, Any] = {"title": existing.title, "lead": "", "fields": {}, "items": []}
        field_specs: dict[str, dict[str, Any]] = {}
        if residual or is_retry:
            decision = await decide(
                self.jev,
                source=source,
                fetched=fetched,
                uploads=new_infos,
                previews=[],
                targets=[target],
                tags=[],
                explicit_target=target,
                ask_supertag=False,
                allow_preview=False,
            )
            engine = decision.get("engine", "jev") if decision is not None else "folded"
            strong = quality == "high" or (decision is not None and decision["difficulty"] >= STRONG_DIFFICULTY)
            new_uploads = [upload for upload in uploads if str(upload.upload_id) in {i["upload_id"] for i in new_infos}]
            evidence = await self._recognize(source, new_uploads, new_infos, skip_image_recognition)
            tag = None
            if existing.tag is not None:
                tag = {**existing.tag, "fields": existing.empty_fields}
                field_specs = {item["id"]: item for item in existing.empty_fields}
            tier = "strong" if strong else "light"
            try:
                generate = self.llm_strong if strong else self.llm_light
                if generate is None:
                    raise ClipIngestError("clip ingest LLM is not configured")
                result = await compose(
                    generate,
                    sources=sources,
                    uploads=_compose_uploads(new_infos, evidence),
                    detail_level=detail_level,
                    tag=tag,
                    folded=False,
                    existing={
                        "title": existing.title,
                        "lead": existing.lead,
                        "items": existing.texts,
                        "fields": existing.field_values,
                    },
                )
                output = result.output
            except asyncio.CancelledError:
                raise
            except ClipIngestNeedsReviewError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("ClipIngest append compose failed; holding in needs_review: %s", type(exc).__name__)
                raise ClipIngestNeedsReviewError(
                    "文章生成LLMを利用できなかったため、追記せず受付台帳の「要確認」に保留しました"
                    + _compose_failure_detail(exc),
                    review_reason="llm_compose_failed",
                ) from exc
        else:
            output["items"] = [
                {"type": "image", "upload_id": info["upload_id"], "caption": ""} for info in new_infos
            ]
        filtered_fields = {key: value for key, value in (output.get("fields") or {}).items() if key in field_specs}
        items = _preserve_originals(
            items=list(output.get("items") or []),
            lead=output.get("lead") or existing.lead,
            fields=filtered_fields,
            field_specs=field_specs,
            sources=sources,
            upload_infos=new_infos,
            source=source,
            mode="append",
            residual=residual,
        )
        plan = WritePlan(
            target=target,
            mode="append",
            title=existing.title,
            lead=output.get("lead") or "",
            items=items,
            urls=_url_rows(extraction.urls, fetched),
            sources=sources,
            fields=filtered_fields,
            field_specs=field_specs,
            existing_topic_id=existing.match.topic_id,
            existing_updated_at=existing.updated_at,
            keys=set(extraction.keys),
            upload_info={info["upload_id"]: info for info in infos},
            evidence={str(item.get("upload_id")): item for item in evidence},
            generation_metadata=_first_generation_metadata(infos),
            source_refs=_source_refs(extraction.urls, fetched, supplemental, infos),
        )
        return PreparedClip(
            write_plan=plan,
            uploads=list(uploads),
            preview_upload_ids=[],
            fetch_results=fetched,
            supplemental_sources=supplemental,
            attachment_evidence=evidence,
            input_urls=list(extraction.urls),
            decision_engine=engine,
            model_tier=tier,
            preview_used=False,
            supertag_name=existing.tag["name"] if existing.tag else None,
            unconfirmed=unconfirmed,
        )

    async def finalize(self, session: Any, prepared: PreparedClip, *, user_id: UUID) -> ClipIngestResult:
        written = await write(
            session,
            prepared.write_plan,
            user_id=user_id,
            uploads=prepared.uploads,
            storage=self.storage,
        )
        topic = written.topic
        target_label = (
            " ".join(str(written.target.title or "").split())[:200] or "Untitled"
            if prepared.write_plan.target.explicit
            else prepared.write_plan.target.label
        )
        direct = _direct_urls(prepared.fetch_results)
        supplemental_urls = _supplemental_urls(prepared.supplemental_sources)
        changed = written.action != "duplicate_skip"
        result = ClipIngestResult(
            target_id=str(prepared.write_plan.target.node_id),
            target_label=target_label,
            action=written.action,
            changed_node_id=str(topic.id) if changed else None,
            changed_node_title=topic.title if changed else None,
            open_node_id=str(topic.id),
            open_node_title=topic.title,
            direct_urls=direct,
            supplemental_urls=supplemental_urls,
            failed_urls=_failed_urls(prepared.fetch_results),
            used_urls=list(dict.fromkeys([
                *direct, *supplemental_urls, *prepared.input_urls,
                *prepared.write_plan.external_source_urls.values(),
            ])),
            unconfirmed=list(prepared.unconfirmed),
            attachments=written.attachments,
            supertag=prepared.supertag_name,
            model_tier=prepared.model_tier,
            decision_engine=prepared.decision_engine,
            preview_used=prepared.preview_used,
            index_pending=written.index_pending,
        )
        # Ownership evidence, not bare paths: callers hand it to ``cleanup_promoted``.
        result._clip_ingest_promoted_paths = list(written.created)
        result._clip_ingest_storage = self.storage
        result._clip_ingest_upload_ids = [str(upload.upload_id) for upload in prepared.uploads]
        return result


def _file_verbatim_label(file_name: str, kind: str) -> str:
    stem = Path(file_name or "").stem.strip()
    if not stem:
        return "プロンプト原文" if kind == "prompt" else "添付ファイル原文"
    suffix = "（原文）"
    return f"{stem[: max(1, 40 - len(suffix))]}{suffix}"


def _is_substantive_note(text: str) -> bool:
    stripped = replace_urls(str(text or ""), lambda _: "").strip()
    return bool(re.sub(r"[\W_]+", "", stripped))


_CODE_FENCE_LINE = re.compile(r"^[ \t]*```", re.MULTILINE)
_MD_HEADING_LINE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+\S", re.MULTILINE)
_YAML_KEY_LINE = re.compile(r"^[A-Za-z0-9_.-]+[ \t]*:")


def _has_yaml_front_matter(text: str) -> bool:
    lines = source_lines(text)
    first_idx = next((idx for idx, line in enumerate(lines) if line.strip()), None)
    if first_idx is None or lines[first_idx].strip() != "---":
        return False
    has_key = False
    for line in lines[first_idx + 1 :]:
        stripped = line.strip()
        if stripped == "---":
            return has_key
        if _YAML_KEY_LINE.match(line):
            has_key = True
    return False


def _needs_full_source_verbatim(text: str) -> bool:
    """Return True when pasted text has reusable structure (code fence, YAML front matter, or >=2 MD headings)."""

    if not text or not text.strip():
        return False
    if _CODE_FENCE_LINE.search(text):
        return True
    if _has_yaml_front_matter(text):
        return True
    return len(_MD_HEADING_LINE.findall(text)) >= 2


def _non_blank_bounds(text: str) -> tuple[int, int] | None:
    lines = source_lines(text)
    non_blank = [idx for idx, line in enumerate(lines, 1) if line.strip()]
    if not non_blank:
        return None
    return non_blank[0], non_blank[-1]


def _covered_lines(
    source_id: str,
    items: list[dict[str, Any]],
    fields: dict[str, Any],
    field_specs: dict[str, dict[str, Any]],
) -> set[int]:
    covered: set[int] = set()
    for item in items:
        if item.get("type") == "verbatim" and item.get("source_id") == source_id:
            start = item.get("start_line")
            end = item.get("end_line")
            if isinstance(start, int) and isinstance(end, int) and start <= end:
                covered.update(range(start, end + 1))
    for fid, val in fields.items():
        if (
            (field_specs.get(fid) or {}).get("verbatim")
            and isinstance(val, dict)
            and val.get("source_id") == source_id
        ):
            start = val.get("start_line")
            end = val.get("end_line")
            if isinstance(start, int) and isinstance(end, int) and start <= end:
                covered.update(range(start, end + 1))
    return covered


def _is_span_covered(covered: set[int], start_line: int, end_line: int) -> bool:
    return all(line_no in covered for line_no in range(start_line, end_line + 1))


def _preserve_originals(
    *,
    items: list[dict[str, Any]],
    lead: str,
    fields: dict[str, Any],
    field_specs: dict[str, dict[str, Any]],
    sources: dict[str, str],
    upload_infos: list[dict[str, Any]],
    source: str,
    mode: str,
    residual: str = "",
) -> list[dict[str, Any]]:
    """Deterministically preserve full attached text/Markdown/code bodies and uncaptured prompts/reusable text."""

    result = list(items)
    has_text_attachment = False
    for info in upload_infos:
        source_id = info.get("text_source_id")
        if not source_id or source_id not in sources:
            continue
        has_text_attachment = True
        total_lines = len(source_lines(sources[source_id]))
        full_existing = next(
            (
                item
                for item in result
                if item.get("type") == "verbatim"
                and item.get("source_id") == source_id
                and item.get("start_line") == 1
                and item.get("end_line") == total_lines
            ),
            None,
        )
        if full_existing is not None:
            # 同じ file の部分 verbatim や重複フル verbatim を外す。
            result = [
                item
                for item in result
                if not (item.get("type") == "verbatim" and item.get("source_id") == source_id)
                or item is full_existing
            ]
            continue
        # 部分 verbatim を外してから全文 verbatim を1つ入れる。
        result = [
            item
            for item in result
            if not (item.get("type") == "verbatim" and item.get("source_id") == source_id)
        ]
        kind = str(info.get("text_kind") or "quote")
        verbatim_item = {
            "type": "verbatim",
            "kind": kind,
            "label": _file_verbatim_label(str(info.get("file_name") or ""), kind),
            "source_id": source_id,
            "start_line": 1,
            "end_line": total_lines,
        }
        upload_id = str(info.get("upload_id") or "")
        attachment_index = next(
            (
                idx
                for idx, item in enumerate(result)
                if item.get("type") == "image" and str(item.get("upload_id") or "") == upload_id
            ),
            None,
        )
        if attachment_index is not None:
            result.insert(attachment_index, verbatim_item)
        else:
            result.append(verbatim_item)

    note_source = source if mode == "create" else residual
    if has_text_attachment and _is_substantive_note(note_source):
        note_trimmed = note_source.strip()
        known_texts = [lead, *[str(item.get("text") or "") for item in result if item.get("type") == "text"]]
        has_source_verbatim = any(
            item.get("type") == "verbatim" and item.get("source_id") == "source:0" for item in result
        )
        if not has_source_verbatim and not is_redundant_text(note_trimmed, known_texts):
            if len(note_trimmed) <= 500 and "\n" not in note_trimmed:
                result.insert(0, {"type": "text", "text": note_trimmed})
            else:
                if mode == "create":
                    note_source_id = "source:0"
                    note_end_line = len(source_lines(source))
                else:
                    note_source_id = "source:residual"
                    sources[note_source_id] = note_trimmed
                    note_end_line = len(source_lines(note_trimmed))
                result = [
                    item
                    for item in result
                    if not (item.get("type") == "verbatim" and item.get("source_id") == note_source_id)
                ]
                result.insert(
                    0,
                    {
                        "type": "verbatim",
                        "kind": "quote",
                        "label": "添えられた説明（原文）",
                        "source_id": note_source_id,
                        "start_line": 1,
                        "end_line": note_end_line,
                    },
                )

    if mode == "create" or residual:
        if _needs_full_source_verbatim(source):
            bounds = _non_blank_bounds(source)
            covered = _covered_lines("source:0", result, fields, field_specs)
            already_covered = bounds is None or _is_span_covered(covered, bounds[0], bounds[1])
            if not already_covered:
                result = [
                    item
                    for item in result
                    if not (item.get("type") == "verbatim" and item.get("source_id") == "source:0")
                ]
                result.append(
                    {
                        "type": "verbatim",
                        "kind": "prompt" if text_prompt_spans(source) else "quote",
                        "label": "入力原文",
                        "source_id": "source:0",
                        "start_line": 1,
                        "end_line": len(source_lines(source)),
                    }
                )

        spans = text_prompt_spans(source)
        if spans:
            covered = _covered_lines("source:0", result, fields, field_specs)
            added = 0
            for start_line, end_line in spans:
                if _is_span_covered(covered, start_line, end_line):
                    continue
                result = [
                    item
                    for item in result
                    if not (
                        item.get("type") == "verbatim"
                        and item.get("source_id") == "source:0"
                        and isinstance(item.get("start_line"), int)
                        and isinstance(item.get("end_line"), int)
                        and start_line <= item["start_line"]
                        and item["end_line"] <= end_line
                    )
                ]
                label = "プロンプト原文" if added == 0 else f"プロンプト原文 {added + 1}"
                result.append(
                    {
                        "type": "verbatim",
                        "kind": "prompt",
                        "label": label,
                        "source_id": "source:0",
                        "start_line": start_line,
                        "end_line": end_line,
                    }
                )
                covered.update(range(start_line, end_line + 1))
                added += 1
    return result


def _legacy_url_forms(urls: list[str]) -> list[str]:
    """Old rows used ``canonicalize_ingest_url`` (no default-port stripping)."""

    from ..docs_ingest_service import canonicalize_ingest_url

    return [value for value in (canonicalize_ingest_url(url) for url in urls) if value]


def _compose_uploads(infos: list[dict[str, Any]], evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {str(item.get("upload_id")): item for item in evidence}
    result = []
    for info in infos:
        entry = dict(info)
        item = by_id.get(info["upload_id"], {})
        if item.get("recognition_status") == "success" and item.get("recognition"):
            entry["recognition"] = item["recognition"]
        result.append(entry)
    return result


def _first_generation_metadata(infos: list[dict[str, Any]]) -> dict[str, Any]:
    return next((info["generation_metadata"] for info in infos if info.get("generation_metadata")), {})


def _canonical(url: Any) -> str:
    try:
        return safe_source_url(str(url or ""))
    except ValueError:
        return ""


def _direct_urls(fetched: list[Any]) -> list[str]:
    values = [_canonical(getattr(item, "final_url", "") or getattr(item, "requested_url", "")) for item in fetched if getattr(item, "success", False)]
    return list(dict.fromkeys(value for value in values if value))


def _failed_urls(fetched: list[Any]) -> list[dict[str, str]]:
    result = []
    for item in fetched:
        if getattr(item, "success", False):
            continue
        url = _canonical(getattr(item, "requested_url", ""))
        if url:
            result.append(
                {
                    "url": url,
                    "error": str(getattr(item, "error", "") or "取得失敗"),
                    "acquisition_status": str(getattr(item, "acquisition_status", "") or "fetch_failed"),
                }
            )
    return result


def _failed_notes(fetched: list[Any]) -> list[str]:
    return [
        f"URL本文を取得できませんでした（内容は未確認）: {item['url']}（{item['error']}）"
        for item in _failed_urls(fetched)
    ]


def _upload_text_notes(upload_infos: list[dict[str, Any]]) -> list[str]:
    notes: list[str] = []
    for info in upload_infos:
        reason = info.get("text_extract_skip_reason")
        if not reason:
            continue
        file_name = str(info.get("file_name") or "file")
        if reason == "too_large":
            notes.append(
                f"添付『{file_name}』の本文は大きすぎるためDocsへ展開していません（原本は添付に保存）"
            )
        else:
            notes.append(
                f"添付『{file_name}』の本文を読み取れなかったためDocsへ展開していません（原本は添付に保存）"
            )
    return notes


def _supplemental_urls(entries: list[dict[str, Any]]) -> list[str]:
    values = [_canonical(entry.get("url")) for entry in entries if entry.get("evidence_sufficient") is True]
    return list(dict.fromkeys(value for value in values if value))


def _url_rows(input_urls: list[str], fetched: list[Any]) -> list[str]:
    return list(dict.fromkeys([*input_urls, *_direct_urls(fetched)]))


def _source_refs(
    input_urls: list[str],
    fetched: list[Any],
    supplemental: list[dict[str, Any]],
    infos: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = [
        {"source_id": "source:0", "url": url, "source_type": "input", "used": True} for url in input_urls
    ]
    for item in fetched:
        url = _canonical(getattr(item, "final_url", "") or getattr(item, "requested_url", ""))
        if not url:
            continue
        refs.append(
            {
                "url": url,
                "source_type": "direct",
                "used": bool(getattr(item, "success", False)),
                "acquisition_status": str(getattr(item, "acquisition_status", "") or ""),
                "provider": str(getattr(item, "provider", "") or ""),
            }
        )
    refs.extend(
        {"url": url, "source_type": "supplemental", "used": True, "acquisition_status": "supplemental_verified"}
        for url in _supplemental_urls(supplemental)
    )
    refs.extend(
        {
            "source_type": "attachment",
            "upload_id": info["upload_id"],
            "file_name": info.get("file_name"),
            "mime_type": info.get("mime_type"),
            "sha256": info.get("sha256"),
            "used": True,
        }
        for info in infos
    )
    return refs
