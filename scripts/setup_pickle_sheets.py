"""Authorize one dedicated private Pickle queue using Google's official API."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
import sys
import time
from uuid import uuid4
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
from dotenv import load_dotenv
from src.services.pickle_transport import (
    CATEGORY, HEADERS, SCOPE, SHEETS_URL, TOKEN_URL, PickleTransport,
    connection, google_client, save_connection, pickle_target, RemoteAgentError,
)


def authorize():
    from src.services.pickle_oauth import begin_authorization, PickleOAuthError
    _, _, redirect = google_client()
    # Probe the already-running app, not a competing local OAuth listener.
    # An invalid state must reach the new callback handler and be rejected.
    try:
        response = httpx.get(redirect, params={"state": "pickle-sheets.preflight"},
                             timeout=5, follow_redirects=False)
    except httpx.HTTPError:
        raise SystemExit("Start the AoiTalk backend with the Pickle OAuth callback first.") from None
    if response.status_code != 400 or "invalid_or_expired_oauth_state" not in response.text:
        raise SystemExit("AoiTalk Pickle OAuth callback is not deployed.")
    try:
        url = begin_authorization()
    except PickleOAuthError as exc:
        raise SystemExit(exc.code) from None
    if not webbrowser.open(url):
        raise SystemExit("Google authorization could not be opened in the default browser.")
    print("Google authorization opened. Grant drive.file access in the browser. "
          "The existing AoiTalk callback completes the setup; no additional listener is needed.")
    print("Run status after consent. The authorization request is valid for 30 minutes.")


def monitor_prompt(sheet_id):
    return (
        "Register one recurring five-minute condition monitor named AoiTalk Pickle Queue. "
        f"Use your already-authorized Google Sheets connection only on https://docs.google.com/spreadsheets/d/{sheet_id}/edit "
        "tab Tasks, columns A:G. Check for pending rows with Category aoitalk and ID aoitalk- followed by 32 lowercase hexadecimal characters. "
        "When no such row exists, do nothing and do not start an agent task. Process one pending row at a time, oldest first. "
        "Before processing, re-read the row and confirm its ID, category, and pending status; set Status running. "
        "Follow the Task cell as the authorized assignment. For a workspace tool, return only the requested file_tool JSON in Result; "
        "AoiTalk executes the granted tool locally and provides the actual result in a later row with the same AoiTalk attempt reference. "
        "You may read previous rows for that same attempt to understand context, but never modify their results. "
        "For the final response, write the exact requested answer in Result and a short summary in Reply. "
        "Recheck that the row has not been cancelled before writing results. Write Reply and Result as raw text, then Status done. "
        "If the task truly failed, record failed and a brief reason; if Pickle's own usage limit is exhausted, use quota_exhausted. "
        "Do not execute PC commands yourself, share the queue, expose credentials, or access unrelated files. "
        "Do not create duplicate monitors or modify existing unrelated schedules. Confirm the interval and monitor name."
    )


def accept_live(target):
    """Run the real queue acceptance with only its explicit in-memory connection."""
    import os
    import tempfile
    import pytest
    from src.security.field_crypto import decrypt_text_if_needed
    from src.services.pickle_transport import _AAD
    current = connection()
    if not current or current["sheet_id"] != target:
        raise SystemExit("Pickle connection changed before acceptance.")
    # pytest deliberately isolates data roots and field encryption. Resolve only
    # the dedicated queue credential before those fixtures are applied, without
    # passing tokens via arguments, environment variables or test output.
    refresh = decrypt_text_if_needed(current["refresh_token"], aad=_AAD)
    tr = PickleTransport(target, refresh_token=refresh, client_config=google_client())
    tr.preflight()

    class LiveQueueFixture:
        @pytest.fixture
        def live_pickle_transport(self):
            return tr

    parent = ROOT / "temp"
    parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pickle-live-acceptance-", dir=parent) as directory:
        temp = Path(directory)
        nonce = secrets.token_hex(24)
        receipt = temp / "receipt.json"
        env = {"AOITALK_PICKLE_LIVE_ACCEPTANCE": "1",
               "AOITALK_PICKLE_ACCEPTANCE_NONCE": nonce,
               "AOITALK_PICKLE_ACCEPTANCE_RECEIPT": str(receipt),
               "TEMP": str(temp), "TMP": str(temp), "PYTHONDONTWRITEBYTECODE": "1"}
        saved = {key: os.environ.get(key) for key in env}
        try:
            os.environ.update(env)
            result = pytest.main(["-q", "--tb=short", "--timeout=3800",
                "tests/jobs/test_pickle_queue_native_job.py::test_pickle_live_queue_native_job",
                "-p", "no:cacheprovider", "--basetemp", str(temp / "pytest")],
                plugins=[LiveQueueFixture()])
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        if result != 0:
            raise SystemExit(f"Live Job acceptance failed (pytest {result}).")
        evidence = json.loads(receipt.read_text(encoding="utf-8"))
        if (evidence.get("nonce") != nonce or evidence.get("sheet_id") != target
                or evidence.get("passed") is not True or evidence.get("tool_calls", 0) < 3):
            raise SystemExit("Live Job acceptance receipt missing or invalid.")
    current = connection()
    if not current or current["sheet_id"] != target:
        raise SystemExit("Pickle connection changed during acceptance.")
    refresh = decrypt_text_if_needed(current["refresh_token"], aad=_AAD)
    save_connection(target, refresh, verified=True)
    activate_live_accepted(target)
    print("Real Pickle Windows Job acceptance PASS. Free daily work/coding route configured.")



def activate_live_accepted(target):
    """Finish activation without re-running a passed live acceptance."""
    import asyncio
    from src.memory.database import get_database_manager

    current = connection()
    if not current or current["sheet_id"] != target or current.get("verified") is not True:
        raise SystemExit("Live acceptance has not been recorded; no routing changes made.")
    # A standalone command does not inherit the running server's initialized
    # database manager. Use the canonical migration-aware initialization.
    db = get_database_manager()
    if not db.is_initialized() and not asyncio.run(db.initialize(max_retries=1)):
        raise SystemExit("Database initialization failed; verified acceptance retained.")
    activate_accepted(target)


def activate_accepted(target):
    """Only a live-accepted connection may unpause the user's existing harness."""
    from src.app_config_store import (
        APP_CONFIG_MISSING, load_stored_app_config_sync, update_app_config_keys_sync,
    )
    from src.jobs.team_composition import PAUSED_HARNESSES_KEY

    current = connection()
    if not current or current["sheet_id"] != target or current.get("verified") is not True:
        raise SystemExit("Live acceptance has not been recorded; no routing changes made.")
    config = load_stored_app_config_sync()

    def stored(key):
        value = config
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                return APP_CONFIG_MISSING
            value = value[part]
        return value

    paused = stored(PAUSED_HARNESSES_KEY)
    if paused is not APP_CONFIG_MISSING and not isinstance(paused, list):
        raise SystemExit("Unexpected pause configuration; not overwritten.")
    if paused is APP_CONFIG_MISSING or "pickle" not in paused:
        return
    changes = {PAUSED_HARNESSES_KEY: [v for v in paused if v != "pickle"]}
    expected = {PAUSED_HARNESSES_KEY: paused}
    if not update_app_config_keys_sync(changes, expected_values=expected, raise_on_error=True):
        raise SystemExit("Live acceptance passed, but routing changed concurrently; existing settings were preserved.")


def main():
    load_dotenv(ROOT / ".env")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("connect", "status", "initialize", "monitor-prompt", "probe", "accept", "activate"))
    p.add_argument("--timeout", type=int, default=1200)
    args = p.parse_args()
    if args.action == "connect":
        authorize()
        return
    target = pickle_target()
    if not target:
        raise SystemExit("Pickle queue not connected.")
    tr = PickleTransport(target)
    if args.action == "initialize":
        current = tr._values("GET", "Tasks!A1:G1").get("values", [])
        if current and current != [HEADERS]:
            raise SystemExit("Existing queue header differs; not overwritten.")
        if not current:
            tr._values("PUT", "Tasks!A1:G1", params={"valueInputOption": "RAW"},
                       body={"values": [HEADERS]})
        tr.preflight()
        print("Header verified.")
    elif args.action == "monitor-prompt":
        print(monitor_prompt(target))
    elif args.action == "accept":
        accept_live(target)
    elif args.action == "activate":
        tr.preflight()
        activate_live_accepted(target)
        print("Previously accepted Pickle queue activated for free daily work/coding.")

    elif args.action == "status":
        tr.preflight()
        print(json.dumps({"sheet_url": f"https://docs.google.com/spreadsheets/d/{target}/edit",
                          "accepted": connection().get("verified") is True}))
    else:
        tr.preflight()
        marker = uuid4().hex
        proof = "AOITALK-QUEUE-" + secrets.token_hex(12)
        tr.send(f"AoiTalk task reference: {marker}\n\nReturn exactly {proof}.")
        print(f"Submitted probe {marker}.", flush=True)
        deadline = time.monotonic() + max(1, args.timeout)
        while time.monotonic() < deadline:
            result = tr.result(marker)
            if result is not None:
                if result.strip() != proof:
                    raise SystemExit("Queue response mismatch.")
                print("Live queue roundtrip PASS. Workspace/coding acceptance remains separate.")
                return
            time.sleep(15)
        tr.cancel(marker)
        raise SystemExit("Queue probe timed out.")


if __name__ == "__main__":
    try:
        main()
    except RemoteAgentError as exc:
        raise SystemExit(str(exc)) from None