"""Bind a new Sakana Code promotional grant from the official browser flow."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# The official CLI prints this only on the browser login that claimed the grant.
# Do not relay arbitrary CLI diagnostics or accept granted amounts from argv.
_LOGIN_URL = re.compile(
    r"https://console\.sakana\.ai/cli-auth\?port=[0-9]{1,5}&state=[a-f0-9]{32}&host=[\w.%~-]*"
)
_GRANT = re.compile(
    r"\$10\.00 in credit granted\. Valid through (\d{4}-\d\d-\d\d \d\d:\d\d) UTC\."
)


async def login(home: Path) -> tuple[str, datetime]:
    from src.services.sakana_code_cli import cli_command

    proc = await asyncio.create_subprocess_exec(
        *cli_command(home, "login", "--browser"), cwd=home,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    grants = []
    try:
        async with asyncio.timeout(600):
            async for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").strip()
                if _LOGIN_URL.fullmatch(line):
                    print("5分以内にこの端末のブラウザでサインインしてください。", line, sep="\n", flush=True)
                match = _GRANT.fullmatch(line)
                if match:
                    grants.append(match[1])
            if await proc.wait() != 0 or len(grants) != 1:
                raise ValueError("missing grant")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()

    # Truncate to the start of the minute as shown by the CLI.
    expires = datetime.strptime(grants[0], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    if expires <= datetime.now(timezone.utc):
        raise ValueError("expired grant")
    vault = json.loads((home / ".sakana" / "credentials.json").read_text(encoding="utf-8"))
    key = vault["credentials"]["system/api_key"]
    if vault["version"] != 1 or not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key):
        raise ValueError("invalid credential")
    return key, expires


def connect(owner_user_id: str) -> str:
    from src.services.sakana_code_budget import _path, bind_grant, sakana_code_quota

    if not owner_user_id.strip():
        raise ValueError("missing owner")
    if _path().is_file():
        raise FileExistsError("already connected")
    temp = ROOT / "temp"
    temp.mkdir(exist_ok=True)
    if temp.resolve() != temp:
        raise ValueError("unexpected temp path")
    directory = TemporaryDirectory(prefix="sakana-login-", dir=temp)
    try:
        key, expires = asyncio.run(login(Path(directory.name)))
        bind_grant(owner_user_id.strip(), key, expires)
    finally:
        # WSL can briefly retain its Windows cwd after the Linux process exits.
        for retry in range(21):
            try:
                directory.cleanup()
                break
            except PermissionError:
                if retry == 20:
                    raise
                time.sleep(.1)
    return sakana_code_quota({})["reason"]


def web_owner() -> str:
    from src.app_config_store import load_app_config_snapshot_sync
    from src.memory.database import get_database_manager
    from src.services.sakana_web_transport import owner_id

    config = load_app_config_snapshot_sync(existing_database=get_database_manager(existing_only=True))
    return owner_id(config)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sakana Code の新規付与枠を AoiTalk に接続します。")
    parser.add_argument("--owner-user-id", help="利用者の AoiTalk ユーザー ID（省略時は Sakana Web の所有者）")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    try:
        reason = connect(args.owner_user_id if args.owner_user_id is not None else web_owner())
    except FileExistsError:
        raise SystemExit("Sakana Code の付与台帳は既に存在します。再登録は行いません。") from None
    except (Exception, KeyboardInterrupt):
        raise SystemExit("Sakana Code の接続に失敗しました。CLI、認証、新規 $10 付与、残高を確認してください。") from None
    print("Sakana Code の $10 付与を登録しました。共有上限は $9.50 です。", reason)


if __name__ == "__main__":
    main()
