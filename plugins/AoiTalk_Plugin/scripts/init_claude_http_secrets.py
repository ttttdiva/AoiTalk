"""Create owner-only credentials and the connector handoff for the Claude HTTP entry.

Never prints, accepts as arguments, or stores credentials in Git. Re-running keeps
existing credentials and rewrites only connector.txt.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aoitalk_plugin.http_server import MUSE_SLOTS, endpoint_path, read_secret_file  # noqa: E402

DEFAULT_ORIGIN = "https://nk-h01.f5.si"
ORIGIN_RE = re.compile(r"https://[a-z0-9.-]+\Z")


def _owner_only_acl(path: Path, *, directory: bool) -> None:
    import ntsecuritycon
    import win32api
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    try:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        win32api.CloseHandle(token)
    acl = win32security.ACL()
    flags = win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE if directory else 0
    acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, sid)
    win32security.SetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        None, None, acl, None,
    )


def _write_private(path: Path, contents: str, *, new: bool) -> None:
    if path.is_symlink():
        raise ValueError("secret file cannot be a symlink")
    if new:
        with path.open("x", encoding="ascii", newline="") as handle:
            handle.write(contents)
        _owner_only_acl(path, directory=False)
    else:
        _owner_only_acl(path, directory=False)
        path.write_text(contents, encoding="utf-8")


def initialize(state: Path, origin: str = DEFAULT_ORIGIN) -> Path:
    if not state.is_absolute():
        raise ValueError("state directory must be an absolute path")
    if not ORIGIN_RE.fullmatch(origin):
        raise ValueError("origin must be https://<host> with no path")
    state.mkdir(parents=True, exist_ok=True)
    directory = state / "secrets"
    if directory.is_symlink():
        raise ValueError("secret directory cannot be a symlink")
    directory.mkdir(exist_ok=True)
    _owner_only_acl(directory, directory=True)
    for name, factory in (("path.secret", lambda: secrets.token_hex(32)),
                          ("token.secret", lambda: secrets.token_urlsafe(48))):
        target = directory / name
        if not target.exists() and not target.is_symlink():
            _write_private(target, factory(), new=True)
    path_secret = read_secret_file(directory / "path.secret")
    bearer = read_secret_file(directory / "token.secret", token=True)
    handoff = directory / "connector.txt"
    text = (
        "Claude Remote MCP Connector - AoiTalk Plugin\n"
        "Connector name: AoiTalk Plugin\n"
        f"URL: {origin}{endpoint_path(path_secret)}\n"
        "Authentication setting: No sign in\n"
        "Request header name: Authorization\n"
        f"Request header value: Bearer {bearer}\n"
        "\n"
        "This grants AoiTalk task, Docs, Job and CLI-session writes as the configured AoiTalk identity.\n"
        "Keep this file private. Never paste it into a conversation.\n"
    )
    _write_private(handoff, text, new=not handoff.exists())
    return handoff


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument('--muse', action='store_true')
    parser.add_argument("--public-origin", default=DEFAULT_ORIGIN)
    args = parser.parse_args()
    if args.muse:
        directory = args.state_root / "secrets"
        if not directory.is_absolute() or directory.resolve() != directory:
            raise ValueError("invalid Muse secret directory")
        directory.mkdir(parents=True, exist_ok=True)
        _owner_only_acl(directory, directory=True)
        for slot in MUSE_SLOTS:
            target = directory / f"{slot}.secret"
            if not target.exists():
                _write_private(target, secrets.token_urlsafe(48), new=True)
            read_secret_file(target, token=True)
        return
    handoff = initialize(args.state_root, args.public_origin)
    print(f"Private connector instructions: {handoff}")


if __name__ == "__main__":
    main()
