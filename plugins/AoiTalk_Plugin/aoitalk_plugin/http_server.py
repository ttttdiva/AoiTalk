"""Streamable HTTP for Claude (private path, optional Bearer) and Muse (required Bearer).

Serves the same catalog as the stdio/Tunnel server through ``build_mcp_server``
on loopback only. Muse requests must carry the
exact ``Authorization: Bearer`` value. Secrets are read from an owner-only
directory and are never accepted as arguments or written to logs.
"""
from __future__ import annotations

import argparse
import hmac
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .runtime import prepare_runtime

PREFIX = "/aoitalk-mcp"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8784
PATH_SECRET_RE = re.compile(r"[0-9a-f]{64}\Z")


def validate_path_secret(value: str) -> str:
    if not isinstance(value, str) or not PATH_SECRET_RE.fullmatch(value):
        raise ValueError("invalid_path_secret")
    return value


def validate_token(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) < 32
        or any(ord(character) < 0x21 or ord(character) > 0x7E for character in value)
    ):
        raise ValueError("invalid_token")
    return value


def endpoint_path(path_secret: str) -> str:
    return f"{PREFIX}/{validate_path_secret(path_secret)}/mcp"


def _require_owner_only_acl(handle: Any) -> None:
    """Require the process user to own the object and be its only allowed SID."""
    try:
        import win32api
        import win32security

        process_token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
        try:
            current_sid = win32security.GetTokenInformation(process_token, win32security.TokenUser)[0]
            descriptor = win32security.GetSecurityInfo(
                handle,
                win32security.SE_FILE_OBJECT,
                win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
            )
            owner_sid = descriptor.GetSecurityDescriptorOwner()
            dacl = descriptor.GetSecurityDescriptorDacl()
            current = win32security.ConvertSidToStringSid(current_sid)
            if owner_sid is None or dacl is None or win32security.ConvertSidToStringSid(owner_sid) != current:
                raise ValueError("invalid_secret_acl")
            allow = {win32security.ACCESS_ALLOWED_ACE_TYPE, win32security.ACCESS_ALLOWED_OBJECT_ACE_TYPE}
            deny = {win32security.ACCESS_DENIED_ACE_TYPE, win32security.ACCESS_DENIED_OBJECT_ACE_TYPE}
            owner_allowed = False
            for index in range(dacl.GetAceCount()):
                ace = dacl.GetAce(index)
                if ace[0][0] in deny:
                    continue
                if ace[0][0] not in allow or win32security.ConvertSidToStringSid(ace[-1]) != current:
                    raise ValueError("invalid_secret_acl")
                owner_allowed = True
            if not owner_allowed:
                raise ValueError("invalid_secret_acl")
        finally:
            win32api.CloseHandle(process_token)
    except Exception:
        raise ValueError("invalid_secret_acl") from None


def read_secret_file(path: Path, *, token: bool = False) -> str:
    """Read a secret after checking the directory and file are owner-only and not reparse points."""
    win32api = None
    handles: list[Any] = []
    try:
        import win32api
        import win32con
        import win32file

        read_attributes = getattr(win32con, "FILE_READ_ATTRIBUTES", 0x80)
        directory = win32file.CreateFile(
            os.fspath(path.parent), win32con.READ_CONTROL | read_attributes, win32con.FILE_SHARE_READ, None,
            win32con.OPEN_EXISTING, win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS, None,
        )
        handles.append(directory)
        attributes = win32file.GetFileInformationByHandle(directory)[0]
        if not attributes & win32con.FILE_ATTRIBUTE_DIRECTORY or attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("invalid_secret_directory")
        _require_owner_only_acl(directory)
        handle = win32file.CreateFile(
            os.fspath(path), win32con.GENERIC_READ | win32con.READ_CONTROL | read_attributes, win32con.FILE_SHARE_READ,
            None, win32con.OPEN_EXISTING, win32file.FILE_FLAG_OPEN_REPARSE_POINT, None,
        )
        handles.append(handle)
        attributes = win32file.GetFileInformationByHandle(handle)[0]
        if attributes & (win32con.FILE_ATTRIBUTE_DIRECTORY | win32con.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("invalid_secret_file")
        _require_owner_only_acl(handle)
        _, contents = win32file.ReadFile(handle, 4097)
        if len(contents) > 4096:
            raise ValueError("invalid_secret_file")
        value = contents.decode("ascii").strip()
    except UnicodeError:
        raise ValueError("invalid_secret_file") from None
    except ValueError:
        raise
    except Exception:
        raise ValueError("invalid_secret_file") from None
    finally:
        if win32api is not None:
            for handle in reversed(handles):
                try:
                    win32api.CloseHandle(handle)
                except Exception:
                    pass
    return validate_token(value) if token else validate_path_secret(value)


async def _send_plain(send: Any, status: int, body: bytes) -> None:
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store, no-transform"),
        ],
    })
    await send({"type": "http.response.body", "body": body})


MUSE_PATH = "/aoitalk-muse/mcp"
MUSE_SLOTS = ("edge", "profile")


def guard(inner: Any, *, path: str, token: str | None = None, muse_dir: Path | None = None) -> Any:
    if muse_dir is not None:
        if path != MUSE_PATH or token is not None:
            raise ValueError("invalid Muse configuration")
    elif token is None or path == MUSE_PATH:
        raise ValueError("invalid Claude configuration")
    else:
        expected = f"Bearer {validate_token(token)}".encode("ascii")

    def authorized(values: list[bytes]) -> bool:
        if muse_dir is None:
            return not values or (len(values) == 1 and hmac.compare_digest(values[0], expected))
        if len(values) != 1:
            return False
        # Recheck owner-only files on every request so either slot can be revoked live.
        matched = False
        for slot in MUSE_SLOTS:
            try:
                secret = read_secret_file(muse_dir / f"{slot}.secret", token=True)
            except ValueError:
                continue
            matched |= hmac.compare_digest(values[0], b"Bearer " + secret.encode("ascii"))
        return matched

    async def guarded(scope: Mapping[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await inner(scope, receive, send)  # lifespan
            return
        if scope.get("path") != path or (muse_dir is not None and scope.get("query_string")):
            await _send_plain(send, 404, b"not found")
            return
        values = [value for key, value in scope.get("headers") or () if key.lower() == b"authorization"]
        if not authorized(values):
            await _send_plain(send, 401, b"unauthorized")
            return

        async def send_untransformed(message: Mapping[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", ()) if k.lower() != b"cache-control"]
                headers.append((b"cache-control", b"no-store, no-transform"))
                message = {**message, "headers": headers}
            await send(message)

        await inner(scope, receive, send_untransformed)

    return guarded


def build_app(path_secret: str, bearer_token: str, *, server: Any = None) -> Any:
    """Build the protected ASGI app around a fresh server with the canonical catalog."""
    path = endpoint_path(path_secret)
    validate_token(bearer_token)
    return guard(_transport(path, server), path=path, token=bearer_token)


def build_muse_app(directory: Path) -> Any:
    return guard(_transport(MUSE_PATH, None), path=MUSE_PATH, muse_dir=directory)


def _transport(path: str, server: Any) -> Any:
    from mcp.server.transport_security import TransportSecuritySettings

    from .aoitalk_plugin_server import build_mcp_server

    server = server if server is not None else build_mcp_server(include_openai_attachment=path != MUSE_PATH)
    return server.streamable_http_app(
        streamable_http_path=path,
        json_response=True,
        stateless_http=True,
        host=DEFAULT_HOST,
        # The public origin rewrites Host to 127.0.0.1; guard applies the connector policy.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the authenticated AoiTalk Plugin HTTP endpoint for Claude or Muse")
    parser.add_argument('--muse', action='store_true')
    parser.add_argument("--secret-dir", required=True, help="owner-only directory with connector credentials")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    secret_dir = Path(args.secret_dir)
    if not secret_dir.is_absolute():
        raise SystemExit("secret directory must be an absolute path")
    if args.host != DEFAULT_HOST:
        raise SystemExit("host must be 127.0.0.1")
    if not 1 <= args.port <= 65535:
        raise SystemExit("invalid port")
    prepare_runtime(service="muse" if args.muse else "claude")
    app = build_muse_app(secret_dir) if args.muse else build_app(read_secret_file(secret_dir / "path.secret"),
                    read_secret_file(secret_dir / "token.secret", token=True))

    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False, log_config=None)


if __name__ == "__main__":  # pragma: no cover
    main()
