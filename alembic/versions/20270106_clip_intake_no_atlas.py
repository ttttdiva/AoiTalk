"""クリップ受付から MediaAtlas 案内・ヒントを取り除くデータ移行。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270106_clip_intake_no_atlas"
down_revision = "20270105_card_skills"
branch_labels = None
depends_on = None

_META_AAD = "personal_clip_intake_records.destination_meta_json"
_OLD_GUIDANCE = (
    "画像・動画の保存はMediaAtlasの「作品URL取り込み」画面下部の画像アップロードから直接行ってください。"
)


def _clean_reason(raw: object) -> str:
    text = str(raw or "").replace(_OLD_GUIDANCE, "")
    text = text.replace("MediaAtlasへ案内します", "Docsへ振り分けます")
    text = text.strip(" \t\r\n。")
    return text or "振り分け先を確認してください"


def _clean_meta(meta: object) -> object:
    if not isinstance(meta, dict):
        return meta
    cleaned = dict(meta)
    cleaned.pop("media_atlas_redirect", None)
    cleaned.pop("guidance", None)
    proposal = cleaned.get("proposal")
    if isinstance(proposal, dict):
        updated_proposal = dict(proposal)
        updated_proposal["route_kind"] = "docs"
        cleaned["proposal"] = updated_proposal
    return cleaned


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())

    if "personal_clip_intake_records" in existing:
        rows = bind.execute(
            sa.text(
                """
                SELECT id, reason, destination_meta_json
                FROM personal_clip_intake_records
                WHERE status = 'needs_review'
                  AND (
                    route_kind IN ('media', 'media_atlas', 'media_atlas_redirect')
                    OR review_reason = 'media_atlas_redirect'
                  )
                ORDER BY id
                """
            )
        ).mappings().all()

        if rows:
            from src.security.field_crypto import (
                decrypt_json_value_if_needed,
                encrypt_json_value,
                is_encrypted_value,
            )

            update_stmt = sa.text(
                """
                UPDATE personal_clip_intake_records
                SET route_kind = 'docs',
                    sub_kind = '',
                    review_reason = 'low_confidence',
                    destination_label = '要確認',
                    reason = :reason,
                    destination_meta_json = :destination_meta_json,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = :id
                """
            ).bindparams(sa.bindparam("destination_meta_json", type_=sa.JSON()))

            for row in rows:
                raw_meta = row["destination_meta_json"]
                was_encrypted = is_encrypted_value(raw_meta)
                if was_encrypted:
                    decoded = decrypt_json_value_if_needed(raw_meta, aad=_META_AAD)
                else:
                    decoded = raw_meta
                cleaned_meta = _clean_meta(decoded)
                stored_meta = (
                    encrypt_json_value(cleaned_meta, aad=_META_AAD)
                    if was_encrypted
                    else cleaned_meta
                )
                bind.execute(
                    update_stmt,
                    {
                        "id": row["id"],
                        "reason": _clean_reason(row["reason"])[:1000],
                        "destination_meta_json": stored_meta,
                    },
                )

    if "personal_clip_intake_hints" in existing:
        bind.execute(
            sa.text(
                """
                DELETE FROM personal_clip_intake_hints
                WHERE route_kind IN ('media', 'media_atlas', 'media_atlas_redirect')
                """
            )
        )


def downgrade() -> None:
    pass
