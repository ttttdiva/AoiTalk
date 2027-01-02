"""新規セットアップの共通部品(標準ライブラリのみ)。

パスは常に「実機上の絶対POSIXパス」で扱い、ファイル操作の直前に Layout.real()
で実体へ写す。本番の CLI は写し先を指定できない(試験だけが prefix を使う)。
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

INSTALL_ROOT = "/opt/aoitalk"
CONFIG_ROOT = "/etc/aoitalk"
DATA_ROOT = "/var/lib/aoitalk"
WORK_ROOT = "/var/lib/aoitalk-setup"
COMPOSE_PROJECT = "aoitalk-enterprise"
ENV_PREFIX = "AOITALK_"

# どんな指定があっても、移動も削除もしない場所。
PROTECTED = frozenset(
    "/ /bin /boot /dev /etc /home /lib /lib64 /media /mnt /opt /proc /root /run /sbin /srv /sys"
    " /tmp /usr /var /var/lib /var/log /var/tmp".split()
)


class SetupError(Exception):
    """進めてはいけない状態。画面に出し、診断ファイルへ残して止める。"""

    def __init__(self, message: str, *, step: str = "", hint: str = ""):
        super().__init__(message)
        self.step = step
        self.hint = hint


@dataclass(frozen=True)
class Layout:
    prefix: str = ""

    def real(self, path: str) -> Path:
        if not self.prefix:
            return Path(path)
        return Path(self.prefix) / path.lstrip("/")

    @property
    def production(self) -> bool:
        return not self.prefix


@dataclass
class Result:
    argv: list
    code: int
    stdout: str
    stderr: str


class Runner:
    """外部コマンドはすべてここを通す。失敗時の診断に直近の出力を残す。"""

    def __init__(self):
        self.history: list[dict] = []

    def run(self, argv, *, check=True, timeout=3600, cwd=None, env=None, step="") -> Result:
        argv = [str(part) for part in argv]
        started = time.time()
        try:
            done = subprocess.run(
                argv, capture_output=True, timeout=timeout, cwd=cwd, env=env,
                stdin=subprocess.DEVNULL, check=False,
            )
            result = Result(argv, done.returncode, _decode(done.stdout), _decode(done.stderr))
        except FileNotFoundError as error:
            result = Result(argv, 127, "", str(error))
        except subprocess.TimeoutExpired as error:
            result = Result(argv, 124, _decode(error.stdout or b""), f"timeout after {timeout}s")
        self.record(result, time.time() - started)
        if check and result.code != 0:
            tail = redact(result.stderr or result.stdout)[-800:]
            raise SetupError(f"コマンドが失敗しました (exit {result.code}): {' '.join(argv)}\n{tail}", step=step)
        return result

    def record(self, result: Result, seconds: float) -> None:
        self.history.append({
            "argv": [redact(part) for part in result.argv],
            "exit": result.code,
            "seconds": round(seconds, 1),
            "stdout_tail": redact(result.stdout)[-4000:],
            "stderr_tail": redact(result.stderr)[-4000:],
        })
        del self.history[:-30]


def _decode(data) -> str:
    if isinstance(data, str):
        return data
    return (data or b"").decode("utf-8", "replace")


SECRET_KEY_RE = re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|private[_-]?key|credential|cookie)")
_ASSIGN_RE = re.compile(
    r"(?i)([\w.\-]*(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|credential|cookie)[\w.\-]*\\?[\"']?\s*[=:]\s*)"
    r"(\"(?:\\.|[^\"\\])*\"|'[^']*'|\S+)"
)
_BEARER_RE = re.compile(r"(?i)(bearer\s+|authorization\\?[\"']?\s*[=:]\s*\\?[\"']?\w+\s+)\S+")
_URL_CRED_RE = re.compile(r"(\w+://)[^/\s:@]+:[^/\s@]+@")


def redact(text: str) -> str:
    text = _URL_CRED_RE.sub(r"\1***@", str(text))
    text = _BEARER_RE.sub(r"\1***", text)
    return _ASSIGN_RE.sub(r"\1***", text)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def digest_of(value) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_json(path: Path, *, what: str = ""):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise SetupError(f"{what or path.name} がありません: {path}") from None
    except (OSError, ValueError) as error:
        raise SetupError(f"{what or path.name} を読めません: {path}: {error}") from None


def write_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    """一時ファイルに書いてから置き換える。途中で切れた内容を残さない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, value) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def is_narrow(path: str) -> bool:
    return (
        path.startswith("/")
        and posixpath.normpath(path) == path
        and path not in PROTECTED
        and len([part for part in path.split("/") if part]) >= 2
        and not any(char in path for char in "\0\n\r*?")
    )


def within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def require_narrow(path: str, what: str) -> str:
    if not isinstance(path, str) or not is_narrow(path):
        raise SetupError(f"{what} は十分に深い絶対パスにしてください: {path!r}")
    return path


def assert_no_link(layout: Layout, path: str, what: str) -> None:
    """途中のどこにもシンボリックリンクがないことを確かめる。"""
    current = layout.real("/")
    for part in [part for part in path.split("/") if part]:
        current = current / part
        if current.is_symlink():
            raise SetupError(f"{what} の経路にシンボリックリンクがあります: {current}")
        if not current.exists():
            return


def tree_size(path: Path) -> int:
    if path.is_symlink() or not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def existing_parent(path: Path) -> Path:
    while not path.exists():
        path = path.parent
    return path


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(existing_parent(path)).free


def device_of(path: Path) -> int:
    return existing_parent(path).stat().st_dev


def human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024:
            return f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}TB"


def parse_env(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value
    return values


def render_env(base: str, overrides: dict[str, str]) -> str:
    """既存の行は順序を保って値だけ替え、無いキーは末尾へ足す。"""
    seen = set()
    lines = []
    for line in base.lstrip("\ufeff").splitlines():
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in overrides:
            lines.append(f"{key}={overrides[key]}")
            seen.add(key)
        else:
            lines.append(line)
    lines.extend(f"{key}={value}" for key, value in overrides.items() if key not in seen)
    return "\n".join(lines) + "\n"


@dataclass
class Context:
    layout: Layout
    runner: Runner
    work: str
    setup_dir: Path
    output: list = field(default_factory=list)
    work_ready: bool = False  # 作業場所として使えると確かめるまで、記録も診断も書かない

    def say(self, text: str = "") -> None:
        self.output.append(text)
        print(text, flush=True)

    def work_path(self, name: str) -> Path:
        return self.layout.real(self.work) / name

    def load(self, name: str, what: str = ""):
        return read_json(self.work_path(name), what=what or name)

    def save(self, name: str, value) -> None:
        write_json(self.work_path(name), value)

    def exists(self, name: str) -> bool:
        return self.work_path(name).exists()


def write_diagnosis(context: Context, command: str, error: BaseException) -> Path:
    """失敗の原因を追える1ファイルを残す。秘密らしい値は伏せる。"""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    folder = context.work_path("diagnostics")
    path = folder / f"failure-{stamp}.json"
    index = 1
    while path.exists():
        path = folder / f"failure-{stamp}-{index}.json"
        index += 1
    journal = None
    if context.exists("journal.json"):
        try:
            journal = context.load("journal.json")
        except SetupError:
            journal = "読めません"
    write_json(path, {
        "command": command,
        "step": getattr(error, "step", ""),
        "error": redact(f"{type(error).__name__}: {error}"),
        "hint": getattr(error, "hint", ""),
        "journal": journal,
        "commands": context.runner.history,
        "output_tail": [redact(line) for line in context.output[-60:]],
    })
    return path
