"""Run the official OpenCode CLI on one of its free models, and hand a provider limit back instead of waiting in it.

OpenCode refuses a free model's request that comes without its own tools, and calls that a usage limit. So the tools are
always offered. Without ``--work`` it may only look: whatever changes something is asked for, and nobody answers.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.llm.cli_backends.opencode_free import MAX_RETRY_AT_MS, classify_error, executable, retry_at_ms, retry_file, state_dir

_LOOK = ("read", "glob", "grep", "list", "webfetch", "websearch")


def lane_config(model: str, *, work: bool) -> dict:
    return {
        "$schema": "https://opencode.ai/config.json", "model": model, "snapshots": False, "formatter": False,
        "permissions": [{"action": "*", "resource": "*", "effect": "allow" if work else "ask"},
                        *({"action": name, "resource": "*", "effect": "allow"} for name in (() if work else _LOOK))],
        # The owner's own MCP servers are for the owner's own sessions. Each one costs tokens in every request.
        "policies": [{"action": "mcp.use", "resource": "*", "effect": "deny"}],
    }


def child_environment(config: dict, profile: Path) -> dict:
    # A key would turn a free request into one that is paid for.
    env = {key: value for key, value in os.environ.items() if key.upper() not in {"OPENCODE_API_KEY", "OPENCODE_GO_API_KEY"}}
    return {**env, "OPENCODE_CONFIG_CONTENT": json.dumps(config), "OPENCODE_DB": str(profile / "opencode.db"),
            "OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_CLAUDE_CODE": "1"}


def _refuse(kind: str, **details) -> int:
    print(json.dumps({"type": "error", "error": {"type": kind, **details}}))
    return 1


def _stop_limit_retry(line: bytes) -> bytes | None:
    # OpenCode emits session.retry.scheduled *before* its own next request.
    # A provider limit must go back to the scheduler, not retry inside the CLI.
    try:
        event = json.loads(line)
    except (ValueError, UnicodeError):
        return None
    if not isinstance(event, dict) or event.get("type") != "retry":
        return None
    event["type"] = "error"
    info = classify_error(json.dumps(event))
    if not info or info["kind"] != "rate_limited":
        return None
    delay = info["retry_ms"]
    at = event.get("nextRetryAt")
    if type(at) is int and 0 < at < 2**53:
        delay = max(delay or 0, at - time.time_ns() // 1_000_000)
    if delay:
        event["error"]["retryAfterMs"] = delay
    elif info["shared_pool"]:
        event["error"]["retryAfterMs"] = 60_000
    return (json.dumps(event) + "\n").encode("utf-8")


def run_guarded(profile: Path, command: list[str], project: Path, env: dict | None, *,
                inherit_stdin: bool = True) -> int:
    """Run it, unless the free models are at their limit. Chat and cards share what one of them has learned of it."""
    until = retry_at_ms(profile)
    if until is not None and (remaining := until - time.time_ns() // 1_000_000) > 0:
        return _refuse("provider.free-limit", status=429, retryAfterMs=remaining, local=True)
    # OpenCode merges a positional message and any inherited pipe.
    # An explicit prompt is complete and must not ingest unrelated input.
    with subprocess.Popen(command, cwd=project, env=env, stdout=subprocess.PIPE,
                          stdin=None if inherit_stdin else subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            terminal = _stop_limit_retry(line)
            if terminal is not None:
                proc.kill()
                line = terminal
            info = classify_error(line.decode("utf-8", errors="replace"))
            if info and info["shared_pool"]:
                delay = info["retry_ms"] if info["retry_ms"] is not None else 60_000
                until = min(MAX_RETRY_AT_MS, time.time_ns() // 1_000_000 + delay)
                if until > (retry_at_ms(profile) or 0):
                    deadline = retry_file(profile)
                    pending = deadline.with_name(f"{deadline.name}.{os.getpid()}.tmp")
                    pending.write_text(str(until), encoding="ascii")
                    pending.replace(deadline)
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            if terminal is not None:
                proc.wait()
                return 1
        return proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--prompt", default="")
    parser.add_argument("--session", default="", help="go on in this conversation")
    parser.add_argument("--here", action="store_true", help="in the current folder, not in an empty one")
    parser.add_argument("--work", action="store_true", help="it may change files and run commands")
    args = parser.parse_args()
    cli = executable()
    if not cli:
        return _refuse("provider.unavailable", message="Official OpenCode CLI is not installed")
    profile = state_dir()
    profile.mkdir(parents=True, exist_ok=True)
    env = child_environment(lane_config(args.model, work=args.work), profile)
    command = [cli, "run", "--standalone", "--format", "json", "--archived", "--title", "AoiTalk", "--model", args.model,
               *(["--auto"] if args.work else []), *(["--session", args.session] if args.session else []),
               *([args.prompt] if args.prompt else [])]
    if args.here:
        return run_guarded(profile, command, Path.cwd(), env, inherit_stdin=not args.prompt)
    with tempfile.TemporaryDirectory(prefix="aoitalk-opencode-free-", ignore_cleanup_errors=True) as project:
        # An empty .git directory is insufficient: the CLI walks to the parent
        # repository and includes its instructions in the provider request.
        subprocess.run(["git", "init", "--quiet", "--template="], cwd=project, env=env,
                       check=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return run_guarded(profile, command, Path(project), env, inherit_stdin=not args.prompt)


if __name__ == "__main__":
    raise SystemExit(main())
