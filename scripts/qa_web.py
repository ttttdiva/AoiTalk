"""Show a checkout's WebUI on the running AoiTalk, already signed in as the QA account.

    python scripts/qa_web.py [--checkout PATH] [--minutes 60]

The browser needs no sign-in, so whoever checks the screen never sees or types the password. The address is
printed on one line. It stops after the given time, or when the process ends.
"""
from __future__ import annotations

import argparse
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parents[1]


def main_checkout(folder: Path) -> Path:
    """Where the untracked sign-in file is: the repository's own folder, also when asked from a worktree."""
    common = subprocess.run(["git", "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent


def session_cookie(api: str, credentials: dict[str, str | None]) -> str:
    username, password = (credentials.get(f"AOITALK_QA_ADMIN_{name}") for name in ("USERNAME", "PASSWORD"))
    if not username or not password:
        raise SystemExit("QA用のログイン情報がありません(.env.qa-login)。")
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
    request = urllib.request.Request(api + "/api/auth/login", json.dumps({"username": username, "password": password}).encode(),
                                     {"Content-Type": "application/json"})
    try:
        opener.open(request, timeout=30).close()
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"QA用のアカウントでログインできませんでした(HTTP {exc.code})。") from None
    except OSError:
        raise SystemExit(f"AoiTalk に接続できませんでした({api})。") from None
    if not (cookies := "; ".join(f"{item.name}={item.value}" for item in jar)):
        raise SystemExit("ログインの返事にセッションがありませんでした。")
    return cookies


def end_with_us(server: subprocess.Popen) -> object:
    """The screen is signed in, so it never outlives this process, also when that is killed. Keep what this returns."""
    if os.name != "nt":
        return None
    sys.path.insert(0, str(HERE))
    import ctypes

    from src.shared_local_runtime import windows_job as win

    kernel, limits = win._kernel32(), win._ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = win.KILL_ON_JOB_CLOSE
    job = kernel.CreateJobObjectW(None, None)
    if not (job and kernel.SetInformationJobObject(job, win.EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, int(server._handle))):
        server.kill()
        raise SystemExit("確認用の画面を、終わる時に必ず閉じる形で起動できませんでした。")
    return job


def main() -> int:
    from dotenv import dotenv_values

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checkout", type=Path, default=HERE, help="確認する変更がある作業ツリー")
    parser.add_argument("--api", default="http://127.0.0.1:3000", help="動いている AoiTalk")
    parser.add_argument("--minutes", type=float, default=60, help="自動で終わるまでの時間")
    options = parser.parse_args()
    web = options.checkout.resolve() / "apps/web"
    cookie = session_cookie(options.api.rstrip("/"), dotenv_values(main_checkout(HERE) / ".env.qa-login", interpolate=False))
    if not (web / "node_modules/vite/bin/vite.js").is_file():
        subprocess.run([shutil.which("pnpm") or "pnpm", "install", "--frozen-lockfile", "--prefer-offline"], cwd=web, check=True,
                       stdout=sys.stderr)
    server = subprocess.Popen(["node", "node_modules/vite/bin/vite.js"], cwd=web, text=True, encoding="utf8", errors="replace",
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              env={**os.environ, "AOITALK_API_ORIGIN": options.api, "AOITALK_QA_COOKIE": cookie, "NO_COLOR": "1"})
    held = end_with_us(server)  # noqa: F841 - the system closes it when this process ends
    timer = threading.Timer(options.minutes * 60, server.kill)
    timer.daemon = True
    timer.start()
    shown = False
    try:
        for line in server.stdout:
            line = re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip().replace(cookie, "")
            if found := re.search(r"http://127\.0\.0\.1:\d+", line):
                if not shown:
                    print(f"QA画面(ログイン済み): {found[0]}/", flush=True)
                shown = True
            elif line:
                print(line, flush=True)
        return server.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        timer.cancel()
        server.kill()


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf8", errors="replace")
    raise SystemExit(main())
