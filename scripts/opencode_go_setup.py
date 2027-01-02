"""Inspect the Go subscription using the configured API key. No inference."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from dotenv import load_dotenv, set_key

load_dotenv(ROOT / ".env")

from src.llm.opencode_go import (
    USAGE_URL, USER_AGENT, configured_key, validate_usage,
)


def inspect_usage(key: str) -> tuple[str, dict]:
    with httpx.Client(timeout=15, follow_redirects=False) as client:
        response = client.get(USAGE_URL, headers={
            "Authorization": f"Bearer {key}", "User-Agent": USER_AGENT,
        })
        if response.status_code == 401:
            return "invalid_key", {}
        if response.status_code == 403:
            try:
                error = response.json().get("error", {})
                message = str(error.get("message", "")).lower()
            except (ValueError, AttributeError):
                message = ""
            return ("subscription_required" if "subscription required" in message
                    else "not_entitled"), {}
        if response.status_code != 200:
            return f"http_{response.status_code}", {}
        return "active", validate_usage(response.json())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="Read-only (default)")
    parser.add_argument("--activate", action="store_true",
                        help="Enable AoiTalk routing")
    args = parser.parse_args()
    key = configured_key({})
    if not key:
        print("OPENCODE_API_KEY is not configured.")
        return 1
    if args.activate:
        success, _, _ = set_key(str(ROOT / ".env"), "OPENCODE_GO_AUTO_SETUP", "true")
        print("Go enabled after restart." if success else "Could not save configuration.")
        return 0 if success else 1
    try:
        status, meters = inspect_usage(key)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Go usage check unavailable: {type(exc).__name__}")
        return 1
    print(f"Go subscription: {status}")
    if status != "active":
        # A pending subscription is normal, and the configured key remains in .env.
        return 0 if status == "subscription_required" else 1
    for name, meter in meters.items():
        print(f"{name}: {meter['percent']}% used, {meter['status']}, reset {meter.get('resetsAt', '?')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
