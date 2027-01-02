"""横断検索の出典のうち、メディア運用の生成物(``generation_output``)。個人版だけ。"""
from __future__ import annotations

import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from src.runtime_paths import HOME_ROOT
from ...memory.models import GenerationOutput, MediaAssetRevision
from ...services.search_sources import SourceUnavailable


class GenerationOutputSource:
    kind = "generation_output"

    def inventory_model(self):
        return GenerationOutput

    def acl_columns(self):
        return (GenerationOutput, GenerationOutput.owner_user_id, GenerationOutput.project_id)

    async def acl_related(self, session, batches) -> dict:
        revisions = {}
        for batch in batches:
            result = await session.execute(
                select(MediaAssetRevision.generation_output_id, MediaAssetRevision.owner_user_id,
                       MediaAssetRevision.project_id)
                .where(MediaAssetRevision.generation_output_id.in_(batch))
            )
            revisions.update((r.generation_output_id, SimpleNamespace(**r._mapping)) for r in result)
        return revisions

    def permitted(self, row, revision, scoped, operations_access) -> bool:
        return bool(revision and scoped(row.project_id)
                    and operations_access(row.project_id, row.owner_user_id)
                    and operations_access(revision.project_id, revision.owner_user_id))

    async def resolve(self, resolver, ref, *, open_file: bool, meta: dict):
        """``(title, text, path, resource)`` を返し、``meta`` へ出典情報を足す。"""
        from ...services.media_asset_service import MediaAssetService
        from ...services.media_operations_service import MediaOperationsError

        session = resolver.session
        path = None
        resource = None
        output = await session.get(GenerationOutput, uuid.UUID(ref.id), populate_existing=True)
        if output is None:
            raise SourceUnavailable()
        await resolver._project(output.project_id)
        service = MediaAssetService(workspace_root=resolver.workspace_root)
        actor = await resolver._actor()
        try:
            await service._assert_entity_access(session, actor, output, permission="read")
            revision = (
                await session.execute(
                    select(MediaAssetRevision)
                    .where(MediaAssetRevision.generation_output_id == output.id)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if revision is None:
                raise SourceUnavailable(reason="generation_output_not_registered_as_managed_asset")
            if open_file:
                # Copy through the descriptor-pinned reader. Reopening its
                # original pathname would lose replacement protection.
                scratch = HOME_ROOT / ".local"
                scratch.mkdir(parents=True, exist_ok=True)
                resource = tempfile.TemporaryDirectory(prefix="eg2-source-", dir=scratch)
                target = Path(resource.name) / "payload"
                try:
                    materialized = await service.materialize_for_provider(
                        session,
                        output.id,
                        owner_user_id=revision.owner_user_id,
                        project_id=revision.project_id,
                        expected_sha256=revision.sha256,
                        target=target,
                    )
                    if materialized is None:
                        raise SourceUnavailable(reason="managed_asset_unavailable")
                    await service.get_asset(session, await resolver._actor(), output.id)
                    await resolver._project(output.project_id)
                    path = materialized.path
                except BaseException:
                    resource.cleanup()
                    raise
            else:
                await service.get_asset(session, actor, output.id)
        except MediaOperationsError as exc:
            raise SourceUnavailable(reason="managed_asset_unavailable") from exc
        meta.update(
            project_id=str(output.project_id) if output.project_id else None,
            asset_revision_id=str(revision.id),
            mime_type=revision.mime_type,
            original_url=f"/api/operations/media/assets/{output.id}/preview?expected_sha256={revision.sha256}",
        )
        text = f"generation_output_id: {output.id}\nasset_revision_id: {revision.id}"
        return f"Output {output.external_asset_id}", text, path, resource
