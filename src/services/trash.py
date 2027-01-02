"""Where the workers' deletions go: a folder on the same drive, with the way back.

``rm``, ``del``, ``rmdir`` and ``Remove-Item`` of a worker's command come here through ``trash_shims``. Only the standard
library, because each such command starts this file as a program.
"""
from __future__ import annotations

import base64
from datetime import datetime
import fnmatch
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any, Iterable
import uuid

if __name__ == "__main__":
    # The standalone helper runs with -I -S from <home>/cache/trash-<digest>/.
    HOME_ROOT = Path(__file__).resolve().parents[2]
else:
    from src.runtime_paths import HOME_ROOT, SOURCE_ROOT

_ENTRY = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}\Z")
_CHECKOUT = re.compile(r".+[\\/](?:temp[\\/]kanban-worktrees|\.local[\\/]worktrees)[\\/][^\\/]+", re.IGNORECASE)
_JOB_TEMP = re.compile(r".+[\\/](?:jobs[\\/]_tmp|data[\\/]aoidots)[\\/].+", re.IGNORECASE)
_BUILT = {"node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".gradle", ".kotlin", ".pytest_cache", ".mypy_cache",
          ".ruff_cache", ".vite", ".turbo", ".next", "coverage"}
_sizes: dict[tuple[str, int], int] = {}


class NotMoved(OSError):
    """It is still where it was."""


def _drive(path: str | Path) -> str:
    return os.path.splitdrive(str(path))[0].casefold()


def homes() -> dict[str, Path]:
    """The folder of each drive. A move inside one drive takes no time and no space."""
    if fixed := os.environ.get("AOITALK_TRASH_HOME"):
        return {_drive(fixed): Path(fixed)}
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    return {_drive(local): Path(local) / "AoiTalk/trash", _drive(HOME_ROOT): HOME_ROOT / "artifacts/trash"}


def _home(path: Path) -> Path:
    drive = _drive(path)
    if found := homes().get(drive):
        return found
    if os.name == "nt" and not re.fullmatch(r"[a-z]:", drive):
        raise NotMoved(f"ネットワークの場所などは、ゴミ箱へ移せません: {path}")
    return Path((drive or "") + os.sep) / "AoiTalk-trash"


def _long(path: str | Path) -> str:
    text = str(path)
    return "\\\\?\\" + text if os.name == "nt" and len(text) > 240 and not text.startswith("\\\\") else text


def _is_link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _remove(path: str) -> None:
    def retry(remove, target, error):
        if isinstance(error, FileNotFoundError):
            return
        if not isinstance(error, PermissionError):
            raise error
        os.chmod(target, stat.S_IWRITE)
        remove(target)

    if _is_link(path):
        (os.rmdir if os.path.isjunction(path) else os.unlink)(path)
        return
    if os.path.isdir(path):
        shutil.rmtree(path, onexc=retry)
        return
    try:
        os.unlink(path)
    except PermissionError as exc:
        retry(os.unlink, path, exc)


def built(name: str | Path) -> bool:
    """Whether a build or an installation makes this again."""
    return not _BUILT.isdisjoint(Path(name).parts) or str(name).endswith(".pyc")


def _made_again(path: Path, own: Iterable[str]) -> bool:
    """What a build made in this work's own checkout, and this work's own temporary files. A file such as ``.env`` is
    ignored by Git too, but nothing brings it back."""
    for place in own:
        root = Path(os.path.realpath(place))
        if root not in path.parents:
            continue
        if _JOB_TEMP.fullmatch(str(root)):
            return True
        if _CHECKOUT.fullmatch(str(root)) and built(path.relative_to(root)) and (root / ".git").exists() and subprocess.run(
                ["git", "-C", str(root), "check-ignore", "-q", "--", str(path)], capture_output=True, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0:
            return True
    return False


def put(paths: Iterable[str | Path], *, work: str = "", command: str = "", own: Iterable[str] = ()) -> tuple[list[str], list[str]]:
    """Move these away. The entries they are in now, one for each drive, and what could not be moved and why."""
    entries: dict[Path, tuple[Path, dict[str, Any]]] = {}
    failed: list[str] = []
    for given in paths:
        text = os.path.abspath(str(given))
        try:
            if not os.path.lexists(_long(text)):
                raise NotMoved(f"ありません: {given}")
            # The name itself, not what a link points to. Only the folder above decides the drive.
            path = Path(os.path.realpath(os.path.dirname(text))) / os.path.basename(text)
            if not path.name:
                raise NotMoved(f"ドライブを丸ごと移すことはできません: {given}")
            home = _home(path)
            if any(place == path or path in place.parents or place in path.parents for place in {home, *homes().values()}):
                raise NotMoved(f"ゴミ箱の中と、ゴミ箱を含むフォルダは移せません: {given}")
            if _made_again(path, own):
                _remove(_long(path))
                continue
            entry, meta = entries.setdefault(home, (home / f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}", {
                "at": datetime.now().astimezone().isoformat(timespec="seconds"), "work": work, "command": command[:2000], "items": []}))
            place = entry / str(len(meta["items"])) / path.name
            os.makedirs(_long(place.parent))
            meta["items"].append({"from": str(path), "folder": os.path.isdir(_long(path)) and not _is_link(_long(path))})
            _write(entry, meta)  # Before the move: a stop in between must not leave a thing without its way back.
            try:
                os.rename(_long(path), _long(place))
            except OSError:
                meta["items"].pop()
                os.rmdir(_long(place.parent))
                if meta["items"]:
                    _write(entry, meta)
                else:
                    _remove(_long(entry))
                    entries.pop(home)
                raise
        except OSError as exc:
            failed.append(str(exc) if isinstance(exc, NotMoved) else f"移せませんでした: {given}（{exc.strerror or exc}）")
    return [entry.name for entry, _ in entries.values()], failed


def _write(entry: Path, meta: dict[str, Any]) -> None:
    part = entry / "meta.part"
    part.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf8")
    os.replace(part, entry / "meta.json")


def _size(path: str) -> int:
    if _is_link(path) or not os.path.isdir(path):
        return os.lstat(path).st_size
    total = 0
    with os.scandir(path) as found:
        for item in found:
            try:
                total += _size(item.path) if item.is_dir(follow_symlinks=False) and not item.is_junction() else item.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def entries() -> list[dict[str, Any]]:
    """Newest first, each with its size."""
    found = []
    places = {*homes().values(), *(Path(f"{letter}:\\AoiTalk-trash") for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ")} if os.name == "nt" else homes().values()
    for home in places:
        if not home.is_dir():
            continue
        for entry in home.iterdir():
            if not _ENTRY.fullmatch(entry.name):
                continue
            try:
                meta = json.loads((entry / "meta.json").read_text(encoding="utf8"))
                key = str(entry), (entry / "meta.json").stat().st_mtime_ns
                if key not in _sizes:  # Only read here: a command may still be adding to it.
                    _sizes[key] = sum(_size(_long(place)) for place in entry.iterdir() if place.is_dir())
                found.append({"at": str(meta["at"]), "work": str(meta.get("work") or ""), "items": [{"from": str(item["from"])} for item in meta["items"]],
                              "size": _sizes[key], "id": entry.name, "place": str(entry)})
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return sorted(found, key=lambda item: item["id"], reverse=True)


def _entry(ident: str) -> tuple[Path, dict[str, Any]]:
    for item in entries():
        if item["id"] == ident:
            return Path(item["place"]), item
    raise LookupError("ゴミ箱に見つかりません")


def _clashes(source: str, back: str) -> list[str]:
    if not os.path.lexists(back):
        return []
    if not all(os.path.isdir(path) and not _is_link(path) for path in (source, back)):
        return [back]
    return [clash for name in os.listdir(source) for clash in _clashes(os.path.join(source, name), os.path.join(back, name))]


def _bring_back(source: str, back: str) -> None:
    if not os.path.lexists(back):
        os.makedirs(os.path.dirname(back), exist_ok=True)
        os.rename(source, back)
        return
    for name in os.listdir(source):  # The folder is there again. What belongs in it goes beside what it holds now.
        _bring_back(os.path.join(source, name), os.path.join(back, name))
    os.rmdir(source)


def restore(ident: str) -> list[str]:
    """Back to where each was. What stands there now is never overwritten."""
    entry, meta = _entry(ident)
    moves = [(_long(entry / str(number) / Path(item["from"]).name), _long(item["from"])) for number, item in enumerate(meta["items"])]
    if lost := [back for source, back in moves if not os.path.lexists(source) and not os.path.lexists(back)]:
        raise FileNotFoundError("ゴミ箱の中に見つからない物があります: " + "、".join(lost[:5]))
    moves = [move for move in moves if os.path.lexists(move[0])]
    if taken := [clash for move in moves for clash in _clashes(*move)]:
        raise FileExistsError("元の場所に同じ名前の物があります: " + "、".join(taken[:5]))
    for move in moves:
        _bring_back(*move)
    for place in entry.iterdir():
        if place.is_dir():
            os.rmdir(place)  # It fails where something is left that the record does not name.
    _remove(_long(entry))
    return [item["from"] for item in meta["items"]]


def erase(idents: Iterable[str]) -> None:
    """For good. Only the owner asks for this, on the screen."""
    places = {item["id"]: item["place"] for item in entries()}
    for ident in idents:
        if place := places.get(ident):
            _remove(_long(place))


@lru_cache(maxsize=1)
def _helpers(source: Path, home: Path) -> Path:
    """KT and CLI sessions keep these paths even after their original checkout is retired."""
    services = source / "src/services"
    if source == home:
        return services
    files = [services / "trash.py", services / "process_guard.py", *sorted((services / "trash_shims").iterdir())]
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    target = home / "cache" / f"trash-{digest.hexdigest()}"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            (Path(tmp) / "trash_shims").mkdir()
            for path in files:
                shutil.copy(path, Path(tmp) / path.relative_to(services))
            try:
                Path(tmp).rename(target)
            except OSError:
                if not target.is_dir():
                    raise
    return target


def process_guard_file() -> Path:
    """The copy of ``process_guard.py`` for the programs that run it themselves."""
    return _helpers(SOURCE_ROOT, HOME_ROOT) / "process_guard.py"


def environment(work: str = "", own: Iterable[str] = ()) -> dict[str, str]:
    """What makes a worker's Bash send its ``rm`` here."""
    tools = _helpers(SOURCE_ROOT, HOME_ROOT)
    shims = tools / "trash_shims"
    return {
        "AOITALK_PYTHON": sys.executable, "AOITALK_TRASH": str(tools / "trash.py"),
        "AOITALK_TRASH_WORK": work, "AOITALK_TRASH_OWN": os.pathsep.join(map(str, own)),
        "AOITALK_DEL": f'"{shims / "del.cmd"}"' if " " in str(shims) else str(shims / "del.cmd"),
        "BASH_ENV": (shims / "bash_env.sh").as_posix(),
        # A shell that starts with a PATH of its own still takes a function from here.
        "BASH_FUNC_rm%%": '() { "$AOITALK_PYTHON" -I -S "$AOITALK_TRASH" rm < <(printf "%s\\0" "$@"); }',
    }


BASH_HOW_TO = "要らなくなった物は rm で消してください（ゴミ箱へ移り、後で戻せます）。PowerShell や cmd、Python で消した物は戻せません。"


def how_to() -> str:
    """For a worker whose own shell AoiTalk cannot reach."""
    helper = _helpers(SOURCE_ROOT, HOME_ROOT) / "trash.py"
    return (f"要らなくなった物は、消す代わりに `& '{sys.executable}' -I '{helper}' put <パス>` で"
            "ゴミ箱へ移してください（後で戻せます）。確認は要りません。")


_CMD = re.compile(
    r"""(\bif\s+(?:/i\s+)?(?:not\s+)?(?:exist\s+(?:"[^"]*"|\S+)|(?:defined|errorlevel)\s+\S+|(?:"[^"]*"|[^\s="]+)\s*==\s*(?:"[^"]*"|\S+))\s+\(?\s*@?"""
    r"""|^\s*@?|[&|(]\s*@?|\b(?:do|else)\s+\(?\s*@?)(?:(del|erase)|(rd|rmdir)(?=[^&|)\r\n]*/s\b))(?=[\s/"])|\^.|"[^"]*\"""", re.IGNORECASE)


def cmd_line(command: str) -> str:
    """``del`` and ``rd /s`` are inside cmd.exe itself, so the program for them stands in their place. ``rd`` without
    ``/s`` only takes an empty folder or a link."""
    return _CMD.sub(lambda found: found[0] if found[1] is None else f"{found[1]}call %AOITALK_DEL% {'del' if found[2] else 'rd'}", command)


def powershell_line(command: str) -> str:
    profile = str(_helpers(SOURCE_ROOT, HOME_ROOT) / "trash_shims/profile.ps1").replace("'", "''")
    return f"Invoke-Expression ([IO.File]::ReadAllText('{profile}')); {command}"


def _unix(path: str) -> str:
    if os.name != "nt" or not path.startswith("/"):
        return path
    if found := re.match(r"/([a-zA-Z])(?=/|$)(.*)", path, re.DOTALL):
        return f"{found[1].upper()}:{found[2] or '/'}"
    return os.environ.get("TEMP", "") + path[4:] if re.match(r"/tmp(?=/|$)", path) else path


def _rm(arguments: list[str]) -> tuple[list[str], list[str]]:
    paths, flags, plain = [], "", False
    for argument in arguments:
        if not plain and argument == "--":
            plain = True
        elif not plain and argument.startswith("-") and len(argument) > 1:
            known = {"--recursive": "r", "--force": "f", "--dir": "d", "--verbose": "", "--one-file-system": "", "--preserve-root": ""}
            flag = known.get(argument, argument if argument.startswith("--") else argument[1:])
            if set(flag) - set("rRfdvi"):
                return [], [f"rm: 使えない指定です: {argument}"]
            flags += flag
        else:
            paths.append(_unix(argument))
    problems, chosen = [], []
    for path in paths:
        if not os.path.lexists(path):
            if "f" not in flags:
                problems.append(f"rm: cannot remove '{path}': No such file or directory")
        elif os.path.isdir(path) and not _is_link(path) and not set(flags) & set("rR") and ("d" not in flags or os.listdir(path)):
            problems.append(f"rm: cannot remove '{path}': {'Directory not empty' if 'd' in flags else 'Is a directory'}")
        else:
            chosen.append(path)
    return chosen, problems


def _del(arguments: list[str]) -> tuple[list[str], list[str]]:
    kind, names, deep, wanted = arguments[0], [], False, []
    for argument in arguments[1:]:
        if re.fullmatch(r"(?:/[a-z](?::?[-a-z]*)?)+", argument, re.IGNORECASE):
            deep = deep or "/s" in argument.lower()
            if found := re.search(r"/a:?((?:-?[rhsail])*)", argument, re.IGNORECASE):
                wanted = [(letter.lower(), not minus) for minus, letter in re.findall(r"(-?)([rhsail])", found[1], re.IGNORECASE)] or [("", True)]
        else:
            names.append(argument)
    chosen: list[str] = []
    problems: list[str] = []
    bits = {"r": stat.FILE_ATTRIBUTE_READONLY, "h": stat.FILE_ATTRIBUTE_HIDDEN, "s": stat.FILE_ATTRIBUTE_SYSTEM,
            "a": stat.FILE_ATTRIBUTE_ARCHIVE, "i": stat.FILE_ATTRIBUTE_NOT_CONTENT_INDEXED, "l": stat.FILE_ATTRIBUTE_REPARSE_POINT, "": 0}

    def fits(path: str) -> bool:
        has = os.lstat(path).st_file_attributes
        return all(bool(has & bits[letter]) == on for letter, on in wanted if letter) if wanted else not has & (bits["h"] | bits["s"])

    for name in names:
        if kind == "rd":
            found = [name] if os.path.lexists(name) else []
        else:
            folder, pattern = (name, "*") if os.path.isdir(name) else os.path.split(name)
            match = re.compile(fnmatch.translate(("*" if pattern == "*.*" else pattern).replace("[", "[[]")), re.IGNORECASE).fullmatch
            found = []
            for place, folders, files in os.walk(folder or "."):  # It does not follow a link or a junction.
                found += [path for file in files if match(file) and fits(path := os.path.join(place, file))]
                if not deep:
                    break
        chosen += found
        if not found:
            problems.append(f"見つかりません: {name}")
    return list(dict.fromkeys(chosen)), problems


def main(arguments: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf8", errors="replace")
    action, rest = arguments[0], arguments[1:]
    if action == "rm":
        chosen, problems = _rm(sys.stdin.buffer.read().decode("utf8", "surrogateescape").split("\0")[:-1])
    elif action in ("del", "rd"):
        chosen, problems = _del(arguments)
    elif action == "put64":  # Windows PowerShell pipes plain ASCII only.
        chosen, problems = base64.b64decode(sys.stdin.read()).decode("utf8").split("\0"), []
    elif action == "put":
        chosen, problems = rest, []
    else:
        raise SystemExit("put、rm、del、rd のどれかを指定してください")
    own = [place for place in os.environ.get("AOITALK_TRASH_OWN", "").split(os.pathsep) if place]
    work = os.environ.get("AOITALK_TRASH_WORK", "")
    if not work:  # Several works share one runtime. The checkout that the command stands in tells which it is.
        here = Path.cwd()
        for place in (here, *here.parents):
            if _CHECKOUT.fullmatch(str(place)):
                own.append(str(place))
                work = place.name
                break
    _, failed = put(chosen, work=work, command=" ".join([action, *rest]), own=own)
    for line in [*problems, *failed]:
        print(line, file=sys.stderr)
    return int(bool(problems or failed))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
