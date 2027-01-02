"""Tools of this PC that a card can borrow, in groups.

HomeMCPGateway does the work; here its tools become AoiTalk tools with the same checks and records as every
other one. Reading comes with a card. What acts on a screen, a phone or a long process is lent only where the
one who gave out the card asked for it. Every borrower has a gateway process of its own, so nobody can reach
the browser of another card, and it ends with the card.
"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterable
from contextlib import asynccontextmanager
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import subprocess
from typing import Any
import uuid

logger = logging.getLogger(__name__)

#: Group: its name on the screen, its tools at the gateway, and what the one who lends it should know.
GROUPS: dict[str, tuple[str, tuple[str, ...], str]] = {
    "browser": ("ブラウザ", (
        "browser_start", "browser_navigate", "browser_page_text", "browser_find", "browser_click", "browser_fill",
        "browser_keyboard", "browser_screenshot", "browser_errors", "browser_close"),
        "サインインしていない専用のブラウザ。画面の操作や表示の確認が要る時だけ。読むだけのページには要らない"),
    "screen": ("Windowsの画面", ("desktop_observe", "desktop_act"), "Windowsアプリの画面を見て操作する"),
    "android": ("Android", (
        "adb_devices", "adb_screenshot", "adb_tap", "adb_swipe", "adb_text", "adb_keyevent", "adb_start", "adb_stop",
        "adb_logcat", "adb_package_info", "adb_install", "adb_shell"), "つないだAndroid端末を操作する"),
    "jobs": ("長時間の処理", ("job_start", "job_status", "job_tail", "job_wait", "job_stop"),
             "返事を終えても止まらない処理を始め、経過を見る"),
}
#: Reading a post on X needs nobody's permission.
READ = ("x_fetch_post",)
#: What these tools could do beyond their group: another program, the owner's own sign-ins, or another owner's files.
_NOT_LENT = frozenset({"persistent", "executable_path", "channel", "adb_path", "runtime_dir", "env", "dispatcher_binding",
                       "transport", "app_server", "idempotency_key", "request_fingerprint", "browser_type"})
_READS = frozenset({*READ, "browser_page_text", "browser_find", "browser_errors", "browser_screenshot", "desktop_observe",
                    "adb_devices", "adb_screenshot", "adb_logcat", "adb_package_info", "job_status", "job_tail", "job_wait"})
_IDLE, _LONGEST = 1800, 900
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def named(groups: Iterable[str], *, read_only: bool = False) -> tuple[str, ...]:
    """The tools of these groups."""
    return tuple(name for group in groups if group in GROUPS for name in GROUPS[group][1] if not read_only or name in _READS)


def lent(names: Iterable[str]) -> list[tuple[str, list[str]]]:
    """These tools by group, for one who has the gateway itself."""
    names = set(names)
    return [(title, found) for title, tools, _ in GROUPS.values() if (found := [name for name in tools if name in names])]


def label(group: str) -> str:
    return GROUPS[group][0] if group in GROUPS else group


def _root() -> Path:
    from src.runtime_paths import HOME_ROOT

    return Path(os.environ.get("HOME_MCP_GATEWAY_ROOT") or HOME_ROOT.parent / "80_HomeMCPGateway")


def _command() -> tuple[str, ...] | None:
    """The gateway version its owner selected. None: this PC has no gateway."""
    base = _root() / ".runtime/native"
    try:
        version = (base / "active").read_text("ascii").strip()
    except OSError:
        return None
    binary = base / version / "home-mcp-gateway.exe"
    return (str(binary), "stdio") if version.isalnum() and binary.is_file() else None


def _environment() -> dict[str, str]:
    """No key of AoiTalk goes to the gateway or to what is started there."""
    from mcp.client.stdio import get_default_environment

    return get_default_environment()


@lru_cache(maxsize=2)
def _schemas(command: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """What the gateway says about its tools. Asked once per version."""
    asked = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "aoitalk", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    process = subprocess.Popen(command, cwd=_root(), env=_environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, encoding="utf8", creationflags=_NO_WINDOW)
    try:
        process.stdin.write("".join(json.dumps(item) + "\n" for item in asked))
        process.stdin.flush()
        for line in process.stdout:
            answer = json.loads(line)
            if answer.get("id") == 2:
                return {tool["name"]: tool for tool in answer["result"]["tools"]}
        raise RuntimeError("the gateway ended without its list of tools")
    finally:
        process.kill()
        process.wait(10)


def definitions(names: Iterable[str], owner: Any, card_id: Any) -> list[Any]:
    """These tools for one card. Without a gateway on this PC there are none."""
    from src.runtime_paths import HOME_ROOT
    from src.tools.core import ToolDefinition, ToolParam

    borrower = str(card_id)
    # Beside the card's own work, and never inside a repository it works in.
    folder = HOME_ROOT / "data/aoidots" / str(owner).replace("-", "") / "external" / borrower.replace("-", "")[:12] / "pictures"
    command, wanted = _command(), [name for name in names if name in {*READ, *named(GROUPS)}]
    if command is None or not wanted:
        return []
    try:
        known = _schemas(command)
    except (OSError, RuntimeError, ValueError, KeyError):
        logger.warning("HomeMCPGateway did not tell its tools", exc_info=True)
        return []

    def made(name: str) -> Any:
        schema = known[name].get("inputSchema") or {}
        fields = {key: value for key, value in (schema.get("properties") or {}).items() if key not in _NOT_LENT}

        async def run(**arguments: Any) -> Any:
            return await call(borrower, command, name, {
                key: value for key, value in arguments.items() if key in fields and value is not None}, folder)

        return ToolDefinition(
            name=name, function=run, is_async=True, owner="aoidots", side_effect="read" if name in _READS else "writes",
            description=" ".join((known[name].get("description") or name).split())[:1200],
            parameters=[ToolParam(key, _type(value), str(value.get("description") or value.get("title") or ""),
                                  required=key in (schema.get("required") or ()), default=value.get("default"),
                                  schema={part: item for part, item in value.items() if part not in ("title", "default")})
                        for key, value in fields.items()])

    return [made(name) for name in dict.fromkeys(wanted) if name in known]


@asynccontextmanager
async def verified_moltskin_gateway():
    """One owner-selected native MCP session for an explicitly enabled Jev handoff.

    Called only after AoiTalk authorizes the configured portable route. Do not
    lend this surface to generic callers or forward arbitrary environment.
    """
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    command = _command()
    if command is None:
        raise RuntimeError("moltskin_forbidden_route")
    env = _environment()
    # Per-session, non-secret opt-ins; the regular PC-tool environment and
    # the owner's currently running Gateway are unchanged.
    env = {**env, "HOME_MCP_MOLTSKIN_ENABLED": "1", "HOME_MCP_MOLTSKIN_OWNED_ENABLED": "1"}
    attach, close = "browser_attach_moltskin", "browser_close"
    async with stdio_client(StdioServerParameters(command=command[0], args=list(command[1:]),
                                                   cwd=str(_root()), env=env)) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), 15)
            known = {tool.name: tool.inputSchema for tool in (await asyncio.wait_for(session.list_tools(), 15)).tools}
            if (attach not in known or close not in known or
                "launch_backend" not in (known[attach].get("properties") or {}) or
                "handoff_cdp" not in (known[attach].get("properties") or {})):
                raise RuntimeError("moltskin_forbidden_route")

            async def invoke(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
                if name not in {attach, close}:
                    raise RuntimeError("moltskin_forbidden_route")
                # Only one live session owns this handoff/close. A transport
                # timeout has uncertain outcome and must not become fallback.
                result = await asyncio.wait_for(session.call_tool(name, arguments), 60)
                if result.isError:
                    parts = result.content
                    if len(parts) == 1 and parts[0].type == "text":
                        match = re.fullmatch(
                            r"Error executing tool " + re.escape(name) +
                            r": [A-Za-z_][A-Za-z0-9_]*: (moltskin_[a-z0-9_]+)",
                            parts[0].text.strip())
                        if match:
                            raise RuntimeError(match.group(1))
                    raise RuntimeError("moltskin_api_failed")
                value = getattr(result, "structuredContent", None)
                if value is None and len(result.content) == 1 and result.content[0].type == "text":
                    try:
                        value = json.loads(result.content[0].text)
                    except ValueError:
                        raise RuntimeError("moltskin_api_failed") from None
                if not isinstance(value, dict):
                    raise RuntimeError("moltskin_api_failed")
                return value

            yield invoke


def _type(schema: dict[str, Any]) -> str:
    kinds = [schema.get("type"), *(item.get("type") for item in schema.get("anyOf") or ())]
    return next((kind for kind in kinds if isinstance(kind, str) and kind != "null"), "string")


class _Gateway:
    """The gateway process of one borrower. One task owns it, because it has to be closed where it was opened."""

    def __init__(self, borrower: str, command: tuple[str, ...]):
        self.calls: asyncio.Queue = asyncio.Queue()
        self.task = asyncio.create_task(self._serve(borrower, command), name=f"pc-tools:{borrower}")

    async def _serve(self, borrower: str, command: tuple[str, ...]) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        waiting = None
        try:
            async with stdio_client(StdioServerParameters(command=command[0], args=list(command[1:]), cwd=str(_root()),
                                                          env=_environment())) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    while True:
                        waiting = await asyncio.wait_for(self.calls.get(), _IDLE)
                        if waiting is None:
                            return
                        name, arguments, answer = waiting
                        try:
                            result = await asyncio.wait_for(session.call_tool(name, arguments), _LONGEST)
                        except Exception as exc:
                            if not answer.done():
                                answer.set_exception(exc)
                        else:
                            if not answer.done():
                                answer.set_result(result)
        except TimeoutError:
            pass  # Nobody used it for a while. The next call starts another one.
        except Exception as exc:
            logger.warning("The PC tools of %s ended", borrower, exc_info=True)
            if waiting is not None and not waiting[2].done():
                waiting[2].set_exception(RuntimeError(f"HomeMCPGateway: {type(exc).__name__}"))
        finally:
            if _OPEN.get(borrower) is self:
                del _OPEN[borrower]
            while not self.calls.empty():
                if (left := self.calls.get_nowait()) is not None and not left[2].done():
                    left[2].set_exception(RuntimeError("HomeMCPGateway の接続が終わりました。"))


_OPEN: dict[str, _Gateway] = {}


async def call(borrower: str, command: tuple[str, ...], name: str, arguments: dict[str, Any], folder: Path) -> Any:
    gateway = _OPEN.get(borrower)
    if gateway is None or gateway.task.done():
        gateway = _OPEN[borrower] = _Gateway(borrower, command)
    answer = asyncio.get_running_loop().create_future()
    gateway.calls.put_nowait((name, arguments, answer))
    result = await answer
    found: list[Any] = []
    for part in result.content:
        if part.type == "text":
            try:
                found.append(json.loads(part.text))
            except ValueError:
                found.append(part.text)
        elif part.type == "image":
            found.append({"image": str(await asyncio.to_thread(_keep, folder, part))})
    value = found[0] if len(found) == 1 else found
    if result.isError:
        raise RuntimeError(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
    return value


def _keep(folder: Path, picture: Any) -> Path:
    """A picture as a file, for whoever can look at files."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex[:12]}.{'jpg' if 'jpeg' in (picture.mimeType or '') else 'png'}"
    path.write_bytes(base64.b64decode(picture.data))
    return path


async def give_back(borrower: Any) -> None:
    """The card ended or paused: its browser and its connection end."""
    if (gateway := _OPEN.pop(str(borrower), None)) is not None:
        gateway.calls.put_nowait(None)
        done, _ = await asyncio.wait({gateway.task}, timeout=15)
        if not done:
            gateway.task.cancel()
