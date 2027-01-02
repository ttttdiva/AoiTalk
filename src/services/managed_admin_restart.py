"""Launch the canonical restart operator outside the backend's Windows job.

The already authenticated request is handed to the worker over stdin only.
No credentials are added to argv, environment, status responses or log files.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


AUTH_HEADERS = ("cookie", "authorization", "x-internal-auth", "x-forwarded-user")
STAGES = {
    "pre": "事前確認",
    "build": "実行世代の検証・ビルド",
    "gate": "起動ゲート",
    "reserve": "再起動予約",
    "drain": "処理を終了しています（必要なら強制再起動）",
    "stop": "サービス停止",
    "swap": "実行世代の選択",
    "start": "サービス起動",
    "verify": "起動確認",
    "done": "完了",
}


def managed_restart_enabled() -> bool:
    return os.name == "nt" and (
        os.environ.get("AOITALK_UNIFIED_CONSOLE") == "1"
        or os.environ.get("AOITALK_SUPERVISED_STARTUP", "").lower() in {"1", "true"}
    )


@dataclass
class ManagedRestart:
    process: Any
    log_path: Path

    def status(self) -> dict[str, Any]:
        stage = "pre"
        # The worker writes JSON progress to a private local log. Only known
        # stage labels are exposed; stdout/stderr may contain diagnostic data.
        try:
            with self.log_path.open("rb") as log:
                log.seek(0, 2)
                log.seek(max(0, log.tell() - 32768))
                lines = log.read().splitlines()
            for line in reversed(lines):
                try:
                    item = json.loads(line)
                except (UnicodeError, ValueError):
                    continue
                if isinstance(item, dict) and item.get("stage") in STAGES:
                    stage = item["stage"]
                    break
        except OSError:
            pass
        code = self.process.poll()
        return {
            "state": "running" if code is None else "done" if code == 0 else "failed",
            "stage": stage,
            "message": STAGES[stage],
            "exit_code": code,
        }


def launch_managed_restart(
    project_root: Path, boot_id: str, headers: Mapping[str, str]
) -> ManagedRestart:
    from src.runtime_paths import home_for

    project_root = home_for(project_root)
    script = project_root / "scripts" / "restart_aoitalk.py"
    if not script.is_file():
        raise OSError("Canonical restart operator is missing")
    auth = {key: headers[key] for key in AUTH_HEADERS if headers.get(key)}
    if not auth:
        raise ValueError("Authenticated restart context is missing")
    payload = json.dumps({"boot_id": boot_id, "headers": auth}, ensure_ascii=True).encode()
    if len(payload) > 65536:
        raise ValueError("Restart request is too large")
    log_path = project_root / "logs" / "maintenance" / "admin-restart.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # The Windows supervisor closes the backend job on exit. BREAKAWAY_OK
    # is explicitly configured there; the restart operator must survive it.
    # Fail closed if Windows refuses to create the independent process.
    flags = (
        getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    )
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-B", "-u", str(script), "--web-request"],
            cwd=str(project_root),
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            close_fds=True,
        )
        try:
            assert process.stdin is not None
            with process.stdin as pipe:
                pipe.write(payload)
        except BaseException:
            process.kill()
            process.wait(timeout=5)
            raise
    return ManagedRestart(process, log_path)
