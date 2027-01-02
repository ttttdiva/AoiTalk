"""Check native Job tool round trips of a free cloud provider's models and optionally record the evidence.

``native_job_tools_allowed`` lets a free model use native Job tools only when
``free_cloud.native_job_models.<provider>`` names it for the current credential.
This sends one tool call / tool result / answer exchange per model (no Job,
no repository content) and prints a secret-free table. ``--save`` merges the
passing models into the stored evidence; nothing else is written.

    venv\\Scripts\\python.exe -m scripts.verify_free_cloud_native_tools nvidia-nim
    venv\\Scripts\\python.exe -m scripts.verify_free_cloud_native_tools nvidia-nim --save
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.llm import free_cloud_providers as free_cloud  # noqa: E402


def _load_env_credentials(provider: str) -> None:
    """The running server reads ``.env``; a standalone check needs the same credential."""
    from dotenv import dotenv_values

    path = ROOT / ".env"
    if not path.is_file():
        return
    values = dotenv_values(path, interpolate=False)
    spec = free_cloud.PROVIDERS[provider]
    for name in (*spec.key_env, spec.confirm_env, spec.account_env):
        if name and not os.getenv(name) and str(values.get(name) or "").strip():
            os.environ[name] = str(values[name]).strip()


async def _check(config, provider: str, models: list[str], timeout: float) -> list[dict]:
    async def one(model: str) -> dict:
        started = time.monotonic()
        result = await free_cloud.probe_native_roundtrip(config, provider, model, timeout=timeout)
        return {**result, "seconds": round(time.monotonic() - started, 1)}

    return list(await asyncio.gather(*(one(model) for model in models)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("provider", choices=sorted(free_cloud.PROVIDER_IDS))
    parser.add_argument("--model", action="append", help="Only these models (default: every listed model)")
    parser.add_argument("--timeout", type=float, default=120.0, help="Seconds per request")
    parser.add_argument("--save", action="store_true", help="Record the passing models for the current credential")
    args = parser.parse_args(argv)

    from src.app_config_store import load_app_config_snapshot_sync, update_app_config_keys_sync

    _load_env_credentials(args.provider)
    config = load_app_config_snapshot_sync()
    models = args.model or [model.id for model in free_cloud.PROVIDERS[args.provider].models]
    reason = free_cloud.unavailable_reason(config, args.provider)
    if reason is not None:
        print(json.dumps({"provider": args.provider, "available": False, "reason": reason}, ensure_ascii=False))
        return 2
    results = asyncio.run(_check(config, args.provider, models, args.timeout))
    for row in results:
        print(json.dumps({key: row.get(key) for key in ("model", "ok", "error", "turn", "http", "seconds")},
                         ensure_ascii=False))
    passed = [row["model"] for row in results if row.get("ok")]
    if args.save and passed:
        key = f"free_cloud.native_job_models.{args.provider}"
        evidence = free_cloud.native_evidence_update(config, args.provider, passed)
        stored = update_app_config_keys_sync({key: evidence})
        print(json.dumps({"saved": bool(stored), "models": evidence["models"]}, ensure_ascii=False))
        return 0 if stored else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
