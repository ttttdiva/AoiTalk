"""Register full-body portraits for existing characters from the reference library.

Dry-run by default: prints the match table (matched / ambiguous / unmatched /
folders without a character) as JSON. ``--apply`` normalizes the chosen images
to PNG, stores them in ``<data root>/character_portraits/<owner>/<sha256>.png``
and merges ``{character_id: sha256}`` into ``app_config_settings`` key
``character_portraits:<owner>``. The previous value is included in the output
for rollback. Characters are never created or modified.

    venv\\Scripts\\python.exe scripts\\register_character_portraits.py [--owner UUID] [--apply] [--report FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_SOURCE = Path(r"F:\AI\generated\image\10_Reference\05_Character")


async def _picker_icon_owner(db) -> UUID:
    from sqlalchemy import select

    from src.memory.models import AppConfigSetting
    from src.services.character_picker_icons import PICKER_ICONS

    keys = (
        await db.execute(
            select(AppConfigSetting.key).where(AppConfigSetting.key.like(PICKER_ICONS.settings_prefix + ":%"))
        )
    ).scalars().all()
    if len(keys) != 1:
        raise SystemExit(f"--owner を指定してください（picker icon の所有者が {len(keys)} 件）")
    return UUID(keys[0].split(":", 1)[1])


async def run(args) -> dict:
    from dotenv import load_dotenv

    load_dotenv(Path(args.env_file))
    from src.memory.database import DatabaseManager
    from src.services import character_portrait_import as importer
    from src.services.character_picker_icons import portrait_root

    source = Path(args.source)
    if not source.is_dir():
        raise SystemExit(f"参照フォルダがありません: {source}")
    manager = DatabaseManager(existing_only=True)
    try:
        async with manager.SessionLocal() as db:
            characters = await importer.load_characters(db)
            owner = UUID(args.owner) if args.owner else await _picker_icon_owner(db)
        matches, unused = importer.match_characters(characters, importer.library_folders(source))
        counts: dict[str, int] = {}
        for item in matches:
            counts[item.status] = counts.get(item.status, 0) + 1
        result: dict = {
            "owner": str(owner),
            "characters": len(characters),
            "counts": counts,
            "folders_without_character": unused,
            "matches": [item.report() for item in matches],
            "applied": False,
        }
        if args.apply:
            store = Path(portrait_root().root_path)
            outcome = await importer.apply_portraits(manager.SessionLocal, owner, matches, store)
            result.update(applied=True, settings_key=outcome["key"], previous=outcome["previous"],
                          registered=len(outcome["applied"]))
        return result
    finally:
        await manager.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--owner", help="画像を登録する利用者のID（省略時は picker icon の唯一の所有者）")
    parser.add_argument("--apply", action="store_true", help="画像を保存しDBへ登録する（既定は確認のみ）")
    parser.add_argument("--report", help="結果JSONの書き出し先")
    parser.add_argument("--env-file", default=str(ROOT / ".env"), help="接続設定（既定はリポジトリの .env）")
    args = parser.parse_args()
    result = asyncio.run(run(args))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
