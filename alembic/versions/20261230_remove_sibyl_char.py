"""エージェントモードのキャラクター選択廃止に伴い、既定アシスタント「シビュラ (project_manager)」を削除する。

- 共有キャラクター（shared_character_id IS NOT NULL）に連携している行は削除しない。
- シビュラ以外の assistant 種別キャラクターは削除しない。
- 既存の project_manager / シビュラ 紐付け会話は履歴を保ったまま character_name='' へ移行する。
- users.preferred_character / app_config_settings.global.default_character のシビュラ参照を解除する。
"""

from __future__ import annotations

import json
import logging

import sqlalchemy as sa
from alembic import op

revision = "20261230_remove_sibyl_char"
down_revision = "20261229_personal_clip_intake"
branch_labels = None
depends_on = None

logger = logging.getLogger(__name__)

_RETIRED_SLUGS_AND_NAMES = ("project_manager", "シビュラ")


def upgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())
    deleted_ids: list[str] = []

    if "characters" in existing_tables:
        shared_linked = bind.execute(
            sa.text(
                "SELECT id, name, slug FROM characters "
                "WHERE slug = 'project_manager' AND shared_character_id IS NOT NULL"
            )
        ).fetchall()
        if shared_linked:
            logger.warning(
                "Skipping deletion of shared-linked project_manager character(s): %s",
                [str(row[0]) for row in shared_linked],
            )

        deletable = bind.execute(
            sa.text(
                "SELECT id FROM characters "
                "WHERE slug = 'project_manager' AND shared_character_id IS NULL"
            )
        ).fetchall()
        deleted_ids = [str(row[0]) for row in deletable]

        if deleted_ids:
            bind.execute(
                sa.text(
                    "DELETE FROM characters "
                    "WHERE slug = 'project_manager' AND shared_character_id IS NULL"
                )
            )

    if "conversation_sessions" in existing_tables:
        bind.execute(
            sa.text(
                "UPDATE conversation_sessions "
                "SET character_name = '' "
                "WHERE character_name IN ('project_manager', 'シビュラ')"
            )
        )

    if "users" in existing_tables:
        bind.execute(
            sa.text(
                "UPDATE users "
                "SET preferred_character = NULL "
                "WHERE preferred_character IN ('project_manager', 'シビュラ')"
            )
        )

    if "app_config_settings" in existing_tables:
        row = bind.execute(
            sa.text("SELECT value FROM app_config_settings WHERE key = 'global'")
        ).fetchone()
        if row is not None and isinstance(row[0], dict):
            current_default = str(row[0].get("default_character") or "").strip()
            if current_default in _RETIRED_SLUGS_AND_NAMES:
                updated_global = dict(row[0])
                updated_global["default_character"] = ""
                bind.execute(
                    sa.text(
                        "UPDATE app_config_settings "
                        "SET value = CAST(:val AS jsonb) "
                        "WHERE key = 'global'"
                    ),
                    {"val": json.dumps(updated_global, ensure_ascii=False)},
                )

        if deleted_ids:
            icon_rows = bind.execute(
                sa.text(
                    "SELECT key, value FROM app_config_settings "
                    "WHERE key LIKE 'character_picker_icons:%' "
                    "   OR key LIKE 'character_portraits:%'"
                )
            ).fetchall()
            for key, val in icon_rows:
                if not isinstance(val, dict):
                    continue
                cleaned = {k: v for k, v in val.items() if k not in deleted_ids}
                if len(cleaned) != len(val):
                    bind.execute(
                        sa.text(
                            "UPDATE app_config_settings "
                            "SET value = CAST(:val AS jsonb) "
                            "WHERE key = :key"
                        ),
                        {"key": key, "val": json.dumps(cleaned, ensure_ascii=False)},
                    )


def downgrade() -> None:
    # Retired default character cleanup is intentionally not re-seeded on downgrade.
    pass
