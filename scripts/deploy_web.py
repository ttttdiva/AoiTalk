"""Operate on the local supervised checkout without loading the native library."""

import argparse
import json
from pathlib import Path
import sys
from urllib.request import ProxyHandler, build_opener

if __name__ == "__main__":
    import runtime_snapshot

    sys.exit(runtime_snapshot.run(__file__, selected=sys.argv[1:2] in (["status"], ["rollback"])))

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.runtime_paths import HOME_ROOT as ROOT, SOURCE_ROOT  # noqa: E402
from scripts import build_native_runtime as runtime, restart_aoitalk as restart  # noqa: E402


def live_probe():
    opener = build_opener(ProxyHandler({}))
    initial = restart.health() or {}
    boot = initial.get("boot_id")
    previous: list[str] = []

    def probe(base, name):
        if not boot or initial.get("native_generation") != base:
            raise runtime.BuildError("実行中の API 世代が異なります。")
        with opener.open(restart.LOGIN_URL, timeout=12) as response:
            actual = response.headers.get("X-AoiTalk-Web-Generation")
            ok = (
                response.status == 200
                and response.url == restart.LOGIN_URL
                and bool(response.read())
            )
        current = restart.health()
        if current is not None and current.get("boot_id") != boot:
            raise runtime.BuildError("切替中に API が再起動しました。")
        if not ok:
            raise runtime.BuildError("配信中の Web 世代が一致しません。")
        if actual != name:
            if previous and actual == previous[-1]:
                raise runtime.WebProbePending("配信中の Web 世代が一致しません。")
            raise runtime.BuildError("配信中の Web 世代が一致しません。")
        if current is None:
            raise TimeoutError("API の応答を確認できませんでした。")
        previous[:] = [name]

    return probe


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("deploy", "status", "rollback"))
    args = parser.parse_args()
    try:
        env = restart.native_environment()
        if args.action == "status":
            base = runtime.current_base(ROOT, runtime._public_settings(env))
            print(json.dumps({"backend": base.generation, **runtime.read_web(ROOT, base)}))
            return
        name = runtime.build_web(ROOT, env, source=SOURCE_ROOT) if args.action == "deploy" else None
        print(runtime.switch_web(ROOT, env, name, live_probe(), source=SOURCE_ROOT))
    except (runtime.BuildError, restart.Abort, OSError, ValueError) as exc:
        sys.exit(str(exc))
