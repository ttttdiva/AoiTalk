"""Locate the ordinary Chrome installation of this machine."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def resolve_system_chrome() -> Path | None:
    """手動ログインやローカル取得に使う通常のChromeを探す。"""

    candidates: list[Path] = []
    if sys.platform == "win32":
        for env_name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_name)
            if base:
                candidates.append(
                    Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
                )
    elif sys.platform == "darwin":
        candidates.append(
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        )

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    for command in (
        "google-chrome",
        "google-chrome-stable",
        "chrome",
        "chromium",
        "chromium-browser",
    ):
        executable = shutil.which(command)
        if executable:
            return Path(executable)
    return None
