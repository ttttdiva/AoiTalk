"""Isolated Sakana Code worker. Only the host's quota gate knows the API key.

WSL NAT cannot reach Windows loopback. Exchange one Responses request over
stdio with the host rather than exposing either HTTP listener to the LAN.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable

_BINARY_SHA256 = "b390271c4607f352429e266baf17d62640749fafa24747add6dc6a4b1fe3097c"
_LIMIT = 8 * 1024 * 1024


def _binary() -> Path:
    from src.runtime_paths import HOME_ROOT

    return Path(os.environ.get("AOITALK_SAKANA_CLI", HOME_ROOT / "cache/sakana-code/0.2.1/sakana"))


def cli_available() -> bool:
    path = _binary()
    if not path.is_absolute() or not path.is_file():
        return False
    if os.name == "nt":
        return bool(shutil.which("wsl.exe"))
    return sys.platform == "linux" and os.access(path, os.X_OK)


def _linux(path: Path) -> str:
    if os.name != "nt":
        return str(path)
    if len(path.drive) != 2 or not path.is_absolute():
        raise ValueError("Sakana Code requires a local drive")
    return "/mnt/" + path.drive[0].lower() + path.as_posix()[2:]


def cli_command(home: Path, *args: str) -> list[str]:
    if not cli_available():
        raise RuntimeError("Sakana Code CLI が未導入です")
    binary = _binary()
    with binary.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != _BINARY_SHA256:
            raise RuntimeError("Sakana Code 0.2.1 Linux x86_64 の検証に失敗しました")
    prefix = ["wsl.exe", "-d", "Ubuntu-22.04", "--exec"] if os.name == "nt" else []
    root = _linux(home)
    return [*prefix, "/usr/bin/env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "TZ=UTC",
            f"HOME={root}", f"SAKANA_HOME={root}/.sakana", f"TMPDIR={root}",
            "SAKANA_UPDATE_BASE_URL=http://127.0.0.1:1", _linux(binary), *args]


def _message_text(text: str) -> str:
    # A CLI session title is transport metadata. It must not become a Job
    # tool call or trailing data after a structured final answer.
    body, marker, tail = text.rstrip().rpartition("<!--pragma[@std/session-title]")
    if marker and tail.endswith("-->"):
        try:
            payload = json.loads(tail[:-3])
        except ValueError:
            return text
        if isinstance(payload, dict) and set(payload) == {"title"} and isinstance(payload["title"], str):
            return body.rstrip()
    return text


def _answer(data: bytes) -> str:
    messages = []
    complete = False
    for line in data.splitlines():
        event = json.loads(line)
        kind = event["type"]
        if complete or kind in ("error", "turn.failed"):
            raise ValueError("Sakana Code turn failed")
        if kind in ("item.started", "item.completed"):
            item = event["item"]
            if item["type"] not in ("agent_message", "reasoning"):
                raise ValueError("Sakana Code tool event rejected")
            if kind == "item.completed" and item["type"] == "agent_message":
                messages.append(_message_text(item["text"]))
        complete = kind == "turn.completed"
    if not complete or not messages or not messages[-1].strip():
        raise ValueError("Sakana Code turn incomplete")
    return messages[-1]


def _worker() -> None:
    """Linux side, run by isolated system Python without AoiTalk imports."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import secrets
    import threading

    key = secrets.token_hex(32)
    dispatched = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            # The pinned CLI includes the two model definitions.
            self.send_error(404)

        def do_POST(self):
            nonlocal dispatched
            length = int(self.headers.get("Content-Length", 0))
            if (self.path != "/v1/responses" or dispatched or not 0 < length <= _LIMIT
                    or self.headers.get("Authorization") != "Bearer " + key):
                self.send_error(403)
                return
            dispatched = True
            body = json.loads(self.rfile.read(length))
            body.pop("tools", None)
            print(json.dumps(body), flush=True)
            header = sys.stdin.buffer.readline()
            if not header:
                child.kill()
                return
            size = int(header)
            if not 0 < size <= _LIMIT:
                self.send_error(502)
                return
            response = sys.stdin.buffer.read(size)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    prompt = json.loads(sys.stdin.buffer.readline())
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        env = dict(os.environ, SAKANA_API_KEY=key, SAKANA_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1")
        with subprocess.Popen(sys.argv[1:], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                output, _ = child.communicate(prompt.encode(), timeout=600)
            finally:
                if child.poll() is None:
                    child.kill()
            if child.returncode or not dispatched:
                raise SystemExit(1)
            sys.stdout.buffer.write(output)


async def run_cli(model: str, prompt: str, send: Callable[[dict], Awaitable[bytes]]) -> str:
    from src.utils.subprocess_env import build_aoitalk_subprocess_env

    if model not in ("fugu-max", "sakana-namazu") or not prompt.strip():
        raise ValueError("Invalid Sakana Code invocation")
    from src.runtime_paths import HOME_ROOT

    root = HOME_ROOT / "temp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sakana-code-", dir=root) as folder:
        home = Path(folder)
        (home / ".git").mkdir()
        command = await asyncio.to_thread(cli_command, home, "exec", "--model", model, "--json",
                                          "--no-web-search", "--deny-network", "--permission-mode", "read-only", "-")
        index = command.index(_linux(_binary()))
        command[index:index] = ["/usr/bin/python3", "-IB", _linux(Path(__file__).resolve())]
        process = await asyncio.create_subprocess_exec(
            *command, cwd=home, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=_LIMIT, env=build_aoitalk_subprocess_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            process.stdin.write(json.dumps(prompt).encode() + b"\n")
            await process.stdin.drain()
            body = json.loads(await asyncio.wait_for(process.stdout.readline(), 45))
            if body["model"] != model or body["input"][-1] != {"role": "user", "content": prompt}:
                raise ValueError("Sakana Code request mismatch")
            data = await send(body)
            if not 0 < len(data) <= _LIMIT:
                raise ValueError("Invalid Sakana Code response size")
            process.stdin.write(str(len(data)).encode() + b"\n" + data)
            await process.stdin.drain()
            output, _ = await asyncio.wait_for(process.communicate(), 30)
            if process.returncode:
                raise RuntimeError("Sakana Code CLI failed")
            return _answer(output)
        finally:
            if process.returncode is None:
                process.stdin.close()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except TimeoutError:
                    process.kill()
                    await process.wait()


if __name__ == "__main__":
    _worker()
