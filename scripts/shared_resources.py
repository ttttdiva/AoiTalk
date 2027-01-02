"""Shared resource client. Set AOITALK_TOKEN to an authenticated bearer token."""

import argparse
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


def _origin(url):
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("invalid API origin")
    return (
        parsed.scheme.lower(),
        parsed.hostname.lower(),
        parsed.port or (443 if parsed.scheme.lower() == "https" else 80),
    )


class OriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, origin):
        self.origin = _origin(origin)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(newurl) != self.origin:
            raise urllib.error.HTTPError(
                req.full_url, code, "Cross-origin redirect rejected", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


CONFIRM_SECONDS = 5.0


def validate_run(args):
    if os.name != "nt":
        raise ValueError("Windows Job Object unavailable")
    if not args.argv or not args.argv[0] or any("\0" in a for a in args.argv):
        raise ValueError("invalid command")
    if args.cwd and not os.path.isdir(args.cwd):
        raise ValueError("invalid working directory")
    if not shutil.which(args.argv[0], path=os.environ.get("PATH")) and not os.path.isfile(os.path.join(args.cwd or os.getcwd(), args.argv[0])):
        raise ValueError("command not found")


def run_command(args, call, hold):
    # Import Windows/psutil dependencies only for the execution path.
    import asyncio
    import subprocess
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from src.services.shared_resources.process_tree import spawn_owned, observe_job

    path = "/holds/" + urllib.parse.quote(hold, safe="")
    try:
        try:
            challenge = call(path + "/observer-challenge", {})
        except urllib.error.HTTPError:
            raise
        except (OSError, urllib.error.URLError):
            challenge = call(path + "/observer-challenge", {})
    except urllib.error.HTTPError:
        call(path + "/release", {})
        raise
    argv = args.argv[1:] if args.argv and args.argv[0] == "--" else args.argv
    if not argv:
        raise ValueError("command required")

    async def record(identity):
        body = {
            "nonce": challenge["nonce"],
            "pid": identity["pid"],
            "create_time": identity["create_time"],
        }
        try:
            attached = call(path + "/observer-attach", body)
        except (OSError, urllib.error.URLError):
            attached = call(path + "/observer-attach", body)
        if attached.get("attached") is not True:
            raise ValueError("attachment not confirmed")

    tree = None
    try:
        tree = asyncio.run(
            spawn_owned(
                argv,
                record=record,
                name=challenge["job_name"],
                cwd=args.cwd,
                stdin=sys.stdin,
                stdout=sys.stdout,
                stderr=sys.stderr,
                creationflags=subprocess.CREATE_NO_WINDOW,
                env={k: v for k, v in os.environ.items() if k.upper() not in ("AOITALK_TOKEN", "AOITALK_OBSERVER_NONCE")},
            )
        )
        deadline = time.monotonic() + args.timeout if args.timeout is not None else None
        renew = time.monotonic() + max(0.5, args.ttl / 3)
        while True:
            status = observe_job(tree.identity)
            if status is True:
                code = tree.process.wait()
                break
            if status is None:
                raise OSError("job observation unavailable")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("command timed out")
            if time.monotonic() >= renew:
                response = call(path + "/renew", {"ttl_seconds": args.ttl})
                if response.get("state") != "held":
                    raise ValueError("hold lost")
                renew = time.monotonic() + max(0.5, args.ttl / 3)
            time.sleep(0.2)
    finally:
        observation_failed = False
        if tree is not None:
            # Closing the kill-on-close job terminates only this owned tree.
            tree.close()
            try:
                tree.process.wait(timeout=CONFIRM_SECONDS)
            except subprocess.TimeoutExpired:
                observation_failed = True
            deadline = time.monotonic() + CONFIRM_SECONDS
            while observe_job(tree.identity) is not True:
                if time.monotonic() >= deadline:
                    observation_failed = True
                    break
                time.sleep(0.2)
        deadline = time.monotonic() + CONFIRM_SECONDS
        while True:
            result = call(path + "/release", {})
            if result.get("state") == "released":
                break
            if result.get("state") != "confirming" or time.monotonic() >= deadline:
                raise ValueError("release not confirmed")
            time.sleep(0.2)
        if observation_failed:
            raise ValueError("job observation not confirmed")
    return code


def main():
    # 外のエージェント（パイプ越し）に、Windows の既定の文字コードでなく UTF-8 で返す。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="共有リソースの取得・状態確認・解放と、確保中のコマンド実行")
    parser.add_argument(
        "--url", default="http://127.0.0.1:8000", help="AoiTalk API base URL"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    acquire = sub.add_parser("acquire", help="リソースを取得")
    acquire.add_argument("resource_id")
    acquire.add_argument("--operation-id", default=None)
    acquire.add_argument("--ttl", type=int, default=120)
    acquire.add_argument("--slots", type=float, default=1)
    acquire.add_argument("--vram-mb", type=float, default=0)
    acquire.add_argument("--wait", action="store_true")
    acquire.add_argument("--wait-timeout", type=float)
    acquire.add_argument(
        "--need",
        action="append",
        default=[],
        help="Additional need as RESOURCE_ID[,SLOTS[,VRAM_MB]]",
    )
    acquire.add_argument("--client-label", help="クライアントの表示名")
    acquire.add_argument("--task-label", help="作業の表示名")
    acquire.add_argument("--span", choices=("session", "span"), default="session")
    run = sub.add_parser("run", help="確保してコマンドを実行（-- の後に指定）")
    run.add_argument("resource_id")
    run.add_argument("--operation-id")
    run.add_argument("--ttl", type=int, default=120)
    run.add_argument("--slots", type=float, default=1)
    run.add_argument("--vram-mb", type=float, default=0)
    run.add_argument("--need", action="append", default=[])
    run.add_argument("--client-label", help="クライアントの表示名")
    run.add_argument("--task-label", help="作業の表示名")
    run.add_argument("--span", choices=("session", "span"), default="session")
    run.add_argument("--wait-timeout", type=float)
    run.add_argument("--timeout", type=float)
    run.add_argument("--cwd")
    for name in ("status", "renew", "release"):
        command = sub.add_parser(name)
        command.add_argument("hold_id")
        if name == "renew":
            command.add_argument("--ttl", type=int, default=120)
    raw = sys.argv[1:]
    child_argv = []
    if "run" in raw and "--" in raw:
        separator = raw.index("--")
        child_argv = raw[separator + 1 :]
        raw = raw[:separator]
    args = parser.parse_args(raw)
    if args.command == "run":
        args.argv = child_argv
    token = os.environ.get("AOITALK_TOKEN", "")
    if not token:
        print("AOITALK_TOKEN is required", file=sys.stderr)
        return 2

    def call(path, body=None):
        headers = {"Authorization": "Bearer " + token}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(
            args.url.rstrip("/") + "/api/resources/external" + path,
            data=data,
            headers=headers,
        )
        opener = urllib.request.build_opener(OriginRedirectHandler(args.url))
        with opener.open(req, timeout=2) as response:
            return json.load(response)

    hold = None
    operation_id = (
        (args.operation_id or str(uuid.uuid4()))
        if args.command in ("acquire", "run")
        else None
    )
    try:
        if args.command == "list":
            result = call("")
        elif args.command in ("acquire", "run"):
            payload = {
                "resource_id": args.resource_id,
                "operation_id": operation_id,
                "ttl_seconds": args.ttl,
                "slots": args.slots,
                "vram_mb": args.vram_mb,
            }
            payload["span"] = args.span
            for key in ("client_label", "task_label"):
                if getattr(args, key) is not None:
                    payload[key] = getattr(args, key)
            if args.need:
                needs = [
                    {
                        "resource_id": args.resource_id,
                        "slots": args.slots,
                        "vram_mb": args.vram_mb,
                    }
                ]
                for item in args.need:
                    parts = item.split(",")
                    if not 1 <= len(parts) <= 3 or not parts[0]:
                        raise ValueError("invalid need")
                    needs.append(
                        {
                            "resource_id": parts[0],
                            "slots": float(parts[1]) if len(parts) > 1 else 1,
                            "vram_mb": float(parts[2]) if len(parts) > 2 else 0,
                        }
                    )
                for key in ("resource_id", "slots", "vram_mb"):
                    payload.pop(key)
                payload["needs"] = needs
            if args.command == "run":
                validate_run(args)
            try:
                result = call("/acquire", payload)
            except urllib.error.HTTPError:
                raise
            except (OSError, urllib.error.URLError):
                result = call("/acquire", payload)
            hold = result["id"]
            next_renew = time.monotonic() + max(0.5, args.ttl / 2)
            deadline = (
                time.monotonic() + args.wait_timeout
                if args.wait_timeout is not None
                else None
            )
            while (args.command == "run" or args.wait) and result["state"] == "waiting":
                if deadline is not None and time.monotonic() >= deadline:
                    call("/holds/" + urllib.parse.quote(hold, safe="") + "/release", {})
                    print("Resource wait timed out.", file=sys.stderr)
                    return 1
                time.sleep(min(1, max(0.1, args.ttl / 4)))
                path = "/holds/" + urllib.parse.quote(hold, safe="")
                result = call(path)
                if result["state"] == "waiting" and time.monotonic() >= next_renew:
                    result = call(path + "/renew", {"ttl_seconds": args.ttl})
                    next_renew = time.monotonic() + max(0.5, args.ttl / 2)
            if args.command == "run":
                if result["state"] != "held":
                    raise ValueError("resource not granted")
                return run_command(args, call, hold)
        else:
            path = "/holds/" + urllib.parse.quote(args.hold_id, safe="")
            if args.command == "status":
                result = call(path)
            elif args.command == "renew":
                result = call(path + "/renew", {"ttl_seconds": args.ttl})
            else:
                result = call(path + "/release", {})
        print(json.dumps(result, ensure_ascii=False))
        if args.command == "acquire" and args.wait and result.get("state") != "held":
            return 1
        if isinstance(result, dict) and result.get("state") in (
            "cancelled",
            "expired",
            "confirming",
        ):
            return 1
        return 0
    except KeyboardInterrupt:
        if operation_id and not hold:
            print(
                f"Outcome unknown; retry with --operation-id {operation_id} before starting work.",
                file=sys.stderr,
            )
        if hold:
            try:
                call("/holds/" + urllib.parse.quote(hold, safe="") + "/release", {})
            except (OSError, urllib.error.URLError):
                print("Could not cancel request; it will expire.", file=sys.stderr)
        return 130
    except (OSError, ValueError, urllib.error.URLError):
        print("Resource request failed.", file=sys.stderr)
        if hold:
            print("Status hold ID: " + json.dumps(hold, ensure_ascii=True), file=sys.stderr)
            print("Check with: shared_resources.py status <hold ID>", file=sys.stderr)
        if operation_id:
            print(
                f"Retry with --operation-id {operation_id}; check its status before starting work.",
                file=sys.stderr,
            )
        return 1


if __name__ == "__main__":
    sys.exit(main())
