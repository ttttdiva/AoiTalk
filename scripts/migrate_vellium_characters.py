"""Prepare existing characters for the Vellium engine (owner engine layer and character profiles).

Dry-run by default: prints the inventory (characters by type, voice/portrait coverage,
sessions per chat mode), the planned layer rows and the owners skipped because their
stored binding copies disagree. ``--apply`` inserts the planned rows in one transaction
and writes a rollback receipt; ``--rollback RECEIPT`` deletes only those rows that the
owner has not changed since. Characters, conversations, bindings, voices and portraits
are never modified. Apply to the production database only on the owner's instruction.

    venv\\Scripts\\python.exe scripts\\migrate_vellium_characters.py [--owner ID] [--enable-new-chats]
        [--apply --receipt FILE | --rollback FILE] [--env-file FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def summary(planned: dict) -> dict:
    """Never print the encrypted layer contents."""
    return {
        "version": planned["version"], "inventory": {k: v for k, v in planned["inventory"].items() if k != "talks"},
        "owners": len(planned["inventory"]["talks"]),
        "actions": [{k: v for k, v in item.items() if k != "value"} for item in planned["actions"]],
        "conflicts": planned["conflicts"],
    }


async def run(args) -> dict:
    from dotenv import load_dotenv

    load_dotenv(Path(args.env_file))
    from src.memory.database import DatabaseManager
    from src.services.character_engine import migration

    manager = DatabaseManager(existing_only=True)
    try:
        async with manager.SessionLocal() as db, db.begin():
            if args.rollback:
                receipt = json.loads(Path(args.rollback).read_text(encoding="utf-8"))
                return {"rollback": await migration.rollback(db, receipt["created"])}
            planned = await migration.plan(db, owner=args.owner, enable_new_chats=args.enable_new_chats)
            result = {**summary(planned), "applied": False}
            if args.apply:
                created = await migration.apply(db, planned)
                Path(args.receipt).write_text(json.dumps(
                    {"version": migration.VERSION, "created": created}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
                result.update(applied=True, created=len(created))
            return result
    finally:
        await manager.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--owner", help="対象の会話所有者ID（省略時は全員）")
    parser.add_argument("--enable-new-chats", action="store_true",
                        help="新しいロールプレイの会話で Vellium を最初から有効にする（作成する層だけ）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="計画した層を作成する（既定は確認のみ）")
    mode.add_argument("--rollback", help="apply が書いた受領書のパス")
    parser.add_argument("--receipt", help="apply の受領書の書き出し先")
    parser.add_argument("--env-file", default=str(ROOT / ".env"), help="接続設定（既定はリポジトリの .env）")
    args = parser.parse_args()
    if args.apply and not args.receipt:
        parser.error("--apply には --receipt が必要です")
    result = asyncio.run(run(args))
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
