"""Migrate legacy Daily Note markdown blocks to outline paragraph line nodes.

Default mode is read-only dry-run. Apply with:

    venv\\Scripts\\python.exe scripts\\migrate_daily_markdown_to_outline.py --apply

Options:
    --dry-run             Preview changes without writing (default).
    --apply               Execute the migration and commit.
    --day YYYY-MM-DD      Filter target Daily notes to a specific day.
    --library-id UUID     Filter target Daily notes to a specific Docs library.
    --json                Emit machine-readable JSON report.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_env(env_file: Path | None = None) -> None:
    import os

    if env_file is not None and not env_file.is_file():
        raise FileNotFoundError(f".env file not found: {env_file}")
    try:
        from dotenv import dotenv_values
    except Exception:
        return
    candidates = [env_file] if env_file is not None else [Path.cwd() / ".env", ROOT / ".env"]
    for path in candidates:
        if path is not None and path.is_file():
            values = dotenv_values(path)
            for key, val in values.items():
                if val is None:
                    continue
                if env_file is not None:
                    os.environ[key] = val
                else:
                    os.environ.setdefault(key, val)
            break


async def run_migration(
    *,
    dry_run: bool,
    library_id: UUID | None = None,
    day: date | None = None,
    env_file: Path | None = None,
) -> dict[str, Any]:
    _load_env(env_file)
    from src.memory.database import DatabaseManager
    from src.services.daily_capture_service import DailyCaptureService

    manager = DatabaseManager(existing_only=True)
    try:
        async with manager.SessionLocal() as session:
            service = DailyCaptureService(session)
            report = await service.migrate_markdown_notes(
                dry_run=dry_run,
                library_id=library_id,
                day=day,
            )
            if dry_run:
                await session.rollback()
            else:
                await session.commit()
            return report
    finally:
        await manager.close()


def _format_human_report(report: dict[str, Any]) -> str:
    mode = "DRY-RUN" if report.get("dry_run") else "APPLY"
    lines = [
        f"=== Daily Markdown -> Outline Migration ({mode}) ===",
        f"Before markdown notes : {report.get('before_markdown_count', 0)}",
        f"Migrated              : {report.get('migrated_count', 0)}",
        f"Skipped               : {report.get('skipped_count', 0)}",
        f"After markdown notes  : {report.get('after_markdown_count', 0)}",
        f"Created line nodes    : {report.get('created_line_node_count', 0)}",
    ]
    items = report.get("items") or []
    if not items:
        lines.append("(No target markdown notes found)")
        return "\n".join(lines)
    lines.append("")
    for idx, item in enumerate(items, 1):
        lines.append(
            f"[{idx}] {item.get('status')} | day={item.get('day')} | node={item.get('node_id')} "
            f"| tags={item.get('preserved_tag_count', 0)} | links={item.get('preserved_link_count', 0)}"
        )
        lines.append(f"    original_title : {item.get('original_title')!r}")
        for line_info in item.get("lines") or []:
            indent = "  " * int(line_info.get("depth", 0))
            label = "<blank>" if line_info.get("is_blank") else line_info.get("title", "")
            lines.append(f"    -> {indent}{label}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert legacy Daily Note markdown blocks into outline line nodes."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Preview conversion without modifying the database (default).",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Apply conversion and commit changes.",
    )
    parser.add_argument(
        "--day",
        type=date.fromisoformat,
        default=None,
        help="Filter to a specific day (YYYY-MM-DD).",
    )
    parser.add_argument(
        "--library-id",
        type=UUID,
        default=None,
        help="Filter to a specific Docs library UUID.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output the structured report as JSON.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional .env file path for database connection settings.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dry_run = not args.apply
    report = asyncio.run(
        run_migration(
            dry_run=dry_run,
            library_id=args.library_id,
            day=args.day,
            env_file=args.env_file,
        )
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_human_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
